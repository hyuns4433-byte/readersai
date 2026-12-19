"""🗺️ 임장지도 화면 스크립트 시험 — quickjs 로 map.html 인라인 JS 의 핵심 함수를 돌려 본다.

확인하는 것
  [1] 층 구분(1층·2층·3층 이상·지하·통건물)과 색
  [2] 필터 경계값(보증금≤·월세≤·평수 최소~최대·유형·거래·동·부동산·검색어·단독·내 매물)
  [3] 핀 배지 글자(경쟁 [동 층] 금액 (평) · 내 매물 [내매물] 동 번지 (층·평))
  [4] 팝업 글 helper(금액·관리비·주소·네이버 검색 주소)
  [5] 같은 좌표 묶기(여러 건 +N, 내 매물 먼저)

quickjs 가 없으면 건너뛴다. 실행: python3 tests/test_map_js.py
"""

import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.dirname(HERE)


def check(cond, msg):
    if not cond:
        print(f"  ✗ {msg}")
        raise SystemExit(1)
    print(f"  ✓ {msg}")


def load_script():
    html = open(os.path.join(APP_DIR, "templates", "map.html"), encoding="utf-8").read()
    m = re.search(r"<script>\s*(.*?)\s*</script>", html, re.S)
    js = m.group(1)
    tail = "  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);\n  else init();\n})();"
    check(tail in js, "스크립트 끝(init 호출)을 찾았다")
    export = (
        "  globalThis.__map = { floorInfo: floorInfo, catClass: catClass, matches: matches,"
        " prepCommon: prepCommon, buildGroups: buildGroups, badgeHtml: badgeHtml,"
        " compBadgeText: compBadgeText, mineBadgeText: mineBadgeText, priceLine: priceLine,"
        " mgmtText: mgmtText, amt: amt, addrLabel: addrLabel, naverSearchAddr: naverSearchAddr,"
        " mineBunji: mineBunji, dongShort: dongShort, itemCardHtml: itemCardHtml,"
        " popupHtml: popupHtml, S: S, prepCommon: prepCommon };\n"
    )
    return js.replace(tail, export + "})();")


def main():
    try:
        import quickjs
    except ImportError:
        print("quickjs 없음 — 건너뜀")
        return
    js = load_script()
    prelude = (
        "var document = { readyState: 'loading', addEventListener: function(){} };\n"
        "var window = { innerWidth: 1000 };\n"
        "var L = { divIcon: function(o){ return o; }, latLngBounds: function(a){ return a; } };\n"
    )
    ctx = quickjs.Context()
    ctx.eval(prelude + js)
    M = ctx.eval("JSON.stringify(Object.keys(globalThis.__map))")
    keys = set(json.loads(M))
    check("floorInfo" in keys and "matches" in keys, "시험용 함수 노출")

    def E(expr):
        v = ctx.eval("JSON.stringify(" + expr + ")")
        return json.loads(v)

    print("[1] 층 구분")
    check(E("__map.floorInfo('1/5', '상가')") == {"cat": "1F", "label": "1층"}, "1/5 → 1층")
    check(E("__map.floorInfo('2/5', '상가')")["cat"] == "2F", "2/5 → 2층")
    fi = E("__map.floorInfo('10/15', '사무실')")
    check(fi["cat"] == "3F" and fi["label"] == "10층", "10/15 → 3층 이상·10층")
    fi = E("__map.floorInfo('B1/5', '상가')")
    check(fi["cat"] == "B1" and fi["label"] == "B1", "B1/5 → 지하")
    check(E("__map.floorInfo('B2/6', '상가')")["cat"] == "B1", "B2 → 지하")
    fi = E("__map.floorInfo('전체층/3', '상가')")
    check(fi["cat"] == "WHOLE" and fi["label"] == "전체", "전체층 → 통건물")
    fi = E("__map.floorInfo('4/B1', '건물')")
    check(fi["cat"] == "WHOLE" and fi["label"] == "4층", "유형 건물 → 통건물·4층")
    check(E("__map.floorInfo('', '상가')")["cat"] == "", "빈 층 → 분류 없음")
    check(E("__map.catClass('1F')") == "bg-1f" and E("__map.catClass('B1')") == "bg-b1"
          and E("__map.catClass('2F')") == "bg-2f" and E("__map.catClass('3F')") == "bg-3f"
          and E("__map.catClass('WHOLE')") == "bg-whole",
          "층별 색(초록·보라·파랑·남색·주황)")

    # 시험용 매물 준비 (서버가 주는 배열 그대로)
    comp_cols = ["n", "r", "d", "a", "la", "ln", "t", "tr", "p", "dp", "rt", "py",
                 "f", "el", "so", "sn", "s"]
    mine_cols = ["id", "n", "name", "a", "d", "la", "ln", "t", "tr", "p", "dp", "rt", "py",
                 "f", "el", "r", "sn", "s"]
    comp_rows = [
        ["1000001", "가나공인중개사", "석촌동", "석촌동 272-6", 37.50586, 127.09891, "상가", "월세",
         "3,000/200", 3000, 200, 18.0, "1/5", "있음", "", 3, "대로변 1층 상가"],
        ["1000002", "다라공인중개사", "석촌동", "석촌동 272-6", 37.50586, 127.09891, "상가", "월세",
         "2억 5,000/1,450", 25000, 1450, 40.0, "2/5", "", "1", 2, ""],
        ["1000003", "마바공인중개사", "송파동", "송파동 84-5", 37.50546, 127.10835, "건물", "매매",
         "7억", 70000, 0, 100.0, "4/B1", "", "1", 1, "통건물"],
        ["1000004", "사아공인중개사", "잠실동", "백제고분로 114", 37.512, 127.085, "사무실", "월세",
         "1,000/100", 1000, 100, 15.0, "3/9", "", "", 4, "관리비 15만"],
        ["1000005", "카타공인중개사", "방이동", "방이동 1-1", 37.51, 127.11, "사무실", "월세",
         "500/50", 500, 50, 8.2, "B1/5", "", "3", 2, ""],
    ]
    mine_rows = [
        [43, "2667402500", "석촌 1층 상가", "서울 송파구 석촌동 272-6", "석촌동", 37.50586, 127.09891,
         "상가", "월세", "3,000/200", 3000, 200, 18.0, "1/5", "있음", "리더스부동산", 3, ""],
        [44, "2667402501", "송파 건물", "서울 송파구 송파동 57-3", "송파동", 37.50546, 127.10835,
         "건물", "매매", "78억 4,000", 784000, 0, 289.1, "4/B1", "", "리더스부동산", 1, ""],
        [45, "", "도로명 매물", "서울 송파구 송파대로 391", "석촌동", 37.504, 127.105,
         "상가", "월세", "1,000/80", 1000, 80, 111.9, "2/4", "", "리더스부동산", 1, ""],
    ]
    ctx.eval("var DATA = { compCols: " + json.dumps(comp_cols) + ", mineCols: " + json.dumps(mine_cols) + " };")
    ctx.eval(
        "globalThis.__prep = function(arr, kind, cols){ var o = { kind: kind }; for (var i=0;i<cols.length;i++) o[cols[i]] = arr[i];"
        " if (kind === 'm') o.id = 'm:' + o.id; else o.id = 'c:' + (o.n || (o.la + ',' + o.ln)); return __map.prepCommon(o); };"
    )
    ctx.eval(
        "globalThis.C = " + json.dumps(comp_rows, ensure_ascii=False) + ".map(function(a){ return __prep(a, 'c', DATA.compCols); });"
        "globalThis.MI = " + json.dumps(mine_rows, ensure_ascii=False) + ".map(function(a){ return __prep(a, 'm', DATA.mineCols); });"
        "globalThis.ALLX = C.concat(MI);"
    )

    def reset_S():
        ctx.eval("Object.assign(__map.S, { q:'', maxDep:0, maxRent:0, showMine:true, solo:false,"
                 " floor:'', dong:'', type:'', trade:'', minPy:0, maxPy:0, realtor:'', realtorKw:'' });")

    print("[2] 필터")
    reset_S()
    check(int(ctx.eval("ALLX.filter(function(x){return __map.matches(x,'','');}).length")) == 8,
          "전체 8건(경쟁 5 + 내 매물 3)")
    ctx.eval("__map.S.showMine = false")
    check(int(ctx.eval("ALLX.filter(function(x){return __map.matches(x,'','');}).length")) == 5,
          "내 매물 토글 끄면 경쟁 5건")
    reset_S()
    ctx.eval("__map.S.solo = true")
    check(int(ctx.eval("ALLX.filter(function(x){return __map.matches(x,'','');}).length")) == 6,
          "✨ 단독만 → 경쟁 3건(단독) + 내 매물 3건 = 6건")
    reset_S()
    ctx.eval("__map.S.solo = true; __map.S.showMine = false")
    check(int(ctx.eval("ALLX.filter(function(x){return __map.matches(x,'','');}).length")) == 3,
          "✨ 단독만 + 내 매물 끄기 → 경쟁 단독 3건")
    reset_S()
    ctx.eval("__map.S.floor = '1F'")
    check(E("ALLX.filter(function(x){return __map.matches(x,'','');}).map(function(x){return x.id;})")
          == ["c:1000001", "m:43"], "🟢 1층만 → 석촌 272-6 경쟁·내 매물 2건")
    reset_S()
    ctx.eval("__map.S.floor = 'WHOLE'")
    check(len(E("ALLX.filter(function(x){return __map.matches(x,'','');}).map(function(x){return x.id;})")) == 2,
          "🟠 통건물 → 건물 2건(경쟁·내 매물)")
    reset_S()
    ctx.eval("__map.S.floor = 'B1'")
    check(len(E("ALLX.filter(function(x){return __map.matches(x,'','');}).map(function(x){return x.id;})")) == 1,
          "🟣 지하 → 1건")
    reset_S()
    ctx.eval("__map.S.maxDep = 3000")
    got = E("ALLX.filter(function(x){return __map.matches(x,'','');}).map(function(x){return x.n;})")
    check("1000001" in got and "1000002" not in got and "2667402500" in got,
          f"보증금≤3000 → 3000 포함·25000 제외 ({got})")
    reset_S()
    ctx.eval("__map.S.maxRent = 200")
    got = E("ALLX.filter(function(x){return __map.matches(x,'','');}).map(function(x){return x.n;})")
    check("1000001" in got and "1000003" not in got and "2667402501" not in got,
          "월세≤200 → 월세 200 포함·매매 제외")
    reset_S()
    ctx.eval("__map.S.minPy = 15; __map.S.maxPy = 20")
    got = E("ALLX.filter(function(x){return __map.matches(x,'','');}).map(function(x){return x.n;})")
    check(got == ["1000001", "1000004", "2667402500"], f"전용 15~20평 경계 포함 ({got})")
    reset_S()
    ctx.eval("__map.S.type = '사무실'")
    check(len(E("ALLX.filter(function(x){return __map.matches(x,'','');})")) == 2, "유형 사무실 → 2건")
    reset_S()
    ctx.eval("__map.S.trade = '매매'")
    check(len(E("ALLX.filter(function(x){return __map.matches(x,'','');})")) == 2, "거래 매매 → 2건")
    reset_S()
    ctx.eval("__map.S.dong = '석촌동'")
    check(len(E("ALLX.filter(function(x){return __map.matches(x,'','');})")) == 4, "동 석촌동 → 4건")
    reset_S()
    ctx.eval("__map.S.realtor = '가나공인중개사'")
    check(E("ALLX.filter(function(x){return __map.matches(x,'','');}).map(function(x){return x.n;})") == ["1000001"],
          "부동산 선택 → 1건")
    reset_S()
    ctx.eval("__map.S.realtorKw = '공인'")
    check(int(ctx.eval("ALLX.filter(function(x){return __map.matches(x,'','');}).length")) == 5,
          "부동산 검색 '공인' → 경쟁 5건(내 매물은 리더스부동산)")
    reset_S()
    ctx.eval("__map.S.q = '석촌동272-6'")
    check(int(ctx.eval("ALLX.filter(function(x){return __map.matches(x,'석촌동272-6','석촌동272-6');}).length")) == 3,
          "검색 '석촌동272-6'(띄어쓰기 없이) → 3건")
    reset_S()
    ctx.eval("__map.S.q = '로 114'")
    check(int(ctx.eval("ALLX.filter(function(x){return __map.matches(x,'로 114','로114');}).length")) == 1,
          "검색 '로 114' → 도로명 1건")
    reset_S()
    ctx.eval("__map.S.q = '2667402500'")
    check(int(ctx.eval("ALLX.filter(function(x){return __map.matches(x,'2667402500','2667402500');}).length")) == 1,
          "검색 매물번호 → 1건")
    reset_S()
    ctx.eval("__map.S.q = '대로변'")
    check(int(ctx.eval("ALLX.filter(function(x){return __map.matches(x,'대로변','대로변');}).length")) == 1,
          "검색 키워드(메모 '대로변') → 1건")

    print("[3] 핀 배지")
    check(E("__map.compBadgeText(C[0])") == "[석촌 1층] 3,000/200 (18평)",
          f"경쟁 배지 → {E('__map.compBadgeText(C[0])')}")
    check(E("__map.compBadgeText(C[2])") == "[송파 4층] 7억 (100평)",
          f"통건물 경쟁 배지 → {E('__map.compBadgeText(C[2])')}")
    check(E("__map.mineBadgeText(MI[0])") == "[내매물] 석촌 272-6 (1층·18평)",
          f"내 매물 배지 → {E('__map.mineBadgeText(MI[0])')}")
    check(E("__map.mineBadgeText(MI[2])").startswith("[내매물] 석촌 송파대로 391 (2층·111.9평)"),
          f"도로명 내 매물 배지 → {E('__map.mineBadgeText(MI[2])')}")
    bh = ctx.eval("__map.badgeHtml(C[0])")
    check("pin-badge bg-1f" in bh and "pin-outer" not in bh, "경쟁 배지 색 클래스 bg-1f")
    check("bg-mine" in ctx.eval("__map.badgeHtml(MI[0])"), "내 매물 배지 색 클래스 bg-mine")
    check("&lt;i&gt;" in ctx.eval("__map.badgeHtml(__prep(['1','x','<i>동</i>','주소',37.5,127.1,'상가','월세','1,000/<100',1000,100,10,'1/5','','',1,''], 'c', DATA.compCols))"),
          "배지 글자 HTML 이스케이프")

    print("[4] 팝업 글 helper")
    check(E("__map.priceLine(C[0])") == "보증금 3,000만 / 월세 200만", f"금액 → {E('__map.priceLine(C[0])')}")
    check(E("__map.priceLine(C[1])") == "보증금 2억 5,000 / 월세 1,450만", f"억 월세 → {E('__map.priceLine(C[1])')}")
    check(E("__map.priceLine(C[2])") == "매매 7억", f"매매 → {E('__map.priceLine(C[2])')}")
    check(E("__map.mgmtText('관리비 15만')") == "관리비 15만", "관리비 15만")
    check(E("__map.mgmtText('관리비포함')") == "관리비 포함", "관리비 포함")
    check(E("__map.mgmtText('아무말')") == "", "관리비 없음")
    check(E("__map.addrLabel(C[3])") == "잠실동 백제고분로 114", f"도로명 주소에 동 붙임 → {E('__map.addrLabel(C[3])')}")
    check(E("__map.addrLabel(MI[0])") == "석촌동 272-6", f"서울 송파구 뗀 주소 → {E('__map.addrLabel(MI[0])')}")
    check(E("__map.naverSearchAddr(C[0])") == "서울 송파구 석촌동 272-6", f"네이버 검색 주소 → {E('__map.naverSearchAddr(C[0])')}")
    check(E("__map.naverSearchAddr(C[3])") == "서울 송파구 잠실동 백제고분로 114", f"도로명 검색 주소 → {E('__map.naverSearchAddr(C[3])')}")
    c_il = ctx.eval("(function(){ var o = __prep(['9','x','석촌동','석촌동 일대 (37.5, 127.1)',37.5,127.1,'상가','월세','1,000/100',1000,100,10,'1/5','','',1,''], 'c', DATA.compCols); return __map.naverSearchAddr(o); })()")
    check(c_il == "서울 송파구 석촌동", f"일대(좌표) 주소는 동만 → {c_il}")
    card = ctx.eval("__map.itemCardHtml(C[4])")
    check("fin.land.naver.com/articles/1000005" in card and "map.naver.com/p/search/" in card,
          "팝업 카드에 네이버 거리뷰·매물 원문 링크")
    check("같은 주소 2곳" in card and "엘베" in card and "화장실" not in card, "같은 주소 N곳·엘베 줄")
    card_m = ctx.eval("__map.itemCardHtml(MI[0])")
    check("내 매물" in card_m and "2667402500" in card_m and "리더스부동산" in card_m, "내 매물 팝업 카드")

    print("[5] 같은 좌표 묶기")
    ctx.eval("globalThis.G = __map.buildGroups(ALLX);")
    check(int(ctx.eval("G.length")) == 5, f"8건 → 같은 좌표(272-6 경쟁2+내1, 57-3 경쟁1+내1) 묶어 5개 핀 ({int(ctx.eval('G.length'))})")
    g0 = E("G.filter(function(g){ return g.ckey === '37.50586,127.09891'; })[0].items.map(function(x){return x.id;})")
    check(g0 == ["m:43", "c:1000001", "c:1000002"], f"팝업 순서: 내 매물 먼저 → {g0}")
    extra = int(ctx.eval("G.filter(function(g){ return g.ckey === '37.50586,127.09891'; })[0].extra"))
    check(extra == 2, f"같은 좌표 3건 → +2 배지 (extra={extra})")
    html = ctx.eval("__map.popupHtml(G.filter(function(g){ return g.ckey === '37.50586,127.09891'; })[0])")
    check("이 위치에 매물 <b>3건</b>" in html and html.count("popup-item") == 3, "여러 건 팝업에 3건 모두")
    check("+2" in ctx.eval("G.filter(function(g){ return g.ckey === '37.50586,127.09891'; })[0].fullBadge"),
          "핀 배지에 +2")
    check("pin-dot-n" in ctx.eval("G.filter(function(g){ return g.ckey === '37.50586,127.09891'; })[0].dotBadge"),
          "멀리 볼 때 색점 묶음 숫자 3")
    single = ctx.eval("G.filter(function(g){ return g.ckey === '37.51000,127.11000'; })[0].fullBadge")
    check("pin-more" not in single, "한 건뿐인 핀에는 +N 없음")
    check("pin-badge" in ctx.eval("G.filter(function(g){ return g.ckey === '37.50586,127.09891'; })[0].fullBadge"),
          "fullBadge = 예시 모양 금액 배지")
    check("pin-dot" in ctx.eval("G.filter(function(g){ return g.ckey === '37.50586,127.09891'; })[0].dotBadge"),
          "dotBadge = 색점")
    check("bg-mine" in ctx.eval("G.filter(function(g){ return g.ckey === '37.50400,127.10500'; })[0].dotBadge"),
          "내 매물만 있는 좌표의 색점은 회색")
    check("bg-1f" in ctx.eval("G.filter(function(g){ return g.ckey === '37.50586,127.09891'; })[0].dotBadge"),
          "1층 색점은 초록")

    print("모두 통과")


if __name__ == "__main__":
    main()
