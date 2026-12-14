"""주택 탭 API 시험 — 저장·중복 병합·필터·30일 롤링·인증.

실행: python3 tests/test_housing.py
"""

import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.dirname(HERE)

_tmp = tempfile.mkdtemp(prefix="leaders_housing_test_")
os.environ["DATA_DIR"] = _tmp
os.environ["ADMIN_PIN"] = "test-pin-1234"
os.environ["COOKIE_SECURE"] = "0"
os.environ.pop("DATABASE_URL", None)

sys.path.insert(0, APP_DIR)
import app as leaders  # noqa: E402

PIN = {"X-Admin-Pin": "test-pin-1234"}


def check(cond, msg):
    if not cond:
        print(f"  ✗ {msg}")
        raise SystemExit(1)
    print(f"  ✓ {msg}")


SAMPLE = [
    {"n": "H-1001", "d": "방이동", "a": "서울 송파구 방이동 62-12", "la": 37.5115, "ln": 127.1262,
     "ht": "다세대", "tr": "전세", "p": "2억 3,000", "e": 59.8, "f": "3/5", "dr": "남향",
     "title": "방이동 다세대 전세", "s": "역 5분, 리모델링", "r": "리더스부동산",
     "u": "https://new.land.naver.com/articles/H-1001"},
    {"article_no": "H-1002", "dong": "잠실동", "addr": "서울 송파구 잠실동 183-3",
     "house_type": "다가구", "deal": "월세", "deposit": 1000, "rent": 60,
     "area_py": 12.5, "floor": "2층", "direction": "남동향",
     "title": "잠실 다가구 월세", "realtor": "모아부동산"},
    # 같은 매물번호가 한 번 더 들어오면 한 건으로 합쳐야 한다.
    {"n": "H-1001", "d": "방이동", "a": "서울 송파구 방이동 62-12", "ht": "다세대", "tr": "전세",
     "p": "2억 3,000", "e": 59.8, "f": "3/5", "dr": "남향", "title": "방이동 다세대 전세"},
]


def main():
    leaders.app.config["TESTING"] = True
    c = leaders.app.test_client()

    print("[1] 로그인 없이는 막힌다")
    r = c.get("/api/housing", headers={"Accept": "application/json"})
    check(r.status_code == 401, f"GET /api/housing → 401 (실제 {r.status_code})")
    r = c.post("/api/housing/sync", json={"date": "2026-12-13", "items": SAMPLE})
    check(r.status_code == 401, f"POST /api/housing/sync → 401 (실제 {r.status_code})")

    print("[2] 관리자 핀으로 저장")
    r = c.post("/api/housing/sync", json={"date": "2026-12-13", "items": SAMPLE}, headers=PIN)
    check(r.status_code == 200, f"sync → 200 (실제 {r.status_code})")
    j = r.get_json() or {}
    check(j.get("synced") == 2, f"같은 매물번호는 합쳐 2건 저장 (실제 {j.get('synced')})")
    check(j.get("total") == 2, f"그 날짜 2건 (실제 {j.get('total')})")

    print("[3] 목록·값 정리")
    r = c.post("/login", data={"pin": "test-pin-1234", "next": "/"}, follow_redirects=False)
    check(r.status_code in (302, 303), "로그인")
    r = c.get("/api/housing")
    check(r.status_code == 200, f"GET /api/housing → 200 (실제 {r.status_code})")
    j = r.get_json() or {}
    check(j.get("total") == 2, f"전체 2건 (실제 {j.get('total')})")
    items = {it["no"]: it for it in j.get("items", [])}
    a = items.get("H-1001") or {}
    check(a.get("htype") == "다세대", f"유형 정리: {a.get('htype')}")
    check(a.get("deal") == "전세", f"거래 정리: {a.get('deal')}")
    check(a.get("deposit") == 23000, f"'2억 3,000' → 보증금 23000만원 (실제 {a.get('deposit')})")
    check(abs((a.get("py") or 0) - 18.1) < 0.2, f"㎡ → 평 계산 (실제 {a.get('py')})")
    check(a.get("dir") == "남향", f"향 보존: {a.get('dir')}")
    b = items.get("H-1002") or {}
    check(b.get("htype") == "다가구", f"긴 키 유형: {b.get('htype')}")
    check(b.get("deal") == "월세", f"긴 키 거래: {b.get('deal')}")
    check(b.get("deposit") == 1000 and b.get("rent") == 60, "보증금·월세 숫자")
    check(abs((b.get("m2") or 0) - 41.3) < 0.3, f"평 → ㎡ 계산 (실제 {b.get('m2')})")
    check(j.get("by_dong", {}).get("방이동") == 1, "동별 건수")
    check(j.get("by_type", {}).get("다세대") == 1, "유형별 건수")
    check(j.get("by_deal", {}).get("전세") == 1, "거래별 건수")

    print("[4] append 는 새 값으로 갈아끼운다")
    r = c.post("/api/housing/sync", json={
        "date": "2026-12-14", "mode": "append",
        "items": [{"n": "H-1001", "d": "방이동", "a": "서울 송파구 방이동 62-12",
                   "ht": "다세대", "tr": "월세", "p": "1,000 / 55", "e": 59.8, "f": "3/5"}],
    }, headers=PIN)
    check((r.get_json() or {}).get("synced") == 1, "1건 갱신")
    j = c.get("/api/housing").get_json() or {}
    rows = [it for it in j.get("items", []) if it["no"] == "H-1001"]
    check(len(rows) == 1, f"같은 매물번호는 한 행만 (실제 {len(rows)})")
    check(rows[0]["deal"] == "월세" and rows[0]["date"] == "2026-12-14",
          f"최신 거래·수집일로 갱신 ({rows[0]['deal']}, {rows[0]['date']})")
    check(rows[0]["deposit"] == 1000 and rows[0]["rent"] == 55,
          f"가격 문자열 분해 ({rows[0]['deposit']}/{rows[0]['rent']})")

    print("[5] 30일 롤링")
    r = c.post("/api/housing/sync", json={
        "date": "2026-10-01", "items": [{"n": "OLD-1", "d": "송파동", "a": "옛 매물", "tr": "매매", "p": "5억"}],
    }, headers=PIN)
    check((r.get_json() or {}).get("total", 0) >= 1, "옛 날짜 저장")
    r = c.post("/api/housing/sync", json={
        "date": "2026-12-15", "mode": "append",
        "items": [{"n": "NEW-1", "d": "석촌동", "a": "새 매물", "tr": "매매", "p": "6억"}],
    }, headers=PIN)
    j = c.get("/api/housing").get_json() or {}
    nos = [it["no"] for it in j.get("items", [])]
    check("OLD-1" not in nos, "31일 지난 자료는 지워짐")
    check("NEW-1" in nos and "H-1002" in nos, "최근 자료는 남음")

    print("[6] 전체 조회·모양")
    j = c.get("/api/housing?days=all").get_json() or {}
    check(j.get("mode") == "all", "days=all → mode all")
    check(j.get("total") >= 3, f"전체 3건 이상 (실제 {j.get('total')})")
    it = (j.get("items") or [{}])[0]
    for k in ("no", "date", "dong", "addr", "htype", "deal", "price", "deposit", "rent",
              "m2", "py", "floor", "dir", "title", "desc", "realtor", "url", "status"):
        check(k in it, f"항목 {k}")

    print("[7] 화면·상태 확인은 그대로")
    r = c.get("/healthz")
    j = r.get_json() or {}
    check(r.status_code == 200 and j.get("ok") is True, f"/healthz ok (실제 {r.status_code})")
    check((j.get("columns") or {}).get("ok") is True,
          f"columns.ok 유지 (missing={(j.get('columns') or {}).get('missing')})")
    html = c.get("/").get_data(as_text=True)
    check('data-tab="housing"' in html and ">주택<" in html, "상단에 주택 탭")
    check('id="viewHousing"' in html, "주택 화면 틀")
    check("내일(12/13) 낮 12시 수집부터 송파구 전체 주택 전세·월세·매매 매물이 자동으로 채워집니다."
          in html, "수집 전 안내 문구")
    order = [html.index(x) for x in ('data-tab="board"', 'data-tab="rivals"', 'data-tab="housing"',
                                     'data-tab="ledger"', 'data-tab="aura"')]
    check(order == sorted(order), "탭 순서: 내 매물 → 경쟁 매물 → 주택 → 공적장부 → 송파아우라")

    print("[7-1] 원본 링크는 지금 열리는 형식으로")
    old_url = "https://new.land.naver.com/houses?ms=2AJ3LI,3znyUw,16&articleNo=2667705286"
    r = c.post("/api/housing/sync", json={
        "date": "2026-12-15", "mode": "append",
        "items": [{"n": "2667705286", "d": "가락동", "a": "가락동 186-12", "tr": "매매",
                   "p": "4억 6,500", "u": old_url}],
    }, headers=PIN)
    check((r.get_json() or {}).get("synced") == 1, "숫자 매물번호 저장")
    j = c.get("/api/housing").get_json() or {}
    row = [it for it in j["items"] if it["no"] == "2667705286"][0]
    check(row["url"] == "https://fin.land.naver.com/articles/2667705286",
          f"원본 주소 보정 (실제 {row['url']})")
    r = c.post("/api/housing/sync", json={
        "date": "2026-12-15", "mode": "append",
        "items": [{"n": "H-2002", "d": "방이동", "tr": "전세", "p": "1억",
                   "u": "https://example.com/any"}],
    }, headers=PIN)
    j = c.get("/api/housing").get_json() or {}
    row = [it for it in j["items"] if it["no"] == "H-2002"][0]
    check(row["url"] == "https://example.com/any", f"번호가 숫자가 아니면 그대로 ({row['url']})")

    print("[8] 기존 API 그대로")
    r = c.get("/api/load")
    check(r.status_code == 200 and "listings" in (r.get_json() or {}), "/api/load 유지")
    r = c.get("/api/competitors")
    check(r.status_code == 200 and (r.get_json() or {}).get("ok") is True, "/api/competitors 유지")

    print("\n모두 통과")


if __name__ == "__main__":
    main()
