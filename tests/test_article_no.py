"""네이버 매물번호 표시·검색 시험.

- 내 매물: source_url 에서 매물번호를 뽑아 article_no 로 내려준다(DB 칸 추가 없이).
- 경쟁 매물(article_no)·주택(article_no)도 응답에 매물번호가 빠지지 않는다.
  (칸이 비어 있으면 원본 주소에서 뽑아 채운다)
- 엑셀 저장에 `네이버매물번호` 열이 들어간다.
- 화면: 세 탭 카드에 매물번호 배지, 검색창 안내 문구, 검색 대상에 매물번호·원본주소.

실행: python3 tests/test_article_no.py
"""

import io
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.dirname(HERE)

_tmp = tempfile.mkdtemp(prefix="leaders_ano_test_")
os.environ["DATA_DIR"] = _tmp
os.environ["ADMIN_PIN"] = "test-pin-1234"
os.environ["COOKIE_SECURE"] = "0"
os.environ.pop("DATABASE_URL", None)

sys.path.insert(0, APP_DIR)
import app as leaders  # noqa: E402

PIN = {"X-Admin-Pin": "test-pin-1234"}

FIN = "https://fin.land.naver.com/articles/2667892878"
OFFICES = ("https://new.land.naver.com/offices?ms=2AJsXk,3znoDq,16"
           "&a=SG:SMS:GM&e=RETAIL&articleNo=2667402500")
HOUSES = "https://new.land.naver.com/houses?articleNo=2667402501&foo=1"


def check(cond, msg):
    if not cond:
        print(f"  ✗ {msg}")
        raise SystemExit(1)
    print(f"  ✓ {msg}")


def wipe():
    for t in ("listings", "competitors", "housing"):
        leaders.x(f"DELETE FROM {t}")


def main():
    leaders.app.config["TESTING"] = True
    c = leaders.app.test_client()
    c.get("/healthz")          # init_db + 시드
    wipe()

    print("[1] 원본 주소에서 매물번호 뽑기")
    check(leaders.article_no_text(FIN) == "2667892878", "fin.land /articles/번호")
    check(leaders.article_no_text(OFFICES) == "2667402500", "offices?…&articleNo=번호")
    check(leaders.article_no_text(HOUSES) == "2667402501", "houses?articleNo=번호&다른값")
    check(leaders.article_no_text("") == "", "빈 주소는 빈 값")
    check(leaders.article_no_text("https://example.com/ab") == "", "번호 없는 주소는 빈 값")
    check(leaders.article_no_of(FIN) == 2667892878, "article_no_of 는 숫자(정렬용)")

    print("[2] 내 매물 API 에 article_no 가 실린다")
    c.post("/login", data={"pin": "test-pin-1234", "next": "/"}, follow_redirects=False)
    r = c.post("/api/listings", json={"name": "잠실 상가 A", "addr": "서울 송파구 잠실동 1-1",
                                      "source_url": OFFICES}, headers=PIN)
    check(r.status_code == 200, f"POST /api/listings → 200 (실제 {r.status_code})")
    check((r.get_json() or {}).get("item", {}).get("article_no") == "2667402500",
          "새로 넣은 매물 응답에 article_no")
    r = c.post("/api/listings", json={"name": "직접 등록 매물"},
               headers=PIN)
    check(r.status_code == 200, "직접 등록 매물 저장")
    j = c.get("/api/load").get_json() or {}
    items = {it["name"]: it for it in j.get("listings", [])}
    a = items.get("잠실 상가 A") or {}
    check(a.get("article_no") == "2667402500", f"목록의 article_no (실제 {a.get('article_no')!r})")
    check(a.get("source_url") == OFFICES, "source_url 은 그대로 남는다")
    b = items.get("직접 등록 매물") or {}
    check(b.get("article_no") == "", f"주소 없는 매물은 빈 값 (실제 {b.get('article_no')!r})")

    print("[3] 수정해도 매물번호가 따라온다")
    lid = a.get("id")
    r = c.post(f"/api/listings/{lid}", json={"source_url": FIN}, headers=PIN)
    check(r.status_code == 200, "POST /api/listings/<id>")
    check((r.get_json() or {}).get("item", {}).get("article_no") == "2667892878",
          "주소를 바꾸면 매물번호도 바뀐다")

    print("[4] 엑셀 저장에 네이버매물번호 열")
    r = c.get("/api/load")
    r = c.get("/api/listings.xlsx")
    check(r.status_code == 200, f"GET /api/listings.xlsx → 200 (실제 {r.status_code})")
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(r.data))
    ws = wb.active
    head = [cell.value for cell in ws[1]]
    check("네이버매물번호" in head, f"머리글에 네이버매물번호 (실제 {head})")
    col = head.index("네이버매물번호") + 1
    name_col = head.index("물건명") + 1
    got = {}
    for row in ws.iter_rows(min_row=2):
        got[row[name_col - 1].value] = row[col - 1].value
    check(str(got.get("잠실 상가 A")) == "2667892878",
          f"엑셀 값 (실제 {got.get('잠실 상가 A')!r})")

    print("[5] 경쟁 매물 응답에 매물번호가 빠지지 않는다")
    comp = [
        {"n": "2667000001", "r": "모아부동산", "d": "잠실동", "a": "잠실동 10-1",
         "t": "상가", "tr": "월세", "p": "3,000/200", "u": OFFICES},
        # 칸이 비어 있고 원본 주소에만 번호가 있는 경우 → 주소에서 채운다
        {"r": "장미부동산", "d": "방이동", "a": "방이동 62-12",
         "t": "상가", "tr": "월세", "p": "2,000/150", "u": FIN},
    ]
    r = c.post("/api/competitors/sync", json={"date": "2026-12-14", "items": comp}, headers=PIN)
    check(r.status_code == 200, f"경쟁 매물 sync → 200 (실제 {r.status_code})")
    j = c.get("/api/competitors").get_json() or {}
    cols = j.get("cols") or []
    i_n, i_r = cols.index("n"), cols.index("r")
    nos = {}
    for row in j.get("items", []):
        nos[row[i_r]] = row[i_n]
    check(nos.get("모아부동산") == "2667000001", "저장된 article_no 그대로")
    check(nos.get("장미부동산") == "2667892878",
          f"빈 칸은 원본 주소에서 채움 (실제 {nos.get('장미부동산')!r})")
    check(all(str(v or "").strip() for v in nos.values()), "모든 경쟁 매물에 매물번호")

    print("[6] 주택 응답에 매물번호가 빠지지 않는다")
    house = [
        {"n": "2667402600", "d": "방이동", "a": "방이동 62-12", "ht": "다세대",
         "tr": "전세", "p": "2억 3,000", "title": "방이동 다세대"},
        {"d": "잠실동", "a": "잠실동 183-3", "ht": "다가구", "tr": "월세",
         "p": "1,000/60", "title": "잠실 다가구", "u": HOUSES},
    ]
    r = c.post("/api/housing/sync", json={"date": "2026-12-14", "items": house}, headers=PIN)
    check(r.status_code == 200, f"주택 sync → 200 (실제 {r.status_code})")
    j = c.get("/api/housing").get_json() or {}
    nos = {it["title"]: it["no"] for it in j.get("items", [])}
    check(nos.get("방이동 다세대") == "2667402600", "저장된 article_no 그대로")
    check(nos.get("잠실 다가구") == "2667402501",
          f"빈 칸은 원본 주소에서 채움 (실제 {nos.get('잠실 다가구')!r})")

    print("[7] 화면: 배지·검색 안내·검색 대상")
    for t in ("listings", "competitors", "housing"):
        leaders.x(f"DELETE FROM {t}")
    c.post("/api/listings", json={"name": "잠실 상가 A", "source_url": OFFICES}, headers=PIN)
    html = c.get("/").get_data(as_text=True)
    check("anoBadge" in html, "매물번호 배지 함수가 화면에 있음")
    check(html.count("anoBadge(") >= 3, "세 탭 카드가 모두 배지를 그린다")
    check("매물번호" in html, "화면에 '매물번호' 표시")
    for pid in ("q", "cq", "hq"):
        seg = html.split('id="%s"' % pid, 1)[1].split(">", 1)[0]
        check("매물번호" in seg, f"검색창 {pid} 안내에 매물번호")
    check("article: [l.article_no, l.source_url]" in html,
          "내 매물 검색 대상에 article_no·source_url")
    check("article: [x.n, x.u]" in html, "경쟁 매물 검색 대상에 원본 주소")
    check("article: [x.no, x.url]" in html, "주택 검색 대상에 매물번호·원본 주소")

    print("\n모두 통과")


if __name__ == "__main__":
    main()
