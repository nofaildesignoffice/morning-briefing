"""3단계: 결정적 검증. draft.json이 규칙을 어기면 발행을 막는다.
사용: python pipeline/validate.py [YYYY-MM-DD]   (종료코드 0 = 통과)
"""
import json, re, sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KST = timezone(timedelta(hours=9))
DATE = sys.argv[1] if len(sys.argv) > 1 else datetime.now(KST).strftime("%Y-%m-%d")
WORK = ROOT / "work" / DATE
ORDER = ["kr", "global", "ai", "china", "physical", "musk"]
TYPES = {"official", "news", "community", "video", "person"}
errs = []


def err(msg):
    errs.append(msg)


def norm(s):
    return re.sub(r"\s+", " ", (s or "")).strip().lower()


try:
    draft = json.loads((WORK / "draft.json").read_text(encoding="utf-8"))
except Exception as e:
    print(f"[validate] draft.json을 읽을 수 없음: {e}")
    sys.exit(1)

cand = json.loads((WORK / "candidates.json").read_text(encoding="utf-8"))
social_p = WORK / "social.json"
social = json.loads(social_p.read_text(encoding="utf-8")) if social_p.exists() else {"reddit": [], "x": []}
src = json.loads((ROOT / "sources.json").read_text(encoding="utf-8"))

allowed = set()
for items in cand["sections"].values():
    for c in items:
        allowed.add(c["url"])
        for a in c.get("also_reported_by", []):
            allowed.add(a["url"])
        if c.get("discussion"):
            allowed.add(c["discussion"])
for r in social.get("reddit", []):
    allowed.add(r["url"])
    if r.get("link"):
        allowed.add(r["link"])
et_p = WORK / "experts_text.json"
expert_text = {u: norm(t) for u, t in json.loads(et_p.read_text(encoding="utf-8")).items()} if et_p.exists() else {}
x_text = {x["url"]: norm(x["text"]) + " " + norm(x.get("quoted")) for x in social.get("x", [])}
allowed |= set(x_text)

def text_ok(tag, obj, *fields):
    for f in fields:
        if not (isinstance(obj.get(f), str) and obj[f].strip()):
            err(f"{tag} '{f}' 비어 있음")


def urls_ok(tag, urls):
    if not (isinstance(urls, list) and urls):
        err(f"{tag} 근거 URL이 없음")
        return
    for u in urls:
        if u not in allowed:
            err(f"{tag} 수집되지 않은 URL(지어냈거나 변형됨): {u}")


# 비서 브리핑
b = draft.get("briefing")
if not isinstance(b, dict):
    err("briefing이 없음")
else:
    text_ok("[briefing]", b, "headline", "opening")
    st = b.get("stories") or []
    if not 3 <= len(st) <= 5:
        err(f"[briefing] stories는 3~5개여야 함: {len(st)}개")
    for i, s in enumerate(st):
        tag = f"[story#{i + 1}]"
        text_ok(tag, s, "kicker", "title", "take")
        body = s.get("body")
        if not (isinstance(body, list) and 2 <= len(body) <= 4 and all(isinstance(p, str) and p.strip() for p in body)):
            err(f"{tag} body는 문단 2~4개여야 함")
        urls_ok(tag, s.get("refs"))
    if [f.get("key") for f in b.get("flows") or []] != ["economy", "rates", "stocks", "tech"]:
        err("[briefing] flows는 economy, rates, stocks, tech 순서로 4개여야 함")
    for f in b.get("flows") or []:
        text_ok(f"[flow {f.get('key')}]", f, "line")
        if f.get("dir") not in ("up", "down", "flat", "mixed"):
            err(f"[flow {f.get('key')}] dir 잘못됨: {f.get('dir')}")
    # 흐름에 적은 증시 숫자(소수)는 수집한 값과 같아야 한다
    mk_p = WORK / "markets.json"
    mk = json.loads(mk_p.read_text(encoding="utf-8")) if mk_p.exists() else []
    if mk:
        vals = [abs(m[k]) for m in mk for k in ("close", "d1", "d5", "m1")]
        for f in b.get("flows") or []:
            if f.get("key") not in ("rates", "stocks"):
                continue
            for t in re.findall(r"\d[\d,]*\.\d+", str(f.get("line"))):
                n, dec = float(t.replace(",", "")), len(t.split(".")[1])
                if not any(abs(v - n) <= 0.5 * 10 ** -dec + 1e-9 for v in vals):
                    err(f"[flow {f['key']}] markets.json에 없는 숫자: {t}")
    for i, w in enumerate(b.get("watch") or []):
        text_ok(f"[watch#{i + 1}]", w, "when", "what", "why")

radar = draft.get("radar")
if not isinstance(radar, list) or len(radar) > 6:
    err("radar는 0~6개 목록이어야 함")
for i, t in enumerate(radar if isinstance(radar, list) else []):
    text_ok(f"[radar#{i + 1}]", t, "name", "what", "use", "source")
    if t.get("kind") not in ("service", "skill", "model", "tech"):
        err(f"[radar#{i + 1}] kind 잘못됨: {t.get('kind')}")
    urls_ok(f"[radar#{i + 1}]", [t.get("url")])

if draft.get("date") != DATE:
    err(f"date가 {DATE}가 아님: {draft.get('date')}")
brief = draft.get("brief")
if not (isinstance(brief, list) and len(brief) == 3 and all(isinstance(b, str) and b.strip() for b in brief)):
    err("brief는 비어 있지 않은 문장 3개여야 함")

secs = draft.get("sections", [])
if [s.get("key") for s in secs] != ORDER:
    err(f"sections 순서/구성이 {ORDER}와 다름: {[s.get('key') for s in secs]}")

seen_urls, seen_slugs, total = set(), set(), 0
for s in secs:
    key = s.get("key")
    cap = src["sections"].get(key, {}).get("cap", 6)
    items = s.get("items", [])
    total += len(items)
    if len(items) > cap:
        err(f"[{key}] {len(items)}건 > cap {cap}")
    for i, it in enumerate(items):
        tag = f"[{key}#{i + 1}]"
        for f in ("title", "summary", "why", "source", "url", "slug", "type"):
            if not str(it.get(f, "")).strip():
                err(f"{tag} '{f}' 비어 있음")
        if it.get("type") not in TYPES:
            err(f"{tag} type 잘못됨: {it.get('type')}")
        if not isinstance(it.get("score"), (int, float)) or it["score"] < 6:
            err(f"{tag} score는 6 이상 숫자여야 함")
        if it.get("url") not in allowed:
            err(f"{tag} 수집되지 않은 URL(지어냈거나 변형됨): {it.get('url')}")
        if it.get("url") in seen_urls:
            err(f"{tag} 같은 URL 중복")
        if it.get("slug") in seen_slugs:
            err(f"{tag} 같은 사건(slug) 중복: {it.get('slug')}")
        seen_urls.add(it.get("url"))
        seen_slugs.add(it.get("slug"))
        if "[예시]" in json.dumps(it, ensure_ascii=False):
            err(f"{tag} 예시 데이터가 섞임")

if total < 6:
    err(f"전체 뉴스가 {total}건뿐임(최소 6건)")

for i, v in enumerate(draft.get("voices", [])):
    tag = f"[voice#{i + 1}]"
    for f in ("person", "role", "topic", "quote", "insight", "original", "url"):
        if not str(v.get(f, "")).strip():
            err(f"{tag} '{f}' 비어 있음")
    if v.get("url") not in allowed:
        err(f"{tag} 수집되지 않은 URL: {v.get('url')}")
    elif v["url"] in x_text:
        o = norm(v.get("original")).rstrip(".…")
        if o and o not in x_text[v["url"]]:
            err(f"{tag} original이 X 원문과 글자 그대로 일치하지 않음 (발언 조작 금지)")
    elif v["url"] in expert_text:
        o = norm(v.get("original")).rstrip(".…")
        if o and o not in expert_text[v["url"]]:
            err(f"{tag} original이 수집된 글과 글자 그대로 일치하지 않음 (발언 조작 금지)")

if errs:
    print(f"[validate] 실패 {len(errs)}건")
    for e in errs:
        print(" -", e)
    sys.exit(1)
print(f"[validate] 통과: 브리핑 {len(st)}꼭지, 뉴스 {total}건, 인사이트 {len(draft.get('voices', []))}건, 새 도구 {len(radar)}건")
