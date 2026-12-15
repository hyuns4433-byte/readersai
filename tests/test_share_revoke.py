"""손님 공유 링크 끄기·다시 켜기 시험.

실행: python3 tests/test_share_revoke.py

확인하는 것
- shares·building_shares 표에 끔/켬 칸(is_active)이 생기고, 예전에 발급된 링크는 켜짐으로 남는다.
- 로그인한 팀원만 POST /api/shares/<kind>/<id>/status 로 끄고 켤 수 있다.
- 꺼진 링크는 화면(/s/, /b/)·PDF·비밀번호 열기·손님 반응 어디로도 매물·주소·대장 자료를 내보내지 않고
  "만료된 공유 링크입니다. 리더스부동산에 문의해 주세요." 안내만 준다(410).
- 다시 켜면 즉시 원래대로 열린다.
- 내 매물 상태를 '완료'로 바꿔도 손님 링크는 자동으로 꺼지지 않는다.
"""

import json
import os
import re
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.dirname(HERE)

_tmp = tempfile.mkdtemp(prefix="leaders_share_revoke_test_")
os.environ["DATA_DIR"] = _tmp
os.environ["ADMIN_PIN"] = "test-pin-1234"
os.environ["COOKIE_SECURE"] = "0"
os.environ.pop("DATABASE_URL", None)

sys.path.insert(0, APP_DIR)
import app as leaders  # noqa: E402

PIN = {"X-Admin-Pin": "test-pin-1234"}
REVOKED_MSG = "만료된 공유 링크입니다. 리더스부동산에 문의해 주세요."

ITEMS = [
    {
        "mine": True, "name": "석촌동 274-2 1층 상가", "addr": "송파구 석촌동 274-2",
        "dong": "석촌동", "type": "상가", "trade": "월세", "price": "2,000/150",
        "pyeong": 15.0, "floor": "1/4", "memo": "대로변 코너. 주차 1대.",
        "source_url": "https://fin.land.naver.com/articles/2667892878",
        "lat": 37.5015, "lng": 127.0960,
    },
    {
        "mine": False, "name": "방이동 122-17 3룸", "addr": "송파구 방이동 122-17",
        "dong": "방이동", "type": "상가", "trade": "매매", "price": "12억",
        "area_excl": 99.0, "floor": "3/5",
        "source_url": "https://new.land.naver.com/offices?articleNo=2667402500",
        "lat": 37.5110, "lng": 127.1170,
    },
]

BUILDING = {
    "address": "서울특별시 송파구 방이동 62-12",
    "jibun": "62-12",
    "dong": "방이동",
    "road_address": "서울특별시 송파구 위례성대로12길 7",
    "building": {
        "title": {
            "bldNm": "리더스빌딩",
            "regstrKindCdNm": "일반건축물",
            "platPlc": "서울특별시 송파구 방이동 62-12",
            "newPlatPlc": "서울특별시 송파구 위례성대로12길 7",
            "mainPurpsCdNm": "제2종근린생활시설",
            "platArea": "232.6",
            "totArea": "612.35",
            "hoCnt": "9",
        },
        "floors": [
            {"gb": "지상", "floor": "1", "use": "소매점", "area": "132.5"},
            {"gb": "지상", "floor": "2", "use": "사무소", "area": "138.4"},
        ],
        "expos": {"units": [
            {"dong": "", "ho": "201", "floor": "2", "use": "사무소", "exclu": "59.9", "pubuse": "18.2"},
        ]},
    },
}


def check(cond, msg):
    if not cond:
        print(f"  ✗ {msg}")
        raise SystemExit(1)
    print(f"  ✓ {msg}")


def login(c):
    r = c.post("/login", data={"pin": "test-pin-1234", "next": "/"}, follow_redirects=False)
    check(r.status_code in (302, 303), "팀원 로그인")


def make_share(c, **kw):
    body = {"title": kw.pop("title", "끄기 시험 브리핑"), "items": kw.pop("items", ITEMS)}
    body.update(kw)
    r = c.post("/api/shares", json=body)
    j = r.get_json() or {}
    check(r.status_code == 200 and j.get("ok") is True, f"브리핑 링크 만들기 ({kw or '기본값'})")
    return j


def status_post(c, kind, sid, active=None):
    body = {} if active is None else {"active": active}
    return c.post(f"/api/shares/{kind}/{sid}/status", json=body)


def page_text(c, url):
    r = c.get(url)
    return r.status_code, r.get_data(as_text=True)


def main():
    leaders.app.config["TESTING"] = True
    c = leaders.app.test_client()          # 로그인한 팀원
    guest = leaders.app.test_client()      # 손님(로그인 없음)

    print("[1] 칸 만들기 — 기존 표에 끔/켬 칸이 안전하게 붙는다")
    r = guest.get("/healthz")
    j = r.get_json() or {}
    check(r.status_code == 200 and j.get("ok") is True, "/healthz ok")
    check(j.get("columns", {}).get("ok") is True,
          f"새 칸 점검 통과 (missing={j.get('columns', {}).get('missing')})")
    cols = leaders.share_columns()
    check("is_active" in cols, f"shares.is_active 있음 ({sorted(cols)})")
    bcols = leaders.building_share_columns()
    check("is_active" in bcols, f"building_shares.is_active 있음 ({sorted(bcols)})")

    print("[2] 로그인")
    login(c)

    print("[3] 끄기 전 — 링크는 그대로 열린다")
    sh = make_share(c, hide_exact_addr=False, pin="1234", expires_days=0)
    sid = sh["id"]
    r = guest.post(f"/s/{sid}/unlock", data={"pin": "1234"}, follow_redirects=False)
    check(r.status_code in (302, 303), "비밀번호로 열기 → 리다이렉트")
    code, html = page_text(guest, f"/s/{sid}")
    check(code == 200, f"끄기 전 /s/<id> → 200 (실제 {code})")
    check("석촌동 274-2 1층 상가" in html and "274-2" in html,
          "끄기 전에는 매물 이름·지번이 보인다")
    r = guest.post(f"/s/{sid}/react", json={"idx": 1, "action": "want", "want": True})
    check(r.status_code == 200 and (r.get_json() or {}).get("ok") is True, "손님 반응(보고싶어요) 저장")
    r = guest.get(f"/s/{sid}.pdf")
    check(r.status_code == 200 and r.data[:4] == b"%PDF", "끄기 전 PDF → 200 PDF")

    print("[4] 공유 링크 관리 목록(GET /api/shares)")
    j = (c.get("/api/shares").get_json() or {})
    check(j.get("ok") is True, "GET /api/shares ok")
    mine = next((it for it in (j.get("items") or []) if it.get("id") == sid), None)
    check(mine is not None, "목록에 방금 만든 /s/ 링크가 있다")
    check(mine.get("kind") == "s", f"kind=s (실제 {mine.get('kind')})")
    check(mine.get("active") is True, "처음에는 켜짐(active=true)")
    check((mine.get("url") or "").endswith("/s/" + sid), f"url = /s/<id> (실제 {mine.get('url')})")

    print("[5] 끄기 — 버튼(API)으로만, 매물 상태와 무관하게")
    r = status_post(c, "s", sid, False)
    j = r.get_json() or {}
    check(r.status_code == 200 and j.get("ok") is True, f"POST status {{active:false}} → 200 (실제 {r.status_code})")
    check(j.get("active") is False, "응답 active=false")
    r = status_post(c, "s", sid, False)
    check(r.status_code == 200 and (r.get_json() or {}).get("active") is False, "같은 값으로 또 꺼도 그대로 꺼짐")

    print("[6] 꺼진 /s/ 링크 — 안내만, 매물 정보는 한 줄도 안 나간다")
    code, html = page_text(guest, f"/s/{sid}")
    check(code == 410, f"꺼진 /s/<id> → 410 (실제 {code})")
    check(REVOKED_MSG in html, "안내 문구 '만료된 공유 링크입니다. 리더스부동산에 문의해 주세요.'")
    for leak in ["석촌동 274-2", "274-2", "방이동 122-17", "122-17", "추천 매물 2건",
                 "대로변 코너", "2,000/150", "12억", f"/s/{sid}.pdf"]:
        check(leak not in html, f"꺼진 화면에 '{leak}' 없음")
    check("var MAP = [];" in html.replace("var MAP = [] ;", "var MAP = [];"), "지도 좌표도 비어 있음")

    print("[7] 꺼진 링크의 PDF·비밀번호·손님 반응")
    r = guest.get(f"/s/{sid}.pdf")
    check(r.status_code == 410, f"꺼진 PDF → 410 (실제 {r.status_code})")
    check(b"%PDF" not in r.data[:8], "꺼진 PDF 응답에 PDF 바이트 없음")
    r = guest.post(f"/s/{sid}/unlock", data={"pin": "1234"}, follow_redirects=False)
    check(r.status_code in (302, 303), "비밀번호 열기 요청은 안내 화면으로 넘어감")
    code, html = page_text(guest, f"/s/{sid}")
    check(code == 410 and REVOKED_MSG in html, "비밀번호를 다시 넣어도 410 안내 그대로")
    r = guest.post(f"/s/{sid}/react", json={"idx": 1, "action": "want", "want": True})
    check(r.status_code == 410, f"꺼진 링크에 반응 → 410 (실제 {r.status_code})")
    check(REVOKED_MSG in ((r.get_json() or {}).get("error") or ""), "반응 응답도 같은 안내 문구")

    print("[8] 다시 켜기 — 즉시 원래대로")
    r = status_post(c, "s", sid, True)
    j = r.get_json() or {}
    check(r.status_code == 200 and j.get("active") is True, "다시 켜기 → active=true")
    code, html = page_text(guest, f"/s/{sid}")
    check(code == 200, f"다시 켠 /s/<id> → 200 (실제 {code})")
    check(code == 200 and "274-2" in html, "매물 이름·지번이 다시 보인다")
    r = guest.get(f"/s/{sid}.pdf")
    check(r.status_code == 200 and r.data[:4] == b"%PDF", "다시 켠 PDF → 200 PDF")

    print("[9] active 없이 부르면 지금 상태를 뒤집는다")
    r = status_post(c, "s", sid)
    check(r.status_code == 200 and (r.get_json() or {}).get("active") is False, "켜짐 → 끔(뒤집기)")
    check(page_text(guest, f"/s/{sid}")[0] == 410, "뒤집힌 뒤 손님 화면 410")
    r = status_post(c, "s", sid)
    check(r.status_code == 200 and (r.get_json() or {}).get("active") is True, "끔 → 켜짐(뒤집기)")
    check(page_text(guest, f"/s/{sid}")[0] == 200, "되돌린 뒤 손님 화면 200")

    print("[10] 권한 — 로그인 없이는 끄고 켤 수 없다")
    r = status_post(guest, "s", sid, False)
    check(r.status_code == 401, f"로그인 없는 상태 변경 → 401 (실제 {r.status_code})")
    check(page_text(guest, f"/s/{sid}")[0] == 200, "401 뒤에도 링크는 그대로 열림")
    r = status_post(c, "zz", sid, False)
    check(r.status_code == 400, f"알 수 없는 종류 → 400 (실제 {r.status_code})")
    r = status_post(c, "s", "nonexistent", False)
    check(r.status_code == 404, f"없는 링크 → 404 (실제 {r.status_code})")

    print("[11] 내 매물 상태를 '완료'로 바꿔도 링크는 자동으로 꺼지지 않는다")
    lids = leaders.q("SELECT id FROM listings ORDER BY id LIMIT 1")
    check(bool(lids), "시험용 내 매물이 있다")
    lid = lids[0]["id"]
    r = c.post(f"/api/listings/{lid}", json={"status": "완료"})
    check(r.status_code == 200, f"내 매물 상태 → 완료 (실제 {r.status_code})")
    mine = next((it for it in ((c.get("/api/shares").get_json() or {}).get("items") or [])
                 if it.get("id") == sid), None)
    check(mine and mine.get("active") is True, "완료로 바꿔도 링크는 여전히 켜짐")
    check(page_text(guest, f"/s/{sid}")[0] == 200, "손님 링크도 그대로 열림")
    c.post(f"/api/listings/{lid}", json={"status": "계약가능"})

    print("[12] 건축물대장 공유(/b/)도 같은 방식으로 끄고 켠다")
    r = c.post("/api/building/shares", json=BUILDING)
    j = r.get_json() or {}
    bid = j.get("id") or ""
    check(r.status_code == 200 and bool(re.fullmatch(r"[a-z0-9]{8}", bid)), f"건축물대장 링크 생성 ({bid!r})")
    code, html = page_text(guest, f"/b/{bid}")
    check(code == 200 and "리더스빌딩" in html and "방이동 62-12" in html,
          "끄기 전 /b/<id> 에 건물명·주소가 보인다")
    check(guest.get(f"/b/{bid}.pdf").status_code == 200, "끄기 전 /b/ PDF → 200")

    j = (c.get("/api/shares").get_json() or {})
    bmin = next((it for it in (j.get("building") or []) if it.get("id") == bid), None)
    check(bmin is not None, "관리 목록에 /b/ 링크가 함께 나온다")
    check(bmin.get("kind") == "b" and bmin.get("active") is True, "kind=b · active=true")
    check("리더스빌딩" in (bmin.get("title") or "") and "방이동 62-12" in (bmin.get("title") or ""),
          f"목록 제목에 건물명·주소 (실제 {bmin.get('title')!r})")
    check((bmin.get("url") or "").endswith("/b/" + bid), "url = /b/<id>")
    check((bmin.get("pdf_url") or "").endswith("/b/" + bid + ".pdf"), "pdf_url = /b/<id>.pdf")

    r = status_post(c, "b", bid, False)
    j = r.get_json() or {}
    check(r.status_code == 200 and j.get("ok") is True and j.get("active") is False, "건축물대장 링크 끄기")
    code, html = page_text(guest, f"/b/{bid}")
    check(code == 410, f"꺼진 /b/<id> → 410 (실제 {code})")
    check(REVOKED_MSG in html, "건축물대장도 같은 안내 문구")
    for leak in ["리더스빌딩", "방이동 62-12", "위례성대로12길 7", "232.6", "612.3",
                 '<h2 class="sec">표제부</h2>', '<h2 class="sec">층별 개요', "소매점",
                 f"/b/{bid}.pdf"]:
        check(leak not in html, f"꺼진 대장 화면에 '{leak}' 없음")
    r = guest.get(f"/b/{bid}.pdf")
    check(r.status_code == 410, f"꺼진 대장 PDF → 410 (실제 {r.status_code})")

    r = status_post(c, "b", bid, True)
    check(r.status_code == 200 and (r.get_json() or {}).get("active") is True, "건축물대장 링크 다시 켜기")
    code, html = page_text(guest, f"/b/{bid}")
    check(code == 200 and "리더스빌딩" in html, "다시 켠 대장 화면에 건물명이 보인다")
    check(guest.get(f"/b/{bid}.pdf").status_code == 200, "다시 켠 대장 PDF → 200")

    print("[13] 예전에 발급된 링크(칸 없이 쌓인 행)는 켜짐으로 남는다")
    old_sid, old_bid = "legacyshare01", "legacybd01"
    leaders.x("INSERT INTO shares(id, title, payload, created_at) VALUES(?,?,?,?)",
              (old_sid, "예전 브리핑", json.dumps(ITEMS, ensure_ascii=False), "2026-12-01T10:00:00"))
    leaders.x("INSERT INTO building_shares(id, payload, created_at) VALUES(?,?,?)",
              (old_bid, json.dumps(BUILDING, ensure_ascii=False), "2026-12-01T10:00:00"))
    row = leaders._share_row(old_sid)
    check(leaders._share_active(row) is True, "칸을 안 적고 쌓인 /s/ 행은 켜짐")
    check(page_text(guest, f"/s/{old_sid}")[0] == 200, "예전 /s/ 링크 그대로 열림")
    check(page_text(guest, f"/b/{old_bid}")[0] == 200, "예전 /b/ 링크 그대로 열림")
    r = status_post(c, "s", old_sid, False)
    check(r.status_code == 200, "예전 링크도 새 기능으로 끌 수 있다")
    check(page_text(guest, f"/s/{old_sid}")[0] == 410, "끈 뒤에는 410")

    print("[14] 정리 — 시험용 건축물대장 링크 삭제 경로")
    r = c.delete(f"/api/shares/building/{bid}")
    check(r.status_code == 200 and (r.get_json() or {}).get("ok") is True, "DELETE /api/shares/building/<id>")
    check(guest.get(f"/b/{bid}").status_code == 404, "지운 뒤 /b/<id> → 404")

    print("[15] 기존 기능 회귀")
    r = c.get("/")
    check(r.status_code == 200 and "공유 링크 관리" in r.get_data(as_text=True),
          "관리자 화면에 '공유 링크 관리' 버튼이 있다")
    check(c.get("/api/load").status_code == 200, "/api/load 200")
    j = (c.get("/api/shares").get_json() or {})
    check(j.get("ok") is True and isinstance(j.get("items"), list) and isinstance(j.get("building"), list),
          "GET /api/shares 응답 모양(items·building) 유지")

    print("\n모두 통과")


if __name__ == "__main__":
    main()
