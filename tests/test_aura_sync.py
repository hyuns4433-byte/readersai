"""송파아우라 수집 저장 시험 — POST /api/aura/sync → GET /api/aura/summary.

실행: python3 tests/test_aura_sync.py
- X-Admin-Pin 없이는 401
- 구합니다·매물있어요를 저장하면 summary 가 ready=true 로 행·동별 건수를 돌려주는지
- 같은 글(kind, post_no)을 다시 보내면 늘지 않고 값만 갱신되는지
- 유형·거래·평수·동 이름이 화면 값으로 맞춰지는지
- mode=replace 면 그 종류를 통째로 갈아끼우는지
"""

import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.dirname(HERE)

_tmp = tempfile.mkdtemp(prefix="leaders_aura_sync_test_")
os.environ["DATA_DIR"] = _tmp
os.environ["ADMIN_PIN"] = "test-pin-1234"
os.environ["COOKIE_SECURE"] = "0"
os.environ.pop("DATABASE_URL", None)

sys.path.insert(0, APP_DIR)
import app as leaders  # noqa: E402

PIN = {"X-Admin-Pin": "test-pin-1234"}


def check(cond, msg):
    if not cond:
        print(f"  ✗ {msg}")
        raise SystemExit(1)
    print(f"  ✓ {msg}")


ITEMS = [
    {"kind": "want", "no": "5907612", "date": "2026-12-14", "title": "[투룸|매매] 2룸 월세낀 집",
     "text": "2룸 월세낀 집 매물 5억3천까지", "type": "투룸", "trade": "매매", "price": "5억3천까지",
     "dong": "송파1동,석촌역 도보거리", "realtor": "은혜(송22)", "phone": "02-422-0018",
     "url": "https://property2016.cafe24.com/bbs/board.php?bo_table=buy&wr_id=5907612"},
    {"kind": "have", "no": "403758", "date": "2026-12-14", "title": "[3룸,5000/200(관포), 풀옵션]",
     "type": "쓰리룸", "trade": "월세", "price": "5,000/200", "area": "㎡ 평", "dong": "서울 송파구 잠실동",
     "realtor": "연세(잠204-9)", "phone": "02-419-2001"},
    {"kind": "have", "no": "428649", "date": "2026-12-14", "title": "송파역 대로이면",
     "type": "상가점포", "trade": "월세", "price": "1,500/100", "area": "149㎡ 45평", "dong": "서울 송파구 송파동",
     "realtor": "대운(송103-35)"},
]


def main():
    leaders.app.config["TESTING"] = True
    c = leaders.app.test_client()

    print("[1] 잠금")
    r = c.post("/api/aura/sync", json={"items": ITEMS})
    check(r.status_code == 401, f"핀 없이 저장 → 401 (실제 {r.status_code})")

    print("[2] 저장")
    r = c.post("/api/aura/sync", json={"items": ITEMS}, headers=PIN)
    j = r.get_json()
    check(r.status_code == 200 and j.get("ok"), "핀과 함께 저장 → 200 ok")
    check(j["synced"] == 3, f"3건 저장 (실제 {j['synced']})")
    check(j["counts"] == {"want": 1, "have": 2, "my": 0}, f"종류별 건수 {j['counts']}")

    print("[3] 화면 응답")
    j = c.get("/api/aura/summary", headers=PIN).get_json()
    check(j["ready"] is True, "ready=true")
    check(len(j["want"]["rows"]) == 1 and len(j["have"]["rows"]) == 2, "행 수 1·2")
    w = j["want"]["rows"][0]
    check(w["type"] == "투룸" and w["trade"] == "매매", f"구합니다 유형·거래 {w['type']}/{w['trade']}")
    check(w["realtor"] == w["r"] == "은혜(송22)", "부동산 이름 r·realtor 둘 다")
    h = {r["no"]: r for r in j["have"]["rows"]}
    check(h["403758"]["dong"] == "잠실동", f"동 이름 정리 (실제 {h['403758']['dong']})")
    check(h["428649"]["type"] == "상가" and h["428649"]["py"] == 45.0,
          f"상가점포→상가·평수 45 (실제 {h['428649']['type']}·{h['428649']['py']})")
    check(j["have"]["by_dong"].get("잠실동", {}).get("쓰리룸") == 1, "동별 유형 건수")
    check("연세(잠204-9)" in j["realtors"] and "대운(송103-35)" in j["realtors"], "부동산 목록")

    print("[4] 같은 글 다시 (중복 없이 갱신)")
    again = dict(ITEMS[0], price="5억3천까지(2·3층)", dong="송파동")
    r = c.post("/api/aura/sync", json={"items": [again]}, headers=PIN)
    j = c.get("/api/aura/summary", headers=PIN).get_json()
    check(len(j["want"]["rows"]) == 1, "같은 글은 한 건으로 유지")
    check(j["want"]["rows"][0]["price"].endswith("(2·3층)"), "값은 새 것으로 갱신")
    check(j["want"]["rows"][0]["dong"] == "송파동", "동도 갱신")

    print("[5] replace")
    r = c.post("/api/aura/sync", json={"items": [ITEMS[1]], "mode": "replace"}, headers=PIN)
    j = c.get("/api/aura/summary", headers=PIN).get_json()
    check(len(j["have"]["rows"]) == 1 and len(j["want"]["rows"]) == 1,
          "replace 는 그 종류만 갈아끼움")

    print("[6] 빈 items 거절")
    r = c.post("/api/aura/sync", json={"items": []}, headers=PIN)
    check(r.status_code == 400, f"빈 items → 400 (실제 {r.status_code})")

    print("\n모두 통과")


if __name__ == "__main__":
    main()
