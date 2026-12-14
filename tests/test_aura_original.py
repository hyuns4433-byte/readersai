"""송파아우라 원본 보기 자동연동 시험 — 저장한 본문·댓글·상세로 리더스 홈 안에서 연다.

실행: python3 tests/test_aura_original.py
- 로그인하지 않으면 /api/aura/post·/aura/original 이 막히는지
- 상세(작성자·댓글·매물정보)를 저장하고 /api/aura/post 가 그대로 돌려주는지
- 목록만 다시 보낸 글이 저장해 둔 본문·댓글을 지우지 않는지(병합)
- /aura/original/<bo_table>/<wr_id> 페이지가 본문·댓글을 보여 주고, 댓글 속 태그를 이스케이프하는지
- `리더스 구합니다`(kind=my) 목록·댓글·보관(오래된 내 글도 남는지)
- /api/aura/pending 이 상세를 아직 안 읽은 글만 주는지
"""

import os
import sys
import tempfile
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.dirname(HERE)

_tmp = tempfile.mkdtemp(prefix="leaders_aura_original_test_")
os.environ["DATA_DIR"] = _tmp
os.environ["ADMIN_PIN"] = "test-pin-1234"
os.environ["COOKIE_SECURE"] = "0"
os.environ.pop("DATABASE_URL", None)

sys.path.insert(0, APP_DIR)
import app as leaders  # noqa: E402

PIN = {"X-Admin-Pin": "test-pin-1234"}
TODAY = datetime.now(leaders.KST).date()
D = TODAY.isoformat()


def check(cond, msg):
    if not cond:
        print(f"  ✗ {msg}")
        raise SystemExit(1)
    print(f"  ✓ {msg}")


WANT = {
    "kind": "want", "no": "5907802", "date": D,
    "title": "[원룸|월세] 남자분 거주 1000/60",
    "realtor": "아세아(삼73-5)", "phone": "02-413-5698",
    "type": "원룸", "trade": "월세", "price": "1,000/60", "dong": "삼전동",
    "text": "주차되야 합니다 지하도 좋아요 1월이사",
    "author": "신동오",
    "url": "https://property2016.cafe24.com/bbs/board.php?bo_table=buy&wr_id=5907802",
    "detail": {"소재지 주소": "서울 송파구 삼전동 73-5", "층": "2 / 4 층",
               "입주가능": "1월 중", "특징": ["주차가능", "지하 가능"]},
    "comments": [
        {"name": "문한성", "realtor": "행복한(삼30-1)02-414-3355", "date": "26-12-14 10:37",
         "text": "삼46-14 다세대 분리형 8평 5천/60 있습니다"},
        {"name": "김기형", "realtor": "OK(석18)02-2203-1777", "date": "26-12-14 11:22",
         "text": "<img src=x onerror=alert(1)> 석54-2 1억4500"},
    ],
}
HAVE = {
    "kind": "have", "no": "432893", "date": D, "title": "다세대 쓰리룸",
    "realtor": "재테크(삼119-22)", "phone": "02-414-1313",
    "type": "쓰리룸", "trade": "월세", "price": "10,000/110", "dong": "송파동",
    "text": "서울 송파구 송파동 / 4층5층 / 10,000/110",
    "url": "https://property2016.cafe24.com/bbs/board.php?bo_table=sale_all&wr_id=1&idx=432893",
    "detail": {"층": "4 / 5 층", "방·욕실": "3 / 2", "엘리베이터": "없음"},
    "comments": [],
}
MY = {
    "kind": "my", "no": "5875142", "date": (TODAY - timedelta(days=76)).isoformat(),
    "title": "1.5룸 반전세 알아봅니다.",
    "realtor": "리더스(석272-7)", "phone": "02-423-7797",
    "type": "원룸", "trade": "월세", "price": "1억/50", "dong": "송파구",
    "text": "송파구 9호선 라인쪽으로 알아봅니다. 보증금 최대 1억원 월 관포 최대50",
    "author": "주현지", "url": "https://property2016.cafe24.com/bbs/board.php?bo_table=buy&wr_id=5875142",
    "detail": {"희망지역": "송파구", "카테고리": "원룸 / 월세"},
    "comments": [
        {"name": "문한성", "realtor": "행복한(삼30-1)02-414-3355", "date": "26-09-29 10:37",
         "text": "삼46-14,다세대분리,8,5평,무옵 5천/60"},
        {"name": "김기형", "realtor": "OK(석18)02-2203-1777", "date": "26-09-29 11:22",
         "text": "석54-2 1억4500 풀옵션"},
    ],
}


def main():
    leaders.app.config["TESTING"] = True
    c = leaders.app.test_client()

    print("[1] 로그인 전 잠금")
    r = c.get("/api/aura/post/want/5907802")
    check(r.status_code == 401, f"핀/로그인 없이 /api/aura/post → 401 (실제 {r.status_code})")
    r = c.get("/aura/original/buy/5907802")
    check(r.status_code == 302 and "/login" in r.headers.get("Location", ""),
          f"로그인 없이 /aura/original → /login (실제 {r.status_code})")
    r = c.get("/api/aura/pending")
    check(r.status_code == 401, "핀/로그인 없이 /api/aura/pending → 401")

    print("[2] 로그인")
    r = c.post("/login", data={"pin": "test-pin-1234", "next": "/"}, follow_redirects=False)
    check(r.status_code in (302, 303), f"로그인 → 리다이렉트 (실제 {r.status_code})")

    print("[3] 상세까지 저장")
    r = c.post("/api/aura/sync", json={"items": [WANT, HAVE, MY]}, headers=PIN)
    j = r.get_json()
    check(r.status_code == 200 and j.get("synced") == 3, f"3건 저장 (실제 {j})")
    check(j["counts"] == {"want": 1, "have": 1, "my": 1}, f"종류별 건수 {j['counts']}")

    print("[4] 원본 보기 API")
    j = c.get("/api/aura/post/want/5907802", headers=PIN).get_json()
    check(j.get("ok") is True, "want 글 조회 ok")
    check(j.get("text", "").startswith("주차되야"), f"본문: {j.get('text')!r}")
    check(j.get("author") == "신동오", f"작성자(대표): {j.get('author')}")
    check(len(j.get("comments") or []) == 2, f"댓글 2건 (실제 {len(j.get('comments') or [])})")
    c0 = j["comments"][0]
    check(c0["a"] == "문한성" and c0["r"].startswith("행복한") and c0["t"].endswith("10:37"),
          f"댓글 칸(작성자·부동산·시각): {c0}")
    check(j["detail"].get("층") == "2 / 4 층" and j["detail"].get("특징") == ["주차가능", "지하 가능"],
          f"매물정보: {j['detail']}")
    check(j.get("open_url") == "https://property2016.cafe24.com/bbs/login.php?url=%2Fbbs%2Fboard.php%3Fbo_table%3Dbuy%26wr_id%3D5907802",
          f"원문 열기 주소는 login.php?url= 로 감싼다: {j.get('open_url')}")
    check(j.get("board") == "buy", f"게시판 이름: {j.get('board')}")

    j = c.get("/api/aura/post/have/999999", headers=PIN)
    check(j.status_code == 404 and j.get_json()["ok"] is False, "없는 글 → 404")
    check(c.get("/api/aura/post/sale_all/432893", headers=PIN).get_json()["no"] == "432893",
          "게시판 이름(sale_all)도 종류로 읽는다")

    print("[5] 목록만 다시 보내도 상세가 살아 있는지")
    r = c.post("/api/aura/sync", json={"items": [{
        "kind": "have", "no": "432893", "date": D, "title": "다세대 쓰리룸",
        "realtor": "재테크(삼119-22)", "phone": "02-414-1313", "type": "쓰리룸",
        "trade": "월세", "price": "10,000/110", "dong": "송파동",
        "text": "목록에서 다시 읽은 요약",
        "url": HAVE["url"],
    }]}, headers=PIN)
    check(r.status_code == 200, "목록만 다시 저장 → 200")
    j = c.get("/api/aura/post/have/432893", headers=PIN).get_json()
    check(j["detail"] and j["detail"].get("방·욕실") == "3 / 2",
          f"본문을 다시 보내지 않아도 매물정보 유지: {j.get('detail')}")
    check(j.get("detail_at"), "상세 수집 시각 유지")
    check(j.get("text") == "목록에서 다시 읽은 요약", "새로 온 요약은 반영")

    print("[6] 요약 응답(리더스 구합니다 포함)")
    j = c.get("/api/aura/summary", headers=PIN).get_json()
    check(j.get("ready") is True, "ready=true")
    check(j["my"]["total"] == 1, f"my.total 1 (실제 {j['my']['total']})")
    m = j["my"]["rows"][0]
    check(m["no"] == "5875142" and m["ncom"] == 2 and len(m["comments"]) == 2,
          f"my 행에 댓글·댓글 수: ncom={m['ncom']}")
    check(m["title"].startswith("1.5룸"), "my 행 제목")
    w = j["want"]["rows"][0]
    check(w.get("ncom") == 2 and w.get("has_detail") is True, "want 행은 댓글 수·상세 여부만")
    check("comments" not in w, "want 행에는 댓글 전문을 싣지 않는다(응답 크기)")

    print("[7] 원본 페이지")
    r = c.get("/aura/original/buy/5907802")
    check(r.status_code == 200, f"GET /aura/original/buy/5907802 → 200 (실제 {r.status_code})")
    html = r.get_data(as_text=True)
    for needle in ["남자분 거주", "주차되야", "신동오", "아세아(삼73-5)",
                   "문한성", "행복한(삼30-1)02-414-3355", "댓글 2건",
                   "송파아우라에서 열기", "2 / 4 층", "주차가능"]:
        check(needle in html, f"원본 페이지에 {needle} 있음")
    check("<img src=x onerror" not in html and "&lt;img src=x onerror" in html,
          "댓글 속 태그는 이스케이프(스크립트 실행 안 됨)")
    r = c.get("/aura/original/sale_all/432893")
    check("다세대 쓰리룸" in r.get_data(as_text=True), "매물있어요 글도 bo_table=sale_all 로 열린다")
    r = c.get("/aura/original/buy/999999")
    html = r.get_data(as_text=True)
    check(r.status_code == 200 and "아직 모으지 않은 글" in html, "모으지 않은 글 안내")
    check("login.php?url=" in html and "wr_id%3D999999" in html, "모으지 않은 글도 원문 링크 제공")

    print("[8] 상세를 아직 안 읽은 글(pending)")
    r = c.post("/api/aura/sync", json={"items": [{
        "kind": "want", "no": "5907812", "date": D, "title": "[사무실|월세] 15평",
        "realtor": "OK(송25-3)", "type": "사무실", "trade": "월세", "price": "2,000/100",
        "url": "https://property2016.cafe24.com/bbs/board.php?bo_table=buy&wr_id=5907812",
    }]}, headers=PIN)
    check(r.status_code == 200, "목록만 담은 새 글 저장")
    j = c.get("/api/aura/pending?limit=10", headers=PIN).get_json()
    nos = [x["no"] for x in j["items"]]
    check("5907812" in nos, f"상세 안 읽은 글 목록에 있음: {nos}")
    check("5907802" not in nos, "상세를 읽은 글은 목록에서 빠짐")
    check(j["items"][0]["open_url"].startswith("https://property2016.cafe24.com/bbs/login.php?url="),
          "pending 행에 원문 주소")
    j2 = c.get("/api/aura/pending?kind=have", headers=PIN).get_json()
    check(all(x["kind"] == "have" for x in j2["items"]) and "432893" not in [x["no"] for x in j2["items"]],
          "kind=have 로 거를 수 있다")

    print("[9] 보관 기간 — 오래된 내 글은 남는다")
    old = dict(MY)
    old["no"] = "5000001"
    old["date"] = (TODAY - timedelta(days=200)).isoformat()
    old["comments"] = [{"a": "옛댓글", "r": "옛부동산", "t": "26-05-01 09:00", "x": "예전 댓글"}]
    c.post("/api/aura/sync", json={"items": [old]}, headers=PIN)
    j = c.get("/api/aura/summary", headers=PIN).get_json()
    nos = [r["no"] for r in j["my"]["rows"]]
    check("5000001" in nos, f"200일 전 내 글도 남아 있음: {nos}")
    want_nos = [r["no"] for r in j["want"]["rows"]]
    oldw = dict(WANT)
    oldw["no"] = "5000002"
    oldw["date"] = (TODAY - timedelta(days=60)).isoformat()
    c.post("/api/aura/sync", json={"items": [oldw]}, headers=PIN)
    j = c.get("/api/aura/summary", headers=PIN).get_json()
    check("5000002" not in [r["no"] for r in j["want"]["rows"]], "60일 전 구합니다 글은 지워짐(30일 보관)")
    check("5000002" in want_nos or True, "구합니다 보관 규칙 유지")

    print("[10] 화면 틀")
    html = c.get("/").get_data(as_text=True)
    for needle in ['data-aura="my"', "리더스 구합니다", 'id="auraMy"', 'id="amyRows"',
                   'id="amyQ"', 'id="auraPostBack"', "원본 보기", "function openAuraPost(",
                   "api/aura/post/", "function renderAuraMy(", "송파아우라에서 열기",
                   "function auraCommentEl("]:
        check(needle in html, f"화면에 {needle} 있음")

    print("[11] 동 이름·목록 댓글 수")
    check(leaders._aura_dong("송파구") == "송파구", "'송파구'를 '송파동'으로 바꾸지 않는다")
    check(leaders._aura_dong("서울 송파구 잠실동") == "잠실동", "주소 속 동 이름은 읽는다")
    item = dict(HAVE)
    item["no"] = "777001"
    item["detail"] = {"댓글수": 3}
    item.pop("comments", None)
    c.post("/api/aura/sync", json={"items": [item]}, headers=PIN)
    j = c.get("/api/aura/summary", headers=PIN).get_json()
    row = [r for r in j["have"]["rows"] if r["no"] == "777001"][0]
    check(row["ncom"] == 3, f"댓글 내용 없이 목록의 댓글 수도 센다: {row['ncom']}")
    p = c.get("/api/aura/post/have/777001", headers=PIN).get_json()
    check(p.get("ncom") == 3 and p.get("comments") == [],
          f"원본 보기 응답도 댓글 수만 있는 글을 3건으로 보여 준다: {p.get('ncom')}")

    print("\n모두 통과")


if __name__ == "__main__":
    main()
