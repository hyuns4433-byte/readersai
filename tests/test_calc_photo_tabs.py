"""🧮 수지분석 계산기 · 📸 매물사진 정리함 시험 — 리더스 홈 안으로 옮긴 두 도구.

확인하는 것
  [1] 로그인 보호 — 손님은 화면·API 모두 못 연다(리다이렉트·401).
  [2] 화면 — /calc · /photo 가 열리고, 매물판 탭 줄 아래에 두 도구 줄이 있다.
  [3] 시세 — 고정 스냅샷 대신 리더스 홈 DB(내 매물·경쟁 매물·주택)를 읽어 집계한다.
      경쟁 매물은 최신 스냅샷만, 주택은 매물번호 1건만, 노출종료는 뺀다.
  [4] 평수·층·방향 필터와 중위값(평당·금액), 내 매물 먼저 정렬.
  [5] 지번 대장 — 90일 캐시(lookups)와 '다른 필지 캐시를 보여 주지 않기'.
  [6] 사진첩 저장 — 매물당 4장까지만, 형식·키 확인, 덮어쓰기/이어 붙이기.
  [6-2] 사진첩 지우기 — 1장 삭제(index)·전체 비우기·검증·비로그인 401.
  [7] 사진 정리함 매물 찾기 — mine:{id} · article:{매물번호} 키와 사진 수.
  [8] GPS → 주소 변환 연결(실제 외부 호출 없이).
  [9] 기존 기능 회귀 — /healthz · /api/load · 공유 링크 · 사진첩 조회.

실행: python3 tests/test_calc_photo_tabs.py
"""

import base64
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.dirname(HERE)

_tmp = tempfile.mkdtemp(prefix="leaders_calc_photo_test_")
os.environ["DATA_DIR"] = _tmp
os.environ["ADMIN_PIN"] = "test-pin-1234"
os.environ["COOKIE_SECURE"] = "0"
os.environ.pop("DATABASE_URL", None)
os.environ.pop("KAKAO_REST_KEY", None)

sys.path.insert(0, APP_DIR)
import app as leaders  # noqa: E402

PIN = {"X-Admin-Pin": "test-pin-1234"}
JPEG = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff\xe0" + b"x" * 300).decode()


def check(cond, msg):
    if not cond:
        print(f"  ✗ {msg}")
        raise SystemExit(1)
    print(f"  ✓ {msg}")


def login(c):
    r = c.post("/login", data={"pin": "test-pin-1234", "next": "/"})
    check(r.status_code in (302, 303), "팀원 로그인")


def page(c, path):
    r = c.get(path)
    return r.status_code, r.get_data(as_text=True)


def add_listing(name, addr, dong, tp, trade, price, py, fl, status="계약가능"):
    now = leaders.now_iso()
    return leaders.insert_id(
        "INSERT INTO listings(name,addr,dong,type,trade,price,pyeong,floor,status,"
        "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (name, addr, dong, tp, trade, price, py, fl, status, now, now))


def add_comp(day, no, realtor, dong, addr, tp, trade, price, py, fl, dr="",
             status="노출중"):
    leaders.x(
        "INSERT INTO competitors(snap_date,article_no,realtor,dong,addr,type,btype,trade,"
        "price,pyeong,floor,dir,status,gone_date,source_url,synced_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (day, no, realtor, dong, addr, tp, "", trade, price, py, fl, dr, status, "",
         leaders.naver_article_url(no, ""), leaders.now_iso()))


def add_house(day, no, dong, addr, htype, deal, price_txt, dep, rent, py, fl, dr,
              title, status="노출중"):
    leaders.x(
        "INSERT INTO housing(article_no,collect_date,dong,addr,house_type,deal,price_txt,"
        "deposit,rent,area_py,floor,direction,title,status,synced_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (no, day, dong, addr, htype, deal, price_txt, dep, rent, py, fl, dr, title,
         status, leaders.now_iso()))


def find(items, **kw):
    for it in items:
        if all(it.get(k) == v for k, v in kw.items()):
            return it
    return None


def main():
    print("[1] 로그인 보호 — 손님은 화면도 API도 못 연다")
    guest = leaders.app.test_client()
    for path in ("/calc", "/photo"):
        r = guest.get(path)
        check(r.status_code in (302, 303) and "/login" in (r.headers.get("Location") or ""),
              f"손님 {path} → 로그인 화면으로")
    check(guest.get("/calc", headers={"Accept": "application/json"}).status_code == 401,
          "손님 /calc (JSON 요청) → 401")
    for path in ("/api/calc/load", "/api/calc/sise", "/api/calc/market",
                 "/api/photo/listings"):
        check(guest.get(path).status_code == 401, f"손님 {path} → 401")
    check(guest.post("/api/property-photos", json={"key": "mine:1", "photos": [JPEG]}
                     ).status_code == 401, "손님 POST /api/property-photos → 401")
    check(guest.post("/api/property-photos", json={"key": "mine:1", "mode": "clear"}
                     ).status_code == 401, "손님 POST /api/property-photos mode:clear → 401")
    check(guest.post("/api/property-photos", json={"key": "mine:1", "mode": "delete", "index": 0}
                     ).status_code == 401, "손님 POST /api/property-photos mode:delete → 401")
    check(guest.delete("/api/property-photos?key=mine:1").status_code == 401,
          "손님 DELETE /api/property-photos → 401")
    check(guest.post("/api/photo/geocode", json={"points": []}).status_code == 401,
          "손님 POST /api/photo/geocode → 401")

    c = leaders.app.test_client()
    login(c)

    print("[2] 화면 — 두 도구가 열리고, 매물판 탭 줄 아래에 도구 줄이 있다")
    code, html = page(c, "/calc")
    check(code == 200, "/calc 200")
    check("리더스 상담·수지분석 계산기" in html, "계산기 제목이 보인다")
    check("/api/calc/sise" in html and "/api/calc/parcel" in html,
          "계산기 화면이 새 API(/api/calc/…)를 부른다")
    check("window.initialData" in html and "내 매물" in html,
          "첫 자료(자료 건수)가 서버에서 실려 온다")
    check('href="/"' in html and 'href="/photo"' in html, "계산기에 매물판·사진정리함 오가는 줄")
    check("국토부 실거래가 자료가 아직 연결되지 않아" in html,
          "실거래 미연결을 화면이 숨기지 않고 알린다")

    code, html = page(c, "/photo")
    check(code == 200, "/photo 200")
    check("매물사진 주소정리함" in html, "사진 정리함 제목이 보인다")
    check("서버에는 원본 사진을 올리지 않습니다" in html, "용량 보호 안내가 보인다")
    check("PHOTOS_MAX = 4" in html, "매물당 사진은 4컷까지")
    check("/api/property-photos" in html and "/api/photo/listings" in html,
          "사진 정리함이 사진첩 저장·매물 찾기 API를 부른다")
    check("btnClearAlbum" in html and "사진첩 비우기" in html,
          "사진첩 비우기 버튼이 있다")
    check('class="xdel"' in html and "mode: 'delete'" in html,
          "사진첩 사진마다 × 삭제 버튼을 그리고 서버에 1장 삭제를 보낸다")

    code, html = page(c, "/")
    check(code == 200, "매물판 200")
    check('href="/calc"' in html and 'href="/photo"' in html, "매물판에 두 도구 링크")
    for tab in ("내 매물", "경쟁 매물", "주택", "공적장부", "송파아우라"):
        check(f'data-tab="{ {"내 매물": "board", "경쟁 매물": "rivals", "주택": "housing", "공적장부": "ledger", "송파아우라": "aura"}[tab] }"' in html,
              f"기존 탭 '{tab}' 그대로")
    check('class="tooldock"' in html and "🧮 수지분석" in html,
          "탭 줄 아래 도구 줄이 따로 있다(5개 탭을 밀어내지 않는다)")

    print("[3] 시세 집계 — 시험용 자료만 남기고 다시 센다")
    leaders.x("DELETE FROM listings")
    leaders.x("DELETE FROM competitors")
    leaders.x("DELETE FROM housing")
    leaders.x("DELETE FROM property_photos")

    l1 = add_listing("석촌동 1층 상가", "송파구 석촌동 12-3", "석촌동", "상가", "월세", "2,000/150", 15.0, "1/4")
    l2 = add_listing("석촌동 2층 상가", "송파구 석촌동 40-1", "석촌동", "상가", "월세", "1,000/100", 10.0, "2/4")
    l3 = add_listing("삼전동 빌라", "송파구 삼전동 180-22", "삼전동", "빌라", "매매", "12억", 30.0, "3/4")
    l4 = add_listing("마천동 상가(계약완료)", "송파구 마천동 5", "마천동", "상가", "월세", "3,000/200", 20.0, "1/4",
                     status="노출종료")

    add_comp("2026-12-16", "2667892878", "모아", "석촌동", "석촌동 40", "상가", "월세", "900/90", 9.0, "2층", "남향")
    add_comp("2026-12-16", "2667892879", "모아", "석촌동", "석촌동 41", "상가", "월세", "1,200/120", 12.0, "3층")
    add_comp("2026-12-16", "2667892880", "모아", "석촌동", "석촌동 42", "상가", "월세", "9,999/999", 50.0, "1층",
             status="노출종료")
    add_comp("2026-12-15", "2667892878", "모아", "석촌동", "석촌동 40", "상가", "월세", "7,777/777", 40.0, "2층", "남향")

    add_house("2026-12-16", "2667402500", "삼전동", "삼전동 7", "다세대", "매매", "8억", 80000, None, 25.0, "2/4", "남향",
              "삼전동 다세대")
    add_house("2026-12-15", "2667402500", "삼전동", "삼전동 7", "다세대", "매매", "7억", 70000, None, 25.0, "2/4", "남향",
              "삼전동 다세대(옛 수집분)")
    add_house("2026-12-16", "2667402501", "삼전동", "삼전동 9", "다가구", "전세", "3억", 30000, None, 20.0, "1/2", "",
              "삼전동 다가구 전세")

    j = (c.get("/api/calc/load", headers=PIN).get_json() or {})
    check(j.get("ok") is True, "GET /api/calc/load ok")
    check(j.get("total") == 7, f"합계 7건 — 노출종료 2건·옛 수집분 1건은 뺀다 (실제 {j.get('total')})")
    check(j.get("sources") == {"내_매물": 3, "경쟁_매물": 2, "주택": 2}, f"출처별 건수 (실제 {j.get('sources')})")
    check((j.get("molit") or {}).get("available") is False, "실거래가는 '미연결'로 답한다")
    check(isinstance(j.get("retail"), dict) and "1f" in j["retail"], "층별 월세 프리셋 자리")
    check("석촌동" in (j.get("dongs") or []) and j["dongs"][0] == "송파 전체", "동 목록")

    print("[4] 시세 조회 — 필터·중위값·정렬")
    q = "/api/calc/sise?dong=석촌동&type=상가&trade=월세&py=all&dir=all&fl=전체"
    j = (c.get(q, headers=PIN).get_json() or {})
    L = j.get("listing") or {}
    check(L.get("n") == 4, f"석촌동·상가·월세 4건 — 노출종료 경쟁 매물은 빠진다 (실제 {L.get('n')})")
    check(L.get("per_py") == 10.0, f"전용 평당 월세 중위 10만 (실제 {L.get('per_py')})")
    check(L.get("amount") == 1100.0, f"중위 보증금 1,100만 (실제 {L.get('amount')})")
    check([i["kind"] for i in L["items"]] == ["월세"] * 4, "모두 월세로 읽힌다")
    check(L["items"][0]["mine"] is True and L["items"][0]["src"] == "내_매물",
          "내 매물이 먼저 온다")
    check(L["items"][0]["price"] == "2,000/150", "가격 글은 원문 그대로 보여 준다")
    check((j.get("deal") or {}).get("n") == 0, "실거래(deal) 자리는 0건으로 비어 있다")

    j = (c.get("/api/calc/sise?dong=석촌동&type=상가&trade=월세&fl=2층", headers=PIN).get_json() or {})
    check((j.get("listing") or {}).get("n") == 2, "층 필터 2층 → 2건(내 매물 1 + 경쟁 1)")
    j = (c.get("/api/calc/sise?dong=석촌동&type=상가&trade=월세&dir=south", headers=PIN).get_json() or {})
    check((j.get("listing") or {}).get("n") == 1, "방향 필터 south(남향계열) → 1건")
    j = (c.get("/api/calc/sise?dong=석촌동&type=상가&trade=월세&py=py20", headers=PIN).get_json() or {})
    check((j.get("listing") or {}).get("n") == 1, "평수 15~20평 → 15평 1건(20평은 제외)")

    j = (c.get("/api/calc/sise?dong=삼전동&type=빌라·다세대&trade=매매", headers=PIN).get_json() or {})
    L = j.get("listing") or {}
    check(L.get("n") == 2, f"삼전동 빌라·다세대 매매 2건 (실제 {L.get('n')})")
    check(L.get("per_py") == 3600.0, f"평당 중위 3,600만 — 주택은 최신 수집분만 (실제 {L.get('per_py')})")

    j = (c.get("/api/calc/sise?type=전체&trade=전세", headers=PIN).get_json() or {})
    L = j.get("listing") or {}
    check(L.get("n") == 1 and L["items"][0]["kind"] == "전세", "주택 전세 1건이 전세로 잡힌다")
    check(L["items"][0]["dep"] == 30000, "전세 보증금 3억 = 30,000만")

    j = (c.get("/api/calc/sise?type=상가&trade=월세", headers=PIN).get_json() or {})
    retail = j.get("retail") or {}
    check((retail.get("2f") or {}).get("per_py") is None and (retail.get("2f") or {}).get("n") == 2,
          "표본 2건짜리 층은 기준값을 만들지 않는다(직접 입력)")
    check((retail.get("1f") or {}).get("n") == 1, "1층 표본 수도 함께 알려 준다")

    j = (c.get("/api/calc/market?type=상가&trade=월세", headers=PIN).get_json() or {})
    check(j.get("ok") is True and j.get("count") == 4, f"/api/calc/market 하위 호환 (실제 {j.get('count')})")

    print("[5] 지번 대장 — 90일 캐시 · 다른 필지 캐시는 쓰지 않는다")
    r = c.get("/api/calc/parcel?q=157-4", headers=PIN)
    check(r.status_code == 400, "동 없이 번지만 넣으면 400")

    calls = {"n": 0}
    payload = {"address": "서울특별시 송파구 석촌동 157-4", "pnu": "117101010001570004",
               "land": {"land_m2": 578.0, "land_py": 174.8, "zone": "제2종일반주거지역"},
               "bldg": {"found": True, "floors_above": 4}, "floors": []}

    def fake_fetch(dong, lot, san):
        calls["n"] += 1
        return dict(payload), None, ""

    real_fetch = leaders.calc_fetch_parcel
    leaders.calc_fetch_parcel = fake_fetch
    try:
        j = (c.get("/api/calc/parcel?q=석촌동 157-4", headers=PIN).get_json() or {})
        check(j.get("ok") is True and j.get("cached") is False, "처음 조회 → 새로 받아 온다")
        check((j.get("land") or {}).get("land_py") == 174.8, "대지면적·평수가 그대로 온다")
        check(calls["n"] == 1, "공개 대장 서버는 한 번만 부른다")
        j = (c.get("/api/calc/parcel?q=석촌동 157-4", headers=PIN).get_json() or {})
        check(j.get("cached") is True and calls["n"] == 1, "두 번째는 90일 캐시로 답한다")
        row = leaders.q("SELECT payload FROM lookups WHERE key=?", ("calc-parcel:석촌동 157-4",))
        check(bool(row), "캐시가 lookups 표에 남는다")

        leaders.x("UPDATE lookups SET fetched_at=? WHERE key=?",
                  ("2020-01-01T00:00:00", "calc-parcel:석촌동 157-4"))
        failures = {"n": 0}

        def failing(dong, lot, san):
            failures["n"] += 1
            return None, "timeout", ""

        leaders.calc_fetch_parcel = failing
        j = (c.get("/api/calc/parcel?q=석촌동 157-4", headers=PIN).get_json() or {})
        check(j.get("ok") is True and j.get("stale") is True,
              "오래된 캐시 + 대장 서버 무응답 → 저장해 둔 자료로 표시")
        check("저장해 둔 자료" in (j.get("error") or ""), "오래된 자료임을 화면에 알린다")
        check(failures["n"] == 1, "새로 받아오기를 한 번 시도한다")

        leaders.x("UPDATE lookups SET payload=? WHERE key=?",
                  (json.dumps(dict(payload, pnu="117101010001580004"), ensure_ascii=False),
                   "calc-parcel:석촌동 157-4"))
        j = (c.get("/api/calc/parcel?q=석촌동 157-4", headers=PIN).get_json() or {})
        check(j.get("ok") is False, "다른 필지(157-4 → 158-4) 캐시는 이 지번처럼 보여 주지 않는다")
    finally:
        leaders.calc_fetch_parcel = real_fetch

    print("[6] 사진첩 저장 — 매물당 4장까지 · 형식·키 확인 · 덮어쓰기/이어 붙이기")
    mine_key = f"mine:{l1}"
    r = c.post("/api/property-photos", json={"key": mine_key, "photos": [JPEG]}, headers=PIN)
    check(r.status_code == 200 and (r.get_json() or {}).get("stored") == 1, "1장 저장")
    r = c.post("/api/property-photos", json={"key": mine_key, "photos": [JPEG] * 6}, headers=PIN)
    check(r.status_code == 200 and (r.get_json() or {}).get("stored") == 4,
          "6장을 보내도 4장까지만 남긴다")
    j = (c.get(f"/api/property-photos?keys={mine_key}", headers=PIN).get_json() or {})
    check(len(j["items"].get(mine_key) or []) == 4, "사진첩에 4장")
    photos = j["items"][mine_key]
    check(len({p[:80] for p in photos}) == 1, "같은 사진을 여러 번 보내면 한 장으로 본다(이어 붙이기)")

    r = c.post("/api/property-photos", json={"key": mine_key, "photos": [], "mode": "append"},
               headers=PIN)
    check(r.status_code == 400, "빈 사진 목록은 400")
    r = c.post("/api/property-photos", json={"key": "아무키", "photos": [JPEG]}, headers=PIN)
    check(r.status_code == 400, "모양이 틀린 키는 400")
    r = c.post("/api/property-photos", json={"key": "mine:999999", "photos": [JPEG]}, headers=PIN)
    check(r.status_code == 404, "없는 매물 키는 404 — 빈 사진첩 행을 만들지 않는다")
    r = c.post("/api/property-photos", json={"key": mine_key, "photos": ["not-a-photo"]}, headers=PIN)
    check(r.status_code == 400, "사진이 아닌 값은 400")
    big = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8" + b"z" * 400000).decode()
    r = c.post("/api/property-photos", json={"key": mine_key, "photos": [big]}, headers=PIN)
    check(r.status_code == 400, "400KB 넘는 사진은 서버가 다시 확인해 거른다")

    other = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff\xe1" + b"y" * 300).decode()
    r = c.post("/api/property-photos",
               json={"key": mine_key, "photos": [other], "mode": "replace"}, headers=PIN)
    check(r.status_code == 200 and (r.get_json() or {}).get("stored") == 1,
          "덮어쓰기는 고른 사진만 남긴다")
    r = c.post("/api/property-photos",
               json={"key": mine_key, "photos": [JPEG], "mode": "append"}, headers=PIN)
    j = (c.get(f"/api/property-photos?keys={mine_key}", headers=PIN).get_json() or {})
    check((r.get_json() or {}).get("stored") == 2 and len(j["items"][mine_key]) == 2,
          "이어 붙이기는 기존 사진 뒤에 더한다")
    check(c.post("/api/property-photos", json={"key": f"article:2667892878", "photos": [JPEG]},
                 headers=PIN).status_code == 200, "경쟁 매물(article:번호)에도 붙는다")
    check(c.post("/api/property-photos", json={"key": "article:2667402500", "photos": [JPEG]},
                 headers=PIN).status_code == 200, "주택(article:번호)에도 붙는다")

    print("[6-2] 사진첩 지우기 — 1장 삭제 · 전체 비우기 · 인증")
    # 지금 mine_key 사진첩 = [other, JPEG] 2장
    r = c.post("/api/property-photos", json={"key": mine_key, "mode": "delete", "index": 0}, headers=PIN)
    j = r.get_json() or {}
    check(r.status_code == 200 and j.get("ok") is True and j.get("removed") == 1 and j.get("stored") == 1,
          "POST mode:delete index:0 → 앞의 사진 1장만 지운다(1장 남음)")
    j = (c.get(f"/api/property-photos?keys={mine_key}", headers=PIN).get_json() or {})
    check((j["items"].get(mine_key) or []) == [JPEG], "남은 사진은 뒤에 있던 사진 그대로")
    r = c.post("/api/property-photos", json={"key": mine_key, "mode": "delete", "index": 5}, headers=PIN)
    check(r.status_code == 400, "범위 밖 index → 400")
    r = c.post("/api/property-photos", json={"key": mine_key, "mode": "delete", "index": -1}, headers=PIN)
    check(r.status_code == 400, "음수 index → 400")
    r = c.post("/api/property-photos", json={"key": mine_key, "mode": "delete", "index": "abc"}, headers=PIN)
    check(r.status_code == 400, "숫자가 아닌 index → 400")
    r = c.post("/api/property-photos", json={"key": mine_key, "mode": "delete"}, headers=PIN)
    check(r.status_code == 400, "index 없이 mode:delete → 400")
    r = c.post("/api/property-photos", json={"key": "아무키", "mode": "clear"}, headers=PIN)
    check(r.status_code == 400, "모양이 틀린 키로 비우기 → 400")
    r = c.post("/api/property-photos", json={"key": "mine:999999", "mode": "clear"}, headers=PIN)
    check(r.status_code == 404, "없는 매물 키로 비우기 → 404")
    j = (c.get(f"/api/property-photos?keys={mine_key}", headers=PIN).get_json() or {})
    check((j["items"].get(mine_key) or []) == [JPEG], "거절된 요청은 사진첩을 그대로 둔다")

    r = c.post("/api/property-photos", json={"key": mine_key, "photos": [other], "mode": "append"}, headers=PIN)
    check(r.status_code == 200 and (r.get_json() or {}).get("stored") == 2, "다시 1장 이어 붙여 2장")
    r = c.delete("/api/property-photos", json={"key": mine_key, "index": 1}, headers=PIN)
    j = r.get_json() or {}
    check(r.status_code == 200 and j.get("removed") == 1 and j.get("stored") == 1,
          "DELETE /api/property-photos index:1 → 뒤 사진 1장 지운다")
    r = c.delete(f"/api/property-photos?key={mine_key}&index=0", headers=PIN)
    check(r.status_code == 200 and (r.get_json() or {}).get("stored") == 0, "DELETE index:0 → 마지막 사진 삭제")
    j = (c.get(f"/api/property-photos?keys={mine_key}", headers=PIN).get_json() or {})
    check(not (j["items"].get(mine_key)), "마지막 사진을 지우면 사진첩이 비고 응답에서 빠진다")
    check(not leaders.q("SELECT pkey FROM property_photos WHERE pkey=?", (mine_key,)),
          "마지막 사진을 지우면 property_photos 빈 행도 남기지 않는다")
    other_key_photos = ((c.get("/api/property-photos?keys=article:2667892878", headers=PIN).get_json() or {})
                        .get("items", {}).get("article:2667892878") or [])
    check(len(other_key_photos) == 1, "다른 매물 사진첩은 그대로다")
    r = c.post("/api/property-photos", json={"key": mine_key, "mode": "delete", "index": 0}, headers=PIN)
    check(r.status_code == 404, "빈 사진첩에서 1장 삭제 → 404")

    r = c.post("/api/property-photos", json={"key": mine_key, "photos": [other, JPEG], "mode": "replace"},
               headers=PIN)
    check(r.status_code == 200 and (r.get_json() or {}).get("stored") == 2, "비우기 시험용으로 2장 다시 저장")
    r = c.post("/api/property-photos", json={"key": mine_key, "mode": "clear"}, headers=PIN)
    j = r.get_json() or {}
    check(r.status_code == 200 and j.get("ok") is True and j.get("removed") == 2 and j.get("stored") == 0,
          "POST mode:clear → 사진 2장 모두 비운다")
    j = (c.get(f"/api/property-photos?keys={mine_key}", headers=PIN).get_json() or {})
    check(not (j["items"].get(mine_key)), "비운 사진첩은 조회에서 빠진다")
    check(not leaders.q("SELECT pkey FROM property_photos WHERE pkey=?", (mine_key,)),
          "비운 사진첩은 property_photos 행도 남기지 않는다")
    r = c.post("/api/property-photos", json={"key": mine_key, "mode": "clear"}, headers=PIN)
    check(r.status_code == 200 and (r.get_json() or {}).get("removed") == 0,
          "이미 빈 사진첩 비우기는 200 · removed 0")
    r = c.delete(f"/api/property-photos?key={mine_key}", headers=PIN)
    check(r.status_code == 200 and (r.get_json() or {}).get("removed") == 0,
          "key만 있는 DELETE(전체 비우기)도 200")
    r = c.delete("/api/property-photos", headers=PIN)
    check(r.status_code == 400, "key 없는 DELETE → 400")
    r = c.delete("/api/property-photos?key=mine:999999", headers=PIN)
    check(r.status_code == 404, "없는 매물 키 DELETE → 404")

    # 뒤 시험([7]·[10])이 기대하는 대로 [other, JPEG] 2장으로 되돌려 둔다.
    c.post("/api/property-photos", json={"key": mine_key, "photos": [other], "mode": "replace"}, headers=PIN)
    c.post("/api/property-photos", json={"key": mine_key, "photos": [JPEG], "mode": "append"}, headers=PIN)
    j = (c.get(f"/api/property-photos?keys={mine_key}", headers=PIN).get_json() or {})
    check((j["items"].get(mine_key) or []) == [other, JPEG], "지우기 시험 뒤 사진첩 원래대로 복구")

    print("[7] 사진 정리함 매물 찾기")
    j = (c.get("/api/photo/listings", headers=PIN).get_json() or {})
    first = (j.get("items") or [{}])[0]
    check(j.get("ok") is True and first.get("key", "").startswith("mine:"),
          "검색어가 없으면 내 매물부터 보여 준다")
    j = (c.get("/api/photo/listings?q=2667892878", headers=PIN).get_json() or {})
    hit = find(j.get("items") or [], key="article:2667892878")
    check(hit is not None and hit.get("src") == "모아", "매물번호로 경쟁 매물을 찾는다")
    check(hit.get("photos") == 1, "그 매물에 붙인 사진 수를 함께 준다")
    j = (c.get("/api/photo/listings?q=삼전동", headers=PIN).get_json() or {})
    keys = {it["key"] for it in j.get("items") or []}
    check(f"mine:{l3}" in keys and "article:2667402500" in keys,
          "주소(동)로 내 매물·주택을 함께 찾는다")
    j = (c.get("/api/photo/listings?q=마천", headers=PIN).get_json() or {})
    check(f"mine:{l4}" not in {it["key"] for it in j.get("items") or []},
          "노출이 끝난 매물은 사진 붙이기 후보에서 뺀다")
    j = (c.get("/api/photo/listings?q=" + "없는주소", headers=PIN).get_json() or {})
    check(j.get("total") == 0, "없는 검색어 → 0건")

    print("[8] GPS → 주소 (외부 호출 없이 연결만 확인)")
    seen = []

    def fake_rev(lat, lng):
        seen.append((lat, lng))
        return {"address": "송파구 삼전동 180-22", "dong": "삼전동", "road": "", "approx": False,
                "lat": lat, "lng": lng}

    real_rev = leaders.reverse_geocode
    leaders.reverse_geocode = fake_rev
    try:
        r = c.post("/api/photo/geocode",
                   json={"points": [{"lat": 37.5045, "lon": 127.087}, {"lat": 37.5015, "lon": 127.0961}]},
                   headers=PIN)
        j = r.get_json() or {}
        check(r.status_code == 200 and j.get("count") == 2, "좌표 2곳 → 주소 2건")
        check(j["results"].get("37.5045,127.0870", {}).get("dong") == "삼전동",
              "좌표를 소수점 4자리 키로 돌려준다")
        r = c.post("/api/photo/geocode",
                   json={"points": [{"lat": 37.5, "lon": 127.0 + i / 100} for i in range(12)]},
                   headers=PIN)
        check(len(seen) <= 8 + 2, "한 번에 8곳까지만 주소를 찾는다")
        r = c.post("/api/photo/geocode", json={"points": [{"lat": None, "lon": None}]}, headers=PIN)
        check(r.status_code == 200 and (r.get_json() or {}).get("count") == 0, "좌표가 없으면 건너뛴다")
    finally:
        leaders.reverse_geocode = real_rev
    check(leaders.reverse_geocode(0, 0) is None, "0,0 좌표는 주소로 바꾸지 않는다")
    check(leaders._short_address("대한민국 서울특별시 송파구 석촌동 157-4") == "송파구 석촌동 157-4",
          "긴 주소를 폴더 이름 길이로 줄인다")

    print("[9] 계산 도우미(단위) — 파일 유형·층·거래·평수 구간")
    check(leaders.calc_type_family("근린생활시설") == "상가", "근린생활시설 → 상가")
    check(leaders.calc_type_family("다세대") == "빌라·다세대", "다세대 → 빌라·다세대")
    check(leaders.calc_type_family("다가구") == "다가구·단독", "다가구 → 다가구·단독")
    check(leaders.calc_type_family("오피스텔") == "오피스텔", "오피스텔")
    check(leaders.calc_floor_cat("B1") == "지하" and leaders.calc_floor_cat("3/5") == "3층↑"
          and leaders.calc_floor_cat("1/4") == "1층", "층 글 읽기(B1·3/5·1/4)")
    check(leaders.calc_trade_kind("반전세") == "월세" and leaders.calc_trade_kind("전세") == "전세",
          "반전세는 월세로")
    check(leaders.calc_in_band(15, 10, 15) is False and leaders.calc_in_band(10, 10, 15) is True,
          "평수 구간은 [이상, 미만)")
    check(leaders.calc_median([1, 2, 100]) == 2, "중위값은 평균보다 덜 흔들린다")
    check(leaders.calc_parse_jibun("서울 송파구 석촌동 산12-3") == ("석촌동", "12-3", True),
          "지번 읽기(산 포함)")
    check(leaders.calc_split_lot("157-4") == ("0157", "0004"), "번지 → 행정코드")

    print("[10] 기존 기능 회귀")
    h = c.get("/healthz").get_json() or {}
    check(h.get("ok") is True, "/healthz ok")
    check((h.get("columns") or {}).get("ok") is True, "healthz 칸 점검 통과(새 표·칸 없음)")
    check(c.get("/api/load").status_code == 200, "/api/load 200")
    check(c.get("/api/competitors").status_code == 200, "/api/competitors 200")
    check(c.get("/api/housing").status_code == 200, "/api/housing 200")
    check(c.get("/api/property-photos?keys=").status_code == 200, "사진첩 조회 그대로")
    r = c.post("/api/shares", json={"title": "시험 브리핑", "items": [
        {"mine": True, "name": "석촌동 1층 상가", "addr": "송파구 석촌동 12-3", "dong": "석촌동",
         "type": "상가", "trade": "월세", "price": "2,000/150", "pyeong": 15.0,
         "photo_key": mine_key, "photos": [JPEG]}]})
    sid = (r.get_json() or {}).get("id") or (r.get_json() or {}).get("sid")
    check(r.status_code == 200 and bool(sid), "손님 브리핑 만들기 그대로")
    g2 = leaders.app.test_client()
    r2 = g2.get(f"/s/{sid}")
    check(r2.status_code == 200 and "석촌동 1층 상가" in r2.get_data(as_text=True),
          "손님 링크가 그대로 열린다")
    j = (c.get(f"/api/property-photos?keys={mine_key}", headers=PIN).get_json() or {})
    check((j["items"].get(mine_key) or []) == [JPEG],
          "브리핑에 첨부한 사진이 같은 사진첩(property_photos)에 그대로 들어간다")

    print("\n모두 통과")


if __name__ == "__main__":
    main()
