"""🔎 /calc 주소·호실 통합 조회 · HUG 126% 한도 시험.

확인하는 것
  [1] 로그인 보호 — 손님은 새 API(/api/calc/market-summary·deals·unit·townprice·hug)도 못 연다.
  [2] 화면 — 통합 조회 카드(지번+호실), 대지 전체/호실 대지권 전환, HUG 칸, 8개 절 브리핑.
  [3] 지번+호실 조회 — 건축물정보·대지면적·층별 면적에서 그 층 강조, 집합건물 판정,
      대지권 추정(전체 대지 ÷ 총세대수), 총세대수 미확인 시 needs_share(오계산 방지).
  [4] 호가 시세 — 리더스 DB(내 매물·경쟁 매물·주택)에서 매매·전세·월세 중위값·표본·전세가율,
      평수 대역으로 좁힌 표본, 재개발 문구 건수.
  [5] 실거래 — 국토부 캐시에서 이 지번(같은 층) 거래만 추린다. 인증키 없음/자료 없음은 state.
  [6] 전유부 — 건축HUB 전유부(스텁)에서 그 호 전용·공용면적과 공동주택가격, 7일 캐시.
  [7] 공동주택가격 — realtyprice.kr(스텁)에서 그 호 가격을 만원으로. 실패는 알리미 링크 안내.
  [8] HUG 한도 — 공시가격 × 126% − 선순위, 안전/한도 초과/선순위 60% 초과/7억 초과 판정.
  [9] 회귀 — 기존 시세(/api/calc/sise)·지번 대장(/api/calc/parcel)·/api/load·/healthz 그대로.

실행: python3 tests/test_calc_inquiry_hug.py
"""

import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.dirname(HERE)

_tmp = tempfile.mkdtemp(prefix="leaders_calc_inquiry_test_")
os.environ["DATA_DIR"] = _tmp
os.environ["ADMIN_PIN"] = "test-pin-1234"
os.environ["COOKIE_SECURE"] = "0"
os.environ.pop("DATABASE_URL", None)
os.environ.pop("DATA_KEY", None)      # 인증키 없는 상태에서도 화면·수동 입력이 살아 있어야 한다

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


def add_listing(name, addr, dong, tp, trade, price, py, fl, status="계약가능"):
    now = leaders.now_iso()
    return leaders.insert_id(
        "INSERT INTO listings(name,addr,dong,type,trade,price,pyeong,floor,status,"
        "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (name, addr, dong, tp, trade, price, py, fl, status, now, now))


def add_comp(day, no, dong, addr, tp, trade, price, py, fl, status="노출중"):
    leaders.x(
        "INSERT INTO competitors(snap_date,article_no,realtor,dong,addr,type,btype,trade,"
        "price,pyeong,floor,dir,status,gone_date,source_url,synced_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (day, no, "이웃공인중개사", dong, addr, tp, "", trade, price, py, fl, "", status, "",
         leaders.naver_article_url(no, ""), leaders.now_iso()))


def add_house(day, no, dong, addr, htype, deal, price_txt, dep, rent, py, fl, title):
    leaders.x(
        "INSERT INTO housing(article_no,collect_date,dong,addr,house_type,deal,price_txt,"
        "deposit,rent,area_py,floor,direction,title,status,synced_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (no, day, dong, addr, htype, deal, price_txt, dep, rent, py, fl, "", title,
         "노출중", leaders.now_iso()))


PARCEL = {
    "address": "서울특별시 송파구 석촌동 157-4",
    "road_address": "서울특별시 송파구 가락로 79",
    "label": "석촌동 157-4",
    "pnu": "1171010100015700004",
    "san": False, "lat": 37.5, "lng": 127.1,
    "land": {"land_m2": 578.0, "land_py": 174.8, "zone": "제2종일반주거지역", "jimok": "대",
             "road_side": "중로한면", "price_per_m2": 3000000, "price_per_py": 9917356,
             "price_total": 1734000000, "price_year": "2026"},
    "bldg": {"found": True, "main_purpose": "다세대주택", "households": 12, "floors_above": 4,
             "floors_below": 0, "gross_m2": 900.0, "gross_py": 272.3, "land_m2": 578.0,
             "use_approval": "2005-06-01", "approval_year": "2005", "age": 21,
             "structure": "철근콘크리트", "bcr": 60.0, "far": 200.0, "parking": 6,
             "elevator": 0, "families": 12},
    "floors": [{"floor": "1층", "area_m2": 150.0, "area_py": 45.4, "purpose": "다세대주택"},
               {"floor": "2층", "area_m2": 148.0, "area_py": 44.8, "purpose": "다세대주택"},
               {"floor": "3층", "area_m2": 146.0, "area_py": 44.2, "purpose": "다세대주택"}],
    "missing": [],
}


def stub_parcel_sources():
    """외부 호출 없이 시험한다 — 공개 대장은 고정 응답."""
    leaders.calc_fetch_parcel = lambda dong, lot, san: (dict(PARCEL), None, "")


def main():
    stub_parcel_sources()

    print("[1] 로그인 보호 — 손님은 통합 조회 API를 못 연다")
    guest = leaders.app.test_client()
    for path in ("/api/calc/market-summary?dong=석촌동&type=빌라·다세대",
                 "/api/calc/deals?q=석촌동 157-4",
                 "/api/calc/unit?q=석촌동 157-4&ho=301",
                 "/api/calc/townprice?q=석촌동 157-4",
                 "/api/calc/hug?official=30000"):
        check(guest.get(path).status_code == 401, f"손님 {path.split('?')[0]} → 401")

    c = leaders.app.test_client()
    login(c)

    print("[2] 화면 — 통합 조회·대지권 전환·HUG·8개 절 브리핑")
    html = c.get("/calc").get_data(as_text=True)
    for token, label in (("🔎 주소·호실 통합 조회", "통합 조회 카드"),
                         ('id="qHo"', "호실 입력칸"),
                         ("대지 전체", "대지 전체 기준 전환"),
                         ("호실 대지권", "호실 대지권 전환"),
                         ("전세보증보험(HUG)", "HUG 한도 절"),
                         ("공동주택가격 (공시가격, 만원)", "공시가격 입력칸"),
                         ("realtyprice.kr/notice/town/nfSiteLink.htm", "공시가격 알리미 링크"),
                         ("/api/calc/market-summary", "호가 시세 API"),
                         ("/api/calc/deals", "실거래 API"),
                         ("/api/calc/unit", "전유부 API"),
                         ("/api/calc/townprice", "공시가격 API"),
                         ("/api/calc/hug", "HUG API"),
                         ("① 대상지 · 건축물대장", "브리핑 ① 절"),
                         ("⑧ 리더스 원스톱", "브리핑 ⑧ 절")):
        check(token in html, f"화면에 {label}")

    print("[3] 지번+호실 — 건축물정보·층 매칭·대지권 추정")
    d = c.get("/api/calc/parcel?q=석촌동 157-4&ho=301호").get_json()
    check(d.get("ok") is True, "지번+호실 조회 200")
    i = d.get("inquiry") or {}
    check(i.get("ho") == "301", "호실 '301호' → '301'")
    check(i.get("collective") is True and i.get("market_type") == "빌라·다세대",
          "주용도 '다세대주택' → 집합건물·빌라·다세대")
    u = i.get("unit") or {}
    check(u.get("matched") is True and u.get("floor_no") == 3 and u.get("area_m2") == 146.0,
          "301호 → 3층(층별 대장 146㎡) 매칭")
    check(i.get("households") == 12, "총세대수 12세대")
    check(i.get("land_share_m2") == 48.17, "대지권 추정 578㎡ ÷ 12세대 = 48.17㎡")
    check(i.get("needs_share") is False, "대지권 추정이 있으면 needs_share=False")
    check(d["land"]["land_py"] == 174.8, "대지면적 평환산 그대로")

    # 총세대수가 없는 대장이면 호실 평단가를 전체 대지로 나누지 못하게 표시한다
    no_hh = dict(PARCEL)
    no_hh["bldg"] = dict(PARCEL["bldg"], households=None)
    leaders.calc_enrich_inquiry(no_hh, "301")["inquiry"]["needs_share"] is True
    check(leaders.calc_enrich_inquiry(no_hh, "301")["inquiry"]["needs_share"] is True,
          "총세대수 미확인 집합건물 호실 → needs_share=True(오계산 방지)")
    check(leaders.calc_land_share(578.0, 0) is None, "세대수 0이면 대지권 추정값 없음(지어내지 않음)")
    check(leaders.calc_land_share(0, 12) is None, "대지면적 0이면 대지권 추정값 없음")

    print("[4] 호가 시세 — 리더스 DB 매매·전세·월세 중위값과 전세가율")
    day = "2026-12-16"
    add_listing("석촌 12평 매매", "석촌동 100-1", "석촌동", "빌라", "매매", "3억", 12.0, "3")
    add_listing("석촌 13평 매매", "석촌동 100-2", "석촌동", "빌라", "매매", "3억 3,000", 13.0, "2")
    add_listing("석촌 14평 전세", "석촌동 100-3", "석촌동", "빌라", "전세", "2억", 14.0, "2")
    add_comp(day, "3611111111", "석촌동", "석촌동 100-4", "빌라", "매매", "3억 1,000", 12.5, "3")
    add_comp(day, "3611111112", "석촌동", "석촌동 100-5", "빌라", "매매", "3억 4,000", 13.0, "3")
    add_comp(day, "3611111113", "석촌동", "석촌동 100-6", "빌라", "전세", "2억 1,000", 13.0, "2")
    add_comp(day, "3611111114", "석촌동", "석촌동 100-7", "빌라", "월세", "1,000/70", 12.0, "1")
    add_house(day, "3611111115", "석촌동", "석촌동 100-8", "빌라", "매매", "3억 2,000", None, None,
              12.8, "2", "석촌동 재개발 구역 인근 빌라")
    add_house(day, "3611111116", "석촌동", "석촌동 100-9", "빌라", "월세", "1,000/60", 1000, 60,
              11.5, "3", "석촌동 월세 빌라")
    leaders._calc_cache.update(fp=None, at=0.0, rows=None)

    mk = c.get("/api/calc/market-summary?dong=석촌동&type=빌라·다세대&py=13").get_json()
    check(mk.get("ok") is True, "호가 시세 200")
    S, J, W = mk["매매"], mk["전세"], mk["월세"]
    check(S["n"] >= 4 and S["scope"] == "석촌동", f"매매 표본 {S['n']}건(같은 동)")
    check(S["med"] == 32000, f"매매 중위 3억 2,000만 (실제 {S['med']})")
    check(S["dongs"] and S["dongs"][0][0] == "석촌동", "표본 동 표시")
    check(S.get("redev_n") == 1, "재개발 문구 매물 1건 표시")
    check(J["n"] >= 2 and J["med"] == 20500, f"전세 중위 2억 500만 (실제 {J['med']})")
    check(W["n"] >= 2 and W["rent_med"] == 65, f"월세 중위 65만 (실제 {W['rent_med']})")
    check(mk.get("jeonse_ratio") and 55 < mk["jeonse_ratio"] < 75,
          f"전세가율(평당) {mk.get('jeonse_ratio')}%")
    thin = c.get("/api/calc/market-summary?dong=마천동&type=상가&py=20").get_json()
    check(thin["매매"]["n"] == 0 and thin["매매"]["scope"] == "송파 전체",
          "표본 0이면 송파 전체로 넓히고 n=0을 그대로 알린다")

    print("[5] 실거래 — 인증키 없음/캐시 없음/지번·층으로 추리기")
    d = c.get("/api/calc/deals?q=석촌동 157-4&ho=301").get_json()
    check(d.get("ok") is True and d.get("state") == "no_key",
          "인증키가 없으면 state=no_key로 알리고 수동 입력 유지")
    check("인증키" in (d.get("note") or ""), "안내 문구에 인증키 이야기가 있다")

    leaders.current_datakey = lambda: "test-key"
    snap = {"at": time.time(), "from": "2026-07", "to": "2026-12", "deals": [
        {"t": "RH", "d": "석촌동", "jn": "157-4", "nm": "리더스빌", "a": 30000, "py": 12.5,
         "lpy": 8.0, "fl": "3", "yr": 2005, "gb": "중개거래", "dt": "2026-11-02", "u": "다세대"},
        {"t": "RH", "d": "석촌동", "jn": "157-4", "nm": "리더스빌", "a": 34000, "py": 13.0,
         "lpy": 8.2, "fl": "3", "yr": 2005, "gb": "중개거래", "dt": "2026-10-11", "u": "다세대"},
        {"t": "RH", "d": "석촌동", "jn": "157-4", "nm": "리더스빌", "a": 26000, "py": 11.0,
         "lpy": 7.0, "fl": "1", "yr": 2005, "gb": "직거래", "dt": "2026-09-05", "u": "다세대"},
        {"t": "RH", "d": "석촌동", "jn": "158-9", "nm": "다른빌", "a": 90000, "py": 30.0,
         "lpy": 20.0, "fl": "2", "yr": 2010, "gb": "중개거래", "dt": "2026-11-20", "u": "다세대"},
        {"t": "SH", "d": "삼전동", "jn": "180-22", "nm": "", "a": 50000, "py": 40.0,
         "lpy": 30.0, "fl": "2", "yr": 1990, "gb": "", "dt": "2026-10-01", "u": "단독"},
    ]}
    leaders._molit_mem["data"] = snap
    leaders.molit_snapshot = lambda wait=0.0: snap
    d = c.get("/api/calc/deals?q=석촌동 157-4&ho=301").get_json()
    check(d["state"] == "ok" and d["n"] == 2, f"같은 지번·3층 거래 2건만 (실제 {d['n']})")
    check(d["floor_filtered"] is True, "같은 층 거래가 있으면 그 층으로 좁혔음을 표시")
    check(d["med"] == 32000, f"중위 3억 2,000만 (실제 {d['med']})")
    check(abs(d["per_py"] - 2507.7) < 1, f"중위 전용평당 2,507.7만 (실제 {d['per_py']})")
    d2 = c.get("/api/calc/deals?q=석촌동 157-4").get_json()
    check(d2["n"] == 3, "호실을 비우면 건물 전체 3건")
    d3 = c.get("/api/calc/deals?q=삼전동 999-1").get_json()
    check(d3["state"] == "none" and "찾지 못했습니다" in d3["note"],
          "자료가 없으면 state=none으로 정직하게 알린다")
    check(c.get("/api/calc/deals?q=157-4").status_code == 400, "지번 형식이 아니면 400")

    print("[6] 전유부 — 건축HUB(스텁)에서 이 호 전용·공용면적 + 공동주택가격")
    called = {}

    def fake_expos(bp, key, deadline):
        called["bp"] = dict(bp)
        return "00", "", {"units": [
            {"dong": "1동", "ho": "301", "floor": "3층", "use": "다세대주택",
             "exclu": 59.8, "pubuse": 12.4, "total": 72.2, "areaRows": 2},
            {"dong": "1동", "ho": "302", "floor": "3층", "use": "다세대주택",
             "exclu": 58.2, "pubuse": 12.1, "total": 70.3, "areaRows": 2},
        ], "count": 2, "total": 2, "areaRows": 4, "truncated": False, "state": "ok", "error": ""}

    def fake_call_retry(url, params, budget_s=6.0, tries=2):
        called["hsprc_url"] = url
        if url.endswith("getBrHsprcInfo"):
            return "00", "", [
                {"dongNm": "1동", "hoNm": "301", "hsprc": "385000000", "crtnDay": "20260101",
                 "bldNm": "리더스빌"},
                {"dongNm": "1동", "hoNm": "302", "hsprc": "376000000", "crtnDay": "20260101",
                 "bldNm": "리더스빌"},
            ]
        return "00", "", []

    leaders._fetch_expos = fake_expos
    leaders.call_retry = fake_call_retry
    d = c.get("/api/calc/unit?q=석촌동 157-4&ho=301").get_json()
    check(d.get("ok") is True and d.get("state") == "ok", "전유부 200·state=ok")
    u = d.get("unit") or {}
    check(u.get("ho") == "301" and u.get("exclu") == 59.8 and u.get("pubuse") == 12.4,
          "301호 전유 59.8㎡ · 공용 12.4㎡")
    check(called["bp"]["bjdongCd"] == leaders.DONG_CD["석촌동"] and called["bp"]["bun"] == "0157"
          and called["bp"]["ji"] == "0004", "건축HUB 조회 파라미터(법정동코드·본번·부번)")
    check(d["house_price"]["priceMan"] == 38500, "301호 공동주택가격 3억 8,500만")
    check(called["hsprc_url"].endswith("getBrHsprcInfo"), "공동주택가격은 getBrHsprcInfo")

    # 두 번째 조회는 lookups 캐시(7일)로 답한다 — 외부를 다시 부르지 않는다
    called.clear()
    d2 = c.get("/api/calc/unit?q=석촌동 157-4&ho=301").get_json()
    check(d2.get("cached") is True and not called, "같은 호실 재조회 → 캐시(외부 호출 없음)")
    d3 = c.get("/api/calc/unit?q=석촌동 157-4&ho=999").get_json()
    check(d3.get("state") == "no_unit" and "찾지 못했습니다" in d3.get("note", ""),
          "없는 호실은 state=no_unit으로 알린다")
    leaders.current_datakey = lambda: ""
    leaders.calc_parcel_cache_get = lambda key: (None, "")
    d4 = c.get("/api/calc/unit?q=석촌동 157-4&ho=301").get_json()
    check(d4.get("state") == "no_key" and "인증키" in d4.get("note", ""),
          "인증키가 없으면 전유부 대신 안내(state=no_key)")
    leaders.current_datakey = lambda: "test-key"

    print("[7] 공동주택가격 — realtyprice.kr(스텁)에서 호실 가격을 만원으로")
    def fake_town(dong, bun, ji, ho="", bld_nm="", deadline=None):
        return {"state": "ok",
                "apt": {"name": "리더스빌", "apt": "A123", "jibun": "석촌동 157-4",
                        "road": "가락로 79", "notice": "20260101", "view": "https://x"},
                "rows": [{"dong": "1동", "ho": "301", "area": 59.8, "crtn": "2026.1.1.",
                          "price": 385000000, "priceTxt": "3억 8,500만",
                          "prevTxt": "3억 7,000만", "diffTxt": "+1,500만"},
                         {"dong": "1동", "ho": "302", "area": 58.2, "crtn": "2026.1.1.",
                          "price": 376000000, "priceTxt": "3억 7,600만"}],
                "total": 2, "note": "", "link": leaders.RP_MAIN_URL,
                "search": leaders.RP_SEARCH_URL}
    leaders.town_prices = fake_town
    d = c.get("/api/calc/townprice?q=석촌동 157-4&ho=301호").get_json()
    check(d.get("ok") is True and d.get("matched") is True, "공시가격 200·호실 매칭")
    check(d.get("priceMan") == 38500, "301호 공시가격 3억 8,500만(만원 단위)")
    check(d.get("crtn") == "2026.1.1." and d.get("diffTxt") == "+1,500만", "기준일·전년 대비 표시")
    check(d["apt"]["name"] == "리더스빌", "단지명 그대로")
    leaders.town_prices = lambda *a, **k: {"state": "none", "apt": {}, "rows": [], "total": 0,
                                          "note": "", "link": leaders.RP_MAIN_URL,
                                          "search": leaders.RP_SEARCH_URL}
    d = c.get("/api/calc/townprice?q=석촌동 157-4").get_json()
    check(d.get("matched") is False and d.get("state") == "none"
          and d.get("link", "").startswith("https://www.realtyprice.kr"),
          "단지가 없으면 수동 입력 + 알리미 링크")
    check(c.get("/api/calc/townprice?q=157-4").status_code == 400, "지번 형식 오류 400")

    print("[8] HUG 한도 — 공시가격 × 126% − 선순위, 판정 4가지")
    h = c.get("/api/calc/hug?official=38000&senior=5000&deposit=30000").get_json()
    check(h["housePrice"] == 53200 and h["houseValue"] == 47880, "주택가격 ×140% · 주택가액 ×90%")
    check(h["limit"] == 42880, "한도 = 4억 2,880만 (38,000 × 1.26 − 5,000)")
    check(h["verdict"] == "safe" and h["fits"] is True, "보증금 3억 → 가입 가능")
    over = c.get("/api/calc/hug?official=38000&senior=5000&deposit=45000").get_json()
    check(over["verdict"] == "over" and over["fits"] is False, "한도 초과 판정")
    senior = c.get("/api/calc/hug?official=38000&senior=33000&deposit=10000").get_json()
    check(senior["verdict"] == "senior_over", "선순위가 주택가격 60%(3억 1,920만) 초과 → 가입 불가")
    cap = c.get("/api/calc/hug?official=120000&senior=0&deposit=72000").get_json()
    check(cap["verdict"] == "cap_over", "보증금 7억 초과 → 가입 불가")
    unknown = c.get("/api/calc/hug?official=38000").get_json()
    check(unknown["verdict"] == "unknown" and unknown["fits"] is None,
          "보증금 미입력 → 판정 보류")
    zero = c.get("/api/calc/hug").get_json()
    check(zero["verdict"] == "unknown" and zero["limit"] == 0, "공시가격 미입력 → 한도 0·판정 보류")
    check(leaders.calc_hug(38000, 5000, 30000)["rate"] == 1.26, "126% 기준값")

    print("[9] 회귀 — 기존 시세·대장·화면·상태 확인")
    s = c.get("/api/calc/sise?dong=석촌동&type=빌라·다세대&trade=매매").get_json()
    check(s.get("ok") is True and "listing" in s and "deal" in s, "기존 /api/calc/sise 그대로")
    check(s["listing"]["n"] >= 1, "시세 호가 표본 그대로")
    p = c.get("/api/calc/parcel?q=석촌동 157-4").get_json()
    check(p.get("ok") is True and p["bldg"]["main_purpose"] == "다세대주택",
          "기존 /api/calc/parcel 그대로(호실 없이)")
    check(c.get("/api/load").status_code == 200, "/api/load 그대로")
    check(c.get("/healthz").status_code == 200, "/healthz 그대로")
    check(c.get("/api/calc/load").status_code == 200, "/api/calc/load 그대로")
    html = c.get("/calc").get_data(as_text=True)
    check("🏗️ 신축 수지분석" in html and "🧮 평당·관리비" in html, "기존 탭 3개 그대로")
    check("openBrief" in html and "copyBrief" in html, "브리핑 보기·카톡 복사 버튼 그대로")

    print("\n모두 통과")


if __name__ == "__main__":
    main()
