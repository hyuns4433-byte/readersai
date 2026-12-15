"""말로 한 번에 조건 매칭 시험 — 한국어 조건 읽기, 내 매물·경쟁 매물·주택 찾기와 순위,
매물번호만 넣었을 때 기존 조회로 넘어가는지, 인증.

실행: python3 tests/test_smart_match.py
"""

import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.dirname(HERE)

_tmp = tempfile.mkdtemp(prefix="leaders_smart_test_")
os.environ["DATA_DIR"] = _tmp
os.environ["ADMIN_PIN"] = "test-pin-1234"
os.environ["COOKIE_SECURE"] = "0"
os.environ.pop("DATABASE_URL", None)

sys.path.insert(0, APP_DIR)
import app as leaders  # noqa: E402

PIN = {"X-Admin-Pin": "test-pin-1234"}
TODAY = "2026-12-14"


def check(cond, msg):
    if not cond:
        print(f"  ✗ {msg}")
        raise SystemExit(1)
    print(f"  ✓ {msg}")


def wipe():
    """시드로 들어온 자료를 비우고 빈 상태에서 시험한다."""
    for t in ("listings", "competitors", "housing"):
        leaders.x(f"DELETE FROM {t}")


def listing(c, name, dong, typ, trade, price, pyeong, floor, memo="", url="", agent="",
            addr=""):
    body = {"name": name, "addr": addr or ("서울 송파구 " + dong + " 1-1"),
            "dong": dong,
            "type": typ, "trade": trade, "price": price, "pyeong": pyeong,
            "floor": floor, "memo": memo, "agent": agent, "source_url": url}
    r = c.post("/api/listings", json=body, headers=PIN)
    if r.status_code != 200:
        raise SystemExit(f"매물 등록 실패 {name}: {r.status_code} {r.get_data(as_text=True)}")
    return (r.get_json() or {})["item"]["id"]


def competitors(c, items, day=TODAY):
    r = c.post("/api/competitors/sync", json={"date": day, "items": items}, headers=PIN)
    if r.status_code != 200:
        raise SystemExit(f"경쟁 매물 저장 실패: {r.status_code} {r.get_data(as_text=True)}")


def housing(c, items, day=TODAY):
    r = c.post("/api/housing/sync", json={"date": day, "items": items}, headers=PIN)
    if r.status_code != 200:
        raise SystemExit(f"주택 저장 실패: {r.status_code} {r.get_data(as_text=True)}")


def main():
    leaders.app.config["TESTING"] = True
    c = leaders.app.test_client()
    c.get("/healthz")           # init_db (+ 시드)
    wipe()

    print("[1] 한국어 조건 읽기")
    p = leaders.parse_smart_match_query("석촌동 15평 보증금 2천 월세 150 관리비 10만")
    check(p["dongs"] == ["석촌동"], f"동네: {p['dongs']}")
    check(p["trade"] == "월세", f"거래: {p['trade']}")
    check(p["deposit"] == 2000, f"보증금 2천 → {p['deposit']}만원")
    check(p["rent"] == 150, f"월세 150 → {p['rent']}만원")
    check(p["maint"] == 10, f"관리비 10만 → {p['maint']}만원")
    py = p["pyeong"] or {}
    check(py.get("target") == 15.0, f"평수 목표: {py.get('target')}")
    check(py.get("min") <= 15 <= py.get("max"), f"평수 범위: {py.get('min')}~{py.get('max')}")
    check(p["keywords"] == [], f"남은 낱말 없음: {p['keywords']}")

    p = leaders.parse_smart_match_query("잠실동 3000에 180")
    check(p["dongs"] == ["잠실동"], f"동네: {p['dongs']}")
    check((p["deposit"], p["rent"]) == (3000, 180),
          f"'3000에 180' → 보증금 {p['deposit']} / 월세 {p['rent']}")
    check(p["trade"] == "월세", f"보증금·월세를 나란히 적으면 월세: {p['trade']}")

    p = leaders.parse_smart_match_query("방이동 상가 1층")
    check(p["dongs"] == ["방이동"], f"동네: {p['dongs']}")
    check(p["types"] == ["상가"], f"유형: {p['types']}")
    check(p["floor"] == {"kind": "exact", "n": 1, "label": "1층"}, f"층: {p['floor']}")

    p = leaders.parse_smart_match_query("1억5천에 200")
    check((p["deposit"], p["rent"]) == (15000, 200),
          f"'1억5천에 200' → {p['deposit']} / {p['rent']}")
    check(p["trade"] == "월세", f"거래: {p['trade']}")

    p = leaders.parse_smart_match_query("석촌역 15평대 2억 3,000/180 2층 이상 엘베")
    check(p["dongs"] == ["석촌동"], f"역 이름도 동네로: {p['dongs']}")
    check((p["deposit"], p["rent"]) == (23000, 180), f"2억 3,000/180 → {p['deposit']}/{p['rent']}")
    check(p["floor"] and p["floor"]["kind"] == "min" and p["floor"]["n"] == 2,
          f"'2층 이상': {p['floor']}")
    check(p["elevator"] is True, "엘베 → 엘리베이터 있음")

    p = leaders.parse_smart_match_query("전세 3억 25평 이하 문정동 관리비 없음")
    check(p["trade"] == "전세" and p["deposit"] == 30000, f"전세 3억: {p['trade']} {p['deposit']}")
    check(p["pyeong"] and p["pyeong"]["max"] == 25.0 and p["pyeong"]["min"] is None,
          f"'25평 이하': {p['pyeong']}")
    check(p["maint"] == 0, f"관리비 없음 → {p['maint']}")

    p = leaders.parse_smart_match_query("송파구 석촌동 10~20평")
    check(p["dongs"] == ["석촌동"], f"'송파구'는 동네로 안 본다: {p['dongs']}")
    check(p["pyeong"]["min"] == 10.0 and p["pyeong"]["max"] == 20.0,
          f"'10~20평': {p['pyeong']}")

    print("[2] 금액 읽기")
    for raw, want in (("2천", 2000), ("150", 150), ("5000만", 5000), ("1억5천", 15000),
                      ("2억 3,000", 23000), ("15억", 150000), ("3천5백", 3500),
                      ("1억", 10000)):
        got = leaders._smart_money(raw)
        check(got == want, f"{raw} → {got}만원 (기대 {want})")
    check(leaders._smart_price("4,000/300") == (4000, 300, None), "'4,000/300'")
    check(leaders._smart_price("1억 5,000/700") == (15000, 700, None), "'1억 5,000/700'")
    check(leaders._smart_price("매매 25억", "매매") == (None, None, 250000), "'매매 25억'")
    check(leaders._smart_price("2억 3,000", "전세") == (23000, None, None), "전세 '2억 3,000'")

    print("[3] 로그인 없이는 막힌다")
    r = c.get("/api/smart-match?q=" + "%EC%84%9D%EC%B4%8C%EB%8F%99",
              headers={"Accept": "application/json"})
    check(r.status_code == 401, f"GET /api/smart-match → 401 (실제 {r.status_code})")

    print("[4] 빈 검색어는 400 + 한국어 안내")
    c.post("/login", data={"pin": "test-pin-1234", "next": "/"})
    for q in ("", "   "):
        r = c.get("/api/smart-match", query_string={"q": q})
        j = r.get_json() or {}
        check(r.status_code == 400, f"q={q!r} → 400 (실제 {r.status_code})")
        check(j.get("error") == "검색할 매물번호나 조건을 입력해 주세요.",
              f"안내 문구: {j.get('error')}")

    print("[5] 자료 넣기 — 내 매물·경쟁 매물·주택")
    good = listing(c, "석촌동 상가 1층 15평", "석촌동", "상가", "월세", "2,000/150", 15.0, "1/4",
                   memo="관리비 10만 · 무권리", url="https://fin.land.naver.com/articles/2666000001",
                   agent="리더스")
    floor3 = listing(c, "석촌동 사무실 3층 16평", "석촌동", "사무실", "월세", "2,000/150", 16.0, "3/5",
                     memo="관리비 8만")
    big_py = listing(c, "석촌동 상가 20평", "석촌동", "상가", "월세", "2,000/140", 20.0, "1/4")
    dear = listing(c, "잠실동 상가", "잠실동", "상가", "월세", "1,800/120", 12.0, "1/4")
    over = listing(c, "방이동 상가 1층", "방이동", "상가", "월세", "3,000/400", 15.0, "1/4")
    large = listing(c, "잠실동 상가 1억5천", "잠실동", "상가", "월세", "1억 5,000/200", 25.0, "2/6",
                    memo="관리비 5만")
    check(all([good, floor3, big_py, dear, over, large]), "내 매물 6건 등록")

    competitors(c, [
        {"n": "2666000101", "r": "모아부동산", "d": "석촌동", "a": "송파구 석촌동 2-2",
         "t": "상가", "b": "근린상가", "tr": "월세", "p": "2,000/140", "e": 51.2, "py": 15.5,
         "f": "1/4", "s": "관리비 8만", "u": "https://fin.land.naver.com/articles/2666000101"},
        {"n": "2666000102", "r": "큰길부동산", "d": "석촌동", "a": "송파구 석촌동 3-3",
         "t": "상가", "b": "일반상가", "tr": "월세", "p": "2,000/150", "e": 49.6, "py": 15.0,
         "f": "1/4", "s": "관리비 12만", "u": "https://fin.land.naver.com/articles/2666000102"},
        {"n": "2666000103", "r": "비싼부동산", "d": "석촌동", "a": "송파구 석촌동 4-4",
         "t": "상가", "b": "일반상가", "tr": "월세", "p": "2,000/150", "e": 49.6, "py": 15.0,
         "f": "1/4", "s": "관리비 20만", "u": "https://fin.land.naver.com/articles/2666000103"},
        {"n": "2666000104", "r": "모아부동산", "d": "방이동", "a": "송파구 방이동 5-5",
         "t": "상가", "b": "근린상가", "tr": "월세", "p": "2,500/300", "e": 49.6, "py": 15.0,
         "f": "1/4", "s": "관리비 10만", "u": "https://fin.land.naver.com/articles/2666000104"},
    ])
    # 같은 매물의 다음 날 스냅숏 — 한 건으로 합쳐 보여야 한다.
    competitors(c, [
        {"n": "2666000101", "r": "모아부동산", "d": "석촌동", "a": "송파구 석촌동 2-2",
         "t": "상가", "b": "근린상가", "tr": "월세", "p": "2,000/140", "e": 51.2, "py": 15.5,
         "f": "1/4", "s": "관리비 8만"},
    ], day="2026-12-15")
    housing(c, [
        {"n": "2666000201", "d": "석촌동", "a": "서울 송파구 석촌동 6-6",
         "ht": "다세대", "tr": "전세", "p": "2억 3,000", "e": 49.6, "py": 15.0, "f": "1/3",
         "title": "석촌동 다세대 전세", "s": "역 3분", "r": "리더스부동산"},
        {"n": "2666000202", "d": "잠실동", "a": "서울 송파구 잠실동 7-7",
         "ht": "다가구", "tr": "월세", "p": "1,000/60", "e": 33.1, "py": 10.0, "f": "2/3",
         "title": "잠실동 다가구 월세", "s": "관리비 5만"},
    ])

    print("[6] 말로 찾기 — 석촌동 15평 2천에 150")
    q = "석촌동 15평 보증금 2천 월세 150 관리비 10만"
    r = c.get("/api/smart-match", query_string={"q": q})
    j = r.get_json() or {}
    check(r.status_code == 200 and j.get("ok") is True, f"200 ok (실제 {r.status_code})")
    check(j.get("mode") == "match", f"mode: {j.get('mode')}")
    check("📍 석촌동" in (j.get("summary_chips") or []), f"요약 알약: {j.get('summary_chips')}")
    counts = j.get("counts") or {}
    check(counts.get("listings") == 2,
          f"내 매물 2건 — 유형을 안 말했으니 상가·사무실 모두 (실제 {counts.get('listings')})")
    check(counts.get("competitors") == 2, f"경쟁 매물 2건 (실제 {counts.get('competitors')})")
    check(counts.get("housing") == 0, f"주택 0건 — 거래가 다름 (실제 {counts.get('housing')})")
    check(j.get("total") == 4, f"합계 4건 (실제 {j.get('total')})")
    ids = [it["id"] for it in (j.get("items") or []) if it["kind"] == "listing"]
    check(set(ids) == {good, floor3}, f"조건에 맞는 내 매물만 (실제 {ids})")
    kinds = {it["kind"] for it in (j.get("items") or [])}
    check(kinds == {"listing", "competitor"}, f"내 매물·경쟁 매물이 섞여 (실제 {kinds})")
    top = (j.get("items") or [{}])[0]
    check(top.get("kind") == "listing" and top.get("id") == good,
          f"같은 조건이면 내 매물이 먼저 (실제 {top.get('kind')}/{top.get('id')})")
    scores = [it["score"] for it in (j.get("items") or [])]
    check(scores == sorted(scores, reverse=True), f"점수 높은 순: {scores}")
    check(all(it.get("why") for it in (j.get("items") or [])), "왜 맞는지 이유가 붙는다")

    names = [str(it.get("name") or it.get("realtor") or "") for it in (j.get("items") or [])]
    check("석촌동 상가 20평" not in names, "평수가 넘는 매물(20평)은 빠진다")
    check("잠실동 상가" not in names, "다른 동네 매물은 빠진다")
    comp_nos = [it.get("article_no") for it in (j.get("items") or []) if it["kind"] == "competitor"]
    check("2666000103" not in comp_nos, "관리비가 1.3배를 넘는 매물은 빠진다")
    check("2666000101" in comp_nos and comp_nos.count("2666000101") == 1,
          f"경쟁 매물은 최신 스냅숏 1건으로 합쳐진다: {comp_nos}")

    print("[7] 말로 찾기 — 방이동 상가 1층 / 예산 넘는 매물")
    j = c.get("/api/smart-match", query_string={"q": "방이동 상가 1층"}).get_json() or {}
    check((j.get("counts") or {}).get("listings") == 1, f"방이동 상가 1층 → 내 매물 1건 {j.get('counts')}")
    got = [(it["kind"], it["id"]) for it in (j.get("items") or [])]
    check(("listing", over) in got, "1층 방이동 상가가 들어 있다")
    check(all(it["dong"] == "방이동" for it in (j.get("items") or [])), "다른 동네는 빠진다")

    j = c.get("/api/smart-match", query_string={"q": "잠실동 2천에 150"}).get_json() or {}
    nos = [it["id"] for it in (j.get("items") or []) if it["kind"] == "listing"]
    check(dear in nos, "보증금·월세가 예산 안이면 들어온다")
    check(over not in nos, "예산을 크게 넘는 매물은 빠진다")

    j = c.get("/api/smart-match", query_string={"q": "석촌동 사무실 15평"}).get_json() or {}
    nos = [it["id"] for it in (j.get("items") or []) if it["kind"] == "listing"]
    check(nos == [floor3], f"유형을 말하면 그 유형만 (실제 {nos})")

    print("[8] 말로 찾기 — 1억5천 / 주택(전세)")
    j = c.get("/api/smart-match", query_string={"q": "1억5천에 200"}).get_json() or {}
    check(j.get("parsed", {}).get("deposit") == 15000, f"보증금: {j.get('parsed', {}).get('deposit')}")
    it = (j.get("items") or [{}])[0]
    check(it.get("id") == large, f"'1억 5,000/200' 매물이 1순위 (실제 {it.get('id')})")
    check(it.get("deposit") == 15000 and it.get("rent") == 200,
          f"가격 읽기: {it.get('deposit')}/{it.get('rent')}")

    j = c.get("/api/smart-match", query_string={"q": "석촌동 전세 15평"}).get_json() or {}
    hs = j.get("housing") or []
    check(len(hs) == 1 and hs[0]["article_no"] == "2666000201",
          f"주택에서 전세 매물 (실제 {[h['article_no'] for h in hs]})")
    check(hs[0]["kind_label"] == "주택" and hs[0]["naver_url"].endswith("2666000201"),
          "주택 항목 표시·네이버 주소")

    print("[9] 알아듣지 못한 말")
    j = c.get("/api/smart-match", query_string={"q": "ㅁㄴㅇㄹ"}).get_json() or {}
    check(j.get("total") == 0 and j.get("items") == [], "조건이 없으면 빈 결과")
    check(j.get("note"), f"안내 문구: {j.get('note')}")

    print("[10] 매물번호·링크는 예전 조회로 (mode:article)")
    r = c.get("/api/smart-match", query_string={"q": "2666000001"})
    j = r.get_json() or {}
    check(r.status_code == 200 and j.get("mode") == "article", f"mode: {j.get('mode')}")
    check(j.get("article_no") == "2666000001" and j.get("found") is True, "매물번호로 찾음")
    check((j.get("counts") or {}).get("listings") == 1, f"내 매물 1건 {j.get('counts')}")
    j2 = c.get("/api/article-lookup", query_string={"q": "2666000001"}).get_json() or {}
    check(j2.get("article_no") == j.get("article_no"), "기존 조회와 같은 결과")
    check(j2.get("counts") == j.get("counts"), "건수도 같다")
    check("mode" not in j2, "기존 조회 응답 모양은 그대로")

    r = c.get("/api/smart-match",
              query_string={"q": "https://fin.land.naver.com/articles/2666000001"})
    j = r.get_json() or {}
    check(r.status_code == 200 and j.get("mode") == "article", "링크도 매물번호 조회로")
    check(j.get("found") is True, "링크로 찾음")

    # 번호 + 조건이면 조건 매칭으로 본다.
    j = c.get("/api/smart-match", query_string={"q": "석촌동 2666000001"}).get_json() or {}
    check(j.get("mode") == "match", f"번호처럼 보여도 조건이 있으면 매칭: {j.get('mode')}")

    print("[11] 화면 — 입력칸·🎤 버튼·말로 찾기 코드")
    html = c.get("/").get_data(as_text=True)
    check('id="artQ"' in html, "입력칸")
    check('placeholder="매물번호·주소·말로 조건 (예: 석촌동 157-4 / 삼전역 20평 월세 100 이하)"' in html,
          "새 입력칸 안내 문구(주소 포함)")
    check('id="btnArt"' in html and ">조회<" in html, "조회 버튼")
    check('id="btnVoice"' in html and "🎤 말로 찾기" in html, "🎤 말로 찾기 버튼")
    check('id="artOut"' in html, "결과 자리")
    check(html.index('class="tabs"') < html.index('id="artQ"'), "탭 아래에 조회줄")
    check("api/smart-match" in html, "화면이 /api/smart-match 를 부른다")
    check("api/article-lookup" in html, "매물번호 조회도 그대로 부른다")
    check("SpeechRecognition" in html and "webkitSpeechRecognition" in html, "Web Speech API")
    check("ko-KR" in html, "한국어 음성 인식")
    check("interimResults" in html, "말하는 중간 글자도 받는다")
    check("듣고 있어요" in html, "듣는 중 표시")
    check("마이크" in html and "통화 중" in html, "마이크 권한·통화 중 안내")
    check("summary_chips" in html and "mchip" in html, "조건 알약 표시")
    check("공적장부 조회" in html and "네이버에서 보기" in html, "항목별 버튼")

    print("[12] 기존 기능 그대로")
    for path in ("/api/load", "/api/competitors", "/api/housing"):
        r = c.get(path)
        check(r.status_code == 200, f"{path} 200 (실제 {r.status_code})")
    r = c.get("/api/smart-match", query_string={"q": "석촌동"})
    check(r.status_code == 200, "조건 하나만 있어도 200")

    print("[13] 주소 읽기 — 지번·도로명·건물명")
    p = leaders.parse_smart_match_query("삼전동 180-22")
    check(p["dongs"] == ["삼전동"], f"동네: {p['dongs']}")
    check(p["addr"]["jibun"] and p["addr"]["jibun"][0]["label"] == "180-22",
          f"지번: {p['addr']['jibun']}")
    check(p["deposit"] is None and p["rent"] is None,
          f"지번 숫자를 보증금으로 안 읽는다: {p['deposit']}/{p['rent']}")
    check(p["keywords"] == [], f"남은 낱말 없음: {p['keywords']}")

    for raw in ("삼전동 180의 22", "삼전동 180 다시 22", "삼전동 180 대시 22",
                "석촌동 157-4번지"):
        p = leaders.parse_smart_match_query(raw)
        jj = (p["addr"]["jibun"] or [{}])[0].get("label")
        want = "157-4" if "157" in raw else "180-22"
        check(jj == want, f"{raw!r} → 지번 {jj}")

    p = leaders.parse_smart_match_query("백제고분로32길 3")
    check(p["addr"]["road"] and p["addr"]["road"][0]["street"] == "백제고분로32길",
          f"도로명: {p['addr']['road']}")
    check(p["addr"]["road"][0]["no"] == "3", f"도로명 번지: {p['addr']['road'][0]['no']}")
    check(p["dongs"] == [], f"도로명을 동네로 안 읽는다: {p['dongs']}")

    p = leaders.parse_smart_match_query("석촌호수로 18길 7")
    check(p["addr"]["road"] and p["addr"]["road"][0]["street"] == "석촌호수로18길",
          f"'석촌호수로'가 '석촌동'으로 잘리지 않는다: {p['addr']['road']}")
    check(p["dongs"] == [], f"동네: {p['dongs']}")

    p = leaders.parse_smart_match_query("가락로 79 월세 100 이하")
    check(p["addr"]["road"] and p["addr"]["road"][0]["no"] == "79", f"도로명+조건: {p['addr']['road']}")
    check(p["trade"] == "월세" and p["rent"] == 100, f"주소 뒤 조건도 읽는다: {p['trade']} {p['rent']}")

    p = leaders.parse_smart_match_query("삼전동 180-22 월세")
    check(p["addr"]["jibun"] and p["trade"] == "월세", f"주소+거래: {p['addr']['jibun']} {p['trade']}")
    p = leaders.parse_smart_match_query("석촌동 157-4 지하")
    check(p["floor"] and p["floor"]["kind"] == "basement", f"주소+지하: {p['floor']}")

    p = leaders.parse_smart_match_query("금양빌딩 2층")
    check(p["bldg"] == ["금양빌딩"], f"건물명: {p['bldg']}")
    p = leaders.parse_smart_match_query("금양 빌딩 2층")
    check(p["bldg"] == ["금양빌딩"], f"띄어 말한 건물명: {p['bldg']}")

    p = leaders.parse_smart_match_query("10-20평")
    check(p["addr"]["jibun"] == [] and p["pyeong"] and p["pyeong"]["min"] == 10.0,
          f"'10-20평'을 지번으로 안 본다: {p['addr']['jibun']} / {p['pyeong']}")
    p = leaders.parse_smart_match_query("잠실동 3000에 180")
    check((p["deposit"], p["rent"]) == (3000, 180) and p["addr"]["jibun"] == [],
          f"'3000에 180'은 그대로 금액: {p['deposit']}/{p['rent']}")
    p = leaders.parse_smart_match_query("방이동 62")
    check(p["addr"]["jibun"] and p["addr"]["jibun"][0]["main"] == "62" and p["deposit"] is None,
          f"'방이동 62'는 번지: {p['addr']['jibun']}")
    p = leaders.parse_smart_match_query("삼전동 180 22")
    check(p["addr"]["jibun"] and p["addr"]["jibun"][0]["sub"] == "22" and p["deposit"] is None,
          f"음성 인식이 '-'를 빠뜨려도 번지: {p['addr']['jibun']}")
    p = leaders.parse_smart_match_query("삼전동 180 22평")
    check(p["addr"]["jibun"] and p["addr"]["jibun"][0]["sub"] == ""
          and p["pyeong"] and p["pyeong"]["target"] == 22.0,
          f"'180 22평'의 22는 평수: {p['addr']['jibun']} / {p['pyeong']}")

    print("[14] 주소로 찾기 — 지번")
    jibun_180 = listing(c, "삼전동 180-22 상가", "삼전동", "상가", "월세", "1,000/90", 12.0, "1/3",
                        memo="관리비 8만", addr="서울 송파구 삼전동 180-22")
    jibun_157 = listing(c, "석촌동 157-4 상가", "석촌동", "상가", "월세", "2,000/120", 14.0, "B1/4",
                        memo="지층 창고", addr="서울 송파구 석촌동 157-4")
    road_32 = listing(c, "백제고분로32길 3 사무실", "석촌동", "사무실", "월세", "1,500/110", 13.0, "2/4",
                      addr="서울 송파구 백제고분로32길 3")
    geumyang = listing(c, "금양빌딩 5층 사무실", "석촌동", "사무실", "월세", "3,000/200", 25.0, "5/8",
                       memo="금양빌딩 5층 · 관리비 12만", addr="서울 송파구 석촌동 190-5")
    check(all([jibun_180, jibun_157, road_32, geumyang]), "주소 시험용 내 매물 4건 등록")
    competitors(c, [
        {"n": "2666000301", "r": "삼전부동산", "d": "삼전동", "a": "송파구 삼전동 180-22",
         "t": "상가", "b": "근린상가", "tr": "월세", "p": "1,000/90", "e": 39.6, "py": 12.0,
         "f": "1/3", "s": "", "u": "https://fin.land.naver.com/articles/2666000301"},
    ], day="2026-12-16")
    housing(c, [
        {"n": "2666000302", "d": "석촌동", "a": "서울 송파구 백제고분로32길 5",
         "ht": "다세대", "tr": "월세", "p": "1,000/70", "e": 39.6, "py": 12.0, "f": "1/3",
         "title": "백제고분로32길 다세대", "s": "관리비 5만", "r": "리더스부동산"},
    ], day="2026-12-16")

    def hit(q, kind=None):
        jj = c.get("/api/smart-match", query_string={"q": q}).get_json() or {}
        rows = jj.get("items") or []
        if kind:
            rows = [r for r in rows if r["kind"] == kind]
        return jj, rows

    for q in ("삼전동 180-22", "삼전동 180의 22", "삼전동 180-22 월세"):
        jj, rows = hit(q)
        ids = [r["id"] for r in rows if r["kind"] == "listing"]
        check(ids == [jibun_180], f"{q!r} → 내 매물 180-22 한 건 (실제 {ids})")
        check(all("180-22" in (r.get("addr") or "") for r in rows),
              f"{q!r}: 다른 번지가 섞이지 않는다")
        check((jj.get("counts") or {}).get("competitors") == 1,
              f"{q!r}: 경쟁 매물도 같은 번지로 찾는다 {jj.get('counts')}")
        check(rows[0]["kind"] == "listing", f"{q!r}: 같은 번지면 내 매물이 먼저")
        check("📍 삼전동" in (jj.get("summary_chips") or [])
              and "📌 180-22" in (jj.get("summary_chips") or []),
              f"{q!r}: 알약 {jj.get('summary_chips')}")

    jj, rows = hit("157-4")
    check([r["id"] for r in rows if r["kind"] == "listing"] == [jibun_157],
          f"동네 없이 번지만 말해도 찾는다 (실제 {[r['id'] for r in rows]})")
    jj, rows = hit("석촌동 157-4 지하")
    check([r["id"] for r in rows if r["kind"] == "listing"] == [jibun_157],
          f"주소+지하 (실제 {[r['id'] for r in rows]})")
    jj, rows = hit("석촌동 157-4 2층")
    check([r["id"] for r in rows if r["kind"] == "listing"] == [],
          f"층이 어긋나면 빠진다 (실제 {[r['id'] for r in rows]})")
    jj, rows = hit("방이동 62-12 매매")
    check(rows == [], f"거래가 어긋나면 빠진다 (실제 {len(rows)}건)")
    # 지번은 동네마다 겹치므로 동네가 어긋나면 다른 동네 번지를 끌어오지 않는다.
    jj, rows = hit("방이동 157-4")
    check(all("157-4" not in (r.get("addr") or "") for r in rows),
          f"동네가 어긋나는 지번은 다른 동을 끌어오지 않는다 (실제 {[r.get('addr') for r in rows]})")

    print("[15] 주소로 찾기 — 도로명")
    for q in ("백제고분로32길 3", "백제고분로 32길 3", "백제고분로32길3"):
        jj, rows = hit(q)
        ids = [r["id"] for r in rows if r["kind"] == "listing"]
        check(ids == [road_32], f"{q!r} → 도로명 매물 (실제 {ids})")
        check(all(r["kind"] == "listing" for r in rows),
              f"{q!r}: 번지가 다른 도로명 매물은 빠진다")
        check("📌 백제고분로32길 3" in (jj.get("summary_chips") or []),
              f"{q!r}: 알약 {jj.get('summary_chips')}")
    jj, rows = hit("백제고분로32길 3 2층")
    check([r["id"] for r in rows if r["kind"] == "listing"] == [road_32], "도로명+층")
    # 도로명은 도시에서 하나뿐 — 동네 이름을 잘못 붙여 말해도 정확한 도로명이면 찾는다.
    jj, rows = hit("삼전동 백제고분로32길 3")
    check([r["id"] for r in rows if r["kind"] == "listing"] == [road_32],
          f"도로명이 정확하면 동네 이름이 달라도 찾는다 (실제 {[r.get('addr') for r in rows]})")
    jj, rows = hit("백제고분로32길")
    got = sorted((r["kind"], r.get("addr")) for r in rows)
    check(any(g[1] and "백제고분로32길 3" in g[1] for g in got)
          and any(g[1] and "백제고분로32길 5" in g[1] for g in got),
          f"번지를 빼고 길이름만 말해도 그 길 매물 (실제 {got})")

    print("[16] 주소로 찾기 — 건물명")
    for q in ("금양빌딩", "금양 빌딩", "금양빌딩 5층"):
        jj, rows = hit(q)
        ids = [r["id"] for r in rows if r["kind"] == "listing"]
        check(ids == [geumyang], f"{q!r} → 금양빌딩 매물 (실제 {ids})")
        check("🏢 금양빌딩" in (jj.get("summary_chips") or []),
              f"{q!r}: 알약 {jj.get('summary_chips')}")
    jj, rows = hit("없는빌딩")
    check(rows == [], "없는 건물명은 빈 결과")

    print("[17] 주소는 기존 조건 검색을 깨지 않는다")
    jj, rows = hit("석촌동 15평 보증금 2천 월세 150 관리비 10만")
    ids = [r["id"] for r in rows if r["kind"] == "listing"]
    check({good, floor3} <= set(ids), f"기존 조건 검색 그대로 (실제 {ids})")
    check(over not in ids and big_py not in ids and dear not in ids,
          "예산·평수·동네가 어긋나는 매물은 여전히 빠진다")
    jj, rows = hit("석촌동 상가 15평")
    check(rows and not any("180-22" in (r.get("addr") or "") for r in rows),
          "주소를 안 말하면 주소로 거르지 않는다")

    print("[18] 화면에 주소 안내")
    html = c.get("/").get_data(as_text=True)
    check("석촌동 157-4" in html, "입력칸·안내에 주소 예시")
    check("삼전동 180-22" in html, "말로 찾기 안내에 지번 예시")

    print("\n모두 통과")


if __name__ == "__main__":
    main()
