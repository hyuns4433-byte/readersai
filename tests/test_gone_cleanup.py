"""광고 종료(노출종료) 표시·하단 정렬·30일 정리 시험.

- 내 매물·경쟁 매물·주택 모두 광고가 내려간 매물은 지우지 않고 `노출종료`로 표시하고
  목록 맨 아래에 둔다.
- `노출종료`로 표시한 지 30일이 지난 것만 /api/purge-gone 이 지운다.
  (직접 등록한 내 매물은 매물번호가 없어 지우지 않는다)

실행: python3 tests/test_gone_cleanup.py
"""

import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.dirname(HERE)

_tmp = tempfile.mkdtemp(prefix="leaders_gone_test_")
os.environ["DATA_DIR"] = _tmp
os.environ["ADMIN_PIN"] = "test-pin-1234"
os.environ["COOKIE_SECURE"] = "0"
os.environ.pop("DATABASE_URL", None)

sys.path.insert(0, APP_DIR)
import app as leaders  # noqa: E402

PIN = {"X-Admin-Pin": "test-pin-1234"}
TODAY = "2026-12-14"
OLD_DAY = "2026-11-01"          # 30일(11-14)보다 이전 — 정리 대상
NEW_DAY = "2026-12-10"          # 30일 안쪽 — 남아야 한다


def check(cond, msg):
    if not cond:
        print(f"  ✗ {msg}")
        raise SystemExit(1)
    print(f"  ✓ {msg}")


def wipe():
    """시드로 들어온 자료를 비우고 빈 상태에서 시험한다."""
    for t in ("listings", "competitors", "housing"):
        leaders.x(f"DELETE FROM {t}")


def main():
    leaders.app.config["TESTING"] = True
    c = leaders.app.test_client()
    c.get("/healthz")          # init_db + 시드
    wipe()

    print("[1] 로그인 없이는 막힌다")
    r = c.post("/api/listings/mark-gone", json={"date": TODAY, "article_nos": ["1111111111"]})
    check(r.status_code == 401, f"POST /api/listings/mark-gone → 401 (실제 {r.status_code})")
    r = c.post("/api/housing/mark-gone", json={"date": TODAY, "article_nos": ["H-1"]})
    check(r.status_code == 401, f"POST /api/housing/mark-gone → 401 (실제 {r.status_code})")
    r = c.post("/api/purge-gone", json={"date": TODAY})
    check(r.status_code == 401, f"POST /api/purge-gone → 401 (실제 {r.status_code})")

    r = c.post("/login", data={"pin": "test-pin-1234", "next": "/"}, follow_redirects=False)
    check(r.status_code in (302, 303), "관리자 로그인")

    print("[2] 내 매물: 네이버 연동 매물만 '노출종료'로 표시")
    ids = {}
    for key, body in (
        ("naver", {"name": "네이버 연동 매물", "addr": "송파구 방이동 1-1", "dong": "방이동",
                   "type": "상가", "trade": "월세", "price": "1,000/50",
                   "source_url": "https://fin.land.naver.com/articles/1111111111"}),
        ("manual", {"name": "직접 등록 매물", "addr": "송파구 잠실동 2-2", "dong": "잠실동",
                    "type": "사무실", "trade": "월세", "price": "2,000/80"}),
        ("old", {"name": "오래된 네이버 매물", "addr": "송파구 송파동 3-3", "dong": "송파동",
                 "type": "건물", "trade": "매매", "price": "10억",
                 "source_url": "https://fin.land.naver.com/articles/2222222222"}),
    ):
        r = c.post("/api/listings", json=body, headers=PIN)
        check(r.status_code == 200, f"{key} 매물 등록 (실제 {r.status_code})")
        ids[key] = (r.get_json() or {})["item"]["id"]

    r = c.post("/api/listings/mark-gone",
               json={"date": TODAY, "article_nos": ["1111111111", "9999999999"]}, headers=PIN)
    jh = r.get_json() or {}
    check(r.status_code == 200, f"mark-gone → 200 (실제 {r.status_code})")
    check(jh.get("updated") == 1, f"연동 매물 1건만 바뀜 (실제 {jh.get('updated')})")
    check(jh.get("ids") == [ids["naver"]], f"바뀐 id 가 연동 매물 (실제 {jh.get('ids')})")

    j = c.get("/api/load").get_json() or {}
    by_id = {it["id"]: it for it in j.get("listings", [])}
    check(by_id[ids["naver"]]["status"] == "노출종료",
          f"상태 노출종료 (실제 {by_id[ids['naver']]['status']})")
    check(by_id[ids["naver"]]["gone_date"] == TODAY,
          f"종료일 기록 (실제 {by_id[ids['naver']]['gone_date']})")
    check(by_id[ids["manual"]]["status"] == "계약가능", "직접 등록 매물은 그대로")
    check(j.get("counts", {}).get("노출종료") == 1, "상태별 건수에 노출종료 포함")

    print("[3] 내 매물: 활성 먼저, 노출종료는 맨 아래")
    order = [it["id"] for it in j.get("listings", [])]
    check(order[-1] == ids["naver"], f"노출종료 매물이 맨 아래 (실제 {order})")

    print("[4] 되돌리면 다시 활성")
    r = c.post("/api/listings/mark-gone",
               json={"date": "", "undo": True, "article_nos": ["1111111111"]}, headers=PIN)
    check((r.get_json() or {}).get("updated") == 1, "되돌리기 1건")
    j = c.get("/api/load").get_json() or {}
    row = [it for it in j["listings"] if it["id"] == ids["naver"]][0]
    check(row["status"] == "계약가능" and row["gone_date"] == "",
          f"계약가능·종료일 비움 (실제 {row['status']}/{row['gone_date']})")
    c.post("/api/listings/mark-gone",
           json={"date": TODAY, "article_nos": ["1111111111"]}, headers=PIN)

    print("[5] 경쟁 매물: 표시하면 맨 아래")
    r = c.post("/api/competitors/sync", json={"date": TODAY, "mode": "append", "items": [
        {"n": "2667000001", "r": "미소부동산중개", "d": "방이동", "a": "방이동 5-5",
         "t": "상가", "tr": "월세", "p": "1,000/60", "e": 33.1},
        {"n": "2667000002", "r": "모아부동산", "d": "잠실동", "a": "잠실동 6-6",
         "t": "사무실", "tr": "월세", "p": "2,000/90", "e": 66.1},
        {"n": "2667000003", "r": "리더스부동산", "d": "송파동", "a": "송파동 7-7",
         "t": "건물", "tr": "매매", "p": "20억", "e": 165.3},
    ]}, headers=PIN)
    check(r.status_code == 200, f"경쟁 매물 sync (실제 {r.status_code})")
    r = c.post("/api/competitors/mark-gone",
               json={"date": TODAY, "article_nos": ["2667000002"]}, headers=PIN)
    check((r.get_json() or {}).get("updated", 0) >= 1, "경쟁 매물 노출종료 표시")
    j = c.get("/api/competitors").get_json() or {}
    items = j.get("items", [])
    nos = [it[0] for it in items]
    sts = [it[19] for it in items]
    check(len(items) == 3, f"3건 (실제 {len(items)})")
    check(nos[-1] == "2667000002", f"노출종료가 맨 아래 (실제 {nos})")
    check(sts[-1] == "노출종료" and "노출종료" not in sts[:-1],
          f"맨 아래만 노출종료 (실제 {sts})")

    print("[6] 주택: 표시·정렬")
    r = c.post("/api/housing/sync", json={"date": TODAY, "mode": "append", "items": [
        {"n": "H-2001", "d": "방이동", "a": "방이동 11-1", "ht": "다세대", "tr": "전세",
         "p": "2억", "e": 59.8},
        {"n": "H-2002", "d": "잠실동", "a": "잠실동 12-2", "ht": "다가구", "tr": "월세",
         "p": "1,000/50", "e": 49.6},
        {"n": "H-2003", "d": "송파동", "a": "송파동 13-3", "ht": "연립", "tr": "매매",
         "p": "5억", "e": 82.6},
    ]}, headers=PIN)
    check(r.status_code == 200, f"주택 sync (실제 {r.status_code})")
    r = c.post("/api/housing/mark-gone", json={"date": TODAY, "article_nos": ["H-2003"]},
               headers=PIN)
    jh = r.get_json() or {}
    check(jh.get("updated", 0) >= 1, f"주택 노출종료 표시 (실제 {jh.get('updated')})")
    j = c.get("/api/housing").get_json() or {}
    items = j.get("items", [])
    check(items and items[-1]["no"] == "H-2003", f"노출종료가 맨 아래 (실제 {[i['no'] for i in items]})")
    check(items[-1]["st"] == "노출종료" and items[-1]["gd"] == TODAY,
          f"맨 아래만 노출종료 + 종료일 (실제 {items[-1]['st']}/{items[-1]['gd']})")
    check(all(i["st"] == "노출중" for i in items[:-1]), "나머지는 노출중")

    print("[7] 30일 지난 노출종료만 정리")
    # 내 매물: 오래된 네이버 매물을 11-01 에 노출종료로 표시, 직접 등록 매물도 11-01 로 만들어 둔다
    c.post("/api/listings/mark-gone", json={"date": OLD_DAY, "article_nos": ["2222222222"]},
           headers=PIN)
    c.post("/api/listings/%d" % ids["manual"], json={"status": "노출종료"}, headers=PIN)
    leaders.x("UPDATE listings SET gone_date=? WHERE id=?", (OLD_DAY, ids["manual"]))
    # 경쟁 매물: 한 건은 오래된 날짜로, 한 건은 최근 날짜로
    leaders.x("UPDATE competitors SET gone_date=? WHERE article_no=?", (OLD_DAY, "2667000002"))
    c.post("/api/competitors/mark-gone",
           json={"date": NEW_DAY, "article_nos": ["2667000003"]}, headers=PIN)
    # 주택: 한 건 오래된 날짜
    leaders.x("UPDATE housing SET gone_date=? WHERE article_no=?", (OLD_DAY, "H-2003"))

    r = c.post("/api/purge-gone", json={"date": TODAY, "days": 30}, headers=PIN)
    jp = r.get_json() or {}
    check(r.status_code == 200, f"purge → 200 (실제 {r.status_code})")
    check(jp.get("cutoff") == "2026-11-14", f"기준일 30일 전 (실제 {jp.get('cutoff')})")
    d = jp.get("deleted", {})
    check(d.get("competitors") == 1, f"경쟁 매물 1건 정리 (실제 {d.get('competitors')})")
    check(d.get("housing") == 1, f"주택 1건 정리 (실제 {d.get('housing')})")
    check(d.get("listings") == 1, f"내 매물 1건 정리 (실제 {d.get('listings')})")

    j = c.get("/api/load").get_json() or {}
    left = {it["id"]: it for it in j["listings"]}
    check(ids["old"] not in left, "오래된 네이버 매물은 지워짐")
    check(ids["manual"] in left, "직접 등록 매물은 남음(수기 등록 제외)")
    check(ids["naver"] in left, "최근에 표시한 네이버 매물은 남음")

    j = c.get("/api/competitors").get_json() or {}
    nos = [it[0] for it in j.get("items", [])]
    check("2667000002" not in nos, "오래된 경쟁 매물은 지워짐")
    check("2667000003" in nos, "최근에 표시한 경쟁 매물은 남음")

    j = c.get("/api/housing").get_json() or {}
    nos = [it["no"] for it in j.get("items", [])]
    check("H-2003" not in nos, "오래된 주택 매물은 지워짐")
    check("H-2001" in nos and "H-2002" in nos, "활성 주택 매물은 그대로")

    print("[8] /healthz 칸 점검")
    j = c.get("/healthz").get_json() or {}
    check((j.get("columns") or {}).get("ok") is True,
          f"columns.ok (missing={(j.get('columns') or {}).get('missing')})")

    print("\n모두 통과")


if __name__ == "__main__":
    main()
