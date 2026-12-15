"""네이버 매물번호 조회 시험 — 번호·링크에서 매물번호 뽑기, 내 매물·경쟁 매물·주택 찾기,
없는 매물의 네이버 미리보기(실패해도 조회가 깨지지 않는지), 인증.

실행: python3 tests/test_article_lookup.py
"""

import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.dirname(HERE)

_tmp = tempfile.mkdtemp(prefix="leaders_article_test_")
os.environ["DATA_DIR"] = _tmp
os.environ["ADMIN_PIN"] = "test-pin-1234"
os.environ["COOKIE_SECURE"] = "0"
os.environ.pop("DATABASE_URL", None)

sys.path.insert(0, APP_DIR)
import app as leaders  # noqa: E402

PIN = {"X-Admin-Pin": "test-pin-1234"}

# seed_data.json 의 첫 매물 (source_url 끝이 articleNo=2667402500)
SEED_NO = "2667402500"
SEED_URL = ("https://new.land.naver.com/offices?ms=2AJsXk,3znoDq,16&a=SG:SMS:GM"
            "&e=RETAIL&articleNo=" + SEED_NO)

COMP_NO = "2670000001"
HOUSE_NO = "2670000002"
MISSING_NO = "2999999999"


def check(cond, msg):
    if not cond:
        print(f"  ✗ {msg}")
        raise SystemExit(1)
    print(f"  ✓ {msg}")


def main():
    leaders.app.config["TESTING"] = True
    c = leaders.app.test_client()

    print("[0] 번호·링크에서 매물번호 뽑기")
    cases = [
        ("2664323309", "2664323309"),
        ("  2664323309  ", "2664323309"),
        ("https://fin.land.naver.com/articles/2664323309", "2664323309"),
        ("https://m.land.naver.com/article/info/2664323309", "2664323309"),
        ("https://new.land.naver.com/offices?ms=2AJTaE,3znKm2,16&articleNo=2664323309",
         "2664323309"),
        ("매물 2664323309 입니다", "2664323309"),
        ("12345", ""),
        ("abc", ""),
        ("", ""),
    ]
    for raw, want in cases:
        got = leaders.article_no_in(raw)
        check(got == want, f"{raw[:46]!r} → {got!r} (기대 {want!r})")

    print("[1] 로그인 없이는 막힌다")
    r = c.get("/api/article-lookup?q=" + SEED_NO, headers={"Accept": "application/json"})
    check(r.status_code == 401, f"GET /api/article-lookup → 401 (실제 {r.status_code})")

    print("[2] 매물번호가 없으면 400 + 한국어 안내")
    c.post("/login", data={"pin": "test-pin-1234", "next": "/"})
    r = c.get("/api/article-lookup?q=abc")
    j = r.get_json() or {}
    check(r.status_code == 400, f"GET ?q=abc → 400 (실제 {r.status_code})")
    check(j.get("ok") is False, "ok:false")
    check("네이버부동산 매물번호(숫자 6자리 이상) 또는 매물 링크를 입력해 주세요."
          == (j.get("error") or ""), f"안내 문구: {j.get('error')}")
    r = c.get("/api/article-lookup")
    check(r.status_code == 400, f"?q 없음 → 400 (실제 {r.status_code})")

    print("[3] 내 매물 — 번호로 찾기")
    r = c.get("/api/article-lookup?q=" + SEED_NO)
    j = r.get_json() or {}
    check(r.status_code == 200 and j.get("ok") is True, f"200 ok (실제 {r.status_code})")
    check(j.get("article_no") == SEED_NO, f"매물번호: {j.get('article_no')}")
    check(j.get("naver_url") == "https://fin.land.naver.com/articles/" + SEED_NO,
          f"네이버 주소: {j.get('naver_url')}")
    check(j.get("found") is True, "found:true")
    check((j.get("counts") or {}).get("listings") == 1,
          f"내 매물 1건 (실제 {(j.get('counts') or {}).get('listings')})")
    it = (j.get("listings") or [{}])[0]
    check(it.get("kind") == "listing" and it.get("kind_label") == "내 매물", "종류 표시")
    check(it.get("exact") is True, "번호 꼭 맞음")
    check(it.get("name"), f"이름: {it.get('name')}")
    check(it.get("addr") == "서울 송파구 가락로 155", f"주소: {it.get('addr')}")
    check(it.get("dong") == "송파동", f"동: {it.get('dong')}")
    check(it.get("type") == "사무실" and it.get("trade") == "월세",
          f"유형·거래: {it.get('type')} / {it.get('trade')}")
    check(it.get("price") == "4,000/300", f"가격: {it.get('price')}")
    check(abs((it.get("pyeong") or 0) - 41.7) < 0.05, f"평수: {it.get('pyeong')}")
    check(abs((it.get("m2") or 0) - 137.9) < 0.5, f"㎡ 환산: {it.get('m2')}")
    check(it.get("floor") == "4/5", f"층: {it.get('floor')}")
    check(it.get("status") == "계약가능" and it.get("gone") is False, "상태")
    check(it.get("agent") == "리더스", f"담당: {it.get('agent')}")
    check(it.get("naver_url", "").endswith(SEED_NO), "항목별 네이버 주소")
    ext = j.get("external") or {}
    check(ext.get("skipped") is True, "DB에 있으면 네이버를 부르지 않는다")

    print("[4] 링크(모양 달라도 같은 매물)")
    for q in (
        "https://fin.land.naver.com/articles/" + SEED_NO,
        "https://m.land.naver.com/article/info/" + SEED_NO,
        SEED_URL,
        "  " + SEED_NO + "  ",
    ):
        j = c.get("/api/article-lookup", query_string={"q": q}).get_json() or {}
        n = (j.get("counts") or {}).get("listings")
        check(j.get("found") is True and n == 1, f"{q[:52]} → 내 매물 {n}건")

    print("[5] 경쟁 매물에서 찾기")
    r = c.post("/api/competitors/sync", json={
        "date": "2026-12-14",
        "items": [{"n": COMP_NO, "r": "모아부동산", "d": "방이동",
                   "a": "서울 송파구 방이동 62-12", "t": "상가", "b": "근린상가",
                   "tr": "월세", "p": "2,500/450", "e": 89.9, "py": 27.2,
                   "f": "1/5", "s": "먹자 가능", "u": "https://new.land.naver.com/offices?articleNo=" + COMP_NO}],
    }, headers=PIN)
    check(r.status_code == 200, f"경쟁 매물 저장 (실제 {r.status_code})")
    # 같은 매물의 다음 날 스냅숏 — 조회는 최신 한 건만 보여 줘야 한다.
    c.post("/api/competitors/sync", json={
        "date": "2026-12-15",
        "items": [{"n": COMP_NO, "r": "모아부동산", "d": "방이동",
                   "a": "서울 송파구 방이동 62-12", "t": "상가", "b": "근린상가",
                   "tr": "월세", "p": "2,500/450", "e": 89.9, "py": 27.2, "f": "1/5"}],
    }, headers=PIN)
    j = c.get("/api/article-lookup?q=" + COMP_NO).get_json() or {}
    comps = j.get("competitors") or []
    check(len(comps) == 1, f"경쟁 매물 1건으로 합쳐 보여 줌 (실제 {len(comps)})")
    it = comps[0] if comps else {}
    check(it.get("kind_label") == "경쟁 매물", "종류 표시")
    check(it.get("realtor") == "모아부동산", f"부동산: {it.get('realtor')}")
    check(it.get("date") == "2026-12-15", f"최신 스냅숏: {it.get('date')}")
    check(it.get("type") == "근린상가", f"건물유형: {it.get('type')}")
    check(it.get("naver_url") == "https://fin.land.naver.com/articles/" + COMP_NO,
          "네이버 주소")

    print("[6] 주택에서 찾기")
    r = c.post("/api/housing/sync", json={
        "date": "2026-12-14",
        "items": [{"n": HOUSE_NO, "d": "잠실동", "a": "서울 송파구 잠실동 183-3",
                   "ht": "다가구", "tr": "전세", "p": "2억 3,000", "e": 59.8, "f": "3/5",
                   "dr": "남향", "title": "잠실 다가구 전세", "s": "역 5분",
                   "r": "리더스부동산"}],
    }, headers=PIN)
    check(r.status_code == 200, f"주택 저장 (실제 {r.status_code})")
    j = c.get("/api/article-lookup?q=" + HOUSE_NO).get_json() or {}
    houses = j.get("housing") or []
    check(len(houses) == 1, f"주택 1건 (실제 {len(houses)})")
    it = houses[0] if houses else {}
    check(it.get("kind_label") == "주택", "종류 표시")
    check(it.get("name") == "잠실 다가구 전세", f"제목: {it.get('name')}")
    check(it.get("type") == "다가구" and it.get("trade") == "전세",
          f"유형·거래: {it.get('type')} / {it.get('trade')}")
    check(abs((it.get("pyeong") or 0) - 18.1) < 0.2, f"평수 환산: {it.get('pyeong')}")
    check(it.get("realtor") == "리더스부동산", f"부동산: {it.get('realtor')}")
    check(it.get("exact") is True, "번호 꼭 맞음")

    print("[7] 한 번호가 여러 곳에 있으면 함께")
    c.post("/api/housing/sync", json={
        "date": "2026-12-14", "mode": "append",
        "items": [{"n": SEED_NO, "d": "송파동", "a": "서울 송파구 가락로 155",
                   "ht": "다세대", "tr": "매매", "p": "6억", "title": "가락로 다세대"}],
    }, headers=PIN)
    j = c.get("/api/article-lookup?q=" + SEED_NO).get_json() or {}
    cj = j.get("counts") or {}
    check(cj.get("listings") == 1 and cj.get("housing") == 1,
          f"내 매물 1 · 주택 1 (실제 {cj})")
    check(j.get("total") == sum(int(cj.get(k) or 0)
                               for k in ("listings", "competitors", "housing")),
          f"합계는 항목 합과 같다 (실제 {j.get('total')} / {cj})")
    kinds = [it.get("kind") for it in
             (j.get("listings") or []) + (j.get("competitors") or []) + (j.get("housing") or [])]
    check("listing" in kinds and "housing" in kinds, f"종류가 섞여 온다: {kinds}")

    print("[8] DB에 없는 매물 — 네이버 미리보기")
    orig = leaders.naver_article_preview

    def fake_ok(no):
        return {"ok": True, "url": "https://fin.land.naver.com/articles/" + str(no),
                "title": "방이동 상가 27평", "description": "전용 27.2평 · 월세 2,500/450",
                "error": ""}

    leaders.naver_article_preview = fake_ok
    try:
        r = c.get("/api/article-lookup?q=" + MISSING_NO)
        j = r.get_json() or {}
    finally:
        leaders.naver_article_preview = orig
    check(r.status_code == 200, f"없는 매물도 200 (실제 {r.status_code})")
    check(j.get("ok") is True and j.get("found") is False, "found:false")
    check(j.get("total") == 0 and j.get("listings") == [], "빈 결과")
    ext = j.get("external") or {}
    check(ext.get("ok") is True, "external.ok:true")
    check(ext.get("title") == "방이동 상가 27평", f"제목: {ext.get('title')}")
    check(ext.get("description", "").startswith("전용 27.2평"), f"설명: {ext.get('description')}")
    check(j.get("naver_url") == "https://fin.land.naver.com/articles/" + MISSING_NO,
          "바로 보기 주소")

    print("[9] 네이버가 막혀도 조회는 깨지지 않는다")
    calls = []

    def fake_boom(no):
        calls.append(no)
        return {"ok": False, "url": "https://fin.land.naver.com/articles/" + str(no),
                "title": "", "description": "", "error": "네이버에 연결하지 못했습니다"}

    leaders.naver_article_preview = fake_boom
    try:
        r = c.get("/api/article-lookup?q=" + MISSING_NO)
        j = r.get_json() or {}
    finally:
        leaders.naver_article_preview = orig
    check(r.status_code == 200 and j.get("ok") is True, f"200 ok (실제 {r.status_code})")
    check(j.get("found") is False, "found:false")
    check((j.get("external") or {}).get("ok") is False, "external.ok:false")
    check((j.get("external") or {}).get("url") ==
          "https://fin.land.naver.com/articles/" + MISSING_NO, "그래도 주소는 준다")
    check(calls == [MISSING_NO], "미리보기는 한 번만 시도")

    print("[9-1] 실제 네이버 응답이 실패해도(Timeout·차단) 조용히 포기")
    orig_get = leaders.requests.get

    def dead_get(*a, **k):
        raise leaders.requests.exceptions.ConnectTimeout("blocked")

    leaders.requests.get = dead_get
    try:
        pv = leaders.naver_article_preview(MISSING_NO)
    finally:
        leaders.requests.get = orig_get
    check(pv.get("ok") is False, "미리보기 ok:false")
    check(pv.get("url") == "https://fin.land.naver.com/articles/" + MISSING_NO, "주소 채움")
    check(pv.get("error"), f"이유: {pv.get('error')}")

    print("[9-2] charset 없는 응답(ISO-8859-1로 잘못 짐작)도 한글이 안 깨진다")
    # 지금 고치는 증상 그 자체: UTF-8 바이트를 ISO-8859-1로 읽으면 나오는 글자.
    MOJI = "네이버부동산".encode("utf-8").decode("latin-1")

    def naver_resp(raw_bytes, encoding="ISO-8859-1", content_type=None):
        """실제 requests.Response — 네이버가 charset 없이 text/html만 줄 때와 같게."""
        rr = leaders.requests.Response()
        rr.status_code = 200
        if content_type:
            rr.headers["Content-Type"] = content_type
        rr._content = raw_bytes
        rr.encoding = encoding
        return rr

    # (가) <meta charset>도 없이 UTF-8 바이트만 — 기본값 UTF-8로 읽어야 한다.
    body = ('<html><head><meta property="og:title" content="네이버부동산">'
            '<meta property="og:description" content="방이동 상가 매물"></head></html>'
            ).encode("utf-8")
    resp = naver_resp(body, "ISO-8859-1", "text/html")
    check(resp.text.find("네이버부동산") == -1, "(준비) requests는 원래 깨뜨린다")
    leaders.requests.get = lambda *a, **k: resp
    try:
        pv = leaders.naver_article_preview(MISSING_NO)
    finally:
        leaders.requests.get = orig_get
    check(pv.get("title") == "네이버부동산", f"제목: {pv.get('title')}")
    check(MOJI not in pv.get("title"), f"깨진 글자({MOJI}) 없음")
    check(pv.get("description") == "방이동 상가 매물", f"설명: {pv.get('description')}")
    check(pv.get("ok") is True, "ok:true")

    # (나) 같은 응답을 조회 API로 끝까지 — 화면이 받는 제목이 한글이어야 한다.
    leaders.requests.get = lambda *a, **k: resp
    try:
        r = c.get("/api/article-lookup?q=" + MISSING_NO)
        j = r.get_json() or {}
    finally:
        leaders.requests.get = orig_get
    ext = j.get("external") or {}
    check(r.status_code == 200 and j.get("found") is False, f"200 found:false ({r.status_code})")
    check(ext.get("title") == "네이버부동산", f"API 제목: {ext.get('title')}")
    check(ext.get("ok") is True, "외부 미리보기 ok:true")

    # (다) <meta charset=euc-kr>인데 헤더는 charset 없음 — 그 charset으로 읽어야 한다.
    body_euc = ('<html><head><meta http-equiv="Content-Type" content="text/html; '
                'charset=euc-kr"><meta property="og:title" content="잠실 상가"></head></html>'
                ).encode("euc-kr")
    leaders.requests.get = lambda *a, **k: naver_resp(body_euc, "ISO-8859-1", "text/html")
    try:
        pv = leaders.naver_article_preview(MISSING_NO)
    finally:
        leaders.requests.get = orig_get
    check(pv.get("title") == "잠실 상가", f"euc-kr 제목: {pv.get('title')}")

    # (라) 헤더가 charset=utf-8이라고 적어 준 경우 — 그대로 UTF-8.
    leaders.requests.get = lambda *a, **k: naver_resp(body, "utf-8", "text/html; charset=utf-8")
    try:
        pv = leaders.naver_article_preview(MISSING_NO)
    finally:
        leaders.requests.get = orig_get
    check(pv.get("title") == "네이버부동산", f"charset=utf-8 제목: {pv.get('title')}")

    # (마) content가 없는 시험용 모조 응답 — text 그대로 쓴다(깨지지도, 터지지도 않게).
    class _NoContent:
        status_code = 200
        text = '<meta property="og:title" content="네이버부동산">'
        encoding = "ISO-8859-1"

    check(leaders._page_text(_NoContent()) == _NoContent.text, "content 없으면 text 사용")
    check(len(leaders._page_text(naver_resp(b"a" * 1000), limit=10)) == 10, "앞 limit 바이트만")
    check(leaders._page_text(naver_resp(b"<p>\xff\xfe broken</p>", "utf-8"))[:3] == "<p>",
          "깨진 바이트가 있어도 터지지 않음")

    print("[10] 기존 API·화면 그대로")
    r = c.get("/api/load")
    check(r.status_code == 200 and "listings" in (r.get_json() or {}), "/api/load 유지")
    r = c.get("/api/competitors")
    check(r.status_code == 200 and (r.get_json() or {}).get("ok") is True, "/api/competitors 유지")
    r = c.get("/api/housing")
    check(r.status_code == 200 and (r.get_json() or {}).get("ok") is True, "/api/housing 유지")
    html = c.get("/").get_data(as_text=True)
    check('id="artQ"' in html, "조회줄 입력칸")
    check("매물번호·주소·말로 조건 (예: 석촌동 157-4 / 삼전역 20평 월세 100 이하)" in html,
          "입력칸 안내 문구")
    check('id="btnArt"' in html and ">조회<" in html, "조회 버튼")
    check('id="artOut"' in html, "결과 자리")
    check(html.index('class="tabs"') < html.index('id="artQ"'), "탭 아래에 조회줄")
    check("네이버부동산에서 바로 보기" in html, "바로 보기 문구")

    print("\n모두 통과")


if __name__ == "__main__":
    main()
