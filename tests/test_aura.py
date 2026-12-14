"""송파아우라 탭 시험 — 상단 메뉴·두 화면 틀·빈 상태 응답·부동산(중개업소) 표시·필터.

실행: python3 tests/test_aura.py
- 로그인해야만 열리는지(기존 잠금이 그대로인지)
- / 에 '송파아우라' 탭과 '구합니다'·'매물있어요' 화면 틀이 있는지
- 두 화면에 부동산 드롭다운·검색창·부동산 열이 있는지
- 기존 탭 3개(내 매물·경쟁 매물·공적장부)가 그대로 있는지
- /api/aura/summary 가 ready=false 빈 모양(realtors 포함)으로 답하는지
- 게시글이 들어올 때 부동산 목록·행 이름·동별 건수가 맞게 만들어지는지
"""

import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.dirname(HERE)

_tmp = tempfile.mkdtemp(prefix="leaders_aura_test_")
os.environ["DATA_DIR"] = _tmp
os.environ["ADMIN_PIN"] = "test-pin-1234"
os.environ["COOKIE_SECURE"] = "0"
os.environ.pop("DATABASE_URL", None)

sys.path.insert(0, APP_DIR)
import app as leaders  # noqa: E402


def check(cond, msg):
    if not cond:
        print(f"  ✗ {msg}")
        raise SystemExit(1)
    print(f"  ✓ {msg}")


SAMPLE_WANT = [
    {"date": "2026-12-12", "type": "투룸", "trade": "월세", "price": "500/50", "py": 12.0,
     "dong": "방이동", "title": "방이동 투룸 구합니다", "author": "김",
     "url": "https://example.com/w1", "r": "리더스부동산"},
    {"date": "2026-12-11", "type": "상가", "trade": "월세", "price": "1,000/80", "py": 20.0,
     "dong": "잠실동", "title": "잠실 상가 구합니다", "author": "이",
     "url": "https://example.com/w2", "realtor": "모아부동산"},
]

SAMPLE_HAVE = [
    {"date": "2026-12-12", "dong": "잠실동", "type": "투룸", "trade": "전세", "price": "2억",
     "py": 18.0, "title": "잠실 투룸", "r": "리더스부동산", "url": "https://example.com/h1"},
    {"date": "2026-12-12", "dong": "잠실동", "type": "원룸", "trade": "월세", "price": "500/40",
     "py": 8.0, "title": "잠실 원룸", "realtor": "리더스부동산", "url": "https://example.com/h2"},
    {"date": "2026-12-10", "dong": "송파동", "type": "상가", "trade": "매매", "price": "5억",
     "py": 25.0, "title": "송파 상가", "realtor": "송파공인중개사", "url": "https://example.com/h3"},
]
WANT_ROWS = SAMPLE_WANT
HAVE_ROWS = SAMPLE_HAVE


def main():
    leaders.app.config["TESTING"] = True

    print("[1] 로그인 전 잠금")
    c = leaders.app.test_client()
    r = c.get("/api/aura/summary", headers={"Accept": "application/json"})
    check(r.status_code == 401, f"로그인 전 /api/aura/summary → 401 (실제 {r.status_code})")
    r = c.get("/")
    check(r.status_code == 302 and "/login" in r.headers.get("Location", ""),
          "로그인 전 화면 요청 → /login")

    print("[2] 로그인 후 화면")
    r = c.post("/login", data={"pin": "test-pin-1234", "next": "/"}, follow_redirects=False)
    check(r.status_code in (302, 303), f"로그인 → 리다이렉트 (실제 {r.status_code})")
    r = c.get("/")
    check(r.status_code == 200, f"GET / → 200 (실제 {r.status_code})")
    html = r.get_data(as_text=True)
    for needle in [
        'data-tab="aura"', ">송파아우라<",
        'id="viewAura"',
        'data-aura="want"', 'data-aura="have"',
        ">구합니다<", ">매물있어요<",
        'id="awType"', 'id="awTrade"', 'id="awDate"', 'id="awPy"',
        'id="awTypeChips"', 'id="awTradeChips"', 'id="awCount"',
        'id="ahMatrix"', 'id="ahDong"', 'id="ahType"', 'id="ahTrade"', 'id="ahPy"',
        "포룸", "희망 평수", "전용 평수", "전체 평수", "10~20평", "30평 이상",
        "아직 모인 글이 없습니다.",
        "송파아우라 ‘구합니다’ 게시판에서 글을 모으면 자동으로 표시됩니다. 탭을 다시 누르면 새로 확인합니다.",
        "송파아우라 ‘매물있어요’ 게시판에서 글을 모으면 동별 현황과 함께 표시됩니다. 탭을 다시 누르면 새로 확인합니다.",
        'id="awReset"', 'id="ahReset"', '전체 보기',
        'id="awMiss"', 'id="ahMiss"',
    ]:
        check(needle in html, f"화면에 {needle} 있음")

    print("[3] 부동산 표시·필터 틀")
    # 두 화면 모두 부동산 드롭다운과 검색창을 가진다.
    for needle in ['id="awRealtor"', 'id="ahRealtor"', 'id="awQ"', 'id="ahQ"',
                   'aria-label="부동산 선택"',
                   '구하는 내용·지역·부동산 검색', '매물·지역·부동산 검색']:
        check(needle in html, f"화면에 {needle} 있음")
    # 두 표 모두에 '부동산' 열이 들어간다.
    check(html.count(">부동산<") >= 2, f"표 머리에 부동산 열 (실제 {html.count('>부동산<')}곳)")
    check(html.count('class="etbl a7"') >= 2, "부동산 열이 붙은 7칸 표 두 개")
    # 필터·그리기가 부동산을 읽도록 맞춰져 있다.
    for needle in ['function auraRealtor(', 'AURA.data.realtors', 'f.realtor',
                   'AURA.f.want.realtor', 'AURA.f.have.realtor',
                   'AURA_SEL[kind].realtor', '전체 부동산']:
        check(needle in html, f"스크립트에 {needle} 있음")
    check(html.count("auraRealtor(r)") >= 3, "필터 검색·두 표 그리기에서 auraRealtor 사용")
    check('$("awRealtor")' in html and '$("ahRealtor")' in html
          and '$("ahQ")' in html, "부동산 드롭다운·매물 검색창 이벤트 연결")

    print("[3-1] 행을 누르면 본문 펼치기·원본 보기·확인필요")
    for needle in ['function auraDetailTr(', '"adetail"', '"abody"', '"acond"', '"afoot"',
                   "원본 보기", "확인필요", "function auraHasMiss(", "function auraMissBadge(",
                   "function auraMissOption(", "__miss", "function auraSourceUrl(",
                   "/bbs/login.php?url=", "function auraReset(", "function auraCountWith(",
                   "function auraEmpty("]:
        check(needle in html, f"스크립트에 {needle} 있음")
    check("if (AURA.data && AURA.data.ready && !force) return;" in html,
          "글이 없을 때(ready=false) 탭을 다시 누르면 새로 고침하는 조건")
    check("게시글 연동은 준비 중입니다." not in html, "오래된 안내 문구('게시글 연동은 준비 중입니다.') 삭제")
    check("탭을 다시 누르면 새로 확인합니다" in html, "새로 확인 안내")
    check("?bo_table=" not in html or "login.php?url=" in html, "원본은 login.php?url= 로 감싼다")
    check("r.url" in html and "auraSourceUrl(r.url)" in html, "행 주소를 auraSourceUrl 로 변환")

    print("[4] 기존 탭·화면은 그대로")
    for needle in ['data-tab="board"', 'data-tab="rivals"', 'data-tab="ledger"',
                   'id="viewBoard"', 'id="viewRivals"', 'id="viewLedger"',
                   ">내 매물", ">경쟁 매물", ">공적장부<"]:
        check(needle in html, f"기존 {needle} 유지")

    print("[5] 빈 상태 API")
    r = c.get("/api/aura/summary")
    check(r.status_code == 200, f"GET /api/aura/summary → 200 (실제 {r.status_code})")
    j = r.get_json() or {}
    check(j.get("ok") is True, "ok=true")
    check(j.get("ready") is False, "ready=false (게시글 연동 전)")
    check(j.get("source", "").startswith("송파아우라"), f"source 표기: {j.get('source')}")
    check((j.get("want") or {}).get("rows") == [], "want.rows 는 빈 배열")
    check((j.get("have") or {}).get("rows") == [], "have.rows 는 빈 배열")
    check((j.get("have") or {}).get("by_dong") == {}, "have.by_dong 는 빈 객체")
    check(j.get("types") == ["원룸", "투룸", "쓰리룸", "포룸", "상가", "사무실", "건물·주택"],
          f"유형 목록(포룸 포함): {j.get('types')}")
    check(j.get("py_bands") == ["~10평", "10~20평", "20~30평", "30평 이상"],
          f"평수 구간: {j.get('py_bands')}")
    check(j.get("realtors") == [], f"부동산 목록은 빈 배열: {j.get('realtors')}")

    print("[6] 게시글이 들어오면 부동산 목록·이름·동별 건수")
    j = leaders.aura_summary_payload(WANT_ROWS, HAVE_ROWS, updated_at="2026-12-12 12:00")
    check(j.get("ready") is True and j.get("updated_at") == "2026-12-12 12:00", "ready=true·갱신 시각")
    check(j.get("realtors") == ["리더스부동산", "모아부동산", "송파공인중개사"],
          f"많이 올린 곳부터 부동산 목록: {j.get('realtors')}")
    want = j.get("want", {}).get("rows") or []
    have = j.get("have", {}).get("rows") or []
    check(len(want) == 2 and len(have) == 3, f"구합니다 2건·매물있어요 3건 (실제 {len(want)}·{len(have)})")
    check(all(r.get("r") and r.get("r") == r.get("realtor") for r in want + have),
          "행마다 r·realtor 가 같은 부동산 이름")
    check(want[0].get("r") == "리더스부동산" and want[1].get("r") == "모아부동산",
          f"r·realtor 어느 키로 와도 채워짐 ({want[0].get('r')}, {want[1].get('r')})")
    check(all(r.get("r") for r in have), "매물있어요 행에도 부동산 이름")
    by = j.get("have", {}).get("by_dong") or {}
    check(by.get("잠실동", {}).get("투룸") == 1 and by.get("잠실동", {}).get("원룸") == 1,
          f"동별 유형 건수: {by.get('잠실동')}")
    check(by.get("잠실동", {}).get("total") == 2 and by.get("송파동", {}).get("total") == 1,
          "동별 합계")
    check(j.get("types") == ["원룸", "투룸", "쓰리룸", "포룸", "상가", "사무실", "건물·주택"],
          "유형 목록 유지")
    # 부동산 이름이 없거나 모양이 이상해도 화면이 깨지지 않는다.
    j = leaders.aura_summary_payload([{"title": "이름 없는 글"}, None, "bad"], [], None)
    check(len(j.get("want", {}).get("rows") or []) == 1 and j.get("realtors") == [],
          "부동산 이름 없는 글·잘못된 행은 걸러짐")

    print("[7] 기존 API도 그대로")
    r = c.get("/api/load")
    check(r.status_code == 200, f"GET /api/load → 200 (실제 {r.status_code})")
    j = r.get_json() or {}
    check("listings" in j and "comp" in j, "/api/load 응답 모양 유지")

    print("[8] 빈 칸 보정과 확인필요 목록")
    # 게시판에서 유형·거래를 안 고르고 올린 글: 제목 단서(동물병원)로 상가를 알아본다.
    filled = leaders._aura_fill({
        "title": "1층 또는 2층 전면 실평80평이상 동물병원구합니다",
        "text": "", "type": "", "trade": "", "price": "", "py": None,
    })
    check(filled["type"] == "상가", f"동물병원 글 → 상가 (실제 {filled['type']!r})")
    check(filled["py"] == 80, f"'실평80평이상' → 80평 (실제 {filled['py']!r})")
    check(filled["trade"] == "", "거래는 단서가 없어 비워 둔다(화면이 확인필요로 표시)")
    filled = leaders._aura_fill({"title": "투룸 전세 구합니다", "text": "",
                                 "type": "", "trade": "", "price": "", "py": None})
    check(filled["type"] == "투룸" and filled["trade"] == "전세", "제목만으로 유형·거래 보정")
    # 이미 채워진 값은 건드리지 않는다.
    filled = leaders._aura_fill({"title": "상가", "text": "",
                                 "type": "사무실", "trade": "월세", "price": "2,000/180", "py": 20})
    check(filled["type"] == "사무실" and filled["trade"] == "월세" and filled["py"] == 20,
          "이미 있는 값은 그대로")
    # 행마다 화면이 확인필요로 표시할 빈 칸 목록을 함께 준다.
    j = leaders.aura_summary_payload(
        [{"no": "1", "title": "빈 칸 글", "type": "", "trade": "", "price": "", "dong": "", "py": None}],
        [{"no": "2", "title": "찬 글", "type": "상가", "trade": "매매", "price": "5억", "dong": "잠실동", "py": 20}],
        None)
    check(j["want"]["rows"][0]["miss"] == ["type", "trade", "price", "dong", "py"],
          f"빈 칸 목록: {j['want']['rows'][0]['miss']}")
    check(j["have"]["rows"][0]["miss"] == [], "다 찬 글은 빈 칸 없음")

    print("\n모두 통과")


if __name__ == "__main__":
    main()
