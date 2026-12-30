"""📊 송파 시세 · 🏗️ 신축 실거래 기준값 — 국토부 실거래가(RTMS) 연결 시험.

확인하는 것
  [1] 인증키가 없으면 — available=False, 실거래 0건, 화면에 '아직 연결되지 않았습니다'.
  [2] 수집 — 유형(연립·다세대·단독·다가구·상업·업무용)·계약월별로 받아 한 캐시로 모은다.
      · 페이지(totalCount)를 넘겨 끝까지 받는다.
      · 해제(취소)된 거래는 뺀다.
      · 한 유형이 403이어도 나머지 유형은 그대로 쓴다(부분 성공). 상태를 molit.series 에 남긴다.
      · 세 유형이 모두 403이면 실거래는 비되, 화면이 이유(403·활용신청)를 말한다.
  [3] 캐시 — 받은 자료를 settings 에 남기고 6시간 재사용한다(다시 부르지 않는다).
  [4] /api/calc/sise 실거래 집계 — 동·유형·평수·층·연식·대지권 필터, 중위 전용평당가·대지평당가·
      금액, 표본 기간, 준공연도·대지권 확인 건수, 표본 목록(최신순).
  [5] 상가·사무실은 건물주용도로 나누고, 건물은 상업·업무용 전체임을 note 로 밝힌다.
  [6] newbuildRef — 준공 5년 이내 연립·다세대 매매만으로 전용평당가(송파 전체 + 동별).
  [7] 인증키는 화면·응답·로그 어디에도 나오지 않는다.

실행: python3 tests/test_calc_molit.py
"""

import json
import os
import statistics
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.dirname(HERE)

_tmp = tempfile.mkdtemp(prefix="leaders_molit_test_")
os.environ["DATA_DIR"] = _tmp
os.environ["ADMIN_PIN"] = "test-pin-1234"
os.environ["COOKIE_SECURE"] = "0"
os.environ.pop("DATABASE_URL", None)
os.environ.pop("DATA_KEY", None)

sys.path.insert(0, APP_DIR)
import app as leaders  # noqa: E402

PIN = {"X-Admin-Pin": "test-pin-1234"}
KEY = "TESTKEY-molit-0000"
MONTHS = ["202612", "202611", "202610", "202609", "202608", "202607"]


def check(cond, msg):
    if not cond:
        print(f"  ✗ {msg}")
        raise SystemExit(1)
    print(f"  ✓ {msg}")


def login(c):
    r = c.post("/login", data={"pin": "test-pin-1234", "next": "/"})
    check(r.status_code in (302, 303), "팀원 로그인")


def med(vals, nd=1):
    return round(statistics.median(vals), nd)


# ---------------------------------------------------------------- 가짜 응답
# 실제 API 필드 이름 그대로 만들어 넣는다(파싱까지 함께 시험하려고).

def rh(ym, dong, jibun, amount, area, land, year, fl, name="대명빌라",
       gb="중개거래", cancel=""):
    return {"_ym": ym, "umdNm": dong, "jibun": jibun, "dealAmount": f"{amount:,}",
            "excluUseAr": str(area), "landAr": str(land), "buildYear": str(year),
            "floor": fl, "aptNm": name, "dealingGbn": gb, "cdealType": cancel,
            "dealYear": ym[:4], "dealMonth": ym[4:], "dealDay": "05"}


def sh(ym, dong, jibun, amount, floor_ar, land, year, fl, cancel=""):
    return {"_ym": ym, "umdNm": dong, "jibun": jibun, "dealAmount": f"{amount:,}",
            "totalFloorAr": str(floor_ar), "landAr": str(land), "buildYear": str(year),
            "floor": fl, "dealingGbn": "직거래", "cdealType": cancel,
            "dealYear": ym[:4], "dealMonth": ym[4:], "dealDay": "11"}


def nrg(ym, dong, jibun, amount, bld_ar, land, use, fl, year=1995, cancel=""):
    return {"_ym": ym, "umdNm": dong, "jibun": jibun, "dealAmount": f"{amount:,}",
            "buildingAr": str(bld_ar), "plottageAr": str(land), "buildingUse": use,
            "buildingType": "일반", "floor": fl, "buildYear": str(year),
            "dealingGbn": "중개거래", "cdealType": cancel,
            "dealYear": ym[:4], "dealMonth": ym[4:], "dealDay": "20"}


def apt_trade(ym, dong, jibun, amount, area, year, fl, name):
    return {"_ym": ym, "umdNm": dong, "jibun": jibun, "dealAmount": f"{amount:,}",
            "excluUseAr": str(area), "buildYear": str(year), "floor": fl,
            "aptNm": name, "dealingGbn": "중개거래", "cdealType": "",
            "dealYear": ym[:4], "dealMonth": ym[4:], "dealDay": "18"}


ROWS = {
    "RTMSDataSvcRHTrade": [
        # 석촌동
        rh("202611", "석촌동", "157-4", 52000, 59.9, 12.5, 2024, "3", "석촌 대명빌라"),
        rh("202610", "석촌동", "12-3", 61000, 84.9, 16.5, 2019, "2", "석촌 한빛빌라"),
        rh("202608", "석촌동", "40-1", 38000, 39.7, 8.3, 2005, "1", "석촌 노후빌라"),
        # 해제된 거래 — 세면 안 된다
        rh("202611", "석촌동", "77", 99999, 80.0, 20.0, 2020, "4", cancel="O"),
        # 다른 동
        rh("202609", "삼전동", "7", 45000, 49.6, 10.0, 2023, "1", "삼전 다세대"),
        rh("202607", "송파동", "9-2", 72000, 99.2, 20.0, 2022, "4", "송파 연립"),
    ],
    "RTMSDataSvcSHTrade": [
        sh("202611", "방이동", "62-12", 95000, 150.0, 200.0, 1998, "1"),
        sh("202609", "방이동", "62-12", 99000, 150.0, 200.0, 1998, "1"),
    ],
    "RTMSDataSvcNrgTrade": [
        nrg("202611", "석촌동", "229-9", 30000, 33.0, 50.0, "제2종근린생활시설", "1"),
        nrg("202610", "석촌동", "229-9", 45000, 66.0, 80.0, "업무시설", "3"),
        nrg("202609", "문정동", "801", 120000, 165.0, 300.0, "업무시설", "5"),
        nrg("202608", "석촌동", "5", 70000, 100.0, 120.0, "공장", "2"),
        nrg("202607", "석촌동", "5", 71000, 100.0, 120.0, "공장", "2", cancel="O"),
    ],
    "RTMSDataSvcAptTrade": [
        apt_trade("202611", "석촌동", "275", 128000, 84.9, 2020, "8", "석촌 파크빌"),
        apt_trade("202609", "석촌동", "275", 135000, 84.9, 2020, "8", "석촌 파크빌"),
    ],
}


# ---------------------------------------------------------------- 전·월세 가짜 응답
# 실제 API 필드 이름 그대로(deposit·monthlyRent·contractType·useRRRight·excluUseAr·totalFloorAr).

def rh_rent(ym, dong, jibun, dep, rent, area, year, fl, name="대명빌라",
            ct="신규", rr="", htype="다세대", term="25.03~27.03"):
    return {"_ym": ym, "umdNm": dong, "jibun": jibun, "deposit": f"{dep:,}",
            "monthlyRent": str(rent), "excluUseAr": str(area), "buildYear": str(year),
            "floor": fl, "mhouseNm": name, "contractType": ct, "useRRRight": rr,
            "houseType": htype, "contractTerm": term,
            "dealYear": ym[:4], "dealMonth": ym[4:], "dealDay": "13"}


def sh_rent(ym, dong, dep, rent, floor_ar, year, ct="", rr="", htype="다가구"):
    return {"_ym": ym, "umdNm": dong, "deposit": f"{dep:,}", "monthlyRent": str(rent),
            "totalFloorAr": str(floor_ar), "buildYear": str(year), "contractType": ct,
            "useRRRight": rr, "houseType": htype, "contractTerm": "",
            "dealYear": ym[:4], "dealMonth": ym[4:], "dealDay": "09"}


def apt_rent(ym, dong, jibun, dep, rent, area, year, fl, name="파크빌 아파트",
             ct="갱신", rr="사용"):
    return {"_ym": ym, "umdNm": dong, "jibun": jibun, "deposit": f"{dep:,}",
            "monthlyRent": str(rent), "excluUseAr": str(area), "buildYear": str(year),
            "floor": fl, "aptNm": name, "contractType": ct, "useRRRight": rr,
            "contractTerm": "",
            "dealYear": ym[:4], "dealMonth": ym[4:], "dealDay": "22"}


RENT_ROWS = {
    "RTMSDataSvcRHRent": [
        # 석촌동 전세 — 신규 2건(머리값 기준) + 갱신 2건
        rh_rent("202611", "석촌동", "157-4", 25000, 0, 33.1, 2015, "3"),          # 10.0평 신규
        rh_rent("202611", "석촌동", "12-3", 40000, 0, 59.9, 2019, "2"),          # 18.1평 신규
        rh_rent("202610", "석촌동", "40-1", 18000, 0, 28.0, 2004, "2",
                ct="갱신", rr="사용"),                                            # 8.5평 갱신
        rh_rent("202609", "석촌동", "40-1", 19000, 0, 28.0, 2004, "2", ct="갱신"),  # 8.5평 갱신
        # 월세 2건
        rh_rent("202611", "석촌동", "77", 1000, 55, 23.1, 1998, "1", ct="신규"),   # 7.0평
        rh_rent("202608", "삼전동", "7", 1500, 70, 39.7, 2002, "1", ct="신규"),    # 12.0평
    ],
    "RTMSDataSvcSHRent": [
        sh_rent("202611", "방이동", 30000, 0, 150.0, 1998),                        # 연면적 45.4평 전세
        sh_rent("202610", "방이동", 800, 45, 120.0, 2001),                        # 36.3평 월세
    ],
    "RTMSDataSvcAptRent": [
        apt_rent("202611", "석촌동", "275", 60000, 0, 84.9, 2020, "8"),          # 25.7평 전세(갱신)
        apt_rent("202610", "석촌동", "275", 55000, 0, 59.9, 2020, "5", ct="신규", rr=""),  # 18.1평 전세
        apt_rent("202609", "석촌동", "88", 2000, 80, 49.6, 2003, "3", ct="신규", rr=""),   # 15.0평 월세
    ],
}
RENT_ROWS_TOTAL = sum(len(v) for v in RENT_ROWS.values())


def fake_http_factory(rows_by_svc, forbid=(), auth=( ), rent_by_svc=None, paged=None):
    """data.go.kr 흉내 — 유형·계약월·페이지로 잘라 돌려준다."""
    calls = []
    rent_by_svc = rent_by_svc or {}

    def fake(url, params, timeout=9.0):
        svc = url.rsplit("/", 2)[-2]
        ym = params.get("DEAL_YMD")
        page = int(params.get("pageNo") or 1)
        size = int(params.get("numOfRows") or 10)
        calls.append((svc, ym, page))
        if svc in forbid:
            return {"status": 403, "code": None, "msg": "Forbidden", "items": [], "total": 0}
        if svc in auth:
            return {"status": 200, "code": "22", "msg": "일일 조회 한도 초과", "items": [], "total": 0}
        rows = paged if paged is not None else ([r for r in rent_by_svc.get(svc, []) if r["_ym"] == ym]
                                                if svc in rent_by_svc else
                                                [r for r in rows_by_svc.get(svc, []) if r["_ym"] == ym])
        chunk = rows[(page - 1) * size: page * size]
        items = [{k: v for k, v in r.items() if not k.startswith("_")} for r in chunk]
        return {"status": 200, "code": "00", "msg": "OK", "items": items, "total": len(rows)}

    return fake, calls


def use_snapshot(c, rows=ROWS, forbid=(), auth=(), rent_rows=RENT_ROWS):
    """가짜 응답으로 캐시를 만들어 넣는다(실제 외부 호출 없음)."""
    fake, calls = fake_http_factory(rows, forbid=forbid, auth=auth, rent_by_svc=rent_rows)
    leaders.molit_http_get = fake
    leaders.set_setting(leaders.CALC_MOLIT_SETTING, "")
    leaders._molit_mem["data"] = None
    snap = leaders.molit_fetch_all(KEY, months=MONTHS)
    leaders._molit_mem["data"] = snap
    return snap, calls


def main():
    c = leaders.app.test_client()

    print("[1] 인증키가 없으면 — 실거래 미연결로 답하고 화면도 그렇게 말한다")
    check(leaders.current_datakey() == "", "시험 환경에는 인증키가 없다")
    login(c)
    code, html = (lambda r: (r.status_code, r.get_data(as_text=True)))(c.get("/calc"))
    check(code == 200 and "국토부 실거래가 자료가 아직 연결되지 않아" in html,
          "/calc 이 '아직 연결되지 않았습니다'를 숨기지 않는다")
    j = (c.get("/api/calc/load", headers=PIN).get_json() or {})
    check((j.get("molit") or {}).get("available") is False, "available=False")
    check((j.get("molit") or {}).get("count") == 0, "실거래 0건")
    D = (c.get("/api/calc/sise?dong=석촌동&type=빌라·다세대&trade=매매", headers=PIN).get_json() or {}).get("deal") or {}
    check(D.get("n") == 0 and D.get("per_py") is None, "실거래 표본 0건(없는 숫자를 만들지 않는다)")
    check("인증키" in (D.get("note") or "") or D.get("state") == "loading",
          f"이유를 남긴다 (state={D.get('state')})")
    check(leaders.molit_start_refresh() is None, "인증키가 없으면 수집을 시작하지 않는다")

    print("[2] 수집 — 유형·달마다 받고, 해제 거래는 빼고, 403 은 그 유형만 건너뛴다")
    real_key = leaders.current_datakey
    leaders.current_datakey = lambda: KEY
    try:
        snap, calls = use_snapshot(c)
        check(snap["from"] == "2026-07" and snap["to"] == "2026-12",
              f"기간 {snap.get('from')}~{snap.get('to')} (최근 6개월)")
        series = snap["series"]
        check(series["RH"]["state"] == "ok" and series["RH"]["n"] == 5,
              f"연립·다세대 5건 — 해제 1건 제외 (실제 {series['RH']['n']})")
        check(series["SH"]["n"] == 2, f"단독·다가구 2건 (실제 {series['SH']['n']})")
        check(series["NRG"]["n"] == 4, f"상업·업무용 4건 — 해제 1건 제외 (실제 {series['NRG']['n']})")
        check(series["APT"]["n"] == 2, f"아파트 매매 2건 (실제 {series['APT']['n']})")
        check(series["RHR"]["n"] == 6 and series["SHR"]["n"] == 2 and series["APTR"]["n"] == 3,
              f"전·월세 수집 (실제 {series['RHR']['n']}·{series['SHR']['n']}·{series['APTR']['n']})")
        check(len(snap["deals"]) == 13, f"캐시 매매 13건 (실제 {len(snap['deals'])})")
        check(len(snap["rents"]) == RENT_ROWS_TOTAL,
              f"캐시 전·월세 {RENT_ROWS_TOTAL}건 (실제 {len(snap.get('rents') or [])})")
        check(len({(s, m) for s, m, _p in calls}) == 7 * 6, "7유형 × 6개월 = 42회 조회")
        check(all(p == 1 for _s, _m, p in calls), "한 장에 다 들어오면 페이지를 더 부르지 않는다")

        # 전·월세 세부 — 전세/월세 구분, 신규/갱신, 갱신요구권
        rhr = [d for d in snap["rents"] if d.get("t") == "RHR"]
        check(all(d["kind"] in ("전세", "월세") for d in rhr), "전세·월세 구분(kind)")
        check(sum(1 for d in rhr if d["kind"] == "전세") == 4,
              f"연립·다세대 전세 4건 (실제 {sum(1 for d in rhr if d['kind'] == '전세')})")
        check(sum(1 for d in rhr if d["kind"] == "월세") == 2,
              f"연립·다세대 월세 2건 (실제 {sum(1 for d in rhr if d['kind'] == '월세')})")
        check(any(d.get("ct") == "신규" for d in rhr) and any(d.get("ct") == "갱신" for d in rhr),
              "신규·갱신(contractType)을 그대로 남긴다")
        check(any(d.get("rr") == "사용" for d in rhr), "갱신요구권(useRRRight) 사용 건을 남긴다")

        # 페이지 넘김 — totalCount 가 한 장보다 크면 끝까지 받는다
        many = [rh("202611", "석촌동", str(i), 10000 + i, 50.0, 10.0, 2020, "2") for i in range(1200)]
        fake2, calls2 = fake_http_factory({"RTMSDataSvcRHTrade": many})
        leaders.molit_http_get = fake2
        out = leaders.molit_fetch_month(KEY, "RH", "RTMSDataSvcRHTrade",
                                        "getRTMSDataSvcRHTrade", "202611", 9e9)
        check(out["state"] == "ok" and len(out["items"]) == 1200,
              f"1,200건을 3장으로 나눠 모두 받는다 (실제 {len(out['items'])})")
        check([p for _s, _m, p in calls2] == [1, 2, 3], "pageNo 1·2·3")

        # 403 — 그 유형만 비고 나머지는 산다
        snap, _ = use_snapshot(c, forbid=("RTMSDataSvcRHTrade",))
        series = snap["series"]
        check(series["RH"]["state"] == "blocked" and series["RH"]["n"] == 0,
              "연립·다세대 403 → 그 유형만 0건")
        check(series["SH"]["n"] == 2 and series["NRG"]["n"] == 4, "단독·다가구·상업·업무용은 그대로")
        check(series["APT"]["n"] == 2 and series["RHR"]["n"] == 6 and series["SHR"]["n"] == 2
              and series["APTR"]["n"] == 3, "아파트·전월세 유형은 그대로")
        check("403" in series["RH"]["note"] and "활용신청" in series["RH"]["note"],
              "왜 비었는지(403·활용신청) 화면에 적는다")
        check(series["RH"].get("reason") == "HTTP 403", "받은 응답의 사유도 함께 남긴다")
        meta = leaders.calc_molit_meta(snap)
        check(meta["available"] is True and meta["count"] == 8,
              f"인증키는 있고 나머지 매매 8건은 쓴다 (실제 {meta['count']})")
        check(meta["rent_count"] == RENT_ROWS_TOTAL, "전·월세 건수도 머리말에 실린다")
        check(meta["blocked"] == ["연립·다세대 매매"], "막힌 유형을 따로 알려 준다")
        D = leaders.calc_deal_stats(snap, dong="석촌동", tp="빌라·다세대", trade="매매")
        check(D["n"] == 0 and D["state"] == "blocked" and "403" in D["note"],
              "그 유형을 고르면 실거래 자리에 이유가 뜬다")
        nb = leaders.calc_newbuild_ref(snap)
        check(nb["per_py"] is None and nb["state"] == "blocked", "신축 기준값도 이유를 밝힌다")

        # 전·월세 API 403 → unapproved 로 표시하고 매매·다른 전월세는 그대로
        snap, _ = use_snapshot(c, forbid=("RTMSDataSvcAptRent",))
        series = snap["series"]
        check(series["APTR"]["state"] == "unapproved" and "활용신청" in series["APTR"]["note"],
              "아파트 전월세 403 → unapproved")
        check(series["RHR"]["state"] == "ok" and series["RH"]["state"] == "ok",
              "나머지 유형은 그대로 산다")
        D = leaders.calc_deal_stats(snap, dong="석촌동", tp="아파트", trade="전세")
        check(D["n"] == 0 and D["state"] == "unapproved" and "활용신청" in D["note"],
              "아파트 전세 → unapproved 안내")
        D = leaders.calc_deal_stats(snap, dong="석촌동", tp="빌라·다세대", trade="전세")
        check(D["n"] == 4 and D["state"] == "ok", "연립·다세대 전세는 그대로 집계된다")
        D = leaders.calc_deal_stats(snap, dong="석촌동", tp="아파트", trade="매매")
        check(D["n"] == 2 and not D["state"], "아파트 매매는 그대로 집계된다")

        # 모든 유형 403
        snap, _ = use_snapshot(c, forbid=("RTMSDataSvcRHTrade", "RTMSDataSvcSHTrade",
                                          "RTMSDataSvcNrgTrade", "RTMSDataSvcAptTrade",
                                          "RTMSDataSvcRHRent", "RTMSDataSvcSHRent",
                                          "RTMSDataSvcAptRent"))
        meta = leaders.calc_molit_meta(snap)
        check(meta["available"] is True and meta["count"] == 0, "키는 있는데 받은 건 0건")
        check(len(meta["blocked"]) == 7, "일곱 유형 모두 미개방으로 표시")
        check(len(meta["note"]) > 10, "이유를 문장으로 남긴다")

        # 인증 오류(등록되지 않은 키)
        snap, _ = use_snapshot(c, auth=("RTMSDataSvcNrgTrade",))
        check(snap["series"]["NRG"]["state"] == "auth", "키 오류는 blocked 와 구분한다")

    finally:
        leaders.current_datakey = real_key

    print("[3] 캐시 — settings 에 남겨 6시간 재사용하고, 다시 부르지 않는다")
    real_key = leaders.current_datakey
    leaders.current_datakey = lambda: KEY
    try:
        fake, calls = fake_http_factory(ROWS, rent_by_svc=RENT_ROWS)
        leaders.molit_http_get = fake
        leaders.set_setting(leaders.CALC_MOLIT_SETTING, "")
        leaders.set_setting(leaders.CALC_MOLIT_LOCK_SETTING, "")
        leaders._molit_mem["data"] = None
        t = leaders.molit_start_refresh(force=True)
        check(t is not None, "캐시가 비면 수집을 시작한다")
        t.join(25)
        saved = leaders.molit_load_saved()
        check(saved is not None and len(saved["deals"]) == 13 and len(saved["rents"]) == RENT_ROWS_TOTAL,
              "settings 표에 매매 13건·전월세가 남는다")
        check(len(calls) == 42, f"한 번 수집에 42회 (실제 {len(calls)}회)")

        calls.clear()
        leaders._molit_mem["data"] = None            # 프로세스가 새로 떠도(메모리 비움)
        snap2 = leaders.molit_snapshot(wait=0.2)
        check(snap2 is not None and len(snap2["deals"]) == 13 and len(snap2["rents"]) == RENT_ROWS_TOTAL,
              "저장해 둔 자료로 답한다")
        check(calls == [], "6시간 안이면 국토부를 다시 부르지 않는다")

        # 6시간이 지나면 새로 받는다
        old = dict(saved)
        old["at"] = 0.0
        leaders.set_setting(leaders.CALC_MOLIT_SETTING, json.dumps(old, ensure_ascii=False))
        leaders.set_setting(leaders.CALC_MOLIT_LOCK_SETTING, "")
        leaders._molit_mem["data"] = None
        t = leaders.molit_start_refresh()
        check(t is not None, "오래된 캐시면 수집을 시작한다")
        t.join(25)
        check(len(calls) == 42, f"6시간이 지나면 다시 받는다 (실제 {len(calls)}회)")
        check(len((leaders._molit_mem.get('data') or {}).get('deals') or []) == 13
              and len((leaders._molit_mem.get('data') or {}).get('rents') or []) == RENT_ROWS_TOTAL,
              "새로 받은 자료로 바뀐다")
    finally:
        leaders.current_datakey = real_key

    print("[4] /api/calc/sise 실거래 집계 — 필터·중위값·표본")
    real_key = leaders.current_datakey
    leaders.current_datakey = lambda: KEY
    try:
        snap, _ = use_snapshot(c)

        def sise(**kw):
            q = {"dong": "송파 전체", "type": "빌라·다세대", "trade": "매매",
                 "py": "all", "age": "all", "land": "all", "dir": "all", "fl": "전체"}
            q.update(kw)
            return (c.get("/api/calc/sise?" + "&".join(f"{k}={v}" for k, v in q.items()),
                          headers=PIN).get_json() or {})

        j = sise()
        D = j.get("deal") or {}
        check(D.get("n") == 5, f"송파 전체 연립·다세대 매매 5건 (실제 {D.get('n')})")
        per = [52000 / 18.1, 61000 / 25.7, 38000 / 12.0, 45000 / 15.0, 72000 / 30.0]
        check(D.get("per_py") == med(per), f"전용평당 중위 {med(per)} (실제 {D.get('per_py')})")
        lands = [52000 / 3.8, 61000 / 5.0, 38000 / 2.5, 45000 / 3.0, 72000 / 6.0]
        check(D.get("per_land_py") == med(lands), f"대지평당 중위 {med(lands)} (실제 {D.get('per_land_py')})")
        check(D.get("amount") == med([52000, 61000, 38000, 45000, 72000], 0),
              f"중위 금액 (실제 {D.get('amount')})")
        check(D.get("from") == "2026-07-05" and D.get("to") == "2026-11-05",
              f"표본 기간 {D.get('from')}~{D.get('to')}")
        check(D.get("with_year") == 5 and D.get("with_land") == 5,
              "준공연도·대지권 확인 5건")
        check(len(D.get("items") or []) == 5, "표본 목록 5건")
        check(D["items"][0]["date"] == "2026-11-05", "최신 거래가 먼저 온다")
        check(D["items"][0]["kind"] == "매매" and D["items"][0]["amount"] == 52000, "금액·거래구분")
        check(D["items"][0]["py"] == 18.1 and D["items"][0]["land_py"] == 3.8, "전용·대지 평수")
        check(D["items"][0]["year"] == 2024 and D["items"][0]["fl"] == "3", "준공연도·층")
        check(D["items"][-1]["dealing"] or D["items"][-1]["dealing"] == "", "거래구분 글도 함께")
        check(not any("99999" in str(it) for it in D["items"]), "해제된 거래는 목록에도 없다")
        check(leaders.calc_jibun_text("1**") == "지번 비공개"
              and leaders.calc_jibun_text("157-4") == "157-4",
              "가려진 번지(단독·다가구)는 '지번 비공개'로 보여 준다")

        D = sise(dong="석촌동").get("deal") or {}
        check(D.get("n") == 3, f"석촌동만 3건 (실제 {D.get('n')})")

        D = sise(dong="석촌동", py="py20").get("deal") or {}
        check(D.get("n") == 1 and D["items"][0]["py"] == 18.1,
              f"15~20평 1건 (실제 {D.get('n')})")
        D = sise(dong="석촌동", py="py15").get("deal") or {}
        check(D.get("n") == 1 and D["items"][0]["py"] == 12.0,
              f"10~15평 1건 (실제 {D.get('n')})")

        D = sise(age="new").get("deal") or {}
        check(D.get("n") == 3, f"5년 이내(신축) 3건 (실제 {D.get('n')})")
        D = sise(age="mid").get("deal") or {}
        check(D.get("n") == 1 and D["items"][0]["year"] == 2019, f"5~15년 1건 (실제 {D.get('n')})")
        D = sise(age="old").get("deal") or {}
        check(D.get("n") == 1 and D["items"][0]["year"] == 2005, f"15년 이상 1건 (실제 {D.get('n')})")

        D = sise(land="l3").get("deal") or {}
        check(D.get("n") == 1, f"대지 3평 미만 1건 (실제 {D.get('n')})")
        D = sise(land="l5").get("deal") or {}
        check(D.get("n") == 2, f"대지 3~5평 2건 (실제 {D.get('n')})")
        D = sise(land="l8").get("deal") or {}
        check(D.get("n") == 2, f"대지 5~8평 2건 (실제 {D.get('n')})")

        D = sise(fl="3층↑").get("deal") or {}
        check(D.get("n") == 2, f"3층 이상 2건 (실제 {D.get('n')})")
        D = sise(fl="1층").get("deal") or {}
        check(D.get("n") == 2, f"1층 2건 (실제 {D.get('n')})")

        J = sise(type="다가구·단독")
        D = J.get("deal") or {}
        check(D.get("n") == 2 and D["per_py"] == med([95000 / 45.4, 99000 / 45.4]),
              f"단독·다가구는 연면적 평당으로 (실제 {D.get('n')})")
        check(D["items"][0]["dealing"] == "직거래", "직거래 표시")

        J = sise(type="전체")
        check((J.get("deal") or {}).get("n") == 13, "전체 = 네 매매 유형 합(아파트 포함)")

        check((J.get("molit") or {}).get("count") == 13, "응답에 실거래 상태도 함께 실린다")
        check((J.get("molit") or {}).get("rent_count") == RENT_ROWS_TOTAL, "전·월세 건수도 실린다")
        check((J.get("molit") or {}).get("available") is True, "응답 molit.available=True")

        D = sise(type="아파트").get("deal") or {}
        check(D.get("n") == 2, f"아파트 매매 2건 (실제 {D.get('n')})")

        D = sise(trade="전세").get("deal") or {}
        check(D.get("n") == 4 and D.get("state") == "ok" and D.get("mode") == "rent",
              f"전세는 국토부 전월세 실거래로 집계된다 (실제 n={D.get('n')})")
        check((D.get("contracts") or {}).get("new", {}).get("n") == 2
              and (D.get("contracts") or {}).get("renew", {}).get("n") == 2,
              f"신규·갱신이 나뉜다 (실제 {D.get('contracts')})")
        check(D.get("headline") == "신규" and D.get("per_py") == D["contracts"]["new"]["per_py"],
              "머리값은 신규 계약 기준")
        check(any(b["key"] == "r10" and b["n"] >= 1 for b in D.get("buckets") or []),
              "평형(룸)별 요약이 온다")

        D = sise(trade="전세", ct="renew").get("deal") or {}
        check(D.get("n") == 2 and D.get("headline") == "갱신", f"갱신만 2건 (실제 n={D.get('n')})")
        check(D.get("per_py") == D["contracts"]["renew"]["per_py"], "갱신 기준 중위 보증금평당")

        D = sise(trade="전세", ct="new").get("deal") or {}
        check(D.get("n") == 2 and D.get("headline") == "신규", f"신규만 2건 (실제 n={D.get('n')})")

        D = sise(type="다가구·단독", trade="월세").get("deal") or {}
        check(D.get("mode") == "rent" and D.get("kind") == "월세", "월세 모드")

        D = sise(type="상가", trade="전세").get("deal") or {}
        check(D.get("n") == 0 and D.get("state") == "no_type" and "수집 대상이 아닙니다" in (D.get("note") or ""),
              "상가 전세는 전월세 API 대상이 아니라고 밝힌다")
        D = sise(type="오피스텔").get("deal") or {}
        check(D.get("n") == 0 and D.get("state") == "no_type" and "수집 대상이 아닙니다" in (D.get("note") or ""),
              "오피스텔은 수집 대상이 아니라고 밝힌다")

        print("[4-2] 전·월세 수치 — 중위 보증금·월세·평당가·평형별")
        D = sise(trade="전세").get("deal") or {}
        # 연립·다세대 전세 4건: 25000(10.0평)·40000(18.1평) 신규 / 18000·19000(8.5평) 갱신
        check(D.get("amount") == 32500, f"신규 기준 중위 보증금 32500 (실제 {D.get('amount')})")
        check(D.get("per_py") == med([25000 / 10.0, 40000 / 18.1]), f"신규 평당 보증금 (실제 {D.get('per_py')})")
        alls = D["contracts"]["all"]
        check(alls["amount"] == med([25000, 40000, 18000, 19000], 0),
              f"전체 기준 중위 보증금 (실제 {alls['amount']})")
        check(D["contracts"]["renew"]["amount"] == med([18000, 19000], 0), "갱신 중위 보증금")
        buckets = {b["key"]: b for b in D.get("buckets") or []}
        check(buckets["r10"]["n"] == 2 and buckets["r10"]["amount"] == 18500,
              f"5~10평 2건·중위 18500 (실제 {buckets['r10']})")
        check(buckets["r10"]["basis"] == "전체", "신규가 없는 평형대는 전체 기준")
        check(buckets["r10"]["renew_amount"] == med([18000, 19000], 0), "갱신만 따로도 남는다")
        check(buckets["r15"]["n"] == 1 and buckets["r15"]["amount"] == 25000, "10~15평 1건")
        check(buckets["r20"]["n"] == 1 and buckets["r20"]["amount"] == 40000, "15~20평 1건")
        check("r99" not in buckets, "빈 평형대는 내지 않는다")

        D = sise(type="다가구·단독", trade="월세").get("deal") or {}
        check(D.get("n") == 1 and D.get("rent") == 45,
              f"단독·다가구 월세 1건·중위 월세 45 (실제 {D.get('n')}·{D.get('rent')})")
        check(D.get("per_py_rent") == round(45 / (120.0 / 3.305785), 1),
              f"월세 평당 (실제 {D.get('per_py_rent')})")

        print("[5] 상가·사무실·건물 — 건물주용도로 나눈다")
        D = sise(type="상가").get("deal") or {}
        check(D.get("n") == 1 and "근린생활" in D["items"][0]["use"],
              f"상가 = 근린생활 1건 (실제 {D.get('n')})")
        D = sise(type="사무실").get("deal") or {}
        check(D.get("n") == 2 and all("업무" in it["use"] for it in D["items"]),
              f"사무실 = 업무시설 2건 (실제 {D.get('n')})")
        D = sise(type="건물").get("deal") or {}
        check(D.get("n") == 4, f"건물 = 상업·업무용 전체 4건 (실제 {D.get('n')})")
        check("상가·사무실 포함" in (D.get("note") or ""), "건물 집계 범위를 note 로 밝힌다")
        D = sise(type="상가", py="py15").get("deal") or {}
        check(D.get("n") == 1, "상가에도 평수 필터가 걸린다(33㎡ = 10평)")

        print("[6] newbuildRef — 준공 5년 이내 연립·다세대 매매")
        J = (c.get("/api/calc/load", headers=PIN).get_json() or {})
        nb = J.get("newbuildRef") or {}
        check(nb.get("n") == 3, f"신축 3건 (실제 {nb.get('n')})")
        check(nb.get("dong") == "송파 전체", "동 표기 = 송파 전체")
        check(nb.get("per_py") == med([52000 / 18.1, 45000 / 15.0, 72000 / 30.0]),
              f"신축 전용평당 중위 (실제 {nb.get('per_py')})")
        check(nb.get("from") == "2026-07" and nb.get("to") == "2026-12", "기간 6개월")
        check((nb.get("by_dong") or {}).get("석촌동", {}).get("n") == 1, "동별 표본 수")
        check((nb.get("by_dong") or {}).get("석촌동", {}).get("per_py") == med([52000 / 18.1]),
              "동별 전용평당가")
        code, html = (lambda r: (r.status_code, r.get_data(as_text=True)))(c.get("/calc"))
        check("5년 이내 연립·다세대 매매 3건" in html, "0번 카드에 건수가 찍힌다")
        check("만원/평" in html, "0번 카드에 평당가가 찍힌다")
        S = sise()
        check((S.get("newbuildRef") or {}).get("n") == 3, "시세 API 응답에도 신축 기준값")

        print("[7] 인증키는 화면·응답 어디에도 나오지 않는다")
        body = c.get("/calc").get_data(as_text=True)
        check(KEY not in body, "화면 HTML 에 인증키 없음")
        check(KEY not in json.dumps(sise(), ensure_ascii=False), "시세 응답에 인증키 없음")
        check(KEY not in json.dumps(J, ensure_ascii=False), "머리말 응답에 인증키 없음")
        check(KEY not in json.dumps(leaders.molit_load_saved(), ensure_ascii=False),
              "저장한 캐시에 인증키 없음")
    finally:
        leaders.current_datakey = real_key

    print("\n모두 통과")


if __name__ == "__main__":
    main()
