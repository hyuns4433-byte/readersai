"""✨ 단독 매물 판별 시험 — 경쟁 매물 화면의 `✨ 단독` 배지와 `✨ 단독만` 필터.

같은 주소(지번·도로명)가 내 매물·경쟁 매물을 통틀어 1건뿐이면 `단독`,
번지 없이 동·건물명만 같으면 `단독(추정)`, 다른 부동산도 올렸거나 우리도 올렸으면 배지 없음.

실행: python3 tests/test_solo.py
"""

import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.dirname(HERE)

_tmp = tempfile.mkdtemp(prefix="leaders_solo_test_")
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


def comps(c, day=""):
    url = "/api/competitors" + (("?date=" + day) if day else "")
    j = c.get(url).get_json() or {}
    cols = j.get("cols") or []
    rows = [dict(zip(cols, r)) if isinstance(r, list) else r for r in j.get("items", [])]
    return j, {it.get("n"): it for it in rows}


def sync(c, items, day="2026-12-16"):
    return c.post("/api/competitors/sync",
                  json={"date": day, "mode": "append", "items": items}, headers=PIN)


def comp(no, realtor, addr, dong, **kw):
    it = {"n": no, "r": realtor, "a": addr, "d": dong, "t": "상가", "tr": "월세",
          "p": "2,000/120", "e": 40.0}
    it.update(kw)
    return it


def main():
    leaders.app.config["TESTING"] = True
    c = leaders.app.test_client()
    r = c.post("/login", data={"pin": "test-pin-1234", "next": "/"}, follow_redirects=False)
    check(r.status_code in (302, 303), "로그인")

    print("[0] 응답에 so 칸이 실려 오고 칸 수와 값 수가 맞는다")
    j, items = comps(c)
    cols = j.get("cols") or []
    check("so" in cols, f"cols 에 so 있음 — {cols[-3:]}")
    check(all(len(row) == len(cols) for row in j.get("items", [])), "행마다 칸 수 일치")
    check(j.get("total", 0) > 0, f"기존 경쟁 매물 {j.get('total')}건")

    print("[1] 한 곳만 올린 도로명 주소 → ✨ 단독")
    r = sync(c, [comp("SOLO0001", "테스트공인중개사", "송파구 테스트로1길 9001", "마천동")])
    check(r.status_code == 200, f"sync 200 (실제 {r.status_code})")
    _j, items = comps(c)
    check(items["SOLO0001"]["so"] == "1", f"단독 표시 — {items['SOLO0001']['so']!r}")

    print("[2] 같은 주소에 다른 부동산도 올리면 단독이 아니다")
    sync(c, [comp("SOLO0002", "다른공인중개사", "서울 송파구 테스트로1길 9001", "마천동")])
    _j, items = comps(c)
    check(items["SOLO0001"]["so"] == "", "첫 번째 매물 배지 없음")
    check(items["SOLO0002"]["so"] == "", "두 번째 매물 배지 없음")

    print("[3] 우리(내 매물)도 올린 주소는 단독이 아니다")
    r = c.post("/api/listings", json={
        "name": "테스트 상가", "addr": "서울 송파구 테스트로3길 1234", "dong": "문정동",
        "type": "상가", "trade": "월세", "price": "1,000/80"})
    check(r.status_code in (200, 201), f"내 매물 등록 {r.status_code}")
    sync(c, [comp("SOLO0003", "테스트공인중개사", "송파구 테스트로3길 1234", "문정동")])
    _j, items = comps(c)
    check(items["SOLO0003"]["so"] == "", f"우리 매물과 같은 주소 → 배지 없음 ({items['SOLO0003']['so']!r})")

    print("[4] 지번 주소도 띄어쓰기 차이를 넘어 같은 주소로 본다")
    sync(c, [comp("SOLO0004", "테스트공인중개사", "송파구 잠실동 9001-9", "잠실동")])
    _j, items = comps(c)
    check(items["SOLO0004"]["so"] == "1", "지번 단독 표시")
    sync(c, [comp("SOLO0005", "옆집공인중개사", "서울 송파구 잠실동 9001 - 9", "잠실동")])
    _j, items = comps(c)
    check(items["SOLO0004"]["so"] == "" and items["SOLO0005"]["so"] == "",
          "띄어쓰기가 달라도 같은 지번 → 둘 다 배지 없음")

    print("[4-2] 동 칸이 틀리게 들어와도 주소에 적힌 동으로 같은 집을 묶는다")
    sync(c, [comp("SOLO0008", "테스트공인중개사", "송파구 가락동 9101-1", "석촌동")])
    _j, items = comps(c)
    check(items["SOLO0008"]["so"] == "1", "한 건뿐이면 단독")
    sync(c, [comp("SOLO0009", "옆집공인중개사", "가락동 9101-1", "가락동")])
    _j, items = comps(c)
    check(items["SOLO0008"]["so"] == "" and items["SOLO0009"]["so"] == "",
          "주소는 같은데 동 칸만 다름 → 둘 다 배지 없음")

    print("[5] 번지가 없으면 동·건물명 기준 ✨ 단독(추정)")
    sync(c, [comp("SOLO0006", "테스트공인중개사", "송파구 테스트로7길", "장지동")])
    _j, items = comps(c)
    check(items["SOLO0006"]["so"] == "2", f"단독(추정) — {items['SOLO0006']['so']!r}")
    sync(c, [comp("SOLO0007", "옆집공인중개사", "서울 송파구 테스트로7길", "장지동")])
    _j, items = comps(c)
    check(items["SOLO0006"]["so"] == "" and items["SOLO0007"]["so"] == "",
          "같은 동·건물명에 둘이면 추정 단독도 아니다")

    print("[5-2] 주소 글자가 같은데 동 칸만 다르면 같은 곳으로 본다")
    sync(c, [comp("SOLO0011", "테스트공인중개사", "좌표없음", "")])
    _j, items = comps(c)
    check(items["SOLO0011"]["so"] == "2", f"한 건뿐이면 추정 단독 ({items['SOLO0011']['so']!r})")
    sync(c, [comp("SOLO0012", "옆집공인중개사", "좌표없음", "석촌동")])
    _j, items = comps(c)
    check(items["SOLO0011"]["so"] == "" and items["SOLO0012"]["so"] == "",
          "같은 글자인데 동 칸만 다름 → 둘 다 배지 없음")

    print("[5-3] 로마자로 적은 동(Bangi-dong)도 같은 동으로 묶인다")
    sync(c, [comp("SOLO0013", "테스트공인중개사",
                  "송파구 Bangi-dong, 9101-4 진양빌딩 지하 1층", "방이동")])
    _j, items = comps(c)
    check(items["SOLO0013"]["so"] == "1", "한 건뿐이면 단독")
    sync(c, [comp("SOLO0014", "옆집공인중개사",
                  "송파구 Bangi-dong, 9101-4 진양빌딩 지하 1층", "문정동")])
    _j, items = comps(c)
    check(items["SOLO0013"]["so"] == "" and items["SOLO0014"]["so"] == "",
          "로마자 동 + 지번이 같으면 같은 곳 → 둘 다 배지 없음")

    print("[6] 계약·종료로 내린 매물은 세지 않고, 배지도 달지 않는다")
    r = c.post("/api/competitors/mark-gone",
               json={"date": "2026-12-16", "article_nos": ["SOLO0002"]}, headers=PIN)
    check(r.status_code == 200, f"mark-gone 200 (실제 {r.status_code})")
    _j, items = comps(c)
    check(items["SOLO0001"]["so"] == "1", "남은 한 건이 단독이 된다")
    check(items["SOLO0002"]["so"] == "", "내린 매물에는 배지 없음")
    r = c.post("/api/competitors/mark-gone",
               json={"date": "", "undo": True, "article_nos": ["SOLO0002"]}, headers=PIN)
    check(r.status_code == 200, "되돌리기 200")
    _j, items = comps(c)
    check(items["SOLO0001"]["so"] == "", "되돌리면 다시 단독 아님")

    print("[7] 날짜로 하루만 볼 때도 같은 기준으로 판별한다")
    j, items = comps(c, "2026-12-16")
    check(j.get("total", 0) >= 7, f"그날 {j.get('total')}건")
    check(items["SOLO0001"]["so"] == "", "그날 목록에서도 같은 주소는 단독 아님")
    check(items["SOLO0004"]["so"] == "", "지번 중복도 그대로 반영")
    check(items["SOLO0006"]["so"] == "", "추정 단독도 그대로 반영")

    print("[8] 단독 건수와 목록이 서로 맞는다")
    j, items = comps(c)
    solo = [it for it in items.values() if it.get("so") in ("1", "2")]
    check(len(solo) >= 1, f"단독 {len(solo)}건")
    check(all(it.get("st") != "노출종료" for it in solo), "단독 목록에 계약·종료 매물 없음")
    keys = {}
    for it in solo:
        k, _sure = leaders._solo_key(it.get("d"), it.get("a"))
        keys[k] = keys.get(k, 0) + 1
    check(all(v == 1 for v in keys.values()), f"단독으로 표시된 주소는 모두 한 건뿐 ({len(keys)}곳)")

    print("[9] 판별이 목록·건강 점검을 깨뜨리지 않는다")
    r = c.get("/api/competitors?limit=400&offset=0")
    check(r.status_code == 200, "/api/competitors 200")
    r = c.get("/healthz")
    hj = r.get_json() or {}
    check(r.status_code == 200 and hj.get("ok") is True, "/healthz ok")
    check((hj.get("columns") or {}).get("ok") is True, "columns.ok")

    print("\n모두 통과")


if __name__ == "__main__":
    main()
