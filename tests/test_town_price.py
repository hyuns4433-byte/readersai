"""공동주택 공시가격(부동산공시가격알리미 realtyprice.kr) 연동과 전유부 조회 시간 시험.

실행: python3 tests/test_town_price.py
- 단지 찾기(지번 꼭 맞춤 → 건물명으로 하나 고르기)
- 금년/전년 가격 정리, 호 검색, 없는 지번/응답 실패 구분
- /api/building/townprice: 로그인 필요, 응답 모양, 캐시
- 건축물대장이 느릴 때: 표제부 '응답 지연'을 '건물 없음'으로 잘못 적지 않기,
  전유공용면적 조회가 한 번 늦어도 다시 보내 면적이 채워지기
"""

import os
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.dirname(HERE)

_tmp = tempfile.mkdtemp(prefix="leaders_town_test_")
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


RP_APTS = [
    {"APT_CODE": 20140008, "MOD_APT_NAME": "프라임빌(석촌동도시형생활주택)", "SBUN1": "0006",
     "SBUN2": "0001", "NOTICE_DATE": "20260626", "SPNU": "1171010500100060001",
     "FULL_BJD_NAME": "서울특별시 송파구 석촌동 6-1", "FULL_ROAD_NAME": "서울특별시 송파구 백제고분로33길 23-11"},
    {"APT_CODE": 20332693, "MOD_APT_NAME": "프라임51", "SBUN1": "0229", "SBUN2": "0009",
     "NOTICE_DATE": "20260626", "SPNU": "1171010500102290009",
     "FULL_BJD_NAME": "서울특별시 송파구 석촌동 229-9", "FULL_ROAD_NAME": "서울특별시 송파구 삼학사로8길 24"},
]
RP_HOS = [{"CODE": i, "NAME": n, "KTOWN_HO_SEQ": 9000 + i} for i, n in
          enumerate(["201", "202", "203", "301", "302", "303", "401", "402", "403",
                     "501", "502", "503"], start=1)]
RP_PRICES = {"203": [("2026.1.1", "20260626", "     192,000,000"),
                     ("2025.1.1", "20250626", "     178,000,000"),
                     ("2024.1.1", "20240627", "     170,000,000")],
             "201": [("2026.1.1", "20260626", "     189,000,000"),
                     ("2025.1.1", "20250626", "     175,000,000")]}


def fake_rp(path, data, budget=6.0):
    if path.endswith("getApt.do"):
        return list(RP_APTS)
    if path.endswith("getDong.do"):
        return [{"CODE": 1, "NAME": "1", "APT_CODE": 20332693, "NOTICE_DATE": "20260626"}]
    if path.endswith("getHo.do"):
        return list(RP_HOS)
    if path.endswith("getPriceYear.do"):
        ho = next((h["NAME"] for h in RP_HOS if str(h["CODE"]) == str(data.get("ho_code"))), "")
        return [{"DONG_NAME": "1", "HO_NAME": ho, "NOTICE_DATE_NAME": n, "NOTICE_DATE": d,
                 "NOTICE_AMT": amt, "PRIV_AREA": 27.47, "APT_NAME": "프라임51",
                 "SHORT_ADDR_NAME": "석촌동 229-9",
                 "FULL_ROAD_NAME": "서울특별시 송파구 삼학사로8길 24"}
                for n, d, amt in RP_PRICES.get(ho, [])]
    return []


def main():
    leaders.app.config["TESTING"] = True
    real_rp, real_call = leaders._rp_post, leaders.call

    print("[1] 단지 찾기 — 지번이 꼭 맞는 단지를 고른다")
    leaders._rp_post = fake_rp
    leaders._rp_cache.clear()
    try:
        rows = leaders._rp_dong_rows("석촌동")[0]
        apt = leaders._rp_match_apt(rows, "0229", "0009", "")
        check(apt and apt["apt"] == "20332693" and apt["name"] == "프라임51",
              f"석촌동 229-9 → 프라임51 (실제 {apt and apt['name']})")
        check(leaders._rp_match_apt(rows, "0229", "0099", "") is None, "없는 지번은 None")
        # 같은 지번에 단지가 여럿이면 건물명이 맞는 것을 고른다
        two = [dict(rows[1], name="도림빌라5동", apt="1"), dict(rows[1])]
        pick = leaders._rp_match_apt(two, "0229", "0009", "프라임51")
        check(pick and pick["apt"] == "20332693", "건물명이 겹치는 단지를 고름")

        print("[2] 호별 금년·전년 가격")
        res = leaders.town_prices("석촌동", "0229", "0009", "", "", time.time() + 20)
        check(res["state"] == "ok", f"state=ok (실제 {res['state']})")
        by_ho = {r["ho"]: r for r in res["rows"]}
        check(len(by_ho) == 2, f"가격이 있는 2개 호만 (실제 {len(by_ho)})")
        u = by_ho["203"]
        check(u["price"] == 192000000 and u["priceTxt"] == "1억 9,200만",
              f"금년 1억 9,200만 (실제 {u['priceTxt']})")
        check(u["prevPrice"] == 178000000 and u["prevTxt"] == "1억 7,800만",
              f"전년 1억 7,800만 (실제 {u.get('prevTxt')})")
        check(u["crtn"] == "2026.1.1" and u["prevCrtn"] == "2025.1.1", "기준일 표기")
        check(u["area"] == 27.47, f"전용면적 27.47 (실제 {u['area']})")
        check(u.get("diffTxt") == "+1,400만", f"증가 1,400만 (실제 {u.get('diffTxt')})")
        check(res["apt"]["view"].startswith("https://www.realtyprice.kr/"), "단지 열기 주소")
        check(res["link"] == leaders.RP_MAIN_URL, "바로 열기 링크는 사이트 첫 화면")

        print("[2-1] 호를 고르면 그 호만")
        one = leaders.town_prices("석촌동", "0229", "0009", "203호", "", time.time() + 20)
        check([r["ho"] for r in one["rows"]] == ["203"], f"203 한 건 (실제 {[r['ho'] for r in one['rows']]})")
        none = leaders.town_prices("석촌동", "0229", "0009", "999호", "", time.time() + 20)
        check(none["state"] == "empty_price", f"없는 호 → empty_price (실제 {none['state']})")

        print("[2-2] 공동주택이 아닌 지번 → none(오류 아님)")
        leaders._rp_post = lambda path, data, budget=6.0: (
            [] if path.endswith("getApt.do") else fake_rp(path, data, budget))
        leaders._rp_cache.clear()
        # 단지 목록이 비면 '없음'이 아니라 '응답 없음'과 구분해야 한다: 빈 목록은 slow
        r2 = leaders.town_prices("석촌동", "0229", "0011", "", "", time.time() + 20)
        check(r2["state"] in ("slow", "none"), f"단지 목록이 비면 slow/none (실제 {r2['state']})")

        leaders._rp_post = fake_rp
        leaders._rp_cache.clear()
        r3 = leaders.town_prices("석촌동", "0229", "0011", "", "", time.time() + 20)
        check(r3["state"] == "none", f"목록은 오는데 그 지번 단지가 없으면 none (실제 {r3['state']})")

        print("[3] /api/building/townprice")
        c = leaders.app.test_client()
        r = c.post("/api/building/townprice", json={"dong": "석촌동", "jibun": "229-9"})
        check(r.status_code == 401, f"로그인 전 401 (실제 {r.status_code})")
        r = c.post("/login", data={"pin": "test-pin-1234", "next": "/"}, follow_redirects=False)
        check(r.status_code == 302, "로그인")
        leaders._rp_price_cache.clear()
        r = c.post("/api/building/townprice", json={"dong": "석촌동", "jibun": "229-9"})
        j = r.get_json() or {}
        check(r.status_code == 200 and j.get("ok") is True, f"200 ok (실제 {r.status_code})")
        check(j.get("state") == "ok" and j.get("apt", {}).get("name") == "프라임51",
              "프라임51 단지로 응답")
        row = next((x for x in j.get("rows") or [] if x["ho"] == "203"), {})
        check(row.get("price") == 192000000, "203호 금년 가격이 응답에 담김")
        check(j.get("dong") == "석촌동" and j.get("jibun") == "229-9", "조회한 동·지번 표시")
        r = c.post("/api/building/townprice", json={"dong": "석촌동", "jibun": "229-9"})
        j2 = r.get_json() or {}
        check(j2.get("cached") is True, "두 번째는 기억한 결과")
        r = c.post("/api/building/townprice", json={"dong": "석촌동", "jibun": ""})
        check(r.status_code == 400, f"번지 없음 400 (실제 {r.status_code})")
    finally:
        leaders._rp_post = real_rp
        leaders._rp_cache.clear()
        leaders._rp_price_cache.clear()

    print("[4] 건축물대장이 느릴 때 — 표제부 '응답 지연'을 '건물 없음'으로 적지 않는다")
    real_page, real_geo, real_key = leaders._call_page, leaders.geocode, leaders.current_datakey

    def slow_call(url, params, budget_s=3.5):
        if url.endswith("getBrTitleInfo"):
            return None, "응답 지연", []
        if url.endswith("getBrFlrOulnInfo"):
            return "00", "OK", [{"flrGbCdNm": "지상", "flrNoNm": "2층",
                                 "mainPurpsCdNm": "다세대주택", "area": "35.63"}]
        if url.endswith("getBrHsprcInfo"):
            return "03", "NODATA_ERROR", []
        return "03", "NODATA_ERROR", []

    AREA = [{"dongNm": "프라임51", "hoNm": "203", "flrNoNm": "2층",
             "exposPubuseGbCdNm": "전유", "mainPurpsCdNm": "다세대주택", "area": "27.47"},
            {"dongNm": "프라임51", "hoNm": "203", "flrNoNm": "2층",
             "exposPubuseGbCdNm": "공용", "area": "8.16"}]
    state = {"area_calls": 0}

    def slow_page(url, params, budget_s=3.5):
        if "Pubuse" in url:
            state["area_calls"] += 1
            if state["area_calls"] == 1:      # 첫 시도는 응답 지연
                time.sleep(min(1.0, budget_s))
                return None, "응답 지연", [], 0
            return "00", "", list(AREA), len(AREA)
        return "00", "", [{"dongNm": "프라임51", "hoNm": "203", "flrNoNm": "2층",
                           "mainPurpsCdNm": "다세대주택"}], 1

    leaders.call, leaders._call_page = slow_call, slow_page
    leaders.geocode = lambda a: {"address": "서울특별시 송파구 석촌동 229-9", "lat": 37.5,
                                 "lng": 127.1, "source": "대역"}
    leaders.current_datakey = lambda: "test-key"
    try:
        c = leaders.app.test_client()
        c.post("/login", data={"pin": "test-pin-1234", "next": "/"}, follow_redirects=False)
        t0 = time.time()
        r = c.post("/api/lookup", json={"address": "석촌동 229-9", "refresh": True})
        took = time.time() - t0
        res = (r.get_json() or {}).get("result") or {}
        b = res.get("building") or {}
        units = (b.get("expos") or {}).get("units") or []
        check(r.status_code == 200, f"/api/lookup 200 (실제 {r.status_code})")
        check(len(units) == 1 and units[0]["exclu"] == 27.47 and units[0]["pubuse"] == 8.16,
              f"늦은 첫 응답 뒤 다시 받아 전유 27.47·공용 8.16 (실제 {units})")
        check(state["area_calls"] >= 2, f"전유공용면적을 다시 보냄 (실제 {state['area_calls']}회)")
        notes = " ".join(res.get("notes") or [])
        check("표제부: 응답 지연" in notes or "표제부: 응답" in notes, f"지연을 그대로 알림 ({notes})")
        check("지번 주소로 다시 조회" not in notes, "지연을 '건물 없음'으로 잘못 적지 않음")
        check(took < 20, f"응답 {took:.1f}초")
    finally:
        leaders._call_page, leaders.geocode, leaders.current_datakey = real_page, real_geo, real_key

    print("[5] 한 호실 면적 다시 받기 — 전체 한 장에서 먼저 찾는다")
    real_call = leaders.call
    calls = {"n": 0}

    def no_filter_page(url, params, budget_s=3.5):
        calls["n"] += 1
        return "00", "", list(AREA), len(AREA)

    leaders._call_page = no_filter_page
    leaders.current_datakey = lambda: "test-key"
    try:
        c = leaders.app.test_client()
        c.post("/login", data={"pin": "test-pin-1234", "next": "/"}, follow_redirects=False)
        r = c.post("/api/building/expos/unit",
                   json={"dong": "석촌동", "jibun": "229-9", "dongNm": "프라임51", "hoNm": "203"})
        j = r.get_json() or {}
        check(r.status_code == 200 and j.get("ok") is True, f"200 ok (실제 {r.status_code})")
        u = j.get("unit") or {}
        check(u.get("exclu") == 27.47 and u.get("pubuse") == 8.16,
              f"전유 27.47 / 공용 8.16 (실제 {u.get('exclu')} / {u.get('pubuse')})")
        check(calls["n"] == 1, f"전체 한 장에서 바로 찾음 (실제 {calls['n']}회)")

        print("[5-1] 전체 장에 그 호가 없으면 hoNm으로 좁혀 다시 찾는다")
        calls["n"] = 0

        def other_page(url, params, budget_s=3.5):
            calls["n"] += 1
            if params.get("hoNm"):
                return "00", "", list(AREA), len(AREA)
            other = [{"dongNm": "프라임51", "hoNm": "201", "exposPubuseGbCdNm": "전유", "area": "26.88"}]
            return "00", "", other, 1

        leaders._call_page = other_page
        r = c.post("/api/building/expos/unit",
                   json={"dong": "석촌동", "jibun": "229-9", "dongNm": "프라임51", "hoNm": "203"})
        j = r.get_json() or {}
        u = j.get("unit") or {}
        check(r.status_code == 200 and u.get("exclu") == 27.47,
              f"좁힌 질의로 203호를 찾음 (실제 {r.status_code} {u.get('exclu')})")
        check(calls["n"] >= 2, f"전체 → 좁힌 질의 순 (실제 {calls['n']}회)")
    finally:
        leaders._call_page = real_page

    print()
    if FAILS:
        print(f"{len(FAILS)}개 실패:")
        for f in FAILS:
            print("  -", f)
        sys.exit(1)
    print("모두 통과")


if __name__ == "__main__":
    main()
