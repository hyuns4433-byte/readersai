"""접근 잠금 시험 — 로그인 없이 열리는 곳·막히는 곳, 비밀번호 비교, 세션 쿠키, 무차별 대입 잠금.

실행: python3 tests/test_auth.py
"""

import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.dirname(HERE)

_tmp = tempfile.mkdtemp(prefix="leaders_auth_test_")
os.environ["DATA_DIR"] = _tmp
os.environ["ADMIN_PIN"] = "test-pin-1234"
os.environ.pop("COOKIE_SECURE", None)   # 기본값(1) → Secure 쿠키가 붙는지 본다
os.environ.pop("DATABASE_URL", None)

sys.path.insert(0, APP_DIR)
import app as leaders  # noqa: E402

PIN_OK = {"X-Admin-Pin": "test-pin-1234"}
PIN_BAD = {"X-Admin-Pin": "test-pin-0000"}

BLOCKED_GET = [
    "/", "/api/load", "/api/competitors", "/api/housing", "/api/aura",
    "/api/aura/summary", "/api/listings.xlsx", "/api/article-lookup?q=2664323309",
]
BLOCKED_POST = [
    "/api/listings", "/api/settings", "/api/lookup", "/api/shares",
    "/api/building/pdf", "/api/building/shares", "/api/building/expos/unit",
    "/api/building/townprice", "/api/aura/sync", "/api/competitors/sync",
    "/api/competitors/mark-gone", "/api/housing/sync",
]


def check(cond, msg):
    if not cond:
        print(f"  ✗ {msg}")
        raise SystemExit(1)
    print(f"  ✓ {msg}")


def reset_fails():
    with leaders._fail_lock:
        leaders._fail.clear()


def run():
    c = leaders.app.test_client()

    print("로그인 전 — 페이지·API 전부 잠김")
    for path in BLOCKED_GET:
        r = c.get(path)
        check(r.status_code in (302, 401), f"GET {path} → {r.status_code}")
        if r.status_code == 302:
            check("/login" in (r.headers.get("Location") or ""), f"GET {path} → /login 으로")
    for path in BLOCKED_POST:
        r = c.post(path, json={})
        check(r.status_code == 401, f"POST {path} → {r.status_code} (401 이어야 함)")
        check((r.get_json() or {}).get("ok") is False, f"POST {path} → ok:false")
    r = c.put("/api/listings/1", json={})
    check(r.status_code == 401, f"PUT /api/listings/1 → {r.status_code}")
    r = c.delete("/api/listings/1")
    check(r.status_code == 401, f"DELETE /api/listings/1 → {r.status_code}")

    print("로그인 없이 열려야 하는 곳")
    r = c.get("/login")
    check(r.status_code == 200 and "비밀번호" in r.get_data(as_text=True), "/login 200")
    r = c.get("/healthz")
    body = r.get_data(as_text=True)
    check(r.status_code == 200 and (r.get_json() or {}).get("ok") is True, "/healthz 200 ok")
    check("test-pin-1234" not in body, "/healthz 에 비밀번호가 없다")
    check("임대인" not in body and "landlord" not in body, "/healthz 에 매물 내용이 없다")
    r = c.get("/s/없는링크1234")
    check(r.status_code == 404, f"/s/<없는 id> → {r.status_code} (자료 없음만)")
    r = c.get("/b/없는링크1234")
    check(r.status_code == 404, f"/b/<없는 id> → {r.status_code}")
    r = c.get("/b/없는링크1234.pdf")
    check(r.status_code == 404, f"/b/<없는 id>.pdf → {r.status_code}")
    r = c.get("/nope")
    check(r.status_code == 404, f"없는 주소 /nope → {r.status_code}")
    r = c.get("/api/nope")
    check(r.status_code == 401, f"없는 API /api/nope → {r.status_code} (자료 없음)")

    print("/healthz — DB 오류 때 문구가 새지 않는지")
    orig_q = leaders.q

    def boom(*a, **k):
        raise RuntimeError("password authentication failed for user leaders_secret_user")

    leaders.q = boom
    try:
        r = c.get("/healthz")
        body = r.get_data(as_text=True)
        check(r.status_code == 500 and "check_failed" in body, "DB 오류 → 500 check_failed")
        check("leaders_secret_user" not in body, "DB 계정·접속 정보가 화면에 없다")
    finally:
        leaders.q = orig_q

    print("자동 동기화용 X-Admin-Pin 헤더")
    r = c.get("/api/load", headers=PIN_BAD)
    check(r.status_code == 401, f"틀린 헤더 → {r.status_code}")
    r = c.get("/api/load", headers=PIN_OK)
    check(r.status_code == 200, f"맞는 헤더 → {r.status_code}")
    r = c.get("/api/load", headers={"X-Admin-Pin": " test-pin-1234 "})
    check(r.status_code == 200, "앞뒤 공백이 있어도 같은 비밀번호로 인정")

    print("비밀번호 비교 (상수 시간)")
    check(hasattr(leaders, "_pin_matches"), "hmac.compare_digest 비교 함수가 있다")
    check(leaders._pin_matches("test-pin-1234") is True, "맞는 비밀번호 → True")
    check(leaders._pin_matches("test-pin-12345") is False, "한 글자 긴 비밀번호 → False")
    check(leaders._pin_matches("한글비밀번호") is False, "한글 입력도 오류 없이 False")
    check(leaders._pin_matches("") is False, "빈 값 → False")

    print("로그인 화면")
    reset_fails()
    r = c.post("/login", data={"pin": "틀린비밀번호", "next": "/"})
    check(r.status_code == 302 and "/login" in (r.headers.get("Location") or ""), "틀린 비밀번호 → /login 으로 되돌림")
    check(not r.headers.getlist("Set-Cookie"), "틀린 비밀번호에는 세션 쿠키를 주지 않음")
    r = c.get("/api/load")
    check(r.status_code == 401, "틀린 비밀번호 뒤에도 API 는 잠김")

    r = c.post("/login", data={"pin": "test-pin-1234", "next": "/"})
    loc = r.headers.get("Location") or ""
    check(r.status_code == 302 and loc.endswith("/"), f"맞는 비밀번호 → {loc}")
    cookies = "; ".join(r.headers.getlist("Set-Cookie"))
    check("HttpOnly" in cookies, "세션 쿠키 HttpOnly")
    check("Secure" in cookies, "세션 쿠키 Secure")
    check("SameSite=Lax" in cookies, "세션 쿠키 SameSite=Lax")
    check("test-pin-1234" not in cookies, "쿠키에 비밀번호가 들어가지 않음")
    r = c.get("/")
    check(r.status_code == 200, "로그인 뒤 / 200")
    r = c.get("/api/load")
    check(r.status_code == 200, "로그인 뒤 /api/load 200")

    print("로그인 뒤 돌아갈 주소 (열린 이동 차단)")
    r = c.post("/login", data={"pin": "test-pin-1234", "next": "//evil.example.com"})
    check((r.headers.get("Location") or "") == "/", f"next=//evil.example.com → {r.headers.get('Location')}")
    r = c.post("/login", data={"pin": "test-pin-1234", "next": "https://evil.example.com"})
    check((r.headers.get("Location") or "") == "/", "next=https://... → /")
    r = c.post("/login", data={"pin": "test-pin-1234", "next": "/api/load"})
    check((r.headers.get("Location") or "") == "/api/load", "next=/api/load → 그대로 (사이트 안 경로)")
    r = c.get("/login?next=//evil.example.com")
    check('value="//evil.example.com"' not in r.get_data(as_text=True), "로그인 화면도 바깥 주소를 되돌려 주지 않음")

    print("세션 고정 방지")
    with c.session_transaction() as s:
        s["before_login"] = "x"
    r = c.post("/login", data={"pin": "test-pin-1234", "next": "/"})
    check(r.status_code == 302, "다시 로그인")
    with c.session_transaction() as s:
        check("before_login" not in s, "로그인 전 세션 값은 지워짐")
        check(s.get("admin") is True, "admin 세션은 남음")

    print("로그아웃")
    r = c.get("/logout")
    check(r.status_code == 302, "로그아웃 302")
    r = c.get("/api/load")
    check(r.status_code == 401, "로그아웃 뒤 /api/load 401")

    print("무차별 대입 잠금")
    reset_fails()
    for i in range(10):
        c.post("/login", data={"pin": f"wrong-{i}", "next": "/"})
    r = c.post("/login", data={"pin": "test-pin-1234", "next": "/"})
    loc = r.headers.get("Location") or ""
    check("/login" in loc and "e=" in loc, f"10번 틀린 뒤에는 맞는 비밀번호도 잠김 ({loc[:40]})")
    r = c.get("/api/load")
    check(r.status_code == 401, "잠긴 동안에는 세션이 생기지 않음")
    reset_fails()
    r = c.post("/login", data={"pin": "test-pin-1234", "next": "/"})
    check((r.headers.get("Location") or "") == "/", "10분이 지나 풀리면 다시 로그인됨")

    print("\n모두 통과")


if __name__ == "__main__":
    run()
