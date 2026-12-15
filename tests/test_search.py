"""검색·필터 시험 — 내 매물 필터 순서(엘리베이터 먼저, 검색창 맨 뒤)와
검색 2칸(왼쪽 주소·물건명 / 오른쪽 금액)의 분리 동작을 확인한다.

`templates/index.html` 안의 `/* SEARCH-CORE-BEGIN */ … /* SEARCH-CORE-END */` 블록을
그대로 떼어 내 JS 엔진(quickjs)으로 돌리므로, 화면 코드와 시험 코드가 갈라지지 않는다.

- 왼쪽 칸 `sMatchText(q, desc)`  : 글자·주소 번지·매물번호만. 금액(±20%)은 아예 안 본다.
- 오른쪽 칸 `sMatchPrice(pq, price)`: 금액만. 주소·글자는 안 본다.
- 둘 다 적으면 둘 다 맞아야 보인다(AND).

실행: python3 tests/test_search.py   (pytest 로도 돌아간다)
"""

import json
import os
import re
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.dirname(HERE)
INDEX = os.path.join(APP_DIR, "templates", "index.html")

BEGIN = "/* SEARCH-CORE-BEGIN */"
END = "/* SEARCH-CORE-END */"


def read_index():
    with open(INDEX, encoding="utf-8") as f:
        return f.read()


def search_core():
    html = read_index()
    s = html.index(BEGIN) + len(BEGIN)
    e = html.index(END)
    return html[s:e]


def section(html, view_id, next_id=None):
    start = html.index('id="%s"' % view_id)
    start = html.rindex("<section", 0, start)
    if next_id:
        end = html.index('id="%s"' % next_id)
        end = html.rindex("<section", 0, end)
    else:
        end = html.index("</section>", start)
    return html[start:end]


def function_body(html, name, size=4000):
    start = html.index(name)
    return html[start:start + size]


class SearchBoxLayoutTest(unittest.TestCase):
    def test_my_listings_filters_start_with_elevator_end_with_search_pair(self):
        view = section(read_index(), "viewBoard", "viewRivals")
        ids = re.findall(r'id="(fElev|fDong|fType|fTrade|fFloor|fPy|qPrice|q)"', view)
        self.assertEqual(ids, ["fElev", "fDong", "fType", "fTrade", "fFloor", "fPy", "q", "qPrice"])
        # 두 칸은 한 묶음(.search-pair) 안에 나란히 있다
        pair = view.index('class="search-pair"')
        self.assertLess(pair, view.index('id="q"'))
        self.assertLess(view.index('id="q"'), view.index('id="qPrice"'))

    def test_rivals_and_housing_have_two_search_boxes(self):
        html = read_index()
        rivals = section(html, "viewRivals", "viewHousing")
        self.assertLess(rivals.index('id="cq"'), rivals.index('id="cqPrice"'))
        self.assertLess(rivals.index('id="cqPrice"'), rivals.index('id="cRealtor"'))
        self.assertLess(rivals.index('id="cqPrice"'), rivals.index('id="cDate"'))
        self.assertIn('class="search-pair"', rivals)
        housing = section(html, "viewHousing")
        self.assertLess(housing.index('id="hq"'), housing.index('id="hqPrice"'))
        self.assertLess(housing.index('id="hqPrice"'), housing.index('id="hType"'))
        self.assertIn('class="search-pair"', housing)

    def test_search_pair_css_exists(self):
        html = read_index()
        self.assertRegex(html, r"\.search-pair\{display:grid")
        self.assertIn(".filters .search-pair{grid-column:1 / -1}", html)
        self.assertIn(".cfilters .search-pair{grid-column:1 / -1}", html)

    def test_every_search_box_uses_split_helper(self):
        html = read_index()
        for name in ("function visibleListings", "function filteredComps", "function filteredHousing"):
            body = function_body(html, name)
            self.assertIn("sMatchText(q, d)", body, name)
            self.assertIn("sMatchPrice(pq, d.pn)", body, name)
            self.assertNotIn("sMatch(q, sDesc(", body, name)
            self.assertNotIn("hay.indexOf(q)", body, name)
        # 옛 통짜 함수(금액·주소를 한꺼번에 보던 sMatch/sHit)는 남아 있지 않다
        core = search_core()
        self.assertNotIn("function sMatch(", core)
        self.assertNotIn("function sHit(", core)

    def test_reset_clears_price_box_too(self):
        html = read_index()
        self.assertIn('$("cqPrice").value = ""', function_body(html, "function resetCompFilters", 1500))
        self.assertIn("f.qPrice", function_body(html, "function anyCompFilter", 400))
        self.assertIn("f.qPrice", function_body(html, "function hHasFilter", 300))
        self.assertIn('$("hqPrice").value = ""', html)

    def test_price_state_is_saved_only_for_my_listings(self):
        html = read_index()
        # 내 매물은 이 기기에 검색어를 남긴다(기존 규칙)
        self.assertIn("qPrice: state.qPrice", function_body(html, "function savePrefs", 500))
        self.assertIn('state.qPrice = p.qPrice', function_body(html, "function loadPrefs", 900))
        # 경쟁 매물은 검색어를 저장·복원하지 않는다 — 새로 열면 전체가 보여야 한다
        self.assertNotIn("qPrice:", function_body(html, "function savePrefsC", 700))
        self.assertIn('CV.f.qPrice = ""', function_body(html, "function loadPrefsC", 1400))


# ── 검색 도우미 ──────────────────────────────────────────────────────────────

def _quickjs():
    import quickjs  # noqa: F401  (없으면 시험을 건너뛴다)
    return quickjs.Context()


LISTING = {
    "text": ["석촌동 272-6 1층 상가", "역세권 코너", "석촌동", "상가", "월세", "리더스"],
    "addr": ["서울 송파구 석촌동 272-6"],
    "article": ["2664323309", "https://new.land.naver.com/offices?articleNo=2664323309"],
    "price": "2억2,000/35",
}
BUNJI = {
    "text": ["방이동 100-3 사무실", "방이동", "사무실", "월세"],
    "addr": ["서울 송파구 방이동 100-3"],
    "article": ["2665992255"],
    "price": "500/65",
}
SALE = {
    "text": ["잠실동 13-6 건물", "잠실동", "건물", "매매"],
    "addr": ["서울 송파구 잠실동 13-6"],
    "article": ["2667177520"],
    "price": "95억",
}
HOUSE = {
    "text": ["송파동 다세대 매매", "송파동", "다세대", "매매"],
    "addr": ["서울 송파구 송파동 15-3"],
    "article": ["2668123456"],
    "price": "15억 3,000",
}

# ── 왼쪽 칸(주소·물건명·매물번호) ───────────────────────────────────────────
TEXT_CASES = [
    # (매물, 검색어, 기대)
    (LISTING, "272-6", True),
    (LISTING, "272", True),
    (LISTING, "석촌 272", True),
    (LISTING, "석촌272-6", False),          # 띄어쓰기 없이 붙인 주소는 아직 안 됨
    (LISTING, "2272", False),               # 번지는 정확히
    (LISTING, "2726", False),
    (LISTING, "2664323309", True),          # 매물번호
    (LISTING, "2664323", False),            # 매물번호는 앞자리만으로 안 걸림
    (LISTING, "석촌", True),
    (LISTING, "역세권", True),               # 메모
    (LISTING, "2억2,000", False),           # 금액은 왼쪽 칸에서 보지 않는다
    (LISTING, "2억", False),
    (LISTING, "35", False),                 # 월세 35 — 금액은 왼쪽 칸에서 안 봄
    (LISTING, "석촌 35", False),
    (BUNJI, "100", True),                   # 100-3 의 번지
    (BUNJI, "100-3", True),
    (BUNJI, "2665992255", True),
    (BUNJI, "500/65", False),               # 보증금/월세도 왼쪽 칸에서는 안 봄
    (SALE, "13-6", True),
    (SALE, "95억", False),
    (HOUSE, "15-3", True),
    (HOUSE, "다세대 매매", True),
    (HOUSE, "다세대 전세", False),
    (HOUSE, "", True),
    (HOUSE, "   ", True),
]

# ── 오른쪽 칸(금액) ─────────────────────────────────────────────────────────
PRICE_CASES = [
    (LISTING, "35", True),                  # 월세 ±20%
    (LISTING, "100", False),
    (LISTING, "2억2,000", True),
    (LISTING, "2억", True),
    (LISTING, "2.2억", True),
    (LISTING, "22000", True),               # 5자리 = 보증금/매매가
    (LISTING, "3000", False),               # 보증금 2억2,000 과 안 맞음
    (LISTING, "2억2,000/35", True),         # 보증금/월세 짝
    (LISTING, "3000/150", False),
    (LISTING, "30~40", True),               # 월세 범위
    (LISTING, "272-6", False),              # 번지 모양은 금액이 아니다
    (LISTING, "석촌", False),               # 글자는 금액 칸에서 안 봄
    (BUNJI, "65", True),
    (BUNJI, "100", False),                  # 주소 100-3 은 금액 칸에서 안 봄
    (BUNJI, "50~80", True),
    (BUNJI, "500/65", True),
    (BUNJI, "100~150", False),
    (BUNJI, "1000", False),
    (SALE, "95억", True),
    (SALE, "2억", False),
    (SALE, "1억~2억", False),
    (SALE, "90억~100억", True),
    (SALE, "950000", False),                # 6자리 = 매물번호로만 → 금액 아님
    (HOUSE, "15억", True),
    (HOUSE, "153000", False),               # 6자리 = 매물번호로만
    (HOUSE, "10억~20억", True),
    (HOUSE, "15억 3,000", False),           # 붙여 넣은 통짜 가격은 아직 안 됨(문서화)
    (HOUSE, "", True),
]

MONEY_CASES = [
    ("2억2,000", 22000),
    ("1억 5,000", 15000),
    ("2.2억", 22000),
    ("15억 3,000", 153000),
    ("59,000", 59000),
    ("95억", 950000),
    ("500", 500),
    ("5만", 5),
]

# ── 현장 사례: '석촌 229' 는 석촌동 229-9 한 건만 ───────────────────────────
S229 = {
    "text": ["프라임51 203호 다세대", "석촌동", "다세대", "매매"],
    "addr": ["서울 송파구 석촌동 229-9"],
    "article": ["2670000001"],
    "price": "2억2,000/35",
}
S157 = {
    "text": ["석촌동 상가 1층", "석촌동", "상가", "월세"],
    "addr": ["서울 송파구 석촌동 157-4"],
    "article": ["2670000002"],
    "price": "3,000/229",                   # 월세 229만 — 예전에는 '229' 로 같이 잡혔다
}
S2293 = {
    "text": ["석촌동 사무실", "석촌동", "사무실", "월세"],
    "addr": ["서울 송파구 석촌동 231-5"],
    "article": ["2670000003"],
    "price": "1,000/150",
}
SITE = [S229, S157, S2293]


class SearchHelperTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.ctx = _quickjs()
        except ImportError:
            raise unittest.SkipTest("quickjs 가 없어 JS 시험을 건너뜁니다 (pip install quickjs)")
        cls.ctx.eval(search_core())

    def run_js(self, expr):
        return json.loads(self.ctx.eval("JSON.stringify(%s)" % expr))

    def test_money_parsing(self):
        for text, want in MONEY_CASES:
            got = self.run_js("sMoney(%s)" % json.dumps(text))
            self.assertEqual(got, want, "sMoney(%r)" % text)

    def test_price_strings(self):
        self.assertEqual(self.run_js("sPriceNums('2억2,000/35')"),
                         {"dep": 22000, "mon": 35, "one": None})
        self.assertEqual(self.run_js("sPriceNums('1억 5,000/700')"),
                         {"dep": 15000, "mon": 700, "one": None})
        self.assertEqual(self.run_js("sPriceNums('95억')"),
                         {"dep": None, "mon": None, "one": 950000})
        self.assertEqual(self.run_js("sPriceNums('')"), None)

    def test_token_kinds(self):
        pairs = {
            "272": "num", "100": "num", "272-6": "bunji", "229-9": "bunji",
            "3000": "num", "3,000": "money", "59,000": "money",
            "2억": "money", "2억2,000": "money", "3000/150": "pair",
            "100~150": "range", "1억~2억": "range",
            "2665992255": "article", "2664323": "article",
            "석촌": "text", "석촌동": "text", "다세대": "text",
        }
        for tok, want in pairs.items():
            got = self.run_js("sKind(%s)" % json.dumps(tok))
            self.assertEqual(got, want, "sKind(%r)" % tok)

    def test_text_box_cases(self):
        payload = json.dumps(TEXT_CASES, ensure_ascii=False)
        got = self.run_js("(%s).map(function(c){ return sMatchText(c[1], sDesc(c[0])); })" % payload)
        for (item, q, want), actual in zip(TEXT_CASES, got):
            self.assertEqual(actual, want, "sMatchText(%r) on %r" % (q, item["addr"][0]))

    def test_price_box_cases(self):
        payload = json.dumps(PRICE_CASES, ensure_ascii=False)
        got = self.run_js("(%s).map(function(c){ return sMatchPrice(c[1], c[0].price); })" % payload)
        for (item, q, want), actual in zip(PRICE_CASES, got):
            self.assertEqual(actual, want, "sMatchPrice(%r) on %r" % (q, item["price"]))

    def test_price_box_accepts_parsed_numbers(self):
        """주택 탭처럼 deposit/rent 로 만든 {dep,mon,one} 도 그대로 받는다."""
        self.assertEqual(self.run_js("sMatchPrice('3000', {dep:3000, mon:150, one:null})"), True)
        self.assertEqual(self.run_js("sMatchPrice('150', {dep:3000, mon:150, one:null})"), True)
        self.assertEqual(self.run_js("sMatchPrice('500', {dep:3000, mon:150, one:null})"), False)
        self.assertEqual(self.run_js("sMatchPrice('', null)"), True)

    def test_sukchon_229_returns_only_one(self):
        """'석촌 229' → 석촌동 229-9 한 건(월세 229만 원대는 안 걸린다)."""
        payload = json.dumps(SITE, ensure_ascii=False)
        self.ctx.eval("var SITE = (%s).map(sDesc);" % payload)
        got = self.run_js(
            "(function(){var out={};['석촌 229','석촌','229','157'].forEach(function(q){"
            "out[q]=SITE.filter(function(d){return sMatchText(q,d);})"
            ".map(function(d){return d.addr[0];});});return out;})()")
        self.assertEqual(got["석촌 229"], ["서울 송파구 석촌동 229-9"])
        self.assertEqual(sorted(got["석촌"]), sorted([d["addr"][0] for d in SITE]))
        self.assertEqual(got["229"], ["서울 송파구 석촌동 229-9"])
        self.assertEqual(got["157"], ["서울 송파구 석촌동 157-4"])

    def test_both_boxes_are_and(self):
        """왼쪽 '석촌' + 오른쪽 '229' → 석촌동이면서 월세 200~270만 원대."""
        payload = json.dumps(SITE, ensure_ascii=False)
        self.ctx.eval("var SITE = (%s).map(sDesc);" % payload)
        got = self.run_js(
            "(function(){var out={};[['석촌','229'],['석촌','100'],['229','35'],['석촌','120~160']]"
            ".forEach(function(p){out[p[0]+'|'+p[1]]=SITE.filter(function(d){"
            "return sMatchText(p[0],d)&&sMatchPrice(p[1],d.pn);})"
            ".map(function(d){return d.addr[0];});});return out;})()")
        self.assertEqual(got["석촌|229"], ["서울 송파구 석촌동 157-4"])
        self.assertEqual(got["석촌|100"], [])
        self.assertEqual(got["229|35"], ["서울 송파구 석촌동 229-9"])
        self.assertEqual(got["석촌|120~160"], ["서울 송파구 석촌동 231-5"])

    def test_real_seed_addresses(self):
        """실제 시드 주소로 번지·매물번호·금액 검색이 따로 동작하는지."""
        seed_path = os.path.join(APP_DIR, "seed_data.json")
        with open(seed_path, encoding="utf-8") as f:
            seed = json.load(f)
        comps = seed["competitors"]["items"]
        payload = json.dumps([
            {"text": [c.get("r"), c.get("s"), c.get("d"), c.get("t"), c.get("b"),
                      c.get("tr"), c.get("u")],
             "addr": [c.get("a")], "article": [c.get("n"), c.get("u")],
             "price": c.get("p")}
            for c in comps
        ], ensure_ascii=False)
        self.ctx.eval("var COMPS = (%s).map(sDesc);" % payload)
        hits = self.run_js(
            "(function(){var out={};['242-9','130억','2667177520'].forEach(function(q){"
            "out['t:'+q]=COMPS.filter(function(c){return sMatchText(q,c);}).length;"
            "out['p:'+q]=COMPS.filter(function(c){return sMatchPrice(q,c.pn);}).length;});"
            "return out;})()")
        # 번지 형태는 그 주소가 실제로 있는 매물만 (시드에 있으면 1건 이상)
        self.assertGreaterEqual(hits["t:242-9"], 1)
        self.assertLessEqual(hits["t:242-9"], len(comps))
        # 매물번호는 정확히 1건, 금액 칸에서는 매물번호로 보지 않는다
        self.assertEqual(hits["t:2667177520"], 1)
        self.assertEqual(hits["p:2667177520"], 0)
        # 번지 숫자는 금액 칸에서 보지 않는다
        self.assertEqual(hits["p:242-9"], 0)
        # 금액은 오른쪽 칸에서만 — 왼쪽 칸은 '130억' 글자를 가진 매물이 없다
        self.assertEqual(hits["t:130억"], 0)
        self.assertGreaterEqual(hits["p:130억"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
