"""건축물대장 전유부(호실별 전유·공용면적)·공동주택가격 조회 시험.

실행: python3 tests/test_building_expos.py
- 전유부/전유공용면적 응답 파싱과 호실별 합산
- 일반건축물(빈 응답)에서 오류 없이 빈 목록
- 공동주택가격 파싱·최신 기준일 정리
- PDF·손님 공유에 전유부가 함께 들어가고, 호실을 고르면 그 호만
"""

import io
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.dirname(HERE)

_tmp = tempfile.mkdtemp(prefix="leaders_expos_test_")
os.environ["DATA_DIR"] = _tmp
os.environ["ADMIN_PIN"] = "test-pin-1234"
os.environ["COOKIE_SECURE"] = "0"
os.environ.pop("DATABASE_URL", None)

sys.path.insert(0, APP_DIR)
import app as leaders  # noqa: E402

# 집합건물(오피스텔) 예: 101동 10개 호, 102동 2개 호 + 공용면적 행
EXPOS_ITEMS = [
    {"dongNm": "101동", "hoNm": "101호", "flrNo": "1", "flrNoNm": "1층",
     "mainPurpsCdNm": "제2종근린생활시설", "etcPurps": "소매점", "strctCdNm": "철근콘크리트구조"},
    {"dongNm": "101동", "hoNm": "201호", "flrNo": "2", "flrNoNm": "2층",
     "mainPurpsCdNm": "제2종근린생활시설", "etcPurps": "사무소", "strctCdNm": "철근콘크리트구조"},
    {"dongNm": "101동", "hoNm": "203호", "flrNo": "2", "flrNoNm": "2층",
     "mainPurpsCdNm": "제2종근린생활시설", "etcPurps": "사무소", "strctCdNm": "철근콘크리트구조"},
    {"dongNm": "102동", "hoNm": "1001호", "flrNo": "10", "flrNoNm": "10층",
     "mainPurpsCdNm": "공동주택", "etcPurps": "", "strctCdNm": "철근콘크리트구조"},
]
AREA_ITEMS = [
    {"dongNm": "101동", "hoNm": "101호", "flrNoNm": "1층", "exposPubuseGbCd": "1",
     "exposPubuseGbCdNm": "전유", "mainPurpsCdNm": "제2종근린생활시설", "area": "33.06"},
    {"dongNm": "101동", "hoNm": "101호", "flrNoNm": "1층", "exposPubuseGbCd": "2",
     "exposPubuseGbCdNm": "공용", "area": "10.12"},
    {"dongNm": "101동", "hoNm": "201호", "flrNoNm": "2층", "exposPubuseGbCdNm": "전유", "area": "49.58"},
    {"dongNm": "101동", "hoNm": "201호", "flrNoNm": "2층", "exposPubuseGbCdNm": "공용", "area": "6.61"},
    {"dongNm": "101동", "hoNm": "201호", "flrNoNm": "2층", "exposPubuseGbCdNm": "공용", "area": "3.31"},
    {"dongNm": "101동", "hoNm": "203호", "flrNoNm": "2층", "exposPubuseGbCdNm": "전유", "area": "39.67"},
    {"dongNm": "102동", "hoNm": "1001호", "flrNoNm": "10층", "exposPubuseGbCdNm": "전유", "area": "59.94"},
    {"dongNm": "102동", "hoNm": "1001호", "flrNoNm": "10층", "exposPubuseGbCdNm": "공용", "area": "15.44"},
]

SAMPLE = {
    "address": "서울특별시 송파구 잠실동 40-1",
    "jibun": "40-1",
    "dong": "잠실동",
    "road_address": "서울특별시 송파구 올림픽로 99",
    "building": {
        "title": {"bldNm": "리더스오피스텔", "regstrKindCdNm": "표제부",
                  "platPlc": "서울특별시 송파구 잠실동 40-1", "hoCnt": "12"},
        "floors": [{"gb": "지상", "floor": "1", "use": "소매점", "area": "132.5"}],
        "expos": {"units": leaders._expos_units(EXPOS_ITEMS, AREA_ITEMS)["units"]},
    },
}


def check(cond, msg):
    if not cond:
        print(f"  ✗ {msg}")
        raise SystemExit(1)
    print(f"  ✓ {msg}")


def pdf_text(pdf_bytes):
    from pypdf import PdfReader
    r = PdfReader(io.BytesIO(pdf_bytes))
    return "\n".join((p.extract_text() or "") for p in r.pages), len(r.pages)


def main():
    leaders.app.config["TESTING"] = True

    print("[1] 전유부 파싱 - 호실별 전유·공용 합산")
    got = leaders._expos_units(EXPOS_ITEMS, AREA_ITEMS)
    units = {u["ho"]: u for u in got["units"]}
    check(got["count"] == 4, f"호실 4개 (실제 {got['count']})")
    check(units["101호"]["exclu"] == 33.06, f"101호 전유 33.06 (실제 {units['101호']['exclu']})")
    check(units["101호"]["pubuse"] == 10.12, f"101호 공용 10.12 (실제 {units['101호']['pubuse']})")
    check(units["101호"]["total"] == 43.18, f"101호 합계 43.18 (실제 {units['101호']['total']})")
    check(units["201호"]["pubuse"] == 9.92, f"201호 공용은 두 행 합 9.92 (실제 {units['201호']['pubuse']})")
    check(units["201호"]["total"] == 59.5, f"201호 합계 59.5 (실제 {units['201호']['total']})")
    check(units["203호"]["pubuse"] == 0, "전유 행만 있는 호는 공용 0")
    check(units["203호"]["use"] == "제2종근린생활시설", f"용도는 전유부에서 채움 (실제 {units['203호']['use']})")
    check(units["203호"]["floor"] == "2층", "층 표기 유지")
    check([u["ho"] for u in got["units"]] == ["101호", "201호", "203호", "1001호"],
          f"동·호 번호 순 정렬 (실제 {[u['ho'] for u in got['units']]})")
    check(got["areaRows"] == len(AREA_ITEMS), f"면적 행 수 {len(AREA_ITEMS)} (실제 {got['areaRows']})")
    check(got["truncated"] is False, "잘리지 않음")

    print("[2] 구분 코드값만 와도 전유/공용을 가른다")
    got2 = leaders._expos_units(
        [{"dongNm": "", "hoNm": "5호", "flrNoNm": "1층"}],
        [{"dongNm": "", "hoNm": "5호", "exposPubuseGbCdNm": "전유", "area": "10"},
         {"dongNm": "", "hoNm": "5호", "exposPubuseGbCd": "2", "area": "2.5"}],
    )
    u = got2["units"][0]
    check(u["exclu"] == 10 and u["pubuse"] == 2.5, f"전유 10 / 공용 2.5 (실제 {u['exclu']} / {u['pubuse']})")

    print("[2-1] '503'과 '503호'는 같은 호실로 묶고, 층은 숫자에서 '5층'으로")
    got2b = leaders._expos_units(
        [{"dongNm": "101동", "hoNm": "503호", "flrNo": "5", "mainPurpsCdNm": "아파트"}],
        [{"dongNm": "101동", "hoNm": "503", "exposPubuseGbCdNm": "전유", "area": "83.06"},
         {"dongNm": "101동", "hoNm": "503", "exposPubuseGbCdNm": "공용", "area": "29.15"}],
    )
    u2 = got2b["units"][0]
    check(got2b["count"] == 1, f"호실 하나로 묶임 (실제 {got2b['count']}개)")
    check(u2["ho"] == "503호" and u2["exclu"] == 83.06 and u2["pubuse"] == 29.15, "면적이 그 호로 들어감")
    check(u2["floor"] == "5층", f"층 표기 '5층' (실제 {u2['floor']!r})")

    print("[3] 일반건축물(빈 응답)은 오류 없이 빈 목록")
    empty = leaders._expos_units([], [])
    check(empty["units"] == [] and empty["count"] == 0, "빈 목록")
    check(empty["truncated"] is False, "truncated=False")
    # 엉뚱한 자료(면적 0·빈 dict)도 조용히 넘어간다
    weird = leaders._expos_units([{}, "x", {"hoNm": "1호"}], [{"hoNm": "1호", "area": "0"}, {}])
    check(weird["count"] == 1 and weird["units"][0]["total"] == 0, "면적 0 행은 합산에서 빠짐")

    print("[4] 호실이 많으면 상한에서 자른다")
    many = [{"hoNm": f"{i}호", "dongNm": "1동"} for i in range(1, 6)]
    cut = leaders._expos_units(many, [], cap=3)
    check(len(cut["units"]) == 3 and cut["count"] == 5 and cut["truncated"] is True,
          f"3개만 담고 전체 5개 표시 (실제 {len(cut['units'])}/{cut['count']})")

    print("[5] 동·호수 검색")
    f1, label1 = leaders._expos_filter_units(got["units"], "203호")
    check([u["ho"] for u in f1] == ["203호"] and label1 == "203호", "'203호' → 203호 한 건")
    f2, _ = leaders._expos_filter_units(got["units"], "203")
    check([u["ho"] for u in f2] == ["203호"], f"'203'도 203호 (실제 {[u['ho'] for u in f2]})")
    f3, label3 = leaders._expos_filter_units(got["units"], "102동")
    check([u["ho"] for u in f3] == ["1001호"] and label3, "'102동' → 그 동 호실")
    f4, label4 = leaders._expos_filter_units(got["units"], "999호")
    check(len(f4) == 4 and label4 == "", "없는 호는 전체 유지(빈 문서를 만들지 않음)")
    f5, _ = leaders._expos_filter_units(got["units"], "")
    check(len(f5) == 4, "검색어가 없으면 전체")

    print("[5-1] 전유부를 첫 장만 받으면 partial로 표시")
    real_call, real_page = leaders.call, leaders._call_page
    leaders.call = lambda url, params, budget_s=3.5: ("00", "OK", list(EXPOS_ITEMS))
    leaders._call_page = lambda url, params, budget_s=3.5: (
        ("00", "", list(AREA_ITEMS), len(AREA_ITEMS)) if "Pubuse" in url
        else ("00", "", list(EXPOS_ITEMS), 3450))
    try:
        code, msg, payload = leaders._fetch_expos({"sigunguCd": "11710"}, "k", time.time() + 6)
        check(code == "00", f"전유부 조회 성공 코드 (실제 {code!r})")
        check(payload["total"] == 3450 and payload["partial"] is True,
              f"전체 3450개 / partial (실제 {payload['total']} / {payload['partial']})")
        check(len(payload["units"]) == 4, "받은 호실은 그대로 정리")
    finally:
        leaders.call, leaders._call_page = real_call, real_page

    print("[5-2] 전유부를 다음 장까지 이어 받는다")
    page1 = [{"dongNm": "1동", "hoNm": "101호"}, {"dongNm": "1동", "hoNm": "102호"}]
    page2 = [{"dongNm": "1동", "hoNm": "103호"}]

    def paged(url, params, budget_s=3.5):
        if "Pubuse" in url:
            return "03", "NODATA_ERROR", [], 0
        no = int(params.get("pageNo") or 1)
        return ("00", "", page1, 3) if no == 1 else ("00", "", page2, 3)

    real_call, real_page = leaders.call, leaders._call_page
    leaders.call = lambda url, params, budget_s=3.5: ("03", "NODATA_ERROR", [])
    leaders._call_page = paged
    try:
        code, msg, payload = leaders._fetch_expos({"sigunguCd": "11710"}, "k", time.time() + 8)
        check(payload["count"] == 3 and payload["partial"] is False,
              f"2장에 걸친 3개 호실이 모두 모임 (실제 {payload['count']} / partial {payload['partial']})")
    finally:
        leaders.call, leaders._call_page = real_call, real_page

    print("[6] 공동주택가격 파싱")
    hp = leaders._house_prices([
        {"dongNm": "101동", "hoNm": "203호", "hsprc": "300000000", "crtnDay": "20240430", "bldNm": "리더스"},
        {"dongNm": "101동", "hoNm": "203호", "hsprc": "350000000", "crtnDay": "20250430", "bldNm": "리더스"},
        {"dongNm": "101동", "hoNm": "201호", "hsprc": "280000000", "crtnDay": "20250430"},
        {"dongNm": "101동", "hoNm": "999호", "hsprc": "0", "crtnDay": "20250430"},
        "bad",
    ])
    check(hp["count"] == 2, f"가격 있는 호 2건 (실제 {hp['count']})")
    row = {r["ho"]: r for r in hp["rows"]}
    check(row["203호"]["price"] == 350000000, f"203호는 최신 기준일 가격 (실제 {row['203호']['price']})")
    check(row["203호"]["priceTxt"] == "3억 5,000만", f"억/만 표기 (실제 {row['203호']['priceTxt']})")
    check(row["203호"]["priceNum"] == "350,000,000", "콤마 표기")
    check(row["203호"]["crtnDay"] == "2025.04.30", f"기준일 표기 (실제 {row['203호']['crtnDay']})")
    check(hp["rows"][0]["ho"] == "201호", "호 번호 순 정렬")
    check(leaders._house_prices([])["rows"] == [], "빈 응답 → 빈 목록")
    check(leaders._won_kr(50000000) == "5,000만" and leaders._won_kr(9500) == "9,500",
          "1억 미만 표기")

    c = leaders.app.test_client()
    print("[7] 로그인 전 잠금")
    r = c.post("/api/building/shares", json=SAMPLE)
    check(r.status_code == 401, f"로그인 전 공유 → 401 (실제 {r.status_code})")

    print("[8] 로그인")
    r = c.post("/login", data={"pin": "test-pin-1234", "next": "/"}, follow_redirects=False)
    check(r.status_code in (302, 303), f"로그인 → 리다이렉트 (실제 {r.status_code})")

    print("[9] 전유부 포함 PDF")
    r = c.post("/api/building/pdf", json=SAMPLE)
    check(r.status_code == 200, f"POST /api/building/pdf → 200 (실제 {r.status_code})")
    text, pages = pdf_text(r.data)
    for needle in ["전유부", "101동", "203호", "제2종근린생활시설", "39.7m²", "12.0평",
                   "합계 · 4개 호실", "표제부"]:
        check(needle in text, f"PDF 글자에 '{needle}' 있음")
    check("㎡" not in text, "PDF는 m² 표기(NanumGothic에 ㎡ 글자가 없다)")
    print(f"  · 쪽수 {pages}, 크기 {len(r.data):,} bytes")

    print("[10] 호실을 고른 PDF - 그 호만 담긴다")
    body = dict(SAMPLE)
    body["expos_filter"] = "203호"
    r = c.post("/api/building/pdf", json=body)
    check(r.status_code == 200, "호실 선택 PDF 200")
    text1, _ = pdf_text(r.data)
    check("203호" in text1 and "'203호'" in text1, "고른 호와 선택 표시가 들어감")
    check("101호" not in text1 and "1001호" not in text1, "다른 호실은 빠짐")
    check("표제부" in text1 and "층별 개요" in text1, "표제부·층별개요는 그대로 남음")

    print("[11] 전유부만 있어도 PDF")
    r = c.post("/api/building/pdf", json={"address": "서울특별시 송파구 잠실동 40-1", "jibun": "40-1",
                                          "dong": "잠실동",
                                          "building": {"title": {}, "floors": [],
                                                       "expos": {"units": EXPOS_ITEMS and leaders._expos_units(EXPOS_ITEMS, AREA_ITEMS)["units"]}}})
    check(r.status_code == 200, "표제부·층별개요가 없어도 전유부가 있으면 200")
    check(b"%PDF" == r.data[:4], "PDF 바이트")

    print("[12] 손님 공유 링크에 전유부")
    r = c.post("/api/building/shares", json=SAMPLE)
    bid = (r.get_json() or {}).get("id") or ""
    check(r.status_code == 200 and bid, f"공유 링크 생성 (실제 {r.status_code})")
    c2 = leaders.app.test_client()
    r = c2.get("/b/" + bid)
    check(r.status_code == 200, "비로그인 손님 페이지 200")
    html = r.get_data(as_text=True)
    for needle in ["전유부", "101동 203호", "39.7", "12.0", "합계 · 4개 호실", "면적 단위는 ㎡"]:
        check(needle in html, f"손님 페이지에 '{needle}' 있음")
    r = c2.get("/b/" + bid + ".pdf")
    check(r.status_code == 200 and r.data[:4] == b"%PDF", "손님 PDF도 전유부 포함 200")
    stext, _ = pdf_text(r.data)
    check("전유부" in stext, "손님 PDF에 전유부 글자")

    print("[13] 전유부 없는(일반건축물) 공유는 그대로 동작")
    r = c.post("/api/building/shares", json={
        "address": "서울특별시 송파구 방이동 62-12", "jibun": "62-12", "dong": "방이동",
        "building": {"title": {"platPlc": "서울특별시 송파구 방이동 62-12", "bldNm": "일반빌딩"},
                     "floors": [{"gb": "지상", "floor": "1", "use": "소매점", "area": "132.5"}],
                     "expos": {"units": []}},
    })
    bid2 = (r.get_json() or {}).get("id") or ""
    check(r.status_code == 200 and bid2, "전유부 없이도 공유 링크 생성")
    html2 = c2.get("/b/" + bid2).get_data(as_text=True)
    check("일반건축물이거나 전유부 자료가 없습니다" in html2, "안내 문구 표시")
    check("합계 ·" not in html2, "전유부 표는 안 그림")

    print("[14] 전유부만 있는 공유(표제부·층별개요 없음)도 400이 아니다")
    r = c.post("/api/building/shares", json={
        "address": "서울특별시 송파구 잠실동 40-1", "jibun": "40-1", "dong": "잠실동",
        "building": {"title": {}, "floors": [],
                     "expos": {"units": leaders._expos_units(EXPOS_ITEMS, AREA_ITEMS)["units"]}},
    })
    check(r.status_code == 200, f"전유부만 있어도 200 (실제 {r.status_code})")

    print("[15] /api/lookup 이 전유부·공동주택가격을 함께 담는다(응답 대역)")
    real_call, real_page, real_geo, real_key = leaders.call, leaders._call_page, leaders.geocode, leaders.current_datakey
    state = {"expos": list(EXPOS_ITEMS), "area": list(AREA_ITEMS),
             "hsprc": [{"dongNm": "101동", "hoNm": "203호", "hsprc": "350000000", "crtnDay": "20250430"}]}

    def fake_call(url, params, budget_s=3.5):
        if url.endswith("getBrTitleInfo"):
            return "00", "OK", [{"bldNm": "리더스오피스텔", "platPlc": "서울특별시 송파구 잠실동 40-1",
                                   "totArea": "1234.5", "hoCnt": "12"}]
        if url.endswith("getBrFlrOulnInfo"):
            return "00", "OK", [{"flrGbCdNm": "지상", "flrNoNm": "1층", "mainPurpsCdNm": "소매점", "area": "132.5"}]
        if url.endswith("getBrHsprcInfo"):
            return ("00", "OK", list(state["hsprc"])) if state["hsprc"] else ("03", "NODATA_ERROR", [])
        if url.endswith("getBrExposInfo"):
            return ("00", "OK", list(state["expos"])) if state["expos"] else ("03", "NODATA_ERROR", [])
        return "03", "NODATA_ERROR", []

    leaders.call = fake_call
    leaders._call_page = lambda url, params, budget_s=3.5: (
        ("00", "", list(state["area"]), len(state["area"])) if state["area"] else ("03", "NODATA_ERROR", [], 0))
    leaders.geocode = lambda a: {"address": "서울특별시 송파구 잠실동 40-1", "lat": 37.5, "lng": 127.07,
                                 "source": "대역"}
    leaders.current_datakey = lambda: "test-key"
    try:
        r = c.post("/api/lookup", json={"address": "잠실동 40-1", "refresh": True})
        j = r.get_json() or {}
        res = j.get("result") or {}
        b = res.get("building") or {}
        check(r.status_code == 200 and j.get("ok") is True, f"/api/lookup 200 (실제 {r.status_code})")
        check(len((b.get("expos") or {}).get("units") or []) == 4, "전유부 4개 호실이 응답에 담김")
        check(len((b.get("house_prices") or {}).get("rows") or []) == 1, "공동주택가격 1건이 응답에 담김")
        check((b.get("house_prices") or {}).get("rows", [{}])[0].get("priceTxt") == "3억 5,000만", "가격 표기")

        print("[16] 일반건축물(전유부·가격 없음)은 빈 목록으로 조용히")
        state["expos"], state["area"], state["hsprc"] = [], [], []
        r = c.post("/api/lookup", json={"address": "방이동 62-12", "refresh": True})
        b = ((r.get_json() or {}).get("result") or {}).get("building") or {}
        check((b.get("expos") or {}).get("units") == [], "전유부 빈 목록")
        check((b.get("house_prices") or {}).get("rows") == [], "공동주택가격 빈 목록")
        check(not any("전유" in n for n in (((r.get_json() or {}).get("result") or {}).get("notes") or [])),
              "전유부가 비었다고 오류 안내를 넣지 않음")
    finally:
        leaders.call, leaders._call_page, leaders.geocode, leaders.current_datakey = real_call, real_page, real_geo, real_key
    print("[17] 한 호실 면적만 다시 받기(/api/building/expos/unit)")
    r = leaders.app.test_client().post("/api/building/expos/unit",
                                       json={"dong": "방이동", "jibun": "47", "hoNm": "203호"})
    check(r.status_code == 401, f"로그인 전 → 401 (실제 {r.status_code})")

    real_call, real_page = leaders.call, leaders._call_page

    def only_ho(url, params, budget_s=3.5):
        # 대장이 hoNm으로 걸러 준 것처럼 그 호의 행만 돌려준다
        ho = params.get("hoNm")
        if ho not in ("203", "203호"):
            return "00", "", [], 0
        if "Pubuse" in url:
            return "00", "", [{"hoNm": "203호", "flrNoNm": "2층", "exposPubuseGbCdNm": "전유", "area": "49.58"},
                               {"hoNm": "203호", "flrNoNm": "2층", "exposPubuseGbCdNm": "공용", "area": "6.61"}], 2
        return "00", "", [{"hoNm": "203호", "flrNoNm": "2층", "mainPurpsCdNm": "소매점"}], 1

    leaders._call_page = only_ho
    leaders.current_datakey = lambda: "test-key"
    try:
        r = c.post("/api/building/expos/unit", json={"dong": "방이동", "jibun": "47", "hoNm": "203호"})
        j = r.get_json() or {}
        u = j.get("unit") or {}
        check(r.status_code == 200 and j.get("ok") is True, f"한 호실 조회 200 (실제 {r.status_code})")
        check(u.get("ho") == "203호" and u.get("exclu") == 49.58 and u.get("pubuse") == 6.61,
              f"전유 49.58 / 공용 6.61 (실제 {u.get('exclu')} / {u.get('pubuse')})")
        check(u.get("total") == 56.19 and u.get("use") == "소매점", "합계와 용도")
        r = c.post("/api/building/expos/unit", json={"dong": "방이동", "jibun": "47", "hoNm": "999호"})
        check(r.status_code == 404, f"없는 호 → 404 (실제 {r.status_code})")

        # 대장이 필터를 무시하고 다른 호를 돌려줘도 그 호를 보여 주지 않는다
        leaders._call_page = lambda url, params, budget_s=3.5: (
            ("00", "", [{"hoNm": "108호", "flrNoNm": "1층", "mainPurpsCdNm": "소매점"}], 1)
            if "Pubuse" not in url else
            ("00", "", [{"hoNm": "108호", "exposPubuseGbCdNm": "전유", "area": "33.06"}], 1))
        r = c.post("/api/building/expos/unit", json={"dong": "방이동", "jibun": "47", "hoNm": "203호"})
        check(r.status_code == 404, f"다른 호만 오면 404로 막음 (실제 {r.status_code})")

        leaders._call_page = only_ho
        r = c.post("/api/building/expos/unit", json={"dong": "", "jibun": "", "hoNm": "203호"})
        check(r.status_code == 400, f"주소 없음 → 400 (실제 {r.status_code})")
    finally:
        leaders.call, leaders._call_page = real_call, real_page

    print("\n모두 통과")


if __name__ == "__main__":
    main()
