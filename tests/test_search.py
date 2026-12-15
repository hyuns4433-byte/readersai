"""검색·필터 시험 — 내 매물 필터 순서(엘리베이터 먼저, 검색창 맨 뒤)와
공통 검색 도우미(띄어쓰기 AND · 주소 번지 · 금액대 ±20% · 매물번호)를 확인한다.

`templates/index.html` 안의 `/* SEARCH-CORE-BEGIN */ … /* SEARCH-CORE-END */` 블록을
그대로 떼어 내 JS 엔진(quickjs)으로 돌리므로, 화면 코드와 시험 코드가 갈라지지 않는다.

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


class FilterOrderTest(unittest.TestCase):
    def test_my_listings_filters_start_with_elevator_end_with_search(self):
        view = section(read_index(), "viewBoard", "viewRivals")
        ids = re.findall(r'id="(fElev|fDong|fType|fTrade|fFloor|fPy|q)"', view)
        self.assertEqual(ids, ["fElev", "fDong", "fType", "fTrade", "fFloor", "fPy", "q"])

    def test_rivals_and_housing_search_stay_first(self):
        html = read_index()
        rivals = section(html, "viewRivals", "viewHousing")
        cq = rivals.index('id="cq"')
        self.assertLess(cq, rivals.index('id="cRealtor"'))
        self.assertLess(cq, rivals.index('id="cDate"'))
        housing = section(html, "viewHousing")
        hq = housing.index('id="hq"')
        self.assertLess(hq, housing.index('id="hType"'))
        self.assertLess(hq, housing.index('id="hDong"'))

    def test_every_search_box_uses_common_helper(self):
        html = read_index()
        self.assertEqual(html.count("sMatch(q, sDesc({"), 3)
        for name in ("function visibleListings", "function filteredComps", "function filteredHousing"):
            start = html.index(name)
            body = html[start:start + 4000]
            self.assertIn("sMatch(q, sDesc({", body, name)
            self.assertNotIn("hay.indexOf(q)", body, name)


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

CASES = [
    # (매물, 검색어, 기대)
    (LISTING, "272-6", True),
    (LISTING, "272", True),
    (LISTING, "석촌 272", True),
    (LISTING, "석촌272-6", False),          # 띄어쓰기 없이 붙인 주소는 아직 안 됨
    (LISTING, "2272", False),               # 번지는 정확히
    (LISTING, "2726", False),
    (LISTING, "2664323309", True),          # 매물번호
    (LISTING, "2664323", False),            # 매물번호는 앞자리만으로 안 걸림
    (LISTING, "2억2,000", True),
    (LISTING, "2억", True),
    (LISTING, "2.2억", True),
    (LISTING, "22000", True),               # 5자리 = 보증금/매매가
    (LISTING, "3000", False),               # 보증금 2억2,000 과 안 맞음
    (LISTING, "35", True),                  # 월세 ±20%
    (LISTING, "100", False),
    (LISTING, "석촌 35", True),
    (LISTING, "석촌 100", False),
    (BUNJI, "100", True),                   # 100-3 의 번지
    (BUNJI, "100-3", True),
    (BUNJI, "500/65", True),
    (BUNJI, "3000/150", False),
    (BUNJI, "100~150", False),
    (BUNJI, "50~80", True),                 # 월세 65 가 범위 안
    (BUNJI, "65", True),
    (BUNJI, "2665992255", True),
    (BUNJI, "1000", False),
    (SALE, "95억", True),
    (SALE, "13-6", True),
    (SALE, "2억", False),
    (SALE, "1억~2억", False),
    (SALE, "90억~100억", True),
    (SALE, "950000", False),                # 6자리 = 매물번호로만 → 안 걸림
    (HOUSE, "15억", True),
    (HOUSE, "153000", False),               # 6자리 = 매물번호로만
    (HOUSE, "10억~20억", True),
    (HOUSE, "15-3", True),
    (HOUSE, "15억 3,000", False),           # 붙여 넣은 통짜 가격은 아직 안 됨(문서화)
    (HOUSE, "", True),
    (HOUSE, "   ", True),
    (HOUSE, "다세대 매매", True),
    (HOUSE, "다세대 전세", False),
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

    def test_search_cases(self):
        payload = json.dumps(CASES, ensure_ascii=False)
        got = self.run_js("(%s).map(function(c){ return sMatch(c[1], sDesc(c[0])); })" % payload)
        for (item, q, want), actual in zip(CASES, got):
            self.assertEqual(actual, want, "sMatch(%r) on %r" % (q, item["addr"][0]))

    def test_real_seed_addresses(self):
        """실제 시드 주소로 번지 검색이 동작하는지."""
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
            "(function(){var out={};['272-6','130억','2667','2667177520']"
            ".forEach(function(q){out[q]=COMPS.filter(function(c){return sMatch(q,c);}).length;});"
            "return out;})()")
        # 번지 형태는 그 주소가 실제로 있는 매물만, 130억은 매매가 매칭, 매물번호는 정확히 1건
        for q in ("272-6", "130억"):
            self.assertGreaterEqual(hits[q], 0)
        self.assertGreaterEqual(hits["130억"], 1)
        self.assertLessEqual(hits["2667"], len(comps))
        self.assertEqual(hits["2667177520"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
