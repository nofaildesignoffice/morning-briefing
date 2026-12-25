"""1단계 보조: 증시·환율·금리 최근 한 달 흐름(네이버 금융) → work/<date>/markets.json
숫자는 모델이 아니라 코드가 확정한다. 일부가 실패해도 나머지로 진행한다.
사용: python pipeline/markets.py [YYYY-MM-DD]
"""
import json, sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
import requests

ROOT = Path(__file__).resolve().parent.parent
KST = timezone(timedelta(hours=9))
DATE = sys.argv[1] if len(sys.argv) > 1 else datetime.now(KST).strftime("%Y-%m-%d")
WORK = ROOT / "work" / DATE
UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"}
KR, WD = "https://m.stock.naver.com/api", "https://api.stock.naver.com"
ITEMS = [  # key, 이름, 묶음, 주소, 단위
    ("kospi", "코스피", "국내", f"{KR}/index/KOSPI/price", ""),
    ("kosdaq", "코스닥", "국내", f"{KR}/index/KOSDAQ/price", ""),
    ("usdkrw", "원/달러", "환율·금리", f"{WD}/marketindex/exchange/FX_USDKRW/prices", "원"),
    ("us10y", "미국 10년 금리", "환율·금리", f"{WD}/marketindex/bond/US10YT=RR/prices", "%"),
    ("sp500", "S&P 500", "미국", f"{WD}/index/.INX/price", ""),
    ("nasdaq", "나스닥", "미국", f"{WD}/index/.IXIC/price", ""),
    ("sox", "필라델피아 반도체", "미국", f"{WD}/index/.SOX/price", ""),
    ("samsung", "삼성전자", "종목", f"{KR}/stock/005930/price", "원"),
    ("hynix", "SK하이닉스", "종목", f"{KR}/stock/000660/price", "원"),
    ("nvda", "엔비디아", "종목", f"{WD}/stock/NVDA.O/price", "달러"),
    ("tsla", "테슬라", "종목", f"{WD}/stock/TSLA.O/price", "달러"),
]


def fetch(item):
    key, name, group, url, unit = item
    try:
        r = requests.get(url, params={"page": 1, "pageSize": 22}, headers=UA, timeout=15)
        r.raise_for_status()
        raw = r.json()
        rows = [(x["localTradedAt"][:10], float(str(x["closePrice"]).replace(",", ""))) for x in raw]
        rows = sorted({d: c for d, c in reversed(rows)}.items())      # 하루 한 값, 오래된 순
        c = [v for d, v in rows if d <= DATE]
        if len(c) < 6:
            return None
        pct = lambda n: round((c[-1] / c[-1 - n] - 1) * 100, 2)
        out = {"key": key, "name": name, "group": group, "unit": unit, "asof": [d for d, _ in rows if d <= DATE][-1],
               "close": c[-1], "d1": pct(1), "d5": pct(5), "m1": pct(len(c) - 1), "days": len(c), "spark": c}
        if key == "us10y":   # 금리는 변화율이 아니라 %p로 읽는다
            out.update(d1=round(c[-1] - c[-2], 3), d5=round(c[-1] - c[-6], 3), m1=round(c[-1] - c[0], 3), change_unit="%p")
        else:                # 하루 등락률은 권리락 등을 반영한 네이버 공시값을 쓴다
            last = max((x for x in raw if x["localTradedAt"][:10] <= DATE), key=lambda x: x["localTradedAt"])
            out["d1"] = float(str(last["fluctuationsRatio"]).replace(",", ""))
        return out
    except Exception as e:
        print(f"[markets] {name} 실패: {str(e)[:80]}")
        return None


if __name__ == "__main__":
    WORK.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(4) as ex:
        got = [m for m in ex.map(fetch, ITEMS) if m]
    (WORK / "markets.json").write_text(json.dumps(got, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[markets] {len(got)}/{len(ITEMS)}개")
