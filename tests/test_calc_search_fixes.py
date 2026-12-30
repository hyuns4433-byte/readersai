"""🧮 /calc 수지분석 계산기 — 2026-12-30 3가지 수정 시험.

확인하는 것
  [1] 지번 조회 — '석촌동180-4'/'석촌동 180-4' 파싱과 법정동코드+번지 → PNU 19자리.
  [2] 대지 조회(석촌동 180-4) — building0.com 검색이 이 필지를 못 찾아도(0건)
      PNU 를 직접 만들어 건축물대장(438.4㎡·875.15㎡·20세대·6층·2015-10-19)을 가져온다.
      · 있는 필지: 검색 결과가 그대로 있으면 예전처럼 검색 결과로 부른다(직접 조회 안 함).
      · 없는 번지: not_found. 대장 서버가 모두 실패한 것은 not_found 로 바꿔 말하지 않는다.
      · /api/calc/parcel?q=석촌동180-4 → ok, 두 번째 호출은 90일 캐시.
  [3] 조건 선택 [조회] 버튼 — 화면에 버튼·안내가 있고, 조건을 바꾸는 것만으로는
      /api/calc/sise 를 부르지 않는다(quickjs 로 실제 스크립트를 돌려 확인).
      [조회]를 누르면 고른 조건으로 부르고 '변경됨' 표시가 사라진다.
  [4] 국토부 실거래가 전·월세 — 거래 구분을 월세로 바꾸면 국토부 실거래가에서
      매물 호가로 자동 전환되고, 대지권면적 평수대는 숨고 안내가 뜬다.
      실거래가 기준으로 전세·월세를 조회하면 경고 안에 '매물 호가에서 전·월세 보기'
      버튼이 뜬다. 수동으로 실거래가↔매물 호가 전환하는 길은 그대로다.
  [5] 인라인 스크립트 문법 — esprima 로 전체 파싱.

실행: python3 tests/test_calc_search_fixes.py
"""

import json
import os
import re
import statistics
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.dirname(HERE)

_tmp = tempfile.mkdtemp(prefix="leaders_calc_fix_test_")
os.environ["DATA_DIR"] = _tmp
os.environ["ADMIN_PIN"] = "test-pin-1234"
os.environ["COOKIE_SECURE"] = "0"
os.environ.pop("DATABASE_URL", None)
os.environ.pop("DATA_KEY", None)

sys.path.insert(0, APP_DIR)
import app as leaders  # noqa: E402

PIN = {"X-Admin-Pin": "test-pin-1234"}
TPL = os.path.join(APP_DIR, "templates", "calc.html")


def check(cond, msg):
    if not cond:
        print(f"  ✗ {msg}")
        raise SystemExit(1)
    print(f"  ✓ {msg}")


def login(c):
    r = c.post("/login", data={"pin": "test-pin-1234", "next": "/"})
    check(r.status_code in (302, 303), "팀원 로그인")


# ---------------------------------------------------------------- 석촌동 180-4 가짜 응답
# 2026-12-30 building0.com 실제 응답에서 필요한 칸만 그대로 옮겼다.
PNU_180_4 = "1171010500101800004"
REG_180_4 = {"items": [{
    "platPlc": "서울특별시 송파구 석촌동 180-4번지", "sigunguCd": "11710", "bjdongCd": "10500",
    "platGbCd": "0", "bun": "0180", "ji": "0004", "regstrKindCdNm": "표제부",
    "newPlatPlc": "서울특별시 송파구 백제고분로39길 26-11 (석촌동)",
    "mainAtchGbCdNm": "주건축물", "platArea": "438.4", "archArea": "246.07", "bcRat": "56.13",
    "totArea": "875.15", "vlRatEstmTotArea": "875.15", "vlRat": "199.62",
    "strctCdNm": "철근콘크리트구조", "roofCdNm": "(철근)콘크리트",
    "mainPurpsCdNm": "공동주택", "etcPurps": "공동주택", "hhldCnt": "20", "fmlyCnt": "0",
    "heit": "17.1", "grndFlrCnt": "6", "ugrndFlrCnt": "0", "rideUseElvtCnt": "1",
    "indrAutoUtcnt": "0", "oudrAutoUtcnt": "15", "pmsnoGbCdNm": "신축허가",
    "useAprDay": "20151019"}]}
LANDCHAR_180_4 = {"items": [{
    "lndcgrCodeNm": "대", "ladUseSittnNm": "단독", "prposArea1Nm": "제2종일반주거지역",
    "roadSideCodeNm": "세로한면(가)", "tpgrphHgCodeNm": "평지", "tpgrphFrmCodeNm": "정방형",
    "lndpclAr": "438.4", "stdrYear": "2013", "pblntfPclnd": "3570000"}]}
LANDPRICE_180_4 = {"items": [{"pblntfPclnd": "7006000", "stdrYear": "2026", "lndpclAr": "438.4"}]}
FLOORS_180_4 = {"items": [
    {"flrNoNm": "1층", "flrNo": "1", "flrGbCdNm": "지상", "area": "22.3", "mainPurpsCdNm": "다세대주택"},
    {"flrNoNm": "2층", "flrNo": "2", "flrGbCdNm": "지상", "area": "226.56", "mainPurpsCdNm": "사무소"},
    {"flrNoNm": "6층", "flrNo": "6", "flrGbCdNm": "지상", "area": "130.22", "mainPurpsCdNm": "다세대주택"}]}


def fake_b0_180_4(path, params=None, timeout=4.0):
    """building0.com 흉내 — search.php 는 석촌동 180-4 를 못 찾는다(실제로 0건).

    나머지 엔드포인트는 PNU/번지가 180-4 일 때만 자료를 준다.
    """
    p = dict(params or {})
    if path == "/api/search.php":
        if p.get("q") == "석촌동 157-4":
            return {"building": [{"label": "석촌동 157-4",
                                  "address": "서울특별시 송파구 석촌동 157-4",
                                  "pnu": "1171010500101570004"}], "trade": []}, None
        return {"building": [], "trade": []}, None        # 180-4 검색 결과 0건 (실제와 같다)
    if path == "/api/building-info.php":
        return {"ok": True, "data": None}, None
    if path == "/api/buildings.php":
        if p.get("bun") == "0180" and p.get("ji") == "0004" and p.get("bjdongCd") == "10500":
            return REG_180_4, None
        if p.get("bun") == "0157" and p.get("ji") == "0004":
            return {"items": [dict(REG_180_4["items"][0], platPlc="서울특별시 송파구 석촌동 157-4번지",
                                   platArea="578", totArea="1200", newPlatPlc="석촌로 1")]}, None
        return {"items": []}, None
    if path == "/api/landchar.php":
        if p.get("pnu") == PNU_180_4:
            return LANDCHAR_180_4, None
        return {"items": []}, None
    if path == "/api/landprice.php":
        if p.get("pnu") == PNU_180_4:
            return LANDPRICE_180_4, None
        return {"items": []}, None
    if path == "/api/floors.php":
        if p.get("bun") == "0180" and p.get("ji") == "0004":
            return FLOORS_180_4, None
        return {"items": []}, None
    return None, "http_404"


def test_parcel(c):
    print("[1] 지번 파싱 · PNU 만들기")
    check(leaders.calc_parse_jibun("석촌동180-4") == ("석촌동", "180-4", False),
          "'석촌동180-4' (붙여 쓴 지번)도 동+번지로 읽는다")
    check(leaders.calc_parse_jibun("석촌동 180-4") == ("석촌동", "180-4", False),
          "'석촌동 180-4' 도 같다")
    check(leaders.calc_parse_jibun("송파구 석촌동 산12-3") == ("석촌동", "12-3", True),
          "산 번지도 그대로")
    check(leaders.calc_make_pnu("석촌동", "180-4", False) == PNU_180_4,
          f"석촌동 180-4 → PNU {PNU_180_4}")
    check(leaders.calc_make_pnu("석촌동", "157-4", False) == "1171010500101570004",
          "석촌동 157-4 → 실제 검색 결과와 같은 PNU")
    check(leaders.calc_make_pnu("없는동", "1-1", False) == "", "모르는 동은 PNU 를 만들지 않는다")

    print("[2] 대지 조회 — 검색 색인에 빠진 석촌동 180-4 도 대장을 가져온다")
    real_b0 = leaders.calc_b0_json
    real_sleep = leaders.time.sleep
    leaders.calc_b0_json = fake_b0_180_4
    leaders.time.sleep = lambda *_a, **_k: None
    try:
        calls = []
        def spy(path, params=None, timeout=4.0):
            calls.append((path, dict(params or {})))
            return fake_b0_180_4(path, params, timeout)
        leaders.calc_b0_json = spy

        payload, err, near = leaders.calc_fetch_parcel("석촌동", "180-4", False)
        check(err is None and payload is not None,
              f"검색 0건이어도 법정동코드·번지로 대장을 부른다 (err={err})")
        b, land = payload["bldg"], payload["land"]
        check(b["found"] is True and b["main_purpose"] == "공동주택", "주용도 공동주택")
        check(abs(b["land_m2"] - 438.4) < 0.01 and abs(land["land_m2"] - 438.4) < 0.01,
              f"대지면적 438.4㎡ (실제 {b.get('land_m2')})")
        check(abs(b["gross_m2"] - 875.15) < 0.01, f"연면적 875.15㎡ (실제 {b.get('gross_m2')})")
        check(b["households"] == 20 and b["floors_above"] == 6,
              f"20세대 · 지상 6층 (실제 {b.get('households')}세대 {b.get('floors_above')}층)")
        check(b["use_approval"] == "2015-10-19", f"사용승인 2015-10-19 (실제 {b.get('use_approval')})")
        check(b["age"] == max(0, leaders.datetime.now(leaders.KST).year - 2015),
              "경과 햇수는 사용승인 연도에서 계산")
        check(payload["road_address"] == "서울특별시 송파구 백제고분로39길 26-11 (석촌동)",
              "도로명주소를 그대로 보여 준다")
        check(payload["address"] == "서울특별시 송파구 석촌동 180-4", f"지번 주소 (실제 {payload['address']})")
        check(payload["pnu"] == PNU_180_4, "PNU")
        check(land["zone"] == "제2종일반주거지역" and land["price_year"] == "2026",
              "토지특성·공시지가도 함께 온다")
        check([f["floor"] for f in payload["floors"]] == ["1층", "2층", "6층"],
              "층별 정보도 함께 온다")
        reg_call = [q for pth, q in calls if pth == "/api/buildings.php"]
        check(len(reg_call) == 1 and reg_call[0]["bun"] == "0180" and reg_call[0]["ji"] == "0004",
              "건축물대장을 PNU 본번·부번(0180·0004)으로 바로 부른다")
        check(not any(pth == "/api/buildings.php" and q.get("refresh") for pth, q in calls),
              "검색에 없던 필지는 새로고침 재시도로 시간을 끌지 않는다")

        # 검색에서 찾은 필지(157-4)는 예전처럼 검색 결과 PNU 로 부른다
        calls.clear()
        payload2, err2, _ = leaders.calc_fetch_parcel("석촌동", "157-4", False)
        check(err2 is None and payload2 is not None and payload2["pnu"] == "1171010500101570004",
              "검색에서 찾은 필지는 그 검색 결과의 PNU 로 부른다")
        check(any(pth == "/api/landchar.php" and q.get("pnu") == "1171010500101570004" for pth, q in calls),
              "직접 만든 PNU 가 아니라 검색 PNU 로 부른다")

        # 정말 없는 번지는 not_found
        p3, e3, _ = leaders.calc_fetch_parcel("석촌동", "999-9", False)
        check(p3 is None and e3 == "not_found", f"대장·토지특성에 없는 번지는 not_found (실제 {e3})")

        # 대장 서버가 아예 먹통이면 not_found 로 바꿔 말하지 않는다
        def dead(path, params=None, timeout=4.0):
            return None, "timeout"
        leaders.calc_b0_json = dead
        p4, e4, _ = leaders.calc_fetch_parcel("석촌동", "180-4", False)
        check(p4 is None and e4 == "timeout", f"서버 장애는 timeout 그대로 (실제 {e4})")

        # API 로 — '석촌동180-4' (붙여 씀) → ok, 두 번째는 캐시
        leaders.calc_b0_json = spy
        leaders.x("DELETE FROM lookups")
        j = (c.get("/api/calc/parcel?q=석촌동180-4", headers=PIN).get_json() or {})
        check(j.get("ok") is True and j.get("cached") is False,
              f"/api/calc/parcel?q=석촌동180-4 → ok (실제 {j.get('error') or j.get('ok')})")
        check((j.get("bldg") or {}).get("found") is True
              and (j.get("land") or {}).get("land_m2") == 438.4,
              "응답에 대지 438.4㎡·건축물대장이 차 있다")
        check(j.get("dong") == "석촌동" and j.get("label") == "석촌동 180-4",
              f"동·지번 표기 (실제 {j.get('dong')!r} {j.get('label')!r})")
        j2 = (c.get("/api/calc/parcel?q=석촌동 180-4", headers=PIN).get_json() or {})
        check(j2.get("ok") is True and j2.get("cached") is True,
              "띄어 쓴 같은 지번은 90일 캐시로 답한다")
        row = leaders.q("SELECT payload FROM lookups WHERE key=?", ("calc-parcel:석촌동 180-4",))
        check(bool(row), "캐시가 lookups 표에 'calc-parcel:석촌동 180-4' 로 남는다")

        # 없는 번지는 200 + ok=False + 안내 문구
        j3 = (c.get("/api/calc/parcel?q=석촌동 999-9", headers=PIN).get_json() or {})
        check(j3.get("ok") is False and "찾지 못했습니다" in (j3.get("error") or ""),
              "없는 번지는 찾지 못했다고 답한다")
    finally:
        leaders.calc_b0_json = real_b0
        leaders.time.sleep = real_sleep
        leaders.x("DELETE FROM lookups")


def test_html():
    print("[3] 조건 선택 [조회] 버튼 · 전·월세 처리 (화면)")
    html = open(TPL, encoding="utf-8").read()
    check('id="btnSearch"' in html and 'onclick="runSearch()"' in html and ">조회</button>" in html,
          "조건 선택 안에 [조회] 버튼이 있다")
    check(".search-bar .btn-search { width: 100%; min-height: 46px;" in html,
          "조회 버튼은 모바일에서 폭 100% · 높이 46px (44px 이상)")
    check("@media (min-width: 561px)" in html and ".search-bar { display: flex;" in html,
          "넓은 화면에서는 안내와 버튼을 한 줄에 둔다")
    check("변경된 조건이 있습니다 — [조회]를 눌러 주세요" in html,
          "'변경된 조건' 안내 문구")
    check('onchange="S.dong=this.value;loadSise()"' not in html
          and 'onchange="S.trade=this.value;loadSise()"' not in html,
          "동·유형·거래를 바꿀 때 곧바로 집계하지 않는다")
    check("onchange=\"onFilterChange('dong', this.value)\"" in html
          and "onchange=\"onFilterChange('type', this.value)\"" in html
          and "onchange=\"onFilterChange('trade', this.value)\"" in html,
          "선택 칸은 onFilterChange 로 값을 받아 '변경됨'만 표시한다")
    check("chipsRow" not in html and 'id="ageRow"' in html and 'id="landRow"' in html,
          "필터 칩 줄 그대로")
    check('id="landFilterWrap"' in html and 'id="landTradeNote"' in html,
          "대지권면적 평수대를 감쌀 칸과 매매 전용 안내")
    check("매매만</b> 있어 대지권면적 평수대는 매매일 때만" in html,
          "전세·월세일 때 대지권면적은 매매 전용이라고 알린다")
    check("매물 호가에서 전·월세 보기" in html, "빈 결과 안내의 '매물 호가에서 전·월세 보기' 버튼")
    check("warnbox-act" in html and ".warnbox .btn { margin-top: 8px; min-height: 42px; }" in html,
          "안내 안 버튼 스타일")
    check("setBasis('deal')" in html and "setBasis('listing')" in html,
          "실거래가↔매물 호가 수동 전환 버튼은 그대로")


def test_js_behavior():
    print("[4] 스크립트 동작 — quickjs 로 인라인 스크립트를 실제로 돌린다")
    try:
        import quickjs
    except ImportError:
        print("  (quickjs 없음 — 건너뜀)")
        return
    html = open(TPL, encoding="utf-8").read()
    blocks = re.findall(r"<script>(.*?)</script>", html, re.S)
    check(len(blocks) == 2 and "{{" not in blocks[-1] and "{%" not in blocks[-1],
          "본 스크립트 블록에 서버 템플릿 문법이 없다")
    main = blocks[-1]

    prelude = r"""
var __els = {};
function __mkEl(id) {
  var el = {
    id: id, _html: "", _text: "", value: "", style: {}, dataset: {}, options: [], selectedIndex: -1,
    classList: { _s: {}, add: function(c){this._s[c]=true;}, remove: function(c){delete this._s[c];},
      toggle: function(c,f){ if(f===undefined) f=!this._s[c]; if(f) this._s[c]=true; else delete this._s[c]; },
      contains: function(c){return !!this._s[c];} },
    querySelectorAll: function(){ return []; },
    addEventListener: function(){}, appendChild: function(){}
  };
  Object.defineProperty(el, "innerHTML", { get: function(){return this._html;}, set: function(v){this._html=String(v);} });
  Object.defineProperty(el, "textContent", { get: function(){return this._text;}, set: function(v){this._text=String(v);} });
  return el;
}
var __fetchCalls = [], __responses = [];
var __defaultBody = { ok: true, deal: { n: 0, items: [] }, listing: { n: 0, items: [] },
  molit: { available: true, count: 40, from: "2026-07", to: "2026-12", series: {} },
  newbuildRef: {}, retail: {}, sources: {} };
var document = {
  getElementById: function(id){ if(!__els[id]) __els[id]=__mkEl(id); return __els[id]; },
  querySelectorAll: function(){ return []; }, addEventListener: function(){}
};
var window = { initialData: null, scrollTo: function(){}, addEventListener: function(){} };
var localStorage = { getItem: function(){ return null; }, setItem: function(){} };
function URLSearchParams(o){ this._o=o||{}; this.toString=function(){
  return Object.keys(this._o).map(function(k){ return encodeURIComponent(k)+"="+encodeURIComponent(this._o[k]); }, this).join("&"); }; }
function fetch(url){ __fetchCalls.push(String(url));
  var body = __responses.length ? __responses.shift() : __defaultBody;
  return Promise.resolve({ json: function(){ return Promise.resolve(body); } }); }
function setTimeout(){} function clearTimeout(){}
"""
    init = {"as_of": "2026-12-30", "total": 100, "sources": {"내_매물": 10},
            "molit": {"available": True, "count": 40, "from": "2026-07", "to": "2026-12", "series": {}},
            "newbuildRef": {}, "retail": {}, "dongs": ["송파 전체", "석촌동", "삼전동"]}
    ctx = quickjs.Context()

    def drain():
        while ctx.execute_pending_job():
            pass

    ctx.eval(prelude + "\nwindow.initialData = " + json.dumps(init, ensure_ascii=False) + ";")
    ctx.eval(main)
    drain()

    calls = json.loads(ctx.eval("JSON.stringify(__fetchCalls)"))
    check(len(calls) == 1 and "/api/calc/sise?" in calls[0] and "trade=%EB%A7%A4%EB%A7%A4" in calls[0],
          "첫 화면은 기본 조건(매매·실거래가)으로 한 번 부른다")
    check(ctx.eval("S.basis") == "deal" and ctx.eval("siseDirty") is False,
          "첫 화면은 실거래가 기준 · 변경 없음")
    check("조회 조건:" in ctx.eval("document.getElementById('searchHint').textContent"),
          "기본은 조회된 조건 요약을 보여 준다")

    # 거래 구분을 월세로 → 국토부 실거래가에서 매물 호가로 자동 전환, 아직 부르지 않는다
    ctx.eval("onFilterChange('trade', '월세');")
    check(ctx.eval("S.trade") == "월세" and ctx.eval("S.basis") == "listing",
          "월세를 고르면 국토부 실거래가 → 매물 호가로 자동 전환")
    check(ctx.eval("siseDirty") is True, "'변경됨' 표시")
    hint = ctx.eval("document.getElementById('searchHint').textContent")
    check(hint == "변경된 조건이 있습니다 — [조회]를 눌러 주세요", f"안내 문구 (실제 {hint!r})")
    check(ctx.eval("document.getElementById('searchHint').classList.contains('dirty')") is True
          and ctx.eval("document.getElementById('btnSearch').classList.contains('dirty')") is True,
          "안내·버튼에 dirty 표시")
    check(ctx.eval("document.getElementById('dealFilters').style.display") == "none"
          and ctx.eval("document.getElementById('listingFilters').style.display") == "block",
          "매물 호가 필터(방향·층)가 보인다")
    check(ctx.eval("document.getElementById('landFilterWrap').style.display") == "none"
          and ctx.eval("document.getElementById('landTradeNote').style.display") == "block",
          "전세·월세에서는 대지권면적 평수대를 숨기고 안내를 띄운다")
    check(ctx.eval("document.getElementById('basisDealSub').textContent") == "매매만 제공(전월세 없음)",
          "실거래가 버튼 아래 '매매만 제공'")
    check(len(json.loads(ctx.eval("JSON.stringify(__fetchCalls)"))) == 1,
          "거래 구분을 바꾸는 것만으로는 집계하지 않는다")

    # 동·평수도 바꾸고 [조회] → 월세 조건으로 한 번만 부른다
    ctx.eval("onFilterChange('dong', '석촌동'); onFilterChange('py', 'py10');")
    check(len(json.loads(ctx.eval("JSON.stringify(__fetchCalls)"))) == 1, "동·평수를 골라도 아직 안 부른다")
    ctx.eval("__responses.push(" + json.dumps({
        "ok": True, "deal": {"n": 0, "state": "no_trade", "items": [],
                              "note": "국토부 실거래 자료는 매매만 있습니다. 전세·월세는 매물 호가 탭에서 보세요."},
        "listing": {"n": 3, "per_py": 9.5, "amount": 600, "with_dir": 3,
                    "items": [{"kind": "월세", "price": "500/60", "dong": "석촌동", "type": "빌라·다세대",
                               "py": 8.0, "fl": "2층", "dir": "남향", "mine": True, "desc": "", "addr": "석촌동 1"}]},
        "molit": {"available": True, "count": 40, "from": "2026-07", "to": "2026-12", "series": {}},
        "newbuildRef": {}, "retail": {}, "sources": {}}, ensure_ascii=False) + ");")
    ctx.eval("runSearch();")
    calls = json.loads(ctx.eval("JSON.stringify(__fetchCalls)"))
    check(len(calls) == 2, "[조회]를 누르면 한 번 부른다")
    check("trade=%EC%9B%94%EC%84%B8" in calls[-1] and "dong=%EC%84%9D%EC%B4%8C%EB%8F%99" in calls[-1]
          and "py=py10" in calls[-1] and "type=%EB%B9%8C%EB%9D%BC%C2%B7%EB%8B%A4%EC%84%B8%EB%8C%80" in calls[-1],
          "고른 조건(석촌동·빌라·다세대·월세·5~10평)이 그대로 실려 나간다")
    drain()
    check(ctx.eval("siseDirty") is False, "집계 뒤에는 '변경됨'이 사라진다")
    check(ctx.eval("document.getElementById('sCount').textContent") == "3건", "표본 수 3건")
    hint = ctx.eval("document.getElementById('searchHint').textContent")
    check(hint.startswith("조회 조건: 석촌동 · 빌라·다세대 · 월세 · 5~10평"), f"조회 조건 요약 (실제 {hint!r})")

    # 실거래가 기준으로 돌아가서 전·월세를 조회하면 — 경고 안에 매물 호가로 넘어가는 버튼
    ctx.eval("__responses.push(" + json.dumps({
        "ok": True, "deal": {"n": 0, "state": "no_trade", "items": [],
                              "note": "국토부 실거래 자료는 매매만 있습니다. 전세·월세는 매물 호가 탭에서 보세요."},
        "listing": {"n": 0, "items": []},
        "molit": {"available": True, "count": 40, "from": "2026-07", "to": "2026-12", "series": {}},
        "newbuildRef": {}, "retail": {}, "sources": {}}, ensure_ascii=False) + ");")
    ctx.eval("setBasis('deal');")
    drain()
    warn = ctx.eval("document.getElementById('dealWarn').innerHTML")
    check("warnbox-act" in warn and "매물 호가에서 전·월세 보기" in warn
          and "setBasis('listing')" in warn,
          "전세·월세 실거래가 조회 → 안내 안에 '매물 호가에서 전·월세 보기' 버튼")
    check("국토부 실거래 자료는 매매만 있습니다" in warn, "이유를 함께 보여 준다")
    check(ctx.eval("document.getElementById('dealFilters').style.display") == "block"
          and ctx.eval("document.getElementById('landFilterWrap').style.display") == "none",
          "실거래가로 돌아가도 월세일 때는 대지권면적 칸을 숨긴다")
    check(ctx.eval("S.basis") == "deal", "수동으로 실거래가 보기도 그대로 된다")

    # 매매로 되돌리면 대지권면적 칸이 다시 보인다
    ctx.eval("onFilterChange('trade', '매매'); applyBasisUi();")
    check(ctx.eval("document.getElementById('landFilterWrap').style.display") == "block"
          and ctx.eval("document.getElementById('landTradeNote').style.display") == "none",
          "매매로 돌아오면 대지권면적 평수대가 다시 보인다")
    check(ctx.eval("document.getElementById('basisDealSub').textContent") == "신고된 실제 거래",
          "실거래가 버튼 아래 글이 제자리로")


def test_js_syntax():
    print("[5] 인라인 스크립트 문법")
    try:
        import esprima
    except ImportError:
        print("  (esprima 없음 — 건너뜀)")
        return
    html = open(TPL, encoding="utf-8").read()
    main = re.findall(r"<script>(.*?)</script>", html, re.S)[-1]
    tree = esprima.parseScript(main)
    names = set()
    for node in tree.body:
        if node.type == "FunctionDeclaration" and node.id:
            names.add(node.id.name)
    for fn in ("onFilterChange", "runSearch", "markDirty", "updateSearchBar", "applyBasisUi",
               "setBasis", "loadSise", "chips", "renderChips"):
        check(fn in names, f"함수 {fn} 정의")
    check(len(main) > 40000, "스크립트 전체를 빠짐없이 읽었다")


def test_backend_notes(c):
    print("[6] 서버 — 전세·월세 실거래가 자리는 이유와 함께 비어 있다")
    snap = {"at": 0, "as_of": "", "months": [], "from": "2026-07", "to": "2026-12",
            "series": {"RH": {"label": "연립·다세대 매매", "state": "ok", "n": 5, "note": ""}},
            "deals": [{"t": "RH", "d": "석촌동", "jn": "157-4", "nm": "대명", "a": 50000, "py": 18.1,
                       "lpy": 3.8, "fl": "3", "yr": 2024, "dt": "2026-11-05", "gb": "중개거래"}]}
    old_get = leaders.molit_snapshot
    leaders.molit_snapshot = lambda wait=0.0: snap
    try:
        j = (c.get("/api/calc/sise?dong=석촌동&type=빌라·다세대&trade=월세&py=py10", headers=PIN).get_json() or {})
        D = j.get("deal") or {}
        check(D.get("n") == 0 and D.get("state") == "no_trade", "월세 실거래 자리는 비어 있다(no_trade)")
        check("매매만" in (D.get("note") or "") and "매물 호가" in (D.get("note") or ""),
              f"이유와 안내 (실제 {D.get('note')!r})")
        j = (c.get("/api/calc/sise?dong=석촌동&type=빌라·다세대&trade=전세&py=py10", headers=PIN).get_json() or {})
        check((j.get("deal") or {}).get("state") == "no_trade", "전세도 같은 안내")
        j = (c.get("/api/calc/sise?dong=석촌동&type=빌라·다세대&trade=매매", headers=PIN).get_json() or {})
        check((j.get("deal") or {}).get("n") == 1, "매매는 그대로 집계된다")
    finally:
        leaders.molit_snapshot = old_get


def main():
    c = leaders.app.test_client()
    login(c)
    test_parcel(c)
    test_html()
    test_js_behavior()
    test_js_syntax()
    test_backend_notes(c)
    print("\n모두 통과")


if __name__ == "__main__":
    main()
