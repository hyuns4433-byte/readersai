"""같은 주소·같은 물건에 여러 부동산이 올린 매물(매물번호만 다른 중복)이
빠지지 않고 모두 저장되는지 보는 시험 — 경쟁 매물·주택.

실행: python3 tests/test_same_address.py
"""

import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.dirname(HERE)

_tmp = tempfile.mkdtemp(prefix="leaders_sameaddr_test_")
os.environ["DATA_DIR"] = _tmp
os.environ["ADMIN_PIN"] = "test-pin-1234"
os.environ["COOKIE_SECURE"] = "0"
os.environ.pop("DATABASE_URL", None)

sys.path.insert(0, APP_DIR)
import app as leaders  # noqa: E402

PIN = {"X-Admin-Pin": "test-pin-1234"}

ADDR = "송파구 잠실동 190-4"


def check(cond, msg):
    if not cond:
        print(f"  ✗ {msg}")
        raise SystemExit(1)
    print(f"  ✓ {msg}")


# 같은 건물(잠실동 190-4)·같은 조건(월세 8,100/500, 전용 131㎡)을 세 부동산이 각각 올린 매물.
DUP_COMPS = [
    {"n": "2667916462", "r": "NBC공인중개사사무소", "d": "잠실동", "a": ADDR,
     "t": "사무실", "tr": "월세", "p": "8,100/500", "e": 131.0, "py": 39.6, "f": "3/5"},
    {"n": "2667899007", "r": "시대공인중개사", "d": "잠실동", "a": ADDR,
     "t": "사무실", "tr": "월세", "p": "8,100/500", "e": 131.0, "py": 39.6, "f": "3/5"},
    {"n": "2667661215", "r": "세움공인중개사사무소", "d": "잠실동", "a": ADDR,
     "t": "사무실", "tr": "월세", "p": "8,100/500", "e": 131.0, "py": 39.6, "f": "3/5"},
]


def comps(c):
    j = c.get("/api/competitors").get_json() or {}
    cols = j.get("cols") or []
    rows = [dict(zip(cols, r)) if isinstance(r, list) else r for r in j.get("items", [])]
    return j, {it["n"]: it for it in rows}


def main():
    leaders.app.config["TESTING"] = True
    c = leaders.app.test_client()
    r = c.post("/login", data={"pin": "test-pin-1234", "next": "/"}, follow_redirects=False)
    check(r.status_code in (302, 303), "로그인")

    print("[1] 경쟁 매물: 같은 주소·같은 조건, 부동산만 다른 3건")
    base = comps(c)[0].get("total") or 0   # 시드(12/11 자료) 위에 얹는다
    r = c.post("/api/competitors/sync",
               json={"date": "2026-12-14", "mode": "append", "items": DUP_COMPS}, headers=PIN)
    check(r.status_code == 200, f"sync → 200 (실제 {r.status_code})")
    j = r.get_json() or {}
    check(j.get("synced") == 3, f"3건 모두 저장(주소로 합치지 않음) — 실제 {j.get('synced')}")
    meta, items = comps(c)
    check(meta.get("total") == base + 3, f"목록 전체 {base + 3}건 — 실제 {meta.get('total')}")
    for it in DUP_COMPS:
        check(it["n"] in items, f"{it['r']} 매물 {it['n']} 남아 있음")
    check(len({items[d["n"]]["r"] for d in DUP_COMPS}) == 3, "부동산 3곳이 각각 한 줄")

    print("[2] 같은 매물번호가 다시 오면 새 값으로 갈아끼운다(늘어나지 않음)")
    r = c.post("/api/competitors/sync", json={
        "date": "2026-12-14", "mode": "append",
        "items": [{"n": "2667899007", "r": "시대공인중개사", "d": "잠실동", "a": ADDR,
                   "t": "사무실", "tr": "월세", "p": "8,000/500", "e": 131.0}],
    }, headers=PIN)
    check(r.status_code == 200, "갱신 200")
    meta, items = comps(c)
    check(meta.get("total") == base + 3, f"여전히 {base + 3}건 — 실제 {meta.get('total')}")
    check(items["2667899007"]["p"] == "8,000/500", f"가격 갱신 — {items['2667899007']['p']}")

    print("[3] 한 번에 같은 매물번호가 두 번 와도 500 으로 배치를 잃지 않는다")
    r = c.post("/api/competitors/sync", json={
        "date": "2026-12-14", "mode": "append",
        "items": [{"n": "2667000001", "r": "모아공인중개사사무소", "d": "잠실동", "a": "송파구 잠실동 5-1",
                   "t": "상가", "tr": "월세", "p": "2,000/150"},
                  {"n": "2667000001", "r": "모아공인중개사사무소", "d": "잠실동", "a": "송파구 잠실동 5-1",
                   "t": "상가", "tr": "월세", "p": "2,000/150"}],
    }, headers=PIN)
    check(r.status_code == 200, f"200 (실제 {r.status_code})")
    check((r.get_json() or {}).get("synced") == 1, "같은 번호는 한 줄만")
    meta, items = comps(c)
    check(meta.get("total") == base + 4, f"전체 {base + 4}건 — 실제 {meta.get('total')}")

    print("[4] 주택: 같은 주소·같은 가격, 부동산만 다른 매물")
    hs = [
        {"n": "H-A", "d": "석촌동", "a": "석촌동 백제고분로40길 35-18", "ht": "다세대",
         "tr": "전세", "p": "1억 2,000", "e": 45.0, "f": "2/4", "dr": "남향",
         "r": "(주)엘앤에이부동산중개법인", "title": "다세대 전세"},
        {"n": "H-B", "d": "석촌동", "a": "석촌동 백제고분로40길 35-18", "ht": "다세대",
         "tr": "전세", "p": "1억 2,000", "e": 45.0, "f": "2/4", "dr": "남향",
         "r": "로얄공인중개사사무소", "title": "다세대 전세"},
    ]
    r = c.post("/api/housing/sync", json={"date": "2026-12-14", "mode": "append", "items": hs}, headers=PIN)
    check(r.status_code == 200, f"주택 sync → 200 (실제 {r.status_code})")
    check((r.get_json() or {}).get("synced") == 2, "두 부동산 모두 저장")
    j = c.get("/api/housing").get_json() or {}
    check(j.get("total") == 2, f"주택 2건 — 실제 {j.get('total')}")
    check(len({it["realtor"] for it in j["items"]}) == 2, "부동산 2곳이 각각 한 줄")

    print("[5] 주택: 매물번호가 없어도 부동산이 다르면 따로 저장")
    r = c.post("/api/housing/sync", json={"date": "2026-12-14", "mode": "append", "items": [
        {"d": "방이동", "a": "방이동 62-12", "ht": "다가구", "tr": "월세", "p": "1,000/50",
         "r": "마을공인중개사", "title": "다가구 월세"},
        {"d": "방이동", "a": "방이동 62-12", "ht": "다가구", "tr": "월세", "p": "1,000/50",
         "r": "한양공인중개사사무소", "title": "다가구 월세"},
    ]}, headers=PIN)
    check(r.status_code == 200, "번호 없이도 200")
    check((r.get_json() or {}).get("synced") == 2, "부동산 2곳 각각 저장")
    j = c.get("/api/housing").get_json() or {}
    check(j.get("total") == 4, f"주택 4건 — 실제 {j.get('total')}")

    print("[6] 화면에 쓰는 경쟁 매물 조회 그대로")
    r = c.get("/api/competitors")
    check(r.status_code == 200 and (r.get_json() or {}).get("ok") is True, "/api/competitors 200")
    r = c.get("/healthz")
    j = r.get_json() or {}
    check(r.status_code == 200 and j.get("ok") is True, "/healthz ok")
    check((j.get("columns") or {}).get("ok") is True, "columns.ok")

    print("\n모두 통과")


if __name__ == "__main__":
    main()
