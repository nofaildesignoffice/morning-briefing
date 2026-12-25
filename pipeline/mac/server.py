"""모닝 브리핑 서버: 이 프로젝트 폴더를 맥과 폰에 서비스한다.

  화면·뉴스      index.html, routine.json, news/*.json (이미 공개된 내용이라 키 없이 열림)
  POST /api/sync   기록·루틴 동기화 → data/records.json (항목별로 나중에 고친 쪽이 남음)
  POST /api/login  접속 키 확인 → 쿠키 발급
  /api/voice/*     음성 도우미(127.0.0.1:8770)로 전달
  GET  /connect    폰 연결 QR (이 맥에서만 열림)

/api/는 이 맥에서 직접 열었거나 접속 키 쿠키가 있어야 쓸 수 있다.
data/는 개인 기록이라 git에 올리지 않는다(.gitignore).
실행: launchd com.nofail.morning-server (로그인 시 자동)
"""
import hmac, html, http.client, json, os, re, secrets, shutil, socket, subprocess, sys, threading, time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

PORT = int(os.environ.get("MORNING_PORT", 8780))
ROOT = Path(__file__).resolve().parent.parent.parent
DATA = Path(os.environ.get("MORNING_DATA", ROOT / "data"))
KEY_FILE = Path(os.environ.get("MORNING_KEY", Path.home() / ".local/share/morning-dashboard/access-key"))
VOICE = ("127.0.0.1", 8770)
VOICE_ORIGIN = "https://nofaildesignoffice.github.io"   # voice_server.py가 허용하는 Origin
KINDS = ("reading", "study", "diary", "insight")
COOKIE = "morning_key"
MAX_SYNC, MAX_AUDIO = 30 * 1024 * 1024, 60 * 1024 * 1024
KEEP_BACKUPS = 60
TYPES = {".html": "text/html; charset=utf-8", ".json": "application/json; charset=utf-8",
         ".webmanifest": "application/manifest+json", ".png": "image/png"}
STATIC = re.compile(r"(index\.html|routine\.json|manifest\.webmanifest|icon-\d+\.png|news/[\w-]+\.json)")
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
ID = re.compile(r"[\w-]{1,64}")


def access_key():
    if not KEY_FILE.exists():
        KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write("".join(secrets.choice("abcdefghjkmnpqrstuvwxyz23456789") for _ in range(12)))
    return KEY_FILE.read_text().strip()


# ---------------- 기록 저장 ----------------
_lock = threading.Lock()


def num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v < 1e14 else 0


def load():
    p = DATA / "records.json"
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))   # 깨졌으면 오류를 내고 덮어쓰지 않는다
    return {"notes": {k: [] for k in KINDS}, "deleted": {}, "routine": {}}


def save(state):
    DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
    p, tmp = DATA / "records.json", DATA / "records.json.tmp"
    if p.exists():   # 그날 첫 저장 직전 상태를 백업
        b = DATA / "backups" / f"{time.strftime('%Y-%m-%d')}.json"
        if not b.exists():
            b.parent.mkdir(mode=0o700, exist_ok=True)
            shutil.copy2(p, b)
            for old in sorted(b.parent.glob("*.json"))[:-KEEP_BACKUPS]:
                old.unlink()
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)
        f.flush(); os.fsync(f.fileno())
    os.replace(tmp, p)


def merge(state, inc):
    """inc를 state에 합친다. 바뀐 것이 있으면 True."""
    changed = False
    dele = state["deleted"]
    for k, t in (inc.get("deleted") or {}).items():
        kind, _, i = k.partition("/")
        if kind in KINDS and ID.fullmatch(i) and num(t) > dele.get(k, 0):
            dele[k] = t; changed = True
    for kind in KINDS:
        cur = {x["id"]: x for x in state["notes"].get(kind, [])}
        before = len(cur)
        for x in (inc.get("notes") or {}).get(kind) or []:
            if not (isinstance(x, dict) and ID.fullmatch(str(x.get("id"))) and DATE.fullmatch(str(x.get("date")))):
                continue
            x = {str(k): num(v) if k in ("created", "updated") else str(v if v is not None else "") for k, v in x.items()}
            x.setdefault("updated", 0)
            if x["id"] not in cur or x["updated"] > cur[x["id"]].get("updated", 0):
                if dele.get(f"{kind}/{x['id']}", -1) >= x["updated"]:
                    continue
                cur[x["id"]] = x; changed = True
        keep = [x for x in cur.values() if dele.get(f"{kind}/{x['id']}", -1) < x.get("updated", 0)]
        changed |= len(keep) < before
        state["notes"][kind] = keep
    for d, items in (inc.get("routine") or {}).items():
        if not DATE.fullmatch(d) or not isinstance(items, dict):
            continue
        for i, vt in items.items():
            if not (ID.fullmatch(i) and isinstance(vt, list) and len(vt) == 2):
                continue
            new, old = [bool(vt[0]), num(vt[1])], state["routine"].get(d, {}).get(i)
            if old is None or new[1] > old[1] or (new[1] == old[1] and new[0] and not old[0]):
                state["routine"].setdefault(d, {})[i] = new; changed = True
    return changed


def latest_issue():
    try:
        return max(json.loads((ROOT / "news/index.json").read_text(encoding="utf-8"))["dates"])
    except Exception:
        return ""


# ---------------- 폰 연결 안내 ----------------
TS = ["/opt/homebrew/opt/tailscale/bin/tailscale", f"--socket={Path.home()}/.local/share/morning-dashboard/tailscale/tailscaled.sock"]


def outside_address():
    """Tailscale로 어디서나 열리는 HTTPS 주소. 아직 연결 전이면 None."""
    try:
        web = json.loads(subprocess.run([*TS, "serve", "status", "--json"], capture_output=True, text=True, timeout=5).stdout).get("Web") or {}
        host = next(iter(web)).removesuffix(":443")
        st = json.loads(subprocess.run([*TS, "status", "--json"], capture_output=True, text=True, timeout=5).stdout)
        return f"https://{host}/" if st.get("BackendState") == "Running" else None
    except Exception:
        return None


def addresses():
    out = []
    try:
        name = subprocess.run(["/usr/sbin/scutil", "--get", "LocalHostName"], capture_output=True, text=True, timeout=3).stdout.strip()
        if name: out.append(f"http://{name.lower()}.local:{PORT}/")
    except Exception:
        pass
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))   # 실제로 보내지 않고 내 주소만 알아낸다
            out.append(f"http://{s.getsockname()[0]}:{PORT}/")
    except OSError:
        pass
    return out


def connect_page():
    key, cards, outside = access_key(), "", outside_address()
    urls = [(outside, "어디서나 (추천)")] if outside else []
    urls += [(u, "집 와이파이에서만" + (" · 다른 주소" if n else "")) for n, u in enumerate(addresses())]
    for u, label in urls:
        link = f"{u}#key={key}"
        try:
            import segno
            qr = segno.make(link, error="m").svg_inline(scale=5, border=3)
        except ImportError:
            qr = ""
        cards += f"<section><h2>{label}</h2>{qr}<p>{html.escape(u)}</p></section>"
    return f"""<!DOCTYPE html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>폰 연결 · 모닝 브리핑</title><style>body{{font-family:-apple-system,sans-serif;background:#F6F3EE;color:#2B2926;max-width:820px;margin:40px auto;padding:0 20px;line-height:1.7}}
main{{display:flex;flex-wrap:wrap;gap:16px}}section{{background:#fff;border:1px solid #E4DED5;border-radius:16px;padding:20px}}h2{{font-size:17px;margin:0 0 10px}}code{{background:#D8ED7B;padding:3px 9px;border-radius:7px;font-size:18px}}a{{color:inherit}}</style>
<h1>폰 연결</h1><p>{"폰에 <b>Tailscale</b> 앱을 설치하고 맥과 같은 계정으로 로그인한 뒤, 첫 번째 QR을 찍으세요. 밖에서도 열리고 녹음도 돼요." if outside else "폰을 이 맥과 <b>같은 와이파이</b>에 연결하고 카메라로 QR을 찍으세요."} 열린 화면을 공유 메뉴에서 <b>홈 화면에 추가</b>하면 앱처럼 쓸 수 있어요.</p>
<main>{cards}</main><p>접속 키를 물으면 입력하세요: <code>{html.escape(key)}</code><br>이 키가 있으면 내 기록을 볼 수 있으니 다른 사람에게 알려주지 마세요.</p><p><a href="/">← 대시보드로</a></p></html>"""


# ---------------- HTTP ----------------
class H(BaseHTTPRequestHandler):
    timeout = 60

    def log_message(self, *a): pass

    def _local(self):
        """이 맥의 브라우저에서 직접 연 요청인가(프록시를 거친 요청은 제외)."""
        host = urlsplit("//" + self.headers.get("Host", "")).hostname
        return (self.client_address[0] == "127.0.0.1" and host in ("localhost", "127.0.0.1")
                and not self.headers.get("X-Forwarded-For"))

    def _authed(self):
        if self._local():
            return True
        try:
            c = SimpleCookie(self.headers.get("Cookie", "")).get(COOKIE)
        except Exception:
            c = None
        return bool(c) and hmac.compare_digest(c.value.encode(), access_key().encode())

    def _same_origin(self):
        o = self.headers.get("Origin")
        return not o or urlsplit(o).netloc in (self.headers.get("Host"), self.headers.get("X-Forwarded-Host"))

    def _send(self, code, body, ctype="application/json; charset=utf-8", headers=()):
        if not isinstance(body, bytes):
            body = (body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        for k, v in headers: self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _voice(self, path, body=None):
        c = http.client.HTTPConnection(*VOICE, timeout=200)
        try:
            c.request("GET" if body is None else "POST", path, body,
                      {"Origin": VOICE_ORIGIN, "Content-Type": self.headers.get("Content-Type", "")})
            r = c.getresponse()
            self._send(r.status, r.read())
        except OSError:
            self._send(502, {"error": "음성 도우미가 꺼져 있어요"})
        finally:
            c.close()

    def do_GET(self):
        path = urlsplit(self.path).path.lstrip("/") or "index.html"
        if path == "connect":
            if not self._local():
                return self._send(403, "이 페이지는 맥에서만 열 수 있어요.", "text/plain; charset=utf-8")
            return self._send(200, connect_page(), TYPES[".html"])
        if path in ("api/voice/health", "api/voice/warmup"):
            if not self._authed(): return self._send(401, {"error": "접속 키 필요"})
            return self._voice(path.removeprefix("api/voice"))
        if STATIC.fullmatch(path) and (ROOT / path).is_file():
            return self._send(200, (ROOT / path).read_bytes(), TYPES[Path(path).suffix])
        self._send(404, {"error": "not found"})

    do_HEAD = do_GET

    def do_POST(self):
        path = urlsplit(self.path).path
        if not self._same_origin():
            return self._send(403, {"error": "origin"})
        if path != "/api/login" and not self._authed():
            return self._send(401, {"error": "접속 키 필요"})
        limit = {"/api/login": 1000, "/api/sync": MAX_SYNC, "/api/voice/transcribe": MAX_AUDIO,
                 "/api/voice/organize": 1024 * 1024}.get(path)
        if limit is None:
            return self._send(404, {"error": "not found"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if not 0 < n <= limit:
            return self._send(413, {"error": "본문 크기 오류"})
        raw = self.rfile.read(n)
        if path.startswith("/api/voice/"):
            return self._voice(path.removeprefix("/api/voice"), raw)
        try:
            req = json.loads(raw)
            assert isinstance(req, dict)
        except Exception:
            return self._send(400, {"error": "JSON 오류"})
        if path == "/api/login":
            key = access_key()
            if not hmac.compare_digest(str(req.get("key", "")).strip().lower().encode(), key.encode()):
                time.sleep(1)
                return self._send(401, {"error": "접속 키가 달라요"})
            return self._send(200, {"ok": True}, headers=[
                ("Set-Cookie", f"{COOKIE}={key}; Path=/; Max-Age=34560000; HttpOnly; SameSite=Strict")])
        try:
            with _lock:
                state = load()
                if merge(state, req): save(state)
            self._send(200, {**state, "latest": latest_issue()})
        except Exception as e:
            print(time.strftime("%F %T"), "동기화 오류:", repr(e), file=sys.stderr, flush=True)
            self._send(500, {"error": "기록 저장 실패"})


if __name__ == "__main__":
    access_key()
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
