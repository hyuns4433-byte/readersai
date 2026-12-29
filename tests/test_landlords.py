"""임대인 DB 탭 · 내 매물 자동 채우기 시험 (2026-12-23).

실행: python3 tests/test_landlords.py

확인하는 것
- /api/landlords* 는 로그인 없이는 하나도 열리지 않는다(401/302). PUBLIC_ENDPOINTS 에 없다.
- CSV(한국어 머리글) 가져오기 → 요약(summary) 숫자가 맞는다.
- sync-listings: 자동 후보(층 일치·단일·층 불명)만 반영하고 다른 층 후보는 건드리지 않는다.
  - 기존 사람 입력값은 덮어쓰지 않는다. 다시 돌려도 중복 줄이 쌓이지 않는다(멱등).
  - 현관/호실 비번은 listings.note 에만 들어가고 listings.memo 는 바뀌지 않는다. PNU 0건.
- 같은 날 같은 키 → 그 날 행 갱신 / 날짜가 다르면 새 행 → 이력 보기(history)에 둘 다.
- 신규(POST)·수정(PUT)·삭제(DELETE), 수정 시 키 충돌 409.
- 손님 공유(/s/, PDF)에 landlord·landlord_phone·tenant·tenant_phone·note·door_password 가 없다.
- healthz 가 landlord_records 표를 점검한다.
"""

import csv
import io
import json
import os
import re
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.dirname(HERE)

_tmp = tempfile.mkdtemp(prefix="leaders_landlord_test_")
os.environ["DATA_DIR"] = _tmp
os.environ["ADMIN_PIN"] = "test-pin-1234"
os.environ["COOKIE_SECURE"] = "0"
os.environ.pop("DATABASE_URL", None)

sys.path.insert(0, APP_DIR)
import app as leaders  # noqa: E402

PIN = {"X-Admin-Pin": "test-pin-1234"}
TODAY = leaders._ll_today()

CSV_HEAD = [
    "기록일", "기록ID", "구분", "동", "지번(원본)", "지번(정규화)", "주소(표준)", "호실/층",
    "임대인명", "연락처1", "연락처2", "임차인명", "임차인연락처", "현관/호실비번(내부전용)",
    "권리금", "확인일", "상태", "원본메모", "확인필요", "확인필요사유", "건물명", "업종",
    "전용(평)", "전용(㎡)", "보증금(만원)", "월세(만원)", "관리비(만원)", "권리금(만원)",
    "EV", "주차", "기간", "담당", "경로", "원본시트", "원본행", "내매물ID", "원본키",
]


def check(cond, msg):
    if not cond:
        print(f"  ✗ {msg}")
        raise SystemExit(1)
    print(f"  ✓ {msg}")


def make_csv(rows):
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=CSV_HEAD)
    w.writeheader()
    for r in rows:
        base = {k: "" for k in CSV_HEAD}
        base.update(r)
        w.writerow(base)
    return "\ufeff" + buf.getvalue()


def mk_listing(c, **kw):
    body = {"name": kw.get("name") or kw.get("addr"), "type": "사무실", "trade": "월세",
            "price": "3,000/150", "memo": "손님용 설명 " + kw.get("addr", ""), "agent": "리더스부동산"}
    body.update(kw)
    r = c.post("/api/listings", json=body, headers=PIN)
    j = r.get_json() or {}
    check(r.status_code == 200 and j.get("ok") is True, f"내 매물 만들기 {body.get('addr')}")
    return j["item"]


def run():
    c = leaders.app.test_client()
    # 시드로 들어간 매물 21건을 비우고 이 시험에서 만든 매물만 쓴다.
    leaders.init_db()
    leaders.x("DELETE FROM listings")
    leaders.x("DELETE FROM landlord_records")

    print("[1] 로그인 없이는 /api/landlords* 전부 막힘")
    anon = leaders.app.test_client()
    for path in ("/api/landlords", "/api/landlords/summary",
                 "/api/landlords/history?dong=석촌동&jibun_norm=275-4&floor_unit=4층"):
        r = anon.get(path)
        check(r.status_code == 401 and (r.get_json() or {}).get("ok") is False,
              f"GET {path} → 401 (실제 {r.status_code})")
    for path, body in (("/api/landlords", {"kind": "사무실", "dong": "석촌동", "jibun_raw": "1-1"}),
                       ("/api/landlords/import", {"records": [{"kind": "사무실"}]}),
                       ("/api/landlords/sync-listings", {"dry_run": True}),
                       ("/api/landlords/sheet-sync", {})):
        r = anon.post(path, json=body)
        check(r.status_code == 401, f"POST {path} → 401 (실제 {r.status_code})")
    check(anon.put("/api/landlords/1", json={}).status_code == 401, "PUT /api/landlords/1 → 401")
    check(anon.delete("/api/landlords/1").status_code == 401, "DELETE /api/landlords/1 → 401")
    bad = c.post("/api/landlords/sync-listings", json={"dry_run": True},
                 headers={"X-Admin-Pin": "wrong-pin"})
    check(bad.status_code == 401, "틀린 X-Admin-Pin → 401")
    for ep in ("landlords_list", "landlords_summary", "landlords_history", "landlords_create",
               "landlords_update", "landlords_delete", "landlords_import",
               "landlords_sync_listings", "landlords_sheet_sync"):
        check(ep not in leaders.PUBLIC_ENDPOINTS, f"PUBLIC_ENDPOINTS 에 {ep} 없음")

    print("[2] CSV(한국어 머리글 37열) 가져오기 → 요약")
    rows = [
        {"기록일": TODAY, "기록ID": "LD-T001", "구분": "사무실", "동": "석촌동", "지번(원본)": "275-4",
         "지번(정규화)": "275-4", "주소(표준)": "석촌동 275-4", "호실/층": "4층",
         "연락처1": "010-7650-8510", "임차인연락처": "010-9121-0205", "현관/호실비번(내부전용)": "비번 1230",
         "확인일": "2023-01-31", "상태": "진행", "원본메모": "렌탈스튜디오", "확인필요": "N",
         "전용(평)": "30", "전용(㎡)": "99.2", "보증금(만원)": "4000", "월세(만원)": "140",
         "관리비(만원)": "10", "담당": "황", "경로": "현장", "원본시트": "사무실", "원본행": "389",
         "내매물ID": "", "원본키": f"{TODAY}|사무실|석촌동|275-4|4층|0|src:사무실:389"},
        {"기록일": TODAY, "기록ID": "LD-T002", "구분": "상가", "동": "석촌동", "지번(원본)": "23-5",
         "지번(정규화)": "23-5", "주소(표준)": "석촌동 23-5", "호실/층": "지하1층",
         "연락처1": "010-3232-2491", "확인일": "2023-04-03", "상태": "진행", "확인필요": "N",
         "원본시트": "상가", "원본행": "57",
         "원본키": f"{TODAY}|상가|석촌동|23-5|지하1층|0|src:상가:57"},
        {"기록일": TODAY, "기록ID": "LD-T003", "구분": "사무실", "동": "잠실동", "지번(원본)": "245-16",
         "지번(정규화)": "245-16", "주소(표준)": "잠실동 245-16", "호실/층": "5층",
         "연락처1": "010-0000-0003", "확인일": "2022-02-19", "상태": "종료", "확인필요": "N",
         "원본시트": "사무실", "원본행": "300",
         "원본키": f"{TODAY}|사무실|잠실동|245-16|5층|0|src:사무실:300"},
        {"기록일": TODAY, "기록ID": "LD-T004", "구분": "사무실", "동": "삼전동", "지번(원본)": "133-17",
         "지번(정규화)": "133-17", "주소(표준)": "삼전동 133-17", "호실/층": "5층",
         "연락처1": "010-2826-9941", "현관/호실비번(내부전용)": "비번0601", "확인일": "2022-05-25",
         "상태": "진행", "확인필요": "N", "원본시트": "사무실", "원본행": "196",
         "원본키": f"{TODAY}|사무실|삼전동|133-17|5층|0|src:사무실:196"},
        {"기록일": TODAY, "기록ID": "LD-T005", "구분": "사무실", "동": "방이동", "지번(원본)": "1-1",
         "지번(정규화)": "1-1", "주소(표준)": "방이동 1-1", "호실/층": "2층",
         "연락처1": "010-0000-0005", "확인일": "2022-01-01", "상태": "보류", "확인필요": "Y",
         "확인필요사유": "시험용", "원본시트": "사무실", "원본행": "400",
         "원본키": f"{TODAY}|사무실|방이동|1-1|2층|0|src:사무실:400"},
    ]
    text = make_csv(rows)
    r = c.post("/api/landlords/import", data=text,
               headers={**PIN, "Content-Type": "text/csv; charset=utf-8"})
    j = r.get_json() or {}
    check(r.status_code == 200 and j.get("inserted") == 5 and j.get("total") == 5,
          f"가져오기 5건 (실제 {j})")
    # 같은 CSV 를 다시 → 갱신 5, 새 행 0
    r = c.post("/api/landlords/import", data=text,
               headers={**PIN, "Content-Type": "text/csv; charset=utf-8"})
    j = r.get_json() or {}
    check(j.get("inserted") == 0 and j.get("updated") == 5, "같은 키 다시 가져오면 갱신만(중복 행 없음)")
    # JSON records 로 한 건 더
    r = c.post("/api/landlords/import", json={"records": [{
        "record_date": TODAY, "record_id": "LD-T006", "kind": "상가", "dong": "송파동",
        "jibun_raw": "106-15", "floor_unit": "1층", "phone1": "010-1234-5678",
        "checked_date": "2022-03-17", "status": "진행", "needs_check": "N",
        "orig_sheet": "상가", "orig_row": 10,
    }]}, headers=PIN)
    j = r.get_json() or {}
    check(j.get("inserted") == 1 and j.get("total") == 6, f"JSON records 가져오기 (실제 {j})")

    s = c.get("/api/landlords/summary", headers=PIN).get_json()
    check(s["total"] == 6 and s["office"] == 4 and s["retail"] == 2,
          f"요약 총 6 · 사무실 4 · 상가 2 (실제 {s['total']}/{s['office']}/{s['retail']})")
    check(s["with_password"] == 2, f"비번 보유 2 (실제 {s['with_password']})")
    check(s["needs_check"] == 1, f"확인필요 1 (실제 {s['needs_check']})")
    check(s["active"] == 4 and s["ended"] == 1, "진행(광고중) 4 · 종료(광고없음) 1")
    check(s["latest_date"] == TODAY and s["all_rows"] == 6, "최신 기록일 · 전체 행 6")
    check(s["dongs"] and s["dongs"][0]["dong"] == "석촌동", "동별 목록")

    print("[3] 목록 검색·필터")
    g = c.get("/api/landlords", headers=PIN).get_json()
    check(g["total"] == 6 and g["count"] == 6 and g["date"] == "all", "기본 목록(전체 보기) 6건 · date=all")
    gl = c.get("/api/landlords?date=latest", headers=PIN).get_json()
    check(gl["total"] == 6 and gl["date"] == TODAY, "date=latest 명시 → 최신 기록일 6건")
    check(c.get("/api/landlords?q=석촌동 275-4", headers=PIN).get_json()["total"] == 1, "q=석촌동 275-4 → 1")
    check(c.get("/api/landlords?q=010-2826", headers=PIN).get_json()["total"] == 1, "q=전화번호 → 1")
    check(c.get("/api/landlords?pw=1", headers=PIN).get_json()["total"] == 2, "pw=1 → 비번 보유 2")
    check(c.get("/api/landlords?kind=상가", headers=PIN).get_json()["total"] == 2, "kind=상가 → 2")
    check(c.get("/api/landlords?status=종료", headers=PIN).get_json()["total"] == 1, "status=종료 → 1")
    check(c.get("/api/landlords?check=Y", headers=PIN).get_json()["total"] == 1, "check=Y → 1")
    check(c.get("/api/landlords?dong=삼전동", headers=PIN).get_json()["total"] == 1, "dong=삼전동 → 1")
    check(c.get("/api/landlords?py=20~40평", headers=PIN).get_json()["total"] == 1, "평형 20~40평 → 1")
    check(c.get("/api/landlords?date=all", headers=PIN).get_json()["total"] == 6, "date=all → 전체 이력")
    got = c.get("/api/landlords?q=LD-T001", headers=PIN).get_json()["items"][0]
    check(got["door_password"] == "비번 1230", "로그인한 관리자에게는 비번 보임")

    print("[4] 내 매물 자동 채우기 — 드라이런 · 실행 · 멱등")
    l1 = mk_listing(c, addr="서울 송파구 석촌동 275-4", dong="석촌동", type="사무실", floor="4/5", pyeong=30)
    l2 = mk_listing(c, addr="서울 송파구 석촌동 23-5", dong="석촌동", type="상가", floor="B1/4", pyeong=12)
    l3 = mk_listing(c, addr="서울 송파구 잠실동 245-16", dong="잠실동", type="사무실", floor="2/5", pyeong=20)
    l4 = mk_listing(c, addr="서울 송파구 삼전동 133-17", dong="삼전동", type="사무실", floor="5/7", pyeong=25)
    l5 = mk_listing(c, addr="서울 송파구 삼전동 133-17", dong="삼전동", type="사무실", floor="3/5", pyeong=25)
    before = {x["id"]: x for x in c.get("/api/load", headers=PIN).get_json()["listings"]}

    d = c.post("/api/landlords/sync-listings", json={"dry_run": True}, headers=PIN).get_json()
    check(d["ok"] and d["dry_run"] is True, "드라이런 200")
    check(d["counts"]["auto_floor"] == 3 and d["counts"]["auto_unknown"] == 0
          and d["counts"]["auto_total"] == 3,
          f"자동 후보 3건(층 일치) (실제 {d['counts']})")
    check(d["counts"]["other_floor"] == 2 and d["counts"]["matched"] == 5,
          f"다른 층 후보 2 · 매칭 5 (실제 {d['counts']})")
    auto_ids = sorted(p["listing_id"] for p in d["plans"] if p["auto"])
    check(auto_ids == sorted([l1["id"], l2["id"], l4["id"]]), "자동 대상 = 층이 맞는 3건만")
    # 드라이런은 아무것도 바꾸지 않는다
    mid = {x["id"]: x for x in c.get("/api/load", headers=PIN).get_json()["listings"]}
    check(mid[l1["id"]]["note"] == "" and mid[l1["id"]]["landlord_phone"] == "", "드라이런은 DB 무변경")

    a = c.post("/api/landlords/sync-listings", json={"dry_run": False}, headers=PIN).get_json()
    check(a["applied"] == 3 and sorted(a["applied_ids"]) == auto_ids,
          f"실행 → 3건 반영 (실제 {a.get('applied')} {a.get('applied_ids')})")
    check(a["password_in_note"] == 2, f"비번이 note 에 들어간 건 2 (실제 {a['password_in_note']})")
    after = {x["id"]: x for x in c.get("/api/load", headers=PIN).get_json()["listings"]}
    check(after[l1["id"]]["landlord_phone"] == "010-7650-8510", "L1 임대인 전화 채움")
    check(after[l1["id"]]["tenant_phone"] == "010-9121-0205", "L1 임차인 전화 채움")
    check("LD-T001" in after[l1["id"]]["note"] and "비번 1230" in after[l1["id"]]["note"],
          "L1 note 에 기록ID·비번")
    check(after[l1["id"]]["memo"] == before[l1["id"]]["memo"], "L1 매물 설명(memo) 불변")
    check(after[l2["id"]]["landlord_phone"] == "010-3232-2491", "L2(상가 지하1층) 채움")
    check("비번" not in after[l2["id"]]["note"], "L2 비번 없는 기록")
    check(after[l4["id"]]["landlord_phone"] == "010-2826-9941", "L4 채움")
    check("비번 0601" in after[l4["id"]]["note"], "L4 note 에 비번 0601 (중복 '비번 비번' 없음)")
    check("비번 비번" not in after[l4["id"]]["note"], "note 표기 깔끔")
    for lid in (l3["id"], l5["id"]):
        check(after[lid] == before[lid], f"다른 층 후보 #{lid} 는 손대지 않음(전화·note 비움)")
    check(all("비번" not in (x.get("memo") or "") for x in after.values()), "어떤 memo 에도 비번 없음")
    check(all("PNU" not in (x.get("memo") or "") and "PNU" not in (x.get("note") or "")
              for x in after.values()), "memo·note 에 PNU 0건")
    changed = [i for i in after if after[i] != before[i]]
    check(sorted(changed) == auto_ids, "바뀐 매물은 정확히 그 3건")

    a2 = c.post("/api/landlords/sync-listings", json={"dry_run": False}, headers=PIN).get_json()
    check(a2["applied"] == 0 and a2["counts"]["protected"] == 3,
          f"다시 돌리면 0건(기존 입력값 보호) (실제 {a2['counts']})")
    after2 = {x["id"]: x for x in c.get("/api/load", headers=PIN).get_json()["listings"]}
    check(all((after2[i]["note"] or "").count("[임대인DB") <= 1 for i in after2), "note 자동 줄 중복 없음")
    check(leaders.get_setting("landlord_sheet_dirty_at") != "", "시트 동기화 표시(dirty) 남음")

    print("[5] 날짜별 이력 — 같은 날 갱신 · 다른 날 새 행")
    base = {"kind": "상가", "dong": "풍납동", "jibun_raw": "77-7", "floor_unit": "2층",
            "status": "진행", "source": "app"}
    r1 = c.post("/api/landlords", json=dict(base, phone1="010-1111-1111"), headers=PIN)
    j1 = r1.get_json()
    check(r1.status_code == 200 and j1.get("created") is True, "신규 등록(POST) → 새 행")
    rid = j1["id"]
    check(str(j1["item"]["record_id"]).startswith("LD-A"), "앱 등록 기록ID 자동(LD-A…)")
    r2 = c.post("/api/landlords", json=dict(base, phone1="010-2222-2222"), headers=PIN)
    j2 = r2.get_json()
    check(j2["id"] == rid and j2["created"] is False, "같은 날 같은 키 → 같은 행 갱신")
    check(j2["item"]["phone1"] == "010-2222-2222", "바뀐 값으로 갱신")
    # 날짜가 다르면(어제) 새 행
    r3 = c.post("/api/landlords", json=dict(base, record_date="2026-12-22", phone1="010-3333-3333"),
                headers=PIN)
    j3 = r3.get_json()
    check(j3["id"] != rid and j3["created"] is True, "날짜가 다르면 새 행 추가")
    hist = c.get("/api/landlords/history?dong=풍납동&jibun_norm=77-7&floor_unit=2층&kind=상가",
                 headers=PIN).get_json()
    dates = [x["record_date"] for x in hist["items"]]
    check(hist["count"] == 2 and dates == ["2026-12-22", TODAY], f"이력 2행 날짜순 (실제 {dates})")
    # 오늘 날짜로 앱에서 만든 행이 하나 늘어 최신 목록은 7건, 전체 보기는 어제 행까지 8건
    g2 = c.get("/api/landlords", headers=PIN).get_json()
    check(g2["total"] == 8 and g2["date"] == "all", f"기본(전체 보기) 8건 (실제 {g2['total']})")
    check(g2["items"][0]["id"] == rid and g2["items"][0]["record_date"] == TODAY,
          "최신 등록건이 맨 위(record_date DESC, id DESC)")
    gl2 = c.get("/api/landlords?date=latest", headers=PIN).get_json()
    check(gl2["total"] == 7 and gl2["date"] == TODAY, f"오늘 날짜 최신 목록 7건 (실제 {gl2['total']})")
    sp = c.get("/api/landlords/summary", headers=PIN).get_json()
    check(sp["total"] == 8 and sp["all_rows"] == 8 and sp["date"] == "all",
          f"기본 요약은 전체 8건 기준 (실제 {sp['total']}/{sp['all_rows']})")
    spl = c.get("/api/landlords/summary?date=latest", headers=PIN).get_json()
    check(spl["total"] == 7 and spl["date"] == TODAY, f"summary?date=latest → 7건 (실제 {spl['total']})")
    spd = c.get("/api/landlords/summary?date=2026-12-22", headers=PIN).get_json()
    check(spd["total"] == 1 and spd["date"] == "2026-12-22", f"summary?date=2026-12-22 → 1건 (실제 {spd['total']})")
    check(c.get("/api/landlords?q=010-2222-2222", headers=PIN).get_json()["total"] == 1,
          "갱신된 오늘 행 검색(전체 보기)")
    check(c.get("/api/landlords?date=latest&q=010-3333-3333", headers=PIN).get_json()["total"] == 0,
          "어제 행은 date=latest 목록에 없음")
    check(c.get("/api/landlords?q=010-3333-3333", headers=PIN).get_json()["total"] == 1,
          "기본(전체 보기)에는 어제 행도 있음")
    check(c.get("/api/landlords?date=all&q=풍납동 77-7", headers=PIN).get_json()["total"] == 2,
          "date=all 이면 어제·오늘 이력 2건")

    print("[6] 수정(PUT) · 키 충돌 409 · 삭제(DELETE)")
    r = c.put(f"/api/landlords/{rid}", json={"phone1": "010-9999-9999", "memo_raw": "수정 메모"},
              headers=PIN)
    j = r.get_json()
    check(r.status_code == 200 and j["item"]["phone1"] == "010-9999-9999"
          and j["item"]["record_date"] == TODAY, "PUT 수정 · 기록일 유지")
    # 키 충돌: 오늘 앱에서 만든 다른 행(풍납동 88-8 3층)과 같은 키가 되도록 바꾼다 → 409
    rb = c.post("/api/landlords", headers=PIN, json={
        "kind": "상가", "dong": "풍납동", "jibun_raw": "88-8", "floor_unit": "3층", "phone1": "010-7777-7777"
    }).get_json()
    r = c.put(f"/api/landlords/{rid}",
              json={"dong": "풍납동", "jibun_raw": "88-8", "floor_unit": "3층", "kind": "상가"},
              headers=PIN)
    check(r.status_code == 409, f"같은 날짜·주소·층으로 바꾸면 409 (실제 {r.status_code})")
    r = c.delete(f"/api/landlords/{rid}", headers=PIN)
    check(r.status_code == 200 and (r.get_json() or {}).get("ok") is True, "DELETE 삭제")
    check(c.delete(f"/api/landlords/{rid}", headers=PIN).status_code == 404, "이미 지운 행은 404")
    check(c.delete(f"/api/landlords/{rb['id']}", headers=PIN).status_code == 200, "시험용 둘째 행 정리")
    check(c.put("/api/landlords/999999", json={"phone1": "x"}, headers=PIN).status_code == 404,
          "없는 행 PUT → 404")

    print("[7] 손님 공유(/s/·PDF)에 민감정보 미노출")
    # 매물에 임대인·임차인·비번 메모가 들어 있는 상태에서 손님 링크를 만든다.
    l1_now = {x["id"]: x for x in c.get("/api/load", headers=PIN).get_json()["listings"]}[l1["id"]]
    check(l1_now["landlord_phone"] == "010-7650-8510" and "비번 1230" in l1_now["note"],
          "공유 직전 매물에 민감정보가 있다")
    item = {
        "mine": True, "name": l1_now["name"], "addr": l1_now["addr"], "dong": l1_now["dong"],
        "type": l1_now["type"], "trade": l1_now["trade"], "price": l1_now["price"],
        "pyeong": l1_now["pyeong"], "floor": l1_now["floor"], "memo": l1_now["memo"],
        "source_url": l1_now["source_url"], "key_money": l1_now["key_money"],
        # 악의적으로 민감 칸을 함께 보내도 서버가 화이트리스트로 버려야 한다.
        "landlord": "윤길중", "landlord_phone": l1_now["landlord_phone"],
        "tenant": "꽈배기", "tenant_phone": l1_now["tenant_phone"],
        "note": l1_now["note"], "door_password": "비번 1230",
    }
    r = c.post("/api/shares", json={"title": "임대인 DB 노출 시험", "items": [item]}, headers=PIN)
    j = r.get_json() or {}
    sid = j.get("id")
    check(r.status_code == 200 and sid, "손님 공유 링크 생성")
    guest = leaders.app.test_client()
    body = guest.get(f"/s/{sid}").get_data(as_text=True)
    for secret in ("010-7650-8510", "010-9121-0205", "비번 1230", "LD-T001", "윤길중", "꽈배기"):
        check(secret not in body, f"/s/ 화면에 '{secret}' 없음")
    pdf = guest.get(f"/s/{sid}.pdf")
    check(pdf.status_code == 200, "손님 PDF 200")
    pdf_bytes = pdf.get_data()
    check("석촌동" in pdf_bytes.decode("utf-8", "ignore") or len(pdf_bytes) > 1000, "PDF 내용 있음")
    for secret in ("010-7650-8510", "010-9121-0205", "비번 1230", "LD-T001"):
        check(secret.encode("utf-8") not in pdf_bytes, f"PDF 에 '{secret}' 없음")
    # 저장된 공유 payload 에도 민감 칸이 없다
    row = leaders.q("SELECT payload FROM shares WHERE id=?", (sid,))[0]
    stored = json.loads(row["payload"])[0]
    for k in ("landlord", "landlord_phone", "tenant", "tenant_phone", "note", "door_password"):
        check(k not in stored, f"공유 payload 에 '{k}' 칸 없음")
    # 손님 템플릿에 민감 칸 이름이 없다
    for tpl in ("share.html", "building_share.html"):
        txt = open(os.path.join(APP_DIR, "templates", tpl), encoding="utf-8").read()
        for k in ("landlord_phone", "tenant_phone", "door_password"):
            check(k not in txt, f"{tpl} 에 {k} 없음")

    print("[8] healthz · 임대인 DB 탭 HTML")
    h = anon.get("/healthz").get_json()
    check(h.get("ok") is True and h.get("columns", {}).get("ok") is True,
          "healthz ok · columns ok")
    check("table.landlord_records" not in (h.get("columns", {}).get("missing") or []),
          "healthz 누락 목록에 landlord_records 없음")
    page = c.get("/", headers=PIN).get_data(as_text=True)
    check('data-tab="landlord"' in page and 'id="viewLandlord"' in page, "임대인 DB 탭·뷰 있음")
    check("id=\"llBack\"" in page and "id=\"llHistBack\"" in page, "등록/수정·이력 모달 있음")
    check("loadLandlords" in page and "api/landlords/summary" in page, "탭 불러오기 스크립트 있음")
    check('id="llDate"' in page and '기록일: 전체' in page, "기록일 드롭다운 있음")

    print("\n모두 통과 ✓")


if __name__ == "__main__":
    run()
