"""공적장부 실거래가 항목 보강 · 신축 수지분석용 sale_py 통계 시험.

실행: python3 tests/test_lookup_finance.py
- deal_row: 건물유형·주용도·거래구분(dealingGbn)·매도/매수 주체·대지/대지권/연면적 평 환산
- 면적 환산 평당 매매가(salePerPyeongNum)와 sale_py 통계(avg/mid/min/max/n)
- /api/lookup 응답에 sale_py와 보강 필드가 담김, 실거래 0건이면 sale_py는 빈 객체
- 화면(index.html)에 신축 수지분석 영역과 보강 항목 표시가 들어 있음
"""

import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.dirname(HERE)

_tmp = tempfile.mkdtemp(prefix="leaders_finance_test_")
os.environ["DATA_DIR"] = _tmp
os.environ["ADMIN_PIN"] = "test-pin-1234"
os.environ["COOKIE_SECURE"] = "0"
os.environ.pop("DATABASE_URL", None)

sys.path.insert(0, APP_DIR)
import app as leaders  # noqa: E402

FAILS = []


def check(cond, msg):
    print(("  ✓ " if cond else "  ✗ ") + msg)
    if not cond:
        FAILS.append(msg)


# 상업·업무용 매매: 집합건물, buildingAr(건물면적) 기준
NRG_ITEMS = [
    {"sggCd": "11710", "umdNm": "문정동", "jibun": "618", "dealAmount": "23,410",
     "dealYear": "2026", "dealMonth": "10", "dealDay": "16",
     "buildingType": "집합", "buildingUse": "제2종근린생활", "floor": "6",
     "plottageAr": " ", "buildingAr": "71.78", "landUse": "일반상업",
     "dealingGbn": "직거래", "slerGbn": "법인", "buyerGbn": "개인",
     "buildYear": "2019", "cdealType": " ", "cdealDay": " "},
    {"sggCd": "11710", "umdNm": "문정동", "jibun": "618", "dealAmount": "30,000",
     "dealYear": "2026", "dealMonth": "10", "dealDay": "20",
     "buildingType": "집합", "buildingUse": "제1종근린생활", "floor": "2",
     "plottageAr": " ", "buildingAr": "100.0", "landUse": "일반상업",
     "dealingGbn": "중개거래", "slerGbn": "개인", "buyerGbn": "개인",
     "buildYear": "2019", "cdealType": " ", "cdealDay": " "},
]
RH_ITEMS = [
    {"sggCd": "11710", "umdNm": "문정동", "jibun": "618", "dealAmount": "47,000",
     "dealYear": "2026", "dealMonth": "11", "dealDay": "24",
     "houseType": "다세대", "floor": "3", "excluUseAr": "59.75", "landAr": "40.93",
     "dealingGbn": "직거래", "slerGbn": "법인", "buyerGbn": "개인",
     "buildYear": "2021", "cdealType": " ", "cdealDay": " "},
    {"sggCd": "11710", "umdNm": "문정동", "jibun": "618", "dealAmount": "52,000",
     "dealYear": "2026", "dealMonth": "11", "dealDay": "25",
     "houseType": "연립", "floor": "2", "excluUseAr": "59.75", "landAr": "40.93",
     "dealingGbn": "중개거래", "slerGbn": "개인", "buyerGbn": "개인",
     "buildYear": "2003", "cdealType": " ", "cdealDay": " "},
]
SH_ITEMS = [
    {"sggCd": "11710", "umdNm": "문정동", "jibun": "1-1", "dealAmount": "50,000",
     "dealYear": "2026", "dealMonth": "11", "dealDay": "10",
     "houseType": "단독", "plottageAr": "200", "totalFloorAr": "300",
     "dealingGbn": "중개거래", "slerGbn": "개인", "buyerGbn": "법인",
     "buildYear": "1998", "cdealType": " ", "cdealDay": " "},
]


def main():
    leaders.app.config["TESTING"] = True

    print("[1] deal_row — 상업·업무용 보강 필드와 면적 환산 평당")
    d = leaders.deal_row(NRG_ITEMS[0], "상업·업무용 매매")
    check(d["buildingType"] == "집합", f"건물유형 집합 (실제 {d['buildingType']})")
    check(d["use"] == "제2종근린생활", f"주용도 (실제 {d['use']})")
    check(d["dealType"] == "직거래", f"거래구분 dealingGbn (실제 {d['dealType']})")
    check(d["seller"] == "법인" and d["buyer"] == "개인", f"매도→매수 (실제 {d['seller']}→{d['buyer']})")
    check(d["landUse"] == "일반상업", f"용도지역 (실제 {d['landUse']})")
    check(d["area"] == "71.8㎡" and d["areaPy"] == 21.7, f"건물면적·평 (실제 {d['area']}, {d['areaPy']})")
    want = int(round(23410 / (71.78 / leaders.PYEONG)))
    check(d["salePerPyeongNum"] == want, f"면적 환산 평당 {want} (실제 {d['salePerPyeongNum']})")
    check(d["salePerPyeong"] == leaders.won(want), "면적 환산 평당 표기")
    check(d["floor"] == "6" and d["buildYear"] == "2019", "층·건축연도")
    check(d["land"] == "", "일반상업 집합은 대지면적이 비어 있어도 정상")

    print("[2] deal_row — 단독·다가구는 연면적, 대지면적 기준")
    ds = leaders.deal_row(SH_ITEMS[0], "단독·다가구 매매")
    check(ds["buildingType"] == "단독", f"건물유형 단독 (실제 {ds['buildingType']})")
    check(ds["use"] == "", "주용도 없음")
    check(ds["area"] == "300.0㎡" and ds["areaPy"] == 90.8, f"연면적 (실제 {ds['area']})")
    check(ds["floorAr"] == "300.0㎡" and ds["floorPy"] == 90.8, "연면적 필드")
    check(ds["land"] == "200.0㎡" and ds["landPy"] == 60.5, "대지면적 ㎡/평")
    check(ds["perPyeongNum"] == int(round(50000 / (200 / leaders.PYEONG))), "대지 환산 평당")
    check(ds["salePerPyeongNum"] == int(round(50000 / (300 / leaders.PYEONG))), "연면적 환산 평당")

    print("[3] deal_row — 연립·다세대는 전용면적과 대지권면적")
    dr = leaders.deal_row(RH_ITEMS[0], "연립·다세대 매매")
    check(dr["buildingType"] == "다세대", f"건물유형 다세대 (실제 {dr['buildingType']})")
    check(dr["area"] == "59.8㎡" and dr["areaPy"] == 18.1, f"전용면적 (실제 {dr['area']})")
    check(dr["landShare"] == "40.9㎡" and dr["landSharePy"] == 12.4, "대지권면적 ㎡/평")
    check(dr["dealType"] == "직거래" and dr["seller"] == "법인", "거래구분·매도자")
    want_r = int(round(47000 / (59.75 / leaders.PYEONG)))
    check(dr["salePerPyeongNum"] == want_r, f"전용면적 환산 평당 {want_r} (실제 {dr['salePerPyeongNum']})")

    print("[4] sale_stats — 종류별 avg·mid·min·max·n")
    rows = [leaders.deal_row(x, "상업·업무용 매매") for x in NRG_ITEMS]
    st = leaders.sale_stats(rows)
    s = st.get("상업·업무용 매매") or {}
    vals = sorted(r["salePerPyeongNum"] for r in rows)
    check(s.get("n") == 2, f"n=2 (실제 {s.get('n')})")
    check(s.get("avg") == int(round(sum(vals) / 2)), f"avg (실제 {s.get('avg')})")
    check(s.get("min") == vals[0] and s.get("max") == vals[-1], "min·max")
    check(s.get("mid") is not None, "mid 있음")

    print("[5] /api/lookup — sale_py와 보강 필드가 응답에 담긴다(응답 대역)")
    real_call, real_page, real_geo, real_key = (
        leaders.call, leaders._call_page, leaders.geocode, leaders.current_datakey)

    # call()은 (code, msg, items) 3-튜플을 돌려준다.
    def fake_call3(url, params, budget_s=3.5):
        if url.endswith("getRTMSDataSvcNrgTrade"):
            return "00", "OK", list(NRG_ITEMS)
        if url.endswith("getRTMSDataSvcRHTrade"):
            return "00", "OK", list(RH_ITEMS)
        if url.endswith("getRTMSDataSvcSHTrade"):
            return "00", "OK", list(SH_ITEMS)
        return "03", "NODATA_ERROR", []

    def fake_page(url, params, budget_s=3.5):
        if "Pubuse" in url:
            return "00", "", [], 0
        return "00", "", [], 0

    leaders.call = fake_call3
    leaders._call_page = fake_page
    leaders.geocode = lambda a: {"address": "서울특별시 송파구 문정동 618", "lat": 37.5,
                                 "lng": 127.1, "source": "대역"}
    leaders.current_datakey = lambda: "test-key"
    try:
        c = leaders.app.test_client()
        r = c.post("/login", data={"pin": "test-pin-1234", "next": "/"}, follow_redirects=False)
        check(r.status_code in (302, 303), f"로그인 (실제 {r.status_code})")
        r = c.post("/api/lookup", json={"address": "문정동 618", "refresh": True})
        j = r.get_json() or {}
        res = j.get("result") or {}
        check(r.status_code == 200 and j.get("ok") is True, f"/api/lookup 200 (실제 {r.status_code})")
        want_keys = {"상업·업무용 매매", "연립·다세대 매매", "단독·다가구 매매"}
        sale = res.get("sale_py") or {}
        check(want_keys.issubset(set(sale.keys())), f"sale_py 종류별 통계 키 (실제 {sorted(sale.keys())})")
        for k in want_keys:
            stt = sale.get(k) or {}
            check(all(x in stt for x in ("n", "avg", "mid", "min", "max")),
                  f"{k} 통계 항목 완비")
        check(sale["상업·업무용 매매"]["n"] == 2 and sale["연립·다세대 매매"]["n"] == 2
              and sale["단독·다가구 매매"]["n"] == 1, "종류별 n")
        deals = res.get("deals") or []
        check(len(deals) > 0, "실거래 목록 있음")
        one = next((d for d in deals if d.get("kind") == "상업·업무용 매매"), {})
        check(one.get("buildingType") == "집합" and one.get("dealType") in ("직거래", "중개거래"),
              "목록에 건물유형·거래구분")
        check("seller" in one and "buyer" in one, "목록에 매도·매수 주체")

        print("[6] 실거래 0건이어도 sale_py는 빈 객체로 정상")
        leaders.call = lambda url, params, budget_s=3.5: ("03", "NODATA_ERROR", [])
        r = c.post("/api/lookup", json={"address": "문정동 618-1", "refresh": True})
        res2 = (r.get_json() or {}).get("result") or {}
        check(r.status_code == 200 and res2.get("sale_py") == {}, f"sale_py 빈 객체 (실제 {res2.get('sale_py')})")

        print("[7] 인증키 없음 경로에도 sale_py 빈 객체")
        leaders.current_datakey = lambda: ""
        r = c.post("/api/lookup", json={"address": "문정동 618-2", "refresh": True})
        res3 = (r.get_json() or {}).get("result") or {}
        check(r.status_code == 200 and res3.get("sale_py") == {}, "no_key sale_py {}")

        print("[8] 화면에 신축 수지분석 영역과 보강 항목 표시 코드가 있다")
        leaders.current_datakey = lambda: "test-key"
        html = c.get("/").get_data(as_text=True)
        for needle in ["📐 신축 수지분석", "토지 매입 평당가", "평당 건축비", "부대비용 (%)",
                       "예상 매각 평당가", "총 예상 사업비", "예상 매각 총액", "예상 사업수지",
                       "res.sale_py", "d.buildingType", "d.dealType", "d.seller", "d.buyer",
                       "면적 환산 평당"]:
            check(needle in html, f"화면에 '{needle}'")
    finally:
        leaders.call, leaders._call_page, leaders.geocode, leaders.current_datakey = (
            real_call, real_page, real_geo, real_key)

    if FAILS:
        print(f"\n실패 {len(FAILS)}건")
        raise SystemExit(1)
    print("\n모두 통과")


if __name__ == "__main__":
    main()
