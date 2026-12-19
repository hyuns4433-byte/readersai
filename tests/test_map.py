"""🗺️ 임장지도 시험 — 경쟁 매물·내 매물을 한 지도에 올리는 화면과 API.

확인하는 것
  [1] 로그인 보호 — 손님은 /map · /api/map-listings · /api/map/coords 모두 못 연다.
  [2] DB 마이그레이션 — listings 에 lat·lng 칸이 생기고 /healthz columns.ok 가 참이다.
  [3] 지도 자료(/api/map-listings) — 노출중·좌표 있는 매물만, 가격 숫자 변환(억·설명 글자),
      유형·거래 정리, ✨ 단독 표시, 같은 주소 중개업소 수, 평수 보완.
  [4] 좌표 저장(/api/map/coords) — 송파 밖 좌표·없는 id 는 건너뛰고 남은 건수를 알려 준다.
  [5] 화면(/map) — Leaflet·검색·필터 요소와 안내 문구, 매물판 도구 줄 링크.
  [6] 스크립트 문법(esprima)과 스크립트가 찾는 요소 id 가 화면에 있는지.

실행: python3 tests/test_map.py
"""

import os
import re
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.dirname(HERE)

_tmp = tempfile.mkdtemp(prefix="leaders_map_test_")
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


def login(c):
    r = c.post("/login", data={"pin": "test-pin-1234", "next": "/"})
    check(r.status_code in (302, 303), "팀원 로그인")


def add_listing(name, addr, dong, tp, trade, price, py, fl, lat=None, lng=None,
                status="계약가능"):
    now = leaders.now_iso()
    return leaders.insert_id(
        "INSERT INTO listings(name,addr,dong,type,trade,price,pyeong,floor,status,"
        "lat,lng,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (name, addr, dong, tp, trade, price, py, fl, status, lat, lng, now, now))


def add_comp(day, no, realtor, dong, addr, tp, trade, price, py, fl, lat, lng,
             status="노출중", area=None, memo="", btype=""):
    leaders.x(
        "INSERT INTO competitors(snap_date,article_no,realtor,dong,addr,lat,lng,type,btype,"
        "trade,price,area_excl,pyeong,floor,dir,confirm_date,memo,elevator,status,gone_date,"
        "source_url,synced_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (day, no, realtor, dong, addr, lat, lng, tp, btype, trade, price, area, py, fl,
         "", "", memo, "", status, "", leaders.naver_article_url(no, ""),
         leaders.now_iso()),
    )


def run():
    c = leaders.app.test_client()

    print("[1] 로그인 없이 잠김")
    r = c.get("/map")
    check(r.status_code == 302 and "/login" in (r.headers.get("Location") or ""),
          "GET /map → /login 으로 302")
    r = c.get("/api/map-listings")
    check(r.status_code == 401 and (r.get_json() or {}).get("ok") is False,
          "GET /api/map-listings → 401")
    r = c.post("/api/map/coords", json={"items": [{"id": 1, "lat": 37.5, "lng": 127.1}]})
    check(r.status_code == 401, "POST /api/map/coords → 401")

    print("[2] 마이그레이션 칸")
    cols = leaders.listing_columns()
    check("lat" in cols and "lng" in cols, "listings 에 lat·lng 칸이 생겼다")
    check("lat" in leaders.LISTING_NEW_COLS and "lng" in leaders.LISTING_NEW_COLS,
          "healthz 점검 목록에 lat·lng 가 들어 있다")
    h = c.get("/healthz").get_json()
    check(h.get("ok") is True and h["columns"]["ok"] is True,
          "/healthz columns.ok 참")

    print("[3] 지도 자료")
    leaders.x("DELETE FROM listings")
    leaders.x("DELETE FROM competitors")
    day = "2026-12-19"
    # 경쟁: 좌표 있는 활성 / 노출종료 / 좌표 없음 / 송파 밖 좌표
    add_comp(day, "1000001", "가나공인중개사", "석촌동", "석촌동 272-6", "상가", "월세",
             "3,000/200", 18.0, "1/5", 37.50586, 127.09891,
             memo="대로변 1층 상가 관리비 15만")
    add_comp(day, "1000002", "다라공인중개사", "석촌동", "석촌동 272-6", "상가점포", "월세",
             "2억 5,000/1,450", 40.0, "2/5", 37.50586, 127.09891)
    add_comp(day, "1000003", "가나공인중개사", "송파동", "송파동 84-5", "빌딩", "매매",
             "7억", None, "4/B1", 37.50546, 127.10835, area=330.9, memo="통건물")
    add_comp(day, "1000004", "마바공인중개사", "잠실동", "잠실동 1", "사무실", "단기임대",
             "10억/1억 3,000", 99.0, "3/10", 37.508, 127.084)
    add_comp(day, "1000005", "사아공인중개사", "석촌동", "석촌동 1", "상가", "월세",
             "1,000/100사무실2017.04(10년차)", 12.0, "1/4", 37.5, 127.1,
             status="노출종료")
    add_comp(day, "1000006", "자차공인중개사", "석촌동", "석촌동 2", "상가", "월세",
             "1,000/100", 12.0, "1/4", 0, 0)
    add_comp(day, "1000007", "카타공인중개사", "강남구", "강남구 1", "상가", "월세",
             "1,000/100", 12.0, "1/4", 37.5, 126.9)   # 송파 밖
    # 내 매물: 좌표 있는 활성 2, 좌표 없는 활성 1, 노출종료 1
    id1 = add_listing("석촌동 1층 상가", "서울 송파구 석촌동 272-6", "석촌동", "상가", "월세",
                      "3,000/200", 18.0, "1/5", 37.50586, 127.09891)
    id2 = add_listing("송파 건물", "서울 송파구 송파동 57-3", "송파동", "건물", "매매",
                      "78억 4,000", 289.1, "4/B1", 37.50546, 127.10835)
    id3 = add_listing("좌표 없는 매물", "서울 송파구 방이동 109-15", "방이동", "사무실", "월세",
                      "1,000/100", 20.0, "2/5", None, None)
    add_listing("종료 매물", "서울 송파구 석촌동 272-6", "석촌동", "상가", "월세",
                "3,000/200", 18.0, "1/5", 37.50586, 127.09891, status="노출종료")

    d = c.get("/api/map-listings", headers=PIN).get_json()
    check(d.get("ok") is True, "GET /api/map-listings ok")
    cols_c = d["comp_cols"]
    cols_m = d["mine_cols"]
    comp = [dict(zip(cols_c, row)) for row in d["comp"]]
    mine = [dict(zip(cols_m, row)) for row in d["mine"]]
    nos = {x["n"] for x in comp}
    check(nos == {"1000001", "1000002", "1000003", "1000004"},
          f"경쟁 매물: 활성·좌표 있는 4건만 (실제 {sorted(nos)})")
    check(d["comp_total"] == 6, f"경쟁 전체 활성 6건(좌표 없음 1·송파 밖 1 포함) (실제 {d['comp_total']})")
    check(d["comp_geo"] == 4 and len(comp) == 4, "경쟁 좌표 있는 건수 4")
    check(d["mine_total"] == 3 and d["mine_geo"] == 2 and len(mine) == 2,
          f"내 매물 활성 3·좌표 2 (실제 {d['mine_total']}/{d['mine_geo']})")

    c1 = next(x for x in comp if x["n"] == "1000001")
    check(c1["p"] == "3,000/200" and c1["dp"] == 3000 and c1["rt"] == 200,
          "가격 '3,000/200' → 3000/200만")
    check(c1["so"] == "" and c1["sn"] == 3,
          f"같은 주소 3곳(가나·다라·리더스) → sn 3·단독 아님 (so='{c1['so']}', sn={c1['sn']})")
    c2 = next(x for x in comp if x["n"] == "1000002")
    check(c2["p"] == "2억 5,000/1,450" and c2["dp"] == 25000 and c2["rt"] == 1450,
          f"'2억 5,000/1,450' → 25000/1450 (실제 {c2['dp']}/{c2['rt']})")
    check(c2["t"] == "상가", f"상가점포 → 상가 ({c2['t']})")
    c3 = next(x for x in comp if x["n"] == "1000003")
    check(c3["t"] == "건물" and c3["tr"] == "매매" and c3["p"] == "7억" and c3["dp"] == 70000,
          f"빌딩→건물·매매·7억=70000만 ({c3['t']}/{c3['tr']}/{c3['p']}/{c3['dp']})")
    check(abs((c3["py"] or 0) - 100.1) < 0.1, f"평수 없으면 전용㎡로 보완 ({c3['py']})")
    check(c3["so"] == "1", f"같은 주소 한 곳뿐 → ✨ 단독 '1' ({c3['so']})")
    c4 = next(x for x in comp if x["n"] == "1000004")
    check(c4["tr"] == "월세", f"단기임대 → 월세 ({c4['tr']})")
    check(c4["dp"] == 100000 and c4["rt"] == 13000,
          f"'10억/1억 3,000' → 100000/13000 (실제 {c4['dp']}/{c4['rt']})")

    m1 = next(x for x in mine if x["id"] == id1)
    check(m1["r"] == "리더스부동산" and m1["dp"] == 3000 and m1["rt"] == 200 and m1["sn"] == 3,
          f"내 매물 가격·중개업소·같은 주소 수 ({m1['r']}/{m1['dp']}/{m1['rt']}/{m1['sn']})")
    check(m1["t"] == "상가" and m1["n"] == "", "내 매물 유형·매물번호 빈 값")
    m2 = next(x for x in mine if x["id"] == id2)
    check(m2["t"] == "건물" and m2["tr"] == "매매" and m2["dp"] == 784000 and m2["rt"] == 0,
          f"내 건물 매매 '78억 4,000' → 784000 (실제 {m2['dp']}/{m2['rt']})")

    print("[4] 좌표 저장")
    r = c.post("/api/map/coords", headers=PIN, json={"items": [
        {"id": id3, "lat": 37.5113429713736, "lng": 127.110365799738},
        {"id": id3, "lat": 0, "lng": 0},                 # 건너뜀
        {"id": 999999, "lat": 37.5, "lng": 127.1},       # 없는 id
        {"id": "x", "lat": 37.5, "lng": 127.1},          # 이상한 id
    ]})
    j = r.get_json()
    check(r.status_code == 200 and j["ok"] is True, "POST /api/map/coords 200")
    check(j["updated"] == 1, f"1건만 저장 (updated={j['updated']})")
    check(len(j["skipped"]) == 3, f"잘못된 3건은 건너뜀 (skipped={len(j['skipped'])})")
    check(j["remaining"] == 0, f"남은 좌표 없는 활성 매물 0 (실제 {j['remaining']})")
    r = c.post("/api/map/coords", headers=PIN, json={"items": []})
    check(r.status_code == 400, "빈 items → 400")
    d2 = c.get("/api/map-listings", headers=PIN).get_json()
    mine2 = [dict(zip(d2["mine_cols"], row)) for row in d2["mine"]]
    m3 = next(x for x in mine2 if x["id"] == id3)
    check(abs(m3["la"] - 37.511343) < 1e-5 and d2["mine_geo"] == 3,
          "저장한 좌표가 지도 자료에 바로 반영")

    print("[5] 화면 /map")
    login(c)
    r = c.get("/map")
    html = r.get_data(as_text=True)
    check(r.status_code == 200, "로그인 후 /map 200")
    for needle in ("leaflet", "🗺️ 임장지도", "id=\"qSearch\"", "id=\"maxDep\"", "id=\"maxRent\"",
                   "id=\"btnMine\"", "id=\"btnSolo\"", "id=\"btnReset\"", "data-floor=\"1F\"",
                   "data-floor=\"B1\"", "data-floor=\"2F\"", "data-floor=\"3F\"",
                   "data-floor=\"WHOLE\"", "id=\"selDong\"", "id=\"selType\"", "id=\"selTrade\"",
                   "id=\"minPy\"", "id=\"maxPy\"", "id=\"selRealtor\"", "id=\"realtorKw\"",
                   "/api/map-listings", "네이버 거리뷰", "매물 원문",
                   "fin.land.naver.com/articles/"):
        check(needle in html, f"/map 에 {needle!r} 있음")
    check("📁 내 매물 함께 보기" in html and "✨ 단독만" in html and "초기화" in html,
          "1줄 토글·초기화 단추 글자")
    check("🟢 1층만" in html and "🟣 지하(B1~)" in html and "🟠 통건물" in html,
          "층별 필터 글자")

    idx = open(os.path.join(APP_DIR, "templates", "index.html"), encoding="utf-8").read()
    check('href="/map"' in idx and "임장지도" in idx, "매물판 도구 줄에 임장지도 링크")
    for tpl in ("calc.html", "photo.html"):
        t = open(os.path.join(APP_DIR, "templates", tpl), encoding="utf-8").read()
        check('href="/map"' in t, f"{tpl} 도구 줄에도 임장지도 링크")

    print("[6] 스크립트 점검")
    m = re.search(r"<script>\s*(.*?)\s*</script>", html, re.S)
    check(bool(m), "인라인 스크립트 추출")
    js = m.group(1)
    try:
        import esprima
        esprima.parseScript(js)
        check(True, "esprima 문법 검사 통과")
    except ImportError:
        print("  (esprima 없음 — 문법 검사 건너뜀)")
    ids_in_html = set(re.findall(r'id="([^"]+)"', html))
    ids_in_js = set(re.findall(r"\$\('([^']+)'\)", js))
    missing = sorted(i for i in ids_in_js if i not in ids_in_html)
    check(not missing, f"스크립트가 찾는 id 가 화면에 모두 있다 (빠짐: {missing})")
    check("https://fin.land.naver.com/articles/" in js and "map.naver.com" in js,
          "팝업 링크(네이버 거리뷰·매물 원문)")
    check("esc(" in js, "팝업 글자 이스케이프")

    print("[7] gzip 압축")
    import gzip as _gzip
    raw = c.get("/api/map-listings", headers=dict(PIN)).data
    zr = c.get("/api/map-listings", headers=dict(PIN, **{"Accept-Encoding": "gzip"}))
    check(zr.headers.get("Content-Encoding") == "gzip", "gzip 요청에 Content-Encoding: gzip")
    check(len(zr.data) < len(raw), f"gzip 이 더 작다 ({len(zr.data)} < {len(raw)})")
    import json as _json
    check(_json.loads(_gzip.decompress(zr.data)).get("ok") is True, "gzip 풀면 같은 JSON")

    print("모두 통과")


if __name__ == "__main__":
    run()
