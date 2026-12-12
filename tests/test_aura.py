"""송파아우라 탭 시험 — 상단 메뉴·두 화면 틀·빈 상태 응답.

실행: python3 tests/test_aura.py
- 로그인해야만 열리는지(기존 잠금이 그대로인지)
- / 에 '송파아우라' 탭과 '구합니다'·'매물있어요' 화면 틀이 있는지
- 기존 탭 3개(내 매물·경쟁 매물·공적장부)가 그대로 있는지
- /api/aura/summary 가 ready=false 빈 모양으로 답하는지
"""

import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.dirname(HERE)

_tmp = tempfile.mkdtemp(prefix="leaders_aura_test_")
os.environ["DATA_DIR"] = _tmp
os.environ["ADMIN_PIN"] = "test-pin-1234"
os.environ["COOKIE_SECURE"] = "0"
os.environ.pop("DATABASE_URL", None)

sys.path.insert(0, APP_DIR)
import app as leaders  # noqa: E402


def check(cond, msg):
    if not cond:
        print(f"  ✗ {msg}")
        raise SystemExit(1)
    print(f"  ✓ {msg}")


def main():
    leaders.app.config["TESTING"] = True

    print("[1] 로그인 전 잠금")
    c = leaders.app.test_client()
    r = c.get("/api/aura/summary", headers={"Accept": "application/json"})
    check(r.status_code == 401, f"로그인 전 /api/aura/summary → 401 (실제 {r.status_code})")
    r = c.get("/")
    check(r.status_code == 302 and "/login" in r.headers.get("Location", ""),
          "로그인 전 화면 요청 → /login")

    print("[2] 로그인 후 화면")
    r = c.post("/login", data={"pin": "test-pin-1234", "next": "/"}, follow_redirects=False)
    check(r.status_code in (302, 303), f"로그인 → 리다이렉트 (실제 {r.status_code})")
    r = c.get("/")
    check(r.status_code == 200, f"GET / → 200 (실제 {r.status_code})")
    html = r.get_data(as_text=True)
    for needle in [
        'data-tab="aura"', ">송파아우라<",
        'id="viewAura"',
        'data-aura="want"', 'data-aura="have"',
        ">구합니다<", ">매물있어요<",
        'id="awType"', 'id="awTrade"', 'id="awDate"', 'id="awPy"',
        'id="awTypeChips"', 'id="awTradeChips"', 'id="awCount"',
        'id="ahMatrix"', 'id="ahDong"', 'id="ahType"', 'id="ahTrade"', 'id="ahPy"',
        "포룸", "희망 평수", "전용 평수", "전체 평수", "10~20평", "30평 이상",
        "송파아우라 연동 전입니다.",
        "내일 로그인 후 ‘구합니다’ 글이 룸·금액별로 정리되어 표시됩니다.",
        "내일 로그인 후 동별 ‘매물있어요’ 현황이 정리되어 표시됩니다.",
    ]:
        check(needle in html, f"화면에 {needle} 있음")

    print("[3] 기존 탭·화면은 그대로")
    for needle in ['data-tab="board"', 'data-tab="rivals"', 'data-tab="ledger"',
                   'id="viewBoard"', 'id="viewRivals"', 'id="viewLedger"',
                   ">내 매물", ">경쟁 매물", ">공적장부<"]:
        check(needle in html, f"기존 {needle} 유지")

    print("[4] 빈 상태 API")
    r = c.get("/api/aura/summary")
    check(r.status_code == 200, f"GET /api/aura/summary → 200 (실제 {r.status_code})")
    j = r.get_json() or {}
    check(j.get("ok") is True, "ok=true")
    check(j.get("ready") is False, "ready=false (게시글 연동 전)")
    check(j.get("source", "").startswith("송파아우라"), f"source 표기: {j.get('source')}")
    check((j.get("want") or {}).get("rows") == [], "want.rows 는 빈 배열")
    check((j.get("have") or {}).get("rows") == [], "have.rows 는 빈 배열")
    check((j.get("have") or {}).get("by_dong") == {}, "have.by_dong 는 빈 객체")
    check(j.get("types") == ["원룸", "투룸", "쓰리룸", "포룸", "상가", "사무실", "건물·주택"],
          f"유형 목록(포룸 포함): {j.get('types')}")
    check(j.get("py_bands") == ["~10평", "10~20평", "20~30평", "30평 이상"],
          f"평수 구간: {j.get('py_bands')}")

    print("[5] 기존 API도 그대로")
    r = c.get("/api/load")
    check(r.status_code == 200, f"GET /api/load → 200 (실제 {r.status_code})")
    j = r.get_json() or {}
    check("listings" in j and "comp" in j, "/api/load 응답 모양 유지")

    print("\n모두 통과")


if __name__ == "__main__":
    main()
