"""1단계: 결정적 수집 (RSS · Google News · Hacker News · YouTube RSS · 전문가 글/팟캐스트 · 새 도구).

모델이 아니라 코드가 출처·날짜·URL을 확정한다. 결과: work/<date>/candidates.json
사용: python pipeline/fetch.py [YYYY-MM-DD]
"""
import json, re, sys, html, time, difflib, urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
import xml.etree.ElementTree as ET
import threading
import requests

ROOT = Path(__file__).resolve().parent.parent
KST = timezone(timedelta(hours=9))
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"}
TODAY = sys.argv[1] if len(sys.argv) > 1 else datetime.now(KST).strftime("%Y-%m-%d")
WORK = ROOT / "work" / TODAY
WORK.mkdir(parents=True, exist_ok=True)
SRC = json.loads((ROOT / "sources.json").read_text(encoding="utf-8"))
NOW = datetime.now(timezone.utc)
LOOKBACK = timedelta(hours=SRC.get("lookback_hours", 36))
VIDEO_LOOKBACK = timedelta(hours=72)
EXPERT_LOOKBACK = timedelta(hours=96)   # 긴 글·팟캐스트는 매일 나오지 않아 넉넉히 본다(이미 실은 URL은 seen이 거른다)
EXPERT_TEXT = 1500                      # 후보에 싣는 본문 길이. 전문은 experts_text.json에 따로 둔다(발언 검증용)
SECTION_CAP = {"experts": 60, "tools": 50}
GNEWS_PER_QUERY = 15
coverage = {}


def get(url, **kw):
    kw.setdefault("timeout", 20)
    kw.setdefault("headers", UA)
    for i in range(2):
        try:
            r = requests.get(url, **kw)
            if r.status_code == 200:
                return r
        except requests.RequestException:
            pass
        time.sleep(1.5)
    return None


def clean(s, n=None):
    s = html.unescape(re.sub(r"<[^>]+>", " ", s or ""))
    s = re.sub(r"\s+", " ", s).strip()
    return s[:n] if n else s


def parse_date(s):
    if not s:
        return None
    try:
        d = parsedate_to_datetime(s)
    except Exception:
        try:
            d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except Exception:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.astimezone(timezone.utc)


def norm_url(u):
    p = urllib.parse.urlsplit(u.strip())
    q = [(k, v) for k, v in urllib.parse.parse_qsl(p.query) if not k.lower().startswith(("utm_", "fbclid", "gclid", "ref"))]
    return urllib.parse.urlunsplit((p.scheme.lower(), p.netloc.lower().removeprefix("www."), p.path.rstrip("/"), urllib.parse.urlencode(q), ""))


def parse_feed(content):
    root = ET.fromstring(content)
    out = []
    ns = {"a": "http://www.w3.org/2005/Atom", "media": "http://search.yahoo.com/mrss/"}
    for it in root.iter("item"):
        out.append({
            "title": clean(it.findtext("title")),
            "url": (it.findtext("link") or "").strip(),
            "published": it.findtext("pubDate") or it.findtext("{http://purl.org/dc/elements/1.1/}date"),
            "snippet": clean(it.findtext("description"), 400),
            "outlet": clean(it.findtext("source")) or None,
            "full": clean(it.findtext("{http://purl.org/rss/1.0/modules/content/}encoded") or it.findtext("description")),
            "guid": (it.findtext("guid") or "").strip(),
        })
    for e in root.iter("{http://www.w3.org/2005/Atom}entry"):
        link = e.find("a:link[@rel='alternate']", ns)
        if link is None:
            link = e.find("a:link", ns)
        desc = e.findtext("media:group/media:description", namespaces=ns) or e.findtext("a:summary", namespaces=ns) or e.findtext("a:content", namespaces=ns)
        out.append({
            "title": clean(e.findtext("a:title", namespaces=ns)),
            "url": link.get("href") if link is not None else "",
            "published": e.findtext("a:published", namespaces=ns) or e.findtext("a:updated", namespaces=ns),
            "snippet": clean(desc, 400),
            "outlet": None,
            "full": clean(e.findtext("a:content", namespaces=ns) or desc),
        })
    return out


DECODE_LOCK = threading.Lock()
DECODE_STATE = {"fails": 0, "done": 0}
DECODE_MAX_FAILS = 4      # 연속 실패가 이만큼이면 차단으로 보고 변환 중단
DECODE_PER_QUERY = 5      # 검색어당 원문 변환 건수 (나머지는 Google News 링크 유지)


def gnews_decode(link):
    """news.google.com 리다이렉트 → 언론사 원문 URL. 차단되면 바로 포기(None)."""
    with DECODE_LOCK:
        if DECODE_STATE["fails"] >= DECODE_MAX_FAILS:
            return None
        u = _gnews_decode(link)
        DECODE_STATE["fails"] = 0 if u else DECODE_STATE["fails"] + 1
        DECODE_STATE["done"] += 1
        time.sleep(0.4)
        return u


def _gnews_decode(link):
    try:
        aid = link.split("/articles/")[1].split("?")[0]
        p = requests.get("https://news.google.com/articles/" + aid, headers=UA, timeout=10)
        if p.status_code != 200:
            return None
        sg = re.search(r'data-n-a-sg="([^"]+)"', p.text)
        ts = re.search(r'data-n-a-ts="([^"]+)"', p.text)
        if not (sg and ts):
            return None
        req = [["Fbv4je", f'["garturlreq",[["X","X",["X","X"],null,null,1,1,"US:en",null,1,null,null,null,null,null,0,1],"X","X",1,[1,1,1],1,1,null,0,0,null,0],"{aid}",{ts.group(1)},"{sg.group(1)}"]']]
        d = requests.post("https://news.google.com/_/DotsSplashUi/data/batchexecute",
                          headers={**UA, "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8"},
                          data="f.req=" + urllib.parse.quote(json.dumps([req])), timeout=10).text
        arr = json.loads(d.split("\n\n")[1])[:-2]
        return json.loads(arr[0][2])[1]
    except Exception:
        return None


def mk(section, src_name, src_type, why, it):
    return {"section": section, "source_feed": src_name, "type": src_type, "why_source": why,
            "title": it["title"], "url": it["url"], "outlet": it.get("outlet") or src_name,
            "published": it["published_dt"].isoformat(), "snippet": it.get("snippet", "")}


def recent(items, window):
    keep = []
    for it in items:
        d = parse_date(it.get("published"))
        if d and NOW - d <= window and d <= NOW + timedelta(hours=1):
            it["published_dt"] = d
            keep.append(it)
    return keep


def job_rss(section, s):
    r = get(s["url"])
    if not r:
        coverage[s["name"]] = "failed"
        return []
    try:
        items = recent(parse_feed(r.content), LOOKBACK)
    except ET.ParseError:
        coverage[s["name"]] = "failed(parse)"
        return []
    coverage[s["name"]] = f"ok({len(items)})"
    return [mk(section, s["name"], s["type"], s["why"], it) for it in items]


def job_gnews(section, g):
    hl, gl, ceid = ("ko", "KR", "KR:ko") if g["lang"] == "ko" else ("en-US", "US", "US:en")
    url = f"https://news.google.com/rss/search?q={urllib.parse.quote(g['q'] + ' when:1d')}&hl={hl}&gl={gl}&ceid={ceid}"
    name = f"GoogleNews[{g['q'][:40]}]"
    r = get(url)
    if not r:
        coverage[name] = "failed"
        return []
    items = recent(parse_feed(r.content), LOOKBACK)[:GNEWS_PER_QUERY]
    out, decoded = [], 0
    for i, it in enumerate(items):
        it["title"] = re.sub(r"\s+-\s+[^-]+$", "", it["title"])  # "제목 - 언론사" → 제목
        real = gnews_decode(it["url"]) if i < DECODE_PER_QUERY else None
        if real:
            it["url"], decoded = real, decoded + 1
        c = mk(section, it.get("outlet") or "Google News", "news", g["why"], it)
        c["via"] = "google_news" if not real else "google_news_resolved"
        out.append(c)
    coverage[name] = f"ok({len(out)}, 원문변환 {decoded})"
    return out


def job_hn(section, h):
    since = int((NOW - LOOKBACK).timestamp())
    url = ("https://hn.algolia.com/api/v1/search_by_date?tags=story&hitsPerPage=100"
           f"&numericFilters=points>{h['min_points']},created_at_i>{since}")
    r = get(url)
    if not r:
        coverage["HackerNews"] = "failed"
        return []
    pat = re.compile(r"\b(" + h["query"].replace(" OR ", "|") + r")\b", re.I)
    out = []
    for x in r.json().get("hits", []):
        if not pat.search(x.get("title") or ""):
            continue
        d = datetime.fromtimestamp(x["created_at_i"], timezone.utc)
        out.append({"section": section, "source_feed": "Hacker News", "type": "community", "why_source": h["why"],
                    "title": x["title"], "url": x.get("url") or f"https://news.ycombinator.com/item?id={x['objectID']}",
                    "outlet": "Hacker News", "published": d.isoformat(),
                    "snippet": f"HN {x['points']} points · {x.get('num_comments', 0)} comments",
                    "discussion": f"https://news.ycombinator.com/item?id={x['objectID']}", "score": x["points"]})
    coverage["HackerNews"] = f"ok({len(out)})"
    return out


def job_yt(y):
    r = get(f"https://www.youtube.com/feeds/videos.xml?channel_id={y['channel_id']}")
    name = f"YouTube {y['name']}"
    if not r:
        coverage[name] = "failed"
        return []
    items = recent(parse_feed(r.content), VIDEO_LOOKBACK)
    items = [i for i in items if "/shorts/" not in i["url"]]
    coverage[name] = f"ok({len(items)})"
    return [mk(y["section"], name, "video", y["why"], it) for it in items]


def job_expert(s):
    """전문가 개인의 글·팟캐스트. 누가 쓴 글인지(person, role)를 후보에 함께 싣는다."""
    r = get(s["url"])
    name = f"전문가 {s['name']}"
    if not r:
        coverage[name] = "failed"
        return []
    try:
        items = parse_feed(r.content)
    except ET.ParseError:
        coverage[name] = "failed(parse)"
        return []
    for it in items:   # 팟캐스트는 <link>가 없거나 음성 파일일 수 있다
        if not it["url"].startswith("http"):
            g = it.get("guid", "")
            # 홈 주소만 있으면 회차마다 달라야 중복으로 걸러지지 않는다
            it["url"] = g if g.startswith("http") else f"{s['home']}?ep={urllib.parse.quote(g, safe='')}" if s.get("home") and g else ""
    items = [i for i in recent(items, EXPERT_LOOKBACK) if i["url"]][:s.get("max", 3)]
    coverage[name] = f"ok({len(items)})"
    out = []
    for it in items:
        c = mk("experts", s["name"], "person", s["why"], it)
        c.update(format=s.get("format", "글"), person=s.get("person"), role=s.get("role"), topic=s.get("topic"),
                 snippet=it.get("full", "")[:EXPERT_TEXT], full=it.get("full", ""))
        out.append(c)
    return out


def job_tool(s):
    out = job_rss("tools", s)
    return sorted(out, key=lambda c: c["published"], reverse=True)[:s.get("max", 10)]


def job_github(g):
    """최근 만들어져 별이 빠르게 붙은 AI 저장소. 별 수는 조작될 수 있어 편집 단계에서 내용을 확인한다."""
    since = (NOW - timedelta(days=g["days"])).strftime("%Y-%m-%d")
    out = []
    for q in g["queries"]:
        r = get("https://api.github.com/search/repositories?sort=stars&per_page=10&q="
                + urllib.parse.quote(f"{q} created:>{since} stars:>{g['min_stars']}"))
        for x in (r.json().get("items", []) if r else []):
            if x.get("description") and x["html_url"] not in {c["url"] for c in out}:
                out.append({"section": "tools", "source_feed": "GitHub", "type": "community", "why_source": g["why"],
                            "title": f"{x['full_name']}: {clean(x['description'], 160)}", "url": x["html_url"], "outlet": "GitHub",
                            "published": parse_date(x["created_at"]).isoformat(),
                            "snippet": f"★{x['stargazers_count']} · 포크 {x['forks_count']} · 최근 {g['days']}일 안에 생성 · {', '.join(x.get('topics', [])[:8])}"})
    coverage["GitHub 새 저장소"] = f"ok({len(out)})" if out else "failed"
    return out


def title_key(t):
    return re.sub(r"[\W_]+", "", t.lower())


def main():
    jobs = []
    with ThreadPoolExecutor(max_workers=8) as ex:
        for key, sec in SRC["sections"].items():
            for s in sec.get("rss", []):
                jobs.append(ex.submit(job_rss, key, s))
            for g in sec.get("gnews", []):
                jobs.append(ex.submit(job_gnews, key, g))
            if sec.get("hn"):
                jobs.append(ex.submit(job_hn, key, sec["hn"]))
        for y in SRC.get("youtube", []):
            jobs.append(ex.submit(job_yt, y))
        for s in SRC.get("experts", []):
            jobs.append(ex.submit(job_expert, s))
        for s in SRC.get("tools", {}).get("rss", []):
            jobs.append(ex.submit(job_tool, s))
        if SRC.get("tools", {}).get("github"):
            jobs.append(ex.submit(job_github, SRC["tools"]["github"]))
        raw = [c for j in jobs for c in j.result()]

    # 14일 기억: 이미 낸 URL 제외
    seen_path = ROOT / "state" / "seen.json"
    seen = json.loads(seen_path.read_text(encoding="utf-8")) if seen_path.exists() else {}
    seen_urls = {norm_url(u) for u, d in seen.get("urls", {}).items() if d != TODAY}   # 같은 날 다시 만들 때는 오늘 것을 빼지 않는다

    out, keys, titles = [], set(), []
    official_first = sorted(raw, key=lambda c: (c["type"] != "official", c["published"]), reverse=False)
    for c in official_first:
        k = norm_url(c["url"])
        if not c["title"] or k in keys or k in seen_urls:
            continue
        tk = title_key(c["title"])
        dup = next((t for t in titles if difflib.SequenceMatcher(None, tk, t[0]).ratio() >= 0.8), None)
        if dup:
            dup[1].setdefault("also_reported_by", []).append({"outlet": c["outlet"], "url": c["url"]})
            continue
        keys.add(k)
        c["id"] = f"c{len(out) + 1:03d}"
        titles.append((tk, c))
        out.append(c)

    by_sec = {}
    for c in out:
        by_sec.setdefault(c["section"], []).append(c)
    for k in by_sec:  # 여러 매체 보도 + 최신 순
        by_sec[k].sort(key=lambda c: (len(c.get("also_reported_by", [])), c["published"]), reverse=True)
        by_sec[k] = by_sec[k][:SECTION_CAP.get(k, 60)]
    texts = {c["url"]: c.pop("full") for c in by_sec.get("experts", [])}
    (WORK / "experts_text.json").write_text(json.dumps(texts, ensure_ascii=False), encoding="utf-8")

    result = {"date": TODAY, "collected_at": datetime.now(KST).strftime("%Y-%m-%d %H:%M KST"),
              "coverage": coverage, "sections": by_sec}
    (WORK / "candidates.json").write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[fetch] {TODAY}: " + ", ".join(f"{k}={len(v)}" for k, v in by_sec.items()))
    failed = [k for k, v in coverage.items() if v.startswith("failed")]
    if failed:
        print("[fetch] 실패한 출처:", ", ".join(failed))


if __name__ == "__main__":
    main()
