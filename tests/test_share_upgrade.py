"""손님 공유 브리핑 업그레이드 시험 — 예전 방식 호환, 상세 번지수 가리기, 4자리 비밀번호,
유효기간, 손님 반응(보고싶어요·패스·메모), 공유 현황 목록·삭제 권한.

실행: python3 tests/test_share_upgrade.py
"""

import base64
import json
import math
import os
import re
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.dirname(HERE)

_tmp = tempfile.mkdtemp(prefix="leaders_share_upgrade_test_")
os.environ["DATA_DIR"] = _tmp
os.environ["ADMIN_PIN"] = "test-pin-1234"
os.environ["COOKIE_SECURE"] = "0"
os.environ.pop("DATABASE_URL", None)

sys.path.insert(0, APP_DIR)
import app as leaders  # noqa: E402

PIN = {"X-Admin-Pin": "test-pin-1234"}

# 손님에게 보낼 매물: 내 매물 1건(정확한 지번 '석촌동 274-2') + 경쟁 매물 1건('방이동 122-17')
ITEMS = [
    {
        "mine": True, "name": "석촌동 274-2 1층 상가", "addr": "송파구 석촌동 274-2",
        "dong": "석촌동", "type": "상가", "trade": "월세", "price": "2,000/150",
        "pyeong": 15.0, "floor": "1/4", "memo": "대로변 코너. 주차 1대.",
        "source_url": "https://fin.land.naver.com/articles/2667892878",
        "lat": 37.5015, "lng": 127.0960,
    },
    {
        "mine": False, "name": "방이동 122-17 3룸", "addr": "송파구 방이동 122-17",
        "dong": "방이동", "type": "상가", "trade": "매매", "price": "12억",
        "area_excl": 99.0, "floor": "3/5",
        "source_url": "https://new.land.naver.com/offices?articleNo=2667402500",
        "lat": 37.5110, "lng": 127.1170,
    },
]


# 손님 브리핑에 붙이는 매물 사진 시험용 — 120×90 JPEG 한 장(1.2KB)을 data URL 로.
TINY_JPEG = "data:image/jpeg;base64,/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAoHBwgHBgoICAgLCgoLDhgQDg0NDh0VFhEYIx8lJCIfIiEmKzcvJik0KSEiMEExNDk7Pj4+JS5ESUM8SDc9Pjv/2wBDAQoLCw4NDhwQEBw7KCIoOzs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozv/wAARCABaAHgDASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwD0GiivOvFXirWtN8R3VpaXvlwx7Nq+UhxlFJ5Iz1JroSuZN2PRaK8k/wCE48R/9BH/AMgR/wDxNH/CceI/+gj/AOQI/wD4mq5GTzI9boryT/hOPEf/AEEf/IEf/wATR/wnHiP/AKCP/kCP/wCJo5GHMj1uivJP+E48R/8AQR/8gR//ABNdF4I8R6tq+szW9/d+dEtuzhfLRedyjPAHqaTi0O53NFFFSMKKKKACiiigAooooAK8k8cf8jfff9s//Ra163Xknjj/AJG++/7Z/wDotauG5MtjAooorQgKKKKACuu+G3/Iwz/9ejf+hpXI113w2/5GGf8A69G/9DSlLYa3PTKKKKxNAooooAKKKKACiiigAryTxx/yN99/2z/9FrXrdeSeOP8Akb77/tn/AOi1q4bky2MCiiitCAooooAK674bf8jDP/16N/6GlcjXXfDb/kYZ/wDr0b/0NKUthrc9MooorE0CiiigAooooAKKKKACvJPHH/I333/bP/0Wtet1w3iPwRqer67c39vParFLt2iR2DcKBzhT6VUXZiZ59RXXf8K21n/n5sf+/j//ABNH/CttZ/5+bH/v4/8A8TWnMiLM5Giuu/4VtrP/AD82P/fx/wD4mj/hW2s/8/Nj/wB/H/8AiaOZBZnI113w2/5GGf8A69G/9DSj/hW2s/8APzY/9/H/APia3PCXhLUNB1WW6uprZ0eAxgRMxOSynuB6Um1YaTudhRRRWRYUUUUAFFFFABRRRQAUUUUAFFFFABRRRQAUUUUAFFFFABRRRQAUUUUAFFFFABRRRQAUUUUAFFFFABRRRQAUUUUAFFFFABRRRQAUUUUAf//Z"

def check(cond, msg):
    if not cond:
        print(f"  ✗ {msg}")
        raise SystemExit(1)
    print(f"  ✓ {msg}")


def login(c):
    r = c.post("/login", data={"pin": "test-pin-1234", "next": "/"})
    check(r.status_code in (302, 303), "팀원 로그인")


def make_share(c, **kw):
    body = {"title": kw.pop("title", "브리핑 시험"), "items": kw.pop("items", ITEMS)}
    body.update(kw)
    r = c.post("/api/shares", json=body)
    j = r.get_json() or {}
    check(r.status_code == 200 and j.get("ok") is True, f"브리핑 링크 만들기 ({kw or '기본값'})")
    return j


def page(c, sid):
    r = c.get(f"/s/{sid}")
    return r.status_code, r.get_data(as_text=True)


def map_points(body):
    m = re.search(r"var MAP = (\[.*?\]);", body, re.S)
    if not m:
        return []
    try:
        return json.loads(m.group(1))
    except Exception:
        return []


def meters(a, b):
    """두 좌표(위도, 경도) 사이 거리(m)."""
    r = 6371000.0
    p1, p2 = math.radians(a[0]), math.radians(b[0])
    dp = p2 - p1
    dl = math.radians(b[1] - a[1])
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


def markup(body):
    """화면 본문(스크립트 전) — 큰 글씨형 버튼 코드가 섮이지 않게 글자만 본다."""
    return body.split('<script src="https://unpkg.com/leaflet')[0]


def main():
    leaders.app.config["TESTING"] = True
    admin = leaders.app.test_client()
    login(admin)

    print("[1] 예전 방식({title, items}) 그대로 — 기본값은 14일·번지 공개(필요시 가림)·비밀번호 없음")
    j_def = make_share(admin, title="기본값 확인")
    check(j_def["hide_exact_addr"] is False, "기본으로 상세 번지수 가리기 꺼짐(주소 공개)")
    j = make_share(admin, title="방이동·석촌동 추천 상가", hide_exact_addr=True)
    sid = j["id"]
    check(j["count"] == 2, "건수 2")
    check(j["url"].endswith(f"/s/{sid}"), "url 이 /s/<id>")
    check(j["has_pin"] is False, "비밀번호 없음")
    check(j["hide_exact_addr"] is True, "필요시 번지수 가리기 켜짐")
    check(bool(j["expires_at"]), f"만료일 자동 지정 ({j['expires_at'][:10]})")
    check(j["url"] in j["kakao_text"] and "리더스부동산" in j["kakao_text"],
          "카톡 브리핑 문구에 링크·상호")
    check(j["kakao_text"].count(j["url"]) == 1,
          "카톡 문구에 링크가 정확히 한 번만 들어간다")
    check(j["kakao_text"].rstrip().endswith(j["url"]),
          "링크가 맨 마지막 줄 — 카톡이 그 아래에 미리보기 카드를 펼친다")
    check("리더스부동산" in j["kakao_text"] and "담당 중개사" in j["kakao_text"],
          "카톡 문구에 계약 문의 안내")

    print("[2] 상세 번지수 가리기 — 지번·원문 링크·원래 좌표가 화면 어디에도 없다")
    code, body = page(admin, sid)
    check(code == 200, f"/s/<id> {code}")
    check("274-2" not in body, "지번 274-2 가 없다")
    check("122-17" not in body, "지번 122-17 이 없다")
    check("석촌동 일대" in body, "'석촌동 274-2' → '석촌동 일대'")
    check("방이동 일대 3룸" in body, "'방이동 122-17 3룸' → '방이동 일대 3룸'")
    check("articleNo=2667402500" not in body,
          "타부동산 원문 링크는 번지 가리기 링크에도 없다")
    check("fin.land.naver.com/articles/2667892878" in body,
          "우리 매물 네이버 광고 링크는 번지 가리기 링크 상세에도 유지된다")
    check("반경 50m" in body, "지도에 '반경 50m' 안내 문구")
    check("리더스부동산 공인중개사 × 리더스행정사 행정사가 함께 확인한 브리핑" in body,
          "신뢰 배지(두 분 협업) 보임")
    # 2026-12-15 개편: 컴팩트 상세에서는 보고싶어요·패스 버튼을 빼고
    # 왼쪽 체크박스 + 하단 '방문 신청'으로 일원화했다. 메모 칸·저장 버튼은 남긴다.
    check("보고싶어요" not in markup(body) and "패스" not in markup(body),
          "컴팩트 상세에 보고싶어요·패스 버튼이 없다")
    check('class="rbtn' not in markup(body), "반응 버튼(rbtn) 자체가 없다")
    check('class="cchk"' in body and "선택한 0건 방문 신청하기" in body,
          "왼쪽 체크박스 + 하단 방문 신청 바로 일원화")
    check('class="rnote"' in body and 'class="rnote-save"' in body, "매물별 메모 칸·저장 버튼은 유지")
    check("이 매물에 궁금한 점을 남겨 주세요" in body, "메모 안내 문구")
    check("네이버 광고 보기" in body, "번지를 가린 링크에도 우리 매물 광고 링크는 상세에 보인다")
    check("계약·조건 문의는 담당 중개사" in body, "예의 안내문 보임")

    pts = map_points(body)
    check(len(pts) == 2, f"지도 데이터 2건 (실제 {len(pts)}건)")
    # 좌표는 숫자로 견준다. 글자 포함("127.096")으로 보면 22m 옮긴 좌표가
    # 127.096x 로 시작해 엉뚱하게 걸리는 일이 있다.
    orig0 = (ITEMS[0]["lat"], ITEMS[0]["lng"])
    orig1 = (ITEMS[1]["lat"], ITEMS[1]["lng"])
    for k, orig in ((0, orig0), (1, orig1)):
        got = (pts[k]["lat"], pts[k]["lng"])
        check(abs(got[0] - orig[0]) > 1e-6 or abs(got[1] - orig[1]) > 1e-6,
              f"{k + 1}번 지도 좌표가 원래 좌표와 같지 않다")
    d0 = meters(orig0, (pts[0]["lat"], pts[0]["lng"]))
    d1 = meters(orig1, (pts[1]["lat"], pts[1]["lng"]))
    check(0 < d0 < 50 and 0 < d1 < 50,
          f"지도 중심이 원래 건물에서 50m 안쪽으로만 옮겨진다 ({d0:.0f}m · {d1:.0f}m)")
    check(15 <= d0 <= 30, f"지도 중심이 약 22m 옮겨 그려진다 ({d0:.0f}m)")
    check(all(pts[k]["hide"] is True and pts[k]["radius"] == 50 for k in (0, 1)),
          "지도 데이터가 '반경 50m 원' 모드로 넘어간다")
    check("L.circle(" in body and "#2563eb" in body and "fillOpacity: 0.22" in body,
          "반경 원 설정(테두리 #2563eb · 진하기 0.22)이 화면에 있다")
    code2, body2 = page(leaders.app.test_client(), sid)
    check(map_points(body2) and map_points(body2)[0]["lat"] == pts[0]["lat"],
          "다른 손님에게도 원래 좌표가 없고 같은 링크면 옮긴 자리가 늘 같다(결정적)")
    check(orig0[0] != map_points(body2)[0]["lat"], "다른 손님 화면에도 원래 좌표가 없다")

    print("[3] 가리지 않기로 고르면 지번이 그대로 보인다")
    j3 = make_share(admin, title="번지 포함", hide_exact_addr=False)
    code3, body3 = page(admin, j3["id"])
    check(code3 == 200 and "274-2" in body3, "hide_exact_addr=false → 지번 그대로")
    check(j3["hide_exact_addr"] is False, "응답에도 가리기 꺼짐으로 표시")
    pts3 = map_points(body3)
    check(pts3 and pts3[0]["lat"] == ITEMS[0]["lat"] and pts3[0]["lng"] == ITEMS[0]["lng"],
          "가리지 않으면 지도는 정확한 좌표에 번호 핀으로 찍힌다")
    check(all(pts3[k]["hide"] is False and pts3[k]["radius"] == 0 for k in (0, 1)),
          "가리지 않으면 반경 원 데이터가 없다(radius 0)")

    print("[4] 4자리 비밀번호 — 잠김/틀림/열림")
    j4 = make_share(admin, title="비밀번호 브리핑", pin="1234", client_name="김 사장")
    sid4 = j4["id"]
    check(j4["has_pin"] is True, "has_pin true")
    check("1234" in j4["kakao_text"], "카톡 문구에 비밀번호 안내")
    check("김 사장님" in j4["kakao_text"], "카톡 문구에 고객명")
    guest = leaders.app.test_client()
    code4, body4 = page(guest, sid4)
    check(code4 == 200, "비밀번호 화면 200")
    check("274-2" not in body4 and "석촌동" not in body4, "잠긴 화면에는 매물 내용이 없다")
    check("비밀번호" in body4, "비밀번호 입력 화면")
    r = guest.post(f"/s/{sid4}/unlock", data={"pin": "0000"}, follow_redirects=True)
    check("맞지 않습니다" in r.get_data(as_text=True), "틀린 비밀번호 → 안내")
    code4b, body4b = page(guest, sid4)
    check("석촌동" not in body4b, "틀린 뒤에도 잠김")
    r = guest.post(f"/s/{sid4}/unlock", data={"pin": "1234"}, follow_redirects=True)
    check(r.status_code == 200 and "석촌동 274-2" in r.get_data(as_text=True),
          "맞는 비밀번호 → 브리핑 열림")
    r = guest.post(f"/s/{sid4}/react", json={"idx": 1, "action": "want", "value": True})
    check(r.status_code == 200, "열린 뒤에는 반응을 남길 수 있다")
    locked = leaders.app.test_client()
    check(locked.post(f"/s/{sid4}/react", json={"idx": 1, "want": True}).status_code == 403,
          "잠긴 채로는 반응 403")
    check(locked.get(f"/s/{sid4}.pdf").status_code in (302, 303), "잠긴 채로는 PDF 대신 비밀번호 화면")
    check(guest.get(f"/s/{sid4}.pdf").status_code == 200, "열린 뒤에는 PDF 200")
    bad = admin.post("/api/shares", json={"title": "x", "items": ITEMS, "pin": "12"})
    check(bad.status_code == 400, "4자리가 아닌 비밀번호는 400")

    print("[5] 손님 반응 API — 보고싶어요 / 패스 / 메모 (큰 글씨형 버튼이 쓰는 길)")
    j5 = make_share(admin, title="반응 시험")
    sid5 = j5["id"]
    g = leaders.app.test_client()
    g.get(f"/s/{sid5}")   # 손님이 링크를 연다(조회수 1)
    r = g.post(f"/s/{sid5}/react", json={"idx": 1, "want": True}).get_json()
    check(r["ok"] and r["item"]["want"] is True, "1번 보고싶어요")
    r = g.post(f"/s/{sid5}/react", json={"idx": 1, "pass": True}).get_json()
    check(r["item"]["pass"] is True and r["item"]["want"] is False, "패스로 바꾸면 보고싶어요는 풀린다")
    r = g.post(f"/s/{sid5}/react", json={"idx": 1, "note": "토요일 오후 방문 가능"}).get_json()
    check(r["item"]["note"] == "토요일 오후 방문 가능", "한 줄 메모 저장")
    r = g.post(f"/s/{sid5}/react", json={"idx": 2, "action": "want", "value": True}).get_json()
    check(r["summary"]["want_count"] == 1 and r["summary"]["pass_count"] == 1
          and r["summary"]["notes_count"] == 1, "요약: 보고싶어요 1 · 패스 1 · 메모 1")
    r = g.post(f"/s/{sid5}/react", json={"idx": 9, "want": True})
    check(r.status_code == 400, "없는 매물 번호는 400")

    print("[6] 공유 현황(GET /api/shares) · 삭제(DELETE)")
    lst = admin.get("/api/shares")
    check(lst.status_code == 200, "로그인 상태 200")
    rows = {it["id"]: it for it in (lst.get_json() or {}).get("items", [])}
    check(sid5 in rows, "방금 보낸 링크가 목록에 있다")
    row = rows[sid5]
    check(row["reactions"]["want_count"] == 1 and row["reactions"]["pass_count"] == 1
          and row["reactions"]["notes_count"] == 1, "목록에 반응 요약")
    notes = [x for x in row["reactions"]["items"] if x["note"]]
    check(notes and notes[0]["note"] == "토요일 오후 방문 가능", "목록에 손님 메모 문구")
    check(row["view_count"] >= 1 and row["last_viewed_at"], "조회수·마지막 열람 시각")
    check(row["url"].endswith(f"/s/{sid5}"), "목록에 링크 주소")
    check(rows[sid4]["has_pin"] is True, "목록에 비밀번호 여부")
    check(rows[sid5]["hide_exact_addr"] is False, "목록에 번지 가리기 여부")

    anon = leaders.app.test_client()
    check(anon.get("/api/shares").status_code == 401, "로그인 없이는 목록 401")
    check(anon.delete(f"/api/shares/{sid5}").status_code == 401, "로그인 없이는 삭제 401")
    check(admin.delete(f"/api/shares/{sid5}").status_code == 200, "로그인 상태 삭제 200")
    check(admin.get(f"/s/{sid5}").status_code == 404, "삭제한 링크는 404")
    check(admin.delete(f"/api/shares/{sid5}").status_code == 404, "이미 지운 링크는 404")

    print("[7] 유효기간 — 지나면 손님에게 열리지 않는다")
    j7 = make_share(admin, title="만료 시험")
    sid7 = j7["id"]
    leaders.x("UPDATE shares SET expires_at=? WHERE id=?", ("2020-01-01T00:00:00", sid7))
    code7, body7 = page(leaders.app.test_client(), sid7)
    check(code7 == 410, f"만료된 링크 → {code7} (410)")
    check("열람 기간이 끝난" in body7, "만료 안내 문구")
    check("274-2" not in body7 and "석촌동" not in body7, "만료된 화면에는 매물 내용이 없다")
    check(leaders.app.test_client().post(f"/s/{sid7}/react",
                                        json={"idx": 1, "want": True}).status_code == 410,
          "만료된 링크에는 반응 410")
    j7b = make_share(admin, title="기간 없음", expires_days=0)
    check(j7b["expires_at"] == "", "expires_days=0 → 기간 제한 없음")

    print("[8] 조회수 — 같은 손님이 새로고침해도 한 번만 센다")
    j8 = make_share(admin, title="조회 시험")
    sid8 = j8["id"]
    one = leaders.app.test_client()
    one.get(f"/s/{sid8}")
    one.get(f"/s/{sid8}")
    row8 = {it["id"]: it for it in admin.get("/api/shares").get_json()["items"]}[sid8]
    check(row8["view_count"] == 1, f"두 번 열어도 조회 1회 (실제 {row8['view_count']})")
    leaders.app.test_client().get(f"/s/{sid8}")
    row8b = {it["id"]: it for it in admin.get("/api/shares").get_json()["items"]}[sid8]
    check(row8b["view_count"] == 2, "다른 손님이 열면 조회 2회")

    print("[9] 카톡 미리보기(OG) · 디지털 명함 · 정적 이미지 · 연락처(.vcf)")
    j9 = make_share(admin, title="OG 시험", client_name="박 사장")
    sid9 = j9["id"]
    code9, body9 = page(leaders.app.test_client(), sid9)
    check(code9 == 200, f"손님 화면 {code9}")
    base = "http://localhost"

    def meta(prop, body):
        m = re.search(r'<meta (?:property|name)="' + re.escape(prop) + r'" content="([^"]*)"', body)
        return m.group(1) if m else ""

    check(meta("og:type", body9) == "website", "og:type=website")
    check(meta("og:title", body9) == "OG 시험 · 리더스부동산 · 리더스행정사",
          f"og:title ({meta('og:title', body9)})")
    check("주현지" in meta("og:description", body9)
          and "황재현" in meta("og:description", body9)
          and "박 사장님" in meta("og:description", body9),
          "og:description 에 두 분 소개·고객명")
    check(meta("og:image", body9) == base + "/static/leaders_og.jpg?v=20261215",
          f"og:image 절대주소 ({meta('og:image', body9)})")
    check(meta("og:image:width", body9) == "2048" and meta("og:image:height", body9) == "1152",
          "og:image 2048×1152 (16:9 원본)")
    check(meta("og:image:type", body9) == "image/jpeg",
          f"og:image 형식 ({meta('og:image:type', body9)})")
    check("v=20261215" in meta("og:image", body9), "카톡 캐시 갱신용 버전 쿼리")
    check(meta("og:url", body9) == f"{base}/s/{sid9}", f"og:url ({meta('og:url', body9)})")
    check(meta("twitter:card", body9) == "summary_large_image"
          and meta("twitter:image", body9) == base + "/static/leaders_og.jpg?v=20261215",
          "트위터 카드도 같은 이미지")
    check("og:image" in body9 and "leaders_og.jpg" in body9, "OG 태그가 화면에 실려 온다")

    # 메인 페이지(로그인해 들어온 매물판)와 로그인 화면도 같은 카드를 쓴다 — 어느 주소를 보내도 같은 그림
    admin_index = admin.get("/")
    check(admin_index.status_code == 200, f"매물판 {admin_index.status_code}")
    check(meta("og:image", admin_index.get_data(as_text=True)) == base + "/static/leaders_og.jpg?v=20261215",
          "매물판(/)도 같은 OG 이미지")
    login_body = leaders.app.test_client().get("/login").get_data(as_text=True)
    check(meta("og:image", login_body) == base + "/static/leaders_og.jpg?v=20261215",
          "로그인 화면(주소만 보낼 때 뜨는 화면)도 같은 OG 이미지")

    # 카톡은 링크를 메시지 '끝'에 둘 때 그 아래에 카드를 펼친다 → 중복 URL 금지
    check(j9["kakao_text"].count(j9["url"]) == 1, "고객명이 있어도 링크는 한 번")

    og = leaders.app.test_client().get("/static/leaders_og.jpg?v=20261215")
    check(og.status_code == 200, "/static/leaders_og.jpg 200")
    check(og.content_type == "image/jpeg", f"이미지 형식 {og.content_type}")
    raw = og.get_data()
    check(raw[:3] == b"\xff\xd8\xff", "JPEG 서명")

    def jpeg_size(data):
        """JPEG SOF(프레임 머리) 에 적힌 가로·세로를 읽는다."""
        i = 2
        while i < len(data) - 9:
            if data[i] != 0xFF:
                i += 1
                continue
            marker = data[i + 1]
            if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
                i += 2
                continue
            if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                h = int.from_bytes(data[i + 5:i + 7], "big")
                w = int.from_bytes(data[i + 7:i + 9], "big")
                return w, h
            i += 2 + int.from_bytes(data[i + 2:i + 4], "big")
        return 0, 0

    w, h = jpeg_size(raw)
    check((w, h) == (2048, 1152), f"실제 크기 {w}×{h}")
    check(len(raw) > 100000, f"화질 유지({len(raw)}바이트)")
    check(meta("og:image:width", body9) == str(w) and meta("og:image:height", body9) == str(h),
          "메타 크기와 실제 파일 크기가 같다")
    for name in ("leaders_card.jpg", "leaders_directions.jpg"):
        r = leaders.app.test_client().get("/static/" + name)
        check(r.status_code == 200 and len(r.get_data()) > 20000,
              f"/static/{name} 200 ({len(r.get_data())}바이트)")

    # 손님 화면 — 2026-12-15 개편 뒤 기본은 '컴팩트 리스트형'
    check("리더스 원스탑" in body9, "기본 화면은 컴팩트형(리더스 원스탑 박스)")
    for phrase in ("010-8913-1255", "02-423-7797", "주현지", "(대표)",
                   "공인중개사", "리더스부동산", "리더스행정사"):
        check(phrase in body9, f"원스탑 박스에 '{phrase}'")
    check("/leaders.vcf?card=joo_commercial" in body9 and "연락처 저장" in body9, "연락처 저장 버튼")
    check("leaders_directions.jpg" in body9 and "오시는 길" in body9, "약도 이미지·오시는 길 버튼")
    check("석촌역 5·6번 출구" in body9 and "건물 뒤편 주차장" in body9,
          "오시는 길·주차 안내(약도 시트)가 화면에 있다")
    css = body9.split("<style>")[1].split("</style>")[0]
    sizes = [float(x) for x in re.findall(r"font-size:\s*([\d.]+)px", css)]
    check(sizes and min(sizes) >= 13, f"작은 글씨도 13px 이상 (최소 {min(sizes)}px)")
    check(".brow.tel .v{font-size:24px" in css, "휴대폰 번호는 24px 큰 글씨")
    check("font-size:16px; line-height:1.62" in css, "본문 16px")
    check("try { initMap(); } catch" in body9,
          "지도가 실패해도 반응 버튼·명함 스크립트는 살아 있게 감쌌다")
    check("circleBounds(" in body9 and "getBounds()" not in body9.split("var MAP")[1],
          "반경 원 범위를 원 객체에 묻지 않고 직접 계산(지도 준비 전 예외 방지)")

    print("[9-1] 큰 글씨·약도 펴침형(large) — 옛 큰 화면 그대로")
    j9L = make_share(admin, title="큰 글씨 시험", client_name="박 사장", layout="large")
    check(j9L["layout"] == "large", f"layout 응답 ({j9L['layout']})")
    code92, body92 = page(leaders.app.test_client(), j9L["id"])
    check(code92 == 200, f"큰 글씨 화면 {code92}")
    for phrase in ("대표", "공인중개사", "010-8913-1255", "02-423-7797",
                   "bujaju@naver.com", "가락로 79, 106호", "차단기를 열어 드립니다",
                   "상업용전문중개 리더스", "프랜차이즈·점포개발·상권분석",
                   "리더스부동산 × 리더스행정사"):
        check(phrase in body92, f"큰 글씨형 명함에 '{phrase}'")
    card0 = body92.split('data-card="joo_commercial"')[1].split("</article>")[0]
    check("biz-role\">공인중개사<" in card0, "주현지 대표 직함은 공인중개사 하나")
    check("공인중개사 · 행정사" not in card0, "주현지 대표 직함에 행정사를 붙이지 않는다")
    check("leaders_directions.jpg" in body92 and "오시는 길 · 약도" in body92, "약도 이미지·제목(큰 글씨형)")
    check('id="dirToggle"' not in body92,
          "'오시는 길' 접기 버튼 없이 약도가 바로 보인다")
    dir_open = re.search(r'<div class="biz-dir" id="bizDir"[^>]*>', body92)
    check(dir_open and "hidden" not in dir_open.group(0), "약도 영역은 접혀 있지 않다")
    check('id="briefMap"' in body92, "큰 글씨형은 한눈에 보는 위치 지도(전체 지도)를 쓴다")
    check('id="briefMap"' not in body9, "컴팩트형은 첫 화면에 전체 지도를 두지 않는다")
    check("보고싶어요" in body92 and "패스" in body92,
          "큰 글씨형은 예전처럼 보고싶어요·패스 버튼을 남긴다")
    check('class="rnote-save"' in body92, "큰 글씨형도 메모 저장 버튼")

    # .vcf — 로그인 없이, UTF-8, 줄바꿈 CRLF
    vc = leaders.app.test_client().get("/leaders.vcf")
    check(vc.status_code == 200, f"/leaders.vcf {vc.status_code}")
    check("text/vcard" in vc.headers.get("Content-Type", ""),
          f"Content-Type {vc.headers.get('Content-Type')}")
    check("attachment" in vc.headers.get("Content-Disposition", ""), "다운로드 파일명 헤더")
    card_txt = vc.get_data(as_text=True)
    check(card_txt.startswith("BEGIN:VCARD\r\n") and card_txt.rstrip().endswith("END:VCARD"),
          "BEGIN/END:VCARD (CRLF)")
    unfolded = card_txt.replace("\r\n ", "")   # 접힌 줄을 다시 이어 붙인 본문
    check("VERSION:3.0" in unfolded, "vCard 3.0")
    check("FN:주현지" in unfolded and "ORG:리더스부동산" in unfolded, "이름·상호")
    check("TITLE:리더스부동산 대표 · 공인중개사" in unfolded, "직함")
    check("황재현" in unfolded and "리더스행정사" in unfolded, "메모에 리더스행정사 황재현 협업 안내")
    check("TEL;TYPE=CELL:010-8913-1255" in unfolded and "TEL;TYPE=WORK,VOICE:02-423-7797" in unfolded,
          "휴대폰·사무실 번호")
    check("bujaju@naver.com" in unfolded and "가락로 79, 106호" in unfolded, "메일·주소")
    long_lines = [l for l in card_txt.split("\r\n") if len(l.encode("utf-8")) > 75]
    check(not long_lines, f"75바이트 넘는 줄이 없다(접기 처리) — {len(long_lines)}줄")

    code_free, body_free = page(leaders.app.test_client(), "zzzzzzzz")
    check(code_free == 404 and "찾을 수 없는" in body_free, "없는 링크 404")
    check("leaders_og.jpg" in body_free, "404 화면에도 OG 태그(깨진 링크 미리보기 대비)")

    print("[10] 명함 3종 선택 — 기본값·주택용만·세 장 다·모르는 값")

    def biz_cards(body):
        return re.findall(r'data-card="([a-z_]+)"', body)

    j10 = make_share(admin, title="명함 기본")
    check(j10["cards"] == ["joo_commercial"], f"cards 기본값 (실제 {j10['cards']})")
    code10, body10 = page(leaders.app.test_client(), j10["id"])
    check(code10 == 200, "기본 링크 화면 200")
    check('class="biz-card"' not in body10, "컴팩트형에는 긴 명함 카드가 없다(원스탑 박스로 대신)")
    check("010-8913-1255" in body10 and "공인중개사 주현지(대표)" in body10, "원스탑 박스에 담당자")
    check('data-card="hwang"' not in body10 and "hyunscar@naver.com" not in body10,
          "기본 화면에 황재현 이사 명함 카드는 없다")
    check("/leaders.vcf?card=joo_commercial" in body10, "기본 명함의 연락처 저장 주소")

    j10h = make_share(admin, title="주택 손님", cards=["joo_housing"])
    check(j10h["cards"] == ["joo_housing"], "주택용만 선택")
    code10h, body10h = page(leaders.app.test_client(), j10h["id"])
    check(code10h == 200 and 'class="biz-card"' not in body10h, "주택용 링크 화면 200(컴팩트)")
    check("/leaders.vcf?card=joo_housing" in body10h, "주택용 명함의 연락처 저장 주소")
    check("가락로 79, 1F" in body10h, "주택용 명함의 주소(1F) — 약도 시트")
    body10h_main = body10h.split("<footer>")[0]
    check("공인중개사 주현지(대표)" in body10h_main and "공인중개사 황재현(이사)" not in body10h_main,
          "원스탑 박스는 주현지 대표 한 명만, 행정사 줄 없음")
    check("황재현" not in body10h and "010-4433-9192" not in body10h, "주택 손님 화면에 행정사 명함 없음")
    check("공인중개사가 직접 확인한 브리핑" in body10h
          and "리더스행정사 행정사가 함께" not in body10h,
          "주택용만 고르면 신뢰 띠도 주택 손님에 맞춘다")
    check("리더스행정사 협업" not in body10h, "안내문에서도 행정사 협업 문구를 뺀다")
    check("02-418-3660" not in body10h and "010-4433-9192" not in body10h,
          "주택 손님 원스탑 박스에 행정사 연락처가 없다")
    check("02-423-7797" in body10h and "010-8913-1255" in body10h, "주택 손님 박스에 부동산 번호")
    check("행정사" not in j10h["kakao_text"], f"주택용 카톡 문구에 행정사가 없다")
    check("공인중개사가 권리·건축물대장을 직접 확인" in j10h["kakao_text"], "주택용 카톡 신뢰 문구")

    j10a = make_share(admin, title="세 분 명함", cards=["hwang", "joo_housing", "joo_commercial"])
    check(j10a["cards"] == ["joo_commercial", "joo_housing", "hwang"],
          f"고른 순서와 상관없이 정해진 차례 (실제 {j10a['cards']})")
    code10a, body10a = page(leaders.app.test_client(), j10a["id"])
    check(code10a == 200, "세 장 링크 200")
    check("공인중개사 주현지(대표)" in body10a and "공인중개사 황재현(이사)" in body10a
          and "행정사 황재현" in body10a, "원스탑 박스에 두 분 연락처")
    for phrase in ("010-8913-1255", "010-4433-9192", "황재현", "이사", "공인중개사 · 행정사"):
        check(phrase in body10a, f"세 장 화면에 '{phrase}'")
    check(body10a.count('href="/leaders.vcf?card=') == 3, "명함마다 연락처 저장 링크")
    check("리더스행정사 행정사가 함께" in body10a, "협업 신뢰 띠")

    j10e = make_share(admin, title="명함 없음", cards=[])
    check(j10e["cards"] == ["joo_commercial"], "빈 목록이면 기본 명함")
    j10u = make_share(admin, title="모르는 명함", cards=["bogus"])
    check(j10u["cards"] == ["joo_commercial"], "모르는 값이면 기본 명함")
    leaders.x("UPDATE shares SET cards='' WHERE id=?", (j10u["id"],))
    code10u, body10u = page(leaders.app.test_client(), j10u["id"])
    check(code10u == 200 and "/leaders.vcf?card=joo_commercial" in body10u,
          "옛 링크(cards 비어 있음)도 기본 명함으로 열린다")

    rows10 = {it["id"]: it for it in admin.get("/api/shares").get_json()["items"]}
    check(rows10[j10a["id"]]["cards"] == ["joo_commercial", "joo_housing", "hwang"],
          "공유 현황 목록에 명함 선택이 남는다")

    home = admin.get("/").get_data(as_text=True)
    check("포함할 명함 선택" in home, "링크 만들기 화면에 명함 선택 칸")
    for key in ("joo_commercial", "joo_housing", "hwang"):
        check(f'class="shareCard" value="{key}"' in home, f"명함 체크박스 {key}")
    check("cards: selectedShareCards()" in home, "고른 명함을 서버로 보낸다")
    check("resetShareCards()" in home, "창을 열 때 기본 명함으로 되돌린다")

    print("[11] 명함별 연락처(.vcf) — 주택용·황재현 이사·모르는 값")

    def vcard(query=""):
        r = leaders.app.test_client().get("/leaders.vcf" + query)
        raw = r.get_data(as_text=True)
        return r, raw.replace("\r\n ", ""), raw

    rh, th, rawh = vcard("?card=joo_housing")
    check(rh.status_code == 200 and "TITLE:리더스부동산 대표 · 공인중개사" in th, "주택용 직함")
    check("EMAIL;TYPE=WORK:assabuja@naver.com" in th and "가락로 79, 1F" in th, "주택용 메일·주소")
    check("housing" in rh.headers.get("Content-Disposition", ""),
          f"주택용 파일명 ({rh.headers.get('Content-Disposition')})")
    rw, tw, raww = vcard("?card=hwang")
    check(rw.status_code == 200, "/leaders.vcf?card=hwang 200")
    check("FN:황재현" in tw and "ORG:리더스부동산 · 리더스행정사" in tw, "황재현 이사 이름·상호")
    check("TITLE:공인중개사 · 행정사 (이사)" in tw, "황재현 이사 직함")
    check("TEL;TYPE=CELL:010-4433-9192" in tw and "EMAIL;TYPE=WORK:hyunscar@naver.com" in tw,
          "황재현 이사 번호·메일")
    check("황's 법과부동산 이야기" in tw, "황재현 이사 블로그")
    rb, tb, _ = vcard("?card=nope")
    check(rb.status_code == 200 and "FN:주현지" in tb, "모르는 card 값은 기본 명함")
    for raw in (rawh, raww):
        long_lines = [l for l in raw.split("\r\n") if len(l.encode("utf-8")) > 75]
        check(not long_lines, f"75바이트 넘는 줄 없음 ({len(long_lines)}줄)")

    print("[12] 화면 모드(layout) — 기본 컴팩트·어르신용 large·옛 링크·모르는 값")

    def layout_of(body):
        return "large" if 'id="briefMap"' in body else "compact"

    j12 = make_share(admin, title="모드 기본")
    check(j12["layout"] == "compact", f"모드 없이 만들면 컴팩트 (실제 {j12['layout']})")
    code12, body12 = page(leaders.app.test_client(), j12["id"])
    check(code12 == 200 and layout_of(body12) == "compact", "기본 화면은 컴팩트 리스트형")

    j12b = make_share(admin, title="모드 큰글씨", layout="large")
    check(j12b["layout"] == "large", "layout=large 그대로 저장")
    code12b, body12b = page(leaders.app.test_client(), j12b["id"])
    check(code12b == 200 and layout_of(body12b) == "large", "large 는 큰 글씨·약도 펴침형으로 렌더")

    for bogus in ("", "bogus", "COMPACT", "  ", None):
        jx = make_share(admin, title="모드 이상값", layout=bogus) if bogus is not None else make_share(admin, title="모드 없음2")
        check(jx["layout"] == "compact", f"모르는 모드({bogus!r})는 컴팩트로")

    # 옛 링크: layout 칸이 비어 있는 줄(개편 전 데이터)은 컴팩트로 열린다
    leaders.x("UPDATE shares SET layout='' WHERE id=?", (j12["id"],))
    code12c, body12c = page(leaders.app.test_client(), j12["id"])
    check(code12c == 200 and layout_of(body12c) == "compact", "옛 링크(layout 비어 있음)도 컴팩트로 열린다")

    rows12 = {it["id"]: it for it in admin.get("/api/shares").get_json()["items"]}
    check(rows12[j12b["id"]]["layout"] == "large", "공유 현황 목록에 모드가 남는다")
    check(rows12[j9["id"]]["layout"] == "compact", "목록에서도 기본은 컴팩트")

    home12 = admin.get("/").get_data(as_text=True)
    check("손님 화면 모드" in home12, "링크 만들기 화면에 모드 선택 칸")
    check('class="shareLayout" value="compact" checked' in home12, "컴팩트가 기본 선택")
    check('class="shareLayout" value="large"' in home12, "큰 글씨·약도 펴침형 선택지")
    check("layout: selectedShareLayout()" in home12, "고른 모드를 서버로 보낸다")
    check("resetShareLayout()" in home12, "창을 열면 기본 모드로 되돌린다")

    print("[13] 컴팩트 리스트형 — 한 화면 3~4건 · 체크 방문 신청 · 원스탑 박스")
    ITEMS13 = [
        {"mine": True, "name": "석촌동 274-2 1층 상가", "addr": "송파구 석촌동 274-2",
         "dong": "석촌동", "type": "상가", "trade": "월세", "price": "2,000/150",
         "pyeong": 15.0, "floor": "1/4", "elevator": "있음", "key_money": "3,000",
         "memo": "대로변 코너. 주차 1대.", "lat": 37.5015, "lng": 127.0960},
        {"mine": False, "name": "방이동 122-17 3름", "addr": "송파구 방이동 122-17",
         "dong": "방이동", "type": "사무실", "trade": "매매", "price": "12억",
         "area_excl": 99.0, "floor": "3/5", "lat": 37.5110, "lng": 127.1170},
        {"mine": False, "name": "잠실동 12-3 코너 상가", "addr": "송파구 잠실동 12-3",
         "dong": "잠실동", "type": "상가", "trade": "월세", "price": "1,000/100",
         "area_excl": 66.1, "floor": "1/5", "elevator": "없음", "lat": 37.5130, "lng": 127.1000},
    ]
    j13 = make_share(admin, title="컴팩트 시험", items=ITEMS13, client_name="김 사장")
    sid13 = j13["id"]
    code13, body13 = page(leaders.app.test_client(), sid13)
    check(code13 == 200, f"컴팩트 화면 {code13}")

    # 한 건이 한 화면을 차지하지 않고, 줄마다 3줄로 압축
    check(body13.count('class="crow"') == 3, "매물 3건이 컴팩트 줄로")
    check('class="card"' not in body13, "컴팩트형에는 큰 카드(.card)가 없다")
    check(body13.count('class="cchk"') == 3, "매물마다 방문 희망 체크박스")
    check(body13.count('class="cthumb"') == 3, "매물마다 번호 배지")
    check("월세 2,000/150" in body13, "1줄: 굵은 가격(월세 2,000/150)")
    check("매매 12억" in body13, "1줄: 매매도 가격 앞에 붙는다")
    check('class="ctype">상가<' in body13 and 'class="ctype">사무실<' in body13, "1줄: 유형 배지")
    check("1/4층" in body13 and "15.0평(49.6㎡)" in body13 and "엘베 있음" in body13,
          "3줄: 층·전용평수(평+㎡)·엘베")
    check("권리금 3,000" in body13, "3줄: 핵심 태그(권리금)")
    check('class="cl2">석촌동 274-2 1층 상가<' in body13, "2줄: 핵심 위치·제목 한 줄")
    check("white-space:nowrap" in body13.split(".cl2{")[1].split("}")[0]
          and "text-overflow:ellipsis" in body13.split(".cl2{")[1].split("}")[0],
          "2줄은 한 줄 말넄임")
    heights = re.search(r"\.crow\{([^}]*)\}", body13)
    check(heights is not None, "줄 높이 규칙(.crow)이 있다")

    # 탭하면 아코디언으로 펼침 + 지도는 펼칠 때 invalidateSize
    check(body13.count('class="cbody" id="body') == 3, "매물마다 접히는 상세 영역")
    check(body13.count(' hidden>') >= 3, "상세 영역은 처음에 접혀 있다")
    check('aria-expanded="false"' in body13, "접기 버튼 상태 표기(aria-expanded)")
    check("대로변 코너" in body13, "펼치면 상세 메모")
    check(body13.count('class="cmap" id="map') == 3, "펼치면 매물별 지도")
    check("invalidateSize" in body13, "펼칠 때 지도 크기를 다시 잡는다(invalidateSize)")
    check("ensureItemMap" in body13, "지도는 펼칠 때 처음 그린다")

    # 상세 안의 반응 버튼은 없고, 매물마다 메모 칸+저장 버튼은 남는다
    check('class="rbtn' not in body13, "상세에 보고싶어요·패스 버튼이 없다")
    check(body13.count('class="rnote"') == 3, "매물 3건 모두 메모 칸")
    check(body13.count('class="rnote-save"') == 3, "매물 3건 모두 메모 저장 버튼")
    check("원문 보기" not in body13, "번지 가린 링크에 '원문 보기' 문구는 없다")

    # 하단 고정 바 + 방문 신청 시트 → 기존 피드백 API 로 보낸다
    check('id="pickbar"' in body13 and 'id="pickbar" hidden' in body13, "선택 전에는 숨긴 하단 바")
    check("선택한 0건 방문 신청하기" in body13, "하단 바 문구: 선택한 N건 방문 신청하기")
    check('id="visitModal"' in body13 and 'id="visitTime"' in body13 and 'id="visitMemo"' in body13,
          "방문 희망 시간·메모 입력 칸")
    check('value="주차 가능합니다. "' in body13.split('id="visitMemo"')[1].split(">")[0],
          "방문 신청 메모 기본값: '주차 가능합니다. '")
    check('var VISIT_MEMO_DEFAULT = "주차 가능합니다. "' in body13,
          "시트를 다시 열어도 기본 메모가 다시 들어간다")
    check('id="visitSend"' in body13, "신청 보내기 버튼")
    check('return "/s/" + encodeURIComponent(SID) + "/react"' in body13,
          "방문 신청은 기존 피드백 API(/s/<id>/react)로 보낸다")
    check('action: "want", value: true' in body13 and 'action: "note", note: note' in body13,
          "신청한 매물은 보고싶어요+메모로 남긴다")

    # 원스탑 박스 — 2026-12-15 지시대로 두 사무실 연락처·법정 표시사항을 한 칸에
    check('class="os"' in body13, "리더스 원스탑 박스")
    check("리더스부동산</b><i>ㅣ 중개.인허가.권리분석</i>" in body13, "원스탑: 리더스부동산 줄")
    check("리더스행정사</b><i>ㅣ 상업용 전문중개. 인,허가전문.행정자문.행정대행.출입국visa</i>" in body13,
          "원스탑: 리더스행정사 줄(상업용 전문중개·인허가·행정자문·행정대행·출입국visa)")
    for row in ("리더스부동산", "02-423-7797", "공인중개사 주현지(대표)", "010-8913-1255",
                "공인중개사 황재현(이사)", "010-4433-9192",
                "리더스 행정사사무소", "02-418-3660", "행정사 황재현"):
        check(row in body13, f"원스탑 줄에 '{row}'")
    check("주소: 서울 송파구 가락로79, 1층 106호 · 부동산등록번호 11710-2019-00198" in body13,
          "법정 표시사항(주소·부동산등록번호)")
    check("주차장안내 : 가락로79번지. 동일 건물뒤편에 있으며 방문 전화주시면 차단기 열어드립니다." in body13,
          "주차장 안내 문구")
    check('class="os-legal"' in body13, "법정 표시사항은 작은 글씨 칸으로")
    check('id="dirOpen"' in body13 and 'id="dirModal"' in body13,
          "'오시는 길/약도'는 버튼을 누르면 편다")
    check("leaders_directions.jpg" in body13 and "leaders_card.jpg" in body13,
          "약도 시트에 약도·가게 사진")
    check("네이버 지도로 길찾기" in body13, "약도 시트에 네이버 지도 길찾기")
    check("연락처 저장" in body13 and "/leaders.vcf?card=joo_commercial" in body13,
          "원스탑: 연락처 저장(.vcf)")
    check("계약·조건 문의는 담당 중개사" in body13, "우회계약 방지 안내 1줄")
    check(body13.count('class="osb') == 2, "원스탑 작은 버튼 2개(오시는 길·연락처)")
    # 주현지 대표 번호는 박스 한 곳에만 — 하단 고정 바·footer 에서 중복을 뻼다
    check(body13.count("010-8913-1255") == 1,
          f"010-8913-1255 는 박스에 한 번만 (실제 {body13.count('010-8913-1255')}번)")
    check(body13.count("02-423-7797") == 1, "02-423-7797 도 한 번만")
    check("010-8913-1255</span>" not in body13.split('<footer>')[1].split('</footer>')[0],
          "footer 에 전화번호를 되풀이하지 않는다")
    body13_markup = body13.split("</style>")[1]
    check('class="biz-card"' not in body13_markup and 'id="bizDir"' not in body13_markup,
          "컴팩트형에는 긴 명함 카드·약도 펄침이 없다")

    # 카톡 문구 다이어트 — 핵심 4줄 + 링크
    kt = j13["kakao_text"]
    check(len(kt.splitlines()) <= 5, f"카톡 문구가 5줄 이내 (실제 {len(kt.splitlines())}줄)")
    check(kt.splitlines()[0].startswith("[리더스부동산]"), "첫 줄은 상호+제목")
    check("김 사장님" in kt and "추천 매물 3건" in kt, "둘째 줄에 고객명·건수")
    check(kt.rstrip().endswith(j13["url"]) and kt.count(j13["url"]) == 1, "링크는 끝에 한 번")
    check("담당 중개사" in kt, "계약 문의 안내 유지")

    check(leaders.app.test_client().get(f"/s/{sid13}.pdf").status_code == 200, "컴팩트 링크도 PDF 200")


    print("[14] 매물 사진 — 목록 썸네일·펼친 사진·검사(형식·장수·크기)·payload 상한")
    ITEMS14 = [
        dict(ITEMS13[0], photos=[TINY_JPEG, TINY_JPEG]),
        dict(ITEMS13[1]),                                     # 사진 없음 → 번호 배지
        dict(ITEMS13[2], photos=[TINY_JPEG] * 6),             # 6장 → 4장까지만
    ]
    j14 = make_share(admin, title="사진 시험", items=ITEMS14)
    code14, body14 = page(leaders.app.test_client(), j14["id"])
    check(code14 == 200, f"사진 브리핑 화면 {code14}")
    check(body14.count('data:image/jpeg;base64,') >= 4, "매물 사진이 화면에 실려 온다")
    check('class="cthumb"' in body14 and '<img src="data:image/jpeg;base64,' in body14,
          "컴팩트 목록 왼쪽 네모 칸에 대표 사진")
    thumb1 = body14.split('<article class="crow" data-idx="1"')[1].split("</article>")[0]
    check('data:image/jpeg;base64,' in thumb1 and 'class="cthumb"' in thumb1,
          "1번 매물 줄에 사진 썸네일")
    check('class="n">1<' in thumb1, "사진 위에 번호 배지")
    thumb2 = body14.split('<article class="crow" data-idx="2"')[1].split("</article>")[0]
    check(re.search(r'class="cthumb">\s*2\s*</span>', thumb2) is not None,
          "사진 없는 매물은 번호 배지")
    check("매물 사진 4장" in body14, "사진이 많으면 4장까지만 담긴다")
    check('class="cphb"' in body14 and "크게 보입니다" in body14, "펼치면 사진을 크게 볼 수 있다")
    check('id="lightbox"' in body14 and "lightImg" in body14, "사진 크게 보기(라이트박스)")

    j14L = make_share(admin, title="사진 큰글씨", items=[dict(ITEMS13[0], photos=[TINY_JPEG])],
                      layout="large")
    code14L, body14L = page(leaders.app.test_client(), j14L["id"])
    check(code14L == 200 and "lgph" in body14L and "data:image/jpeg;base64," in body14L,
          "큰 글씨형에서도 사진이 보인다")

    bad = make_share(admin, title="사진 검사", items=[dict(
        ITEMS13[0],
        photos=["https://example.com/x.jpg", "data:text/plain;base64,aGk=",
                "data:image/jpeg;base64,@@not-base64@@",
                "data:image/jpeg;base64," + base64.b64encode(b"x" * 230000).decode(),
                TINY_JPEG],
    )])
    codeb, bodyb = page(leaders.app.test_client(), bad["id"])
    check(codeb == 200, f"검사 브리핑 {codeb}")
    check("data:text/plain" not in bodyb and "example.com/x.jpg" not in bodyb,
          "사진이 아닌 값은 버린다")
    check(bodyb.count("data:image/jpeg;base64,") >= 1, "정상 사진만 남는다")
    check("매물 사진 1장" in bodyb, "한 장 상한(220KB)을 넘는 사진은 버린다")

    j14t = make_share(admin, title="사진 thumb", items=[dict(ITEMS13[0], thumb=TINY_JPEG)])
    codet, bodyt = page(leaders.app.test_client(), j14t["id"])
    check(codet == 200 and "data:image/jpeg;base64," in bodyt, "thumb 한 장으로 보내도 사진으로 담는다")

    j14h = make_share(admin, title="사진 가림", items=[dict(ITEMS13[0], photos=[TINY_JPEG])], hide_exact_addr=True)
    codeh, bodyh = page(leaders.app.test_client(), j14h["id"])
    check(codeh == 200 and "data:image/jpeg;base64," in bodyh and "274-2" not in bodyh,
          "번지 가림 링크에서도 사진은 보이고 지번은 그대로 가린다")

    # 너무 큰 payload 는 통째로 거절한다 (사진 6건 × 4장 × 200KB ≈ 6.4MB > 6MB 상한)
    big = "data:image/jpeg;base64," + base64.b64encode(b"y" * 200000).decode()
    heavy = [dict(ITEMS13[0], photos=[big] * 4) for _ in range(6)]
    rheavy = admin.post("/api/shares", json={"title": "무거운 사진", "items": heavy})
    check(rheavy.status_code == 400, f"사진이 너무 많은 링크는 400 (실제 {rheavy.status_code})")
    check("사진이 너무 많습니다" in (rheavy.get_json() or {}).get("error", ""), "400 안내 문구")
    # 요청 자체가 한도(8MB)를 넘으면 413 + 읽을 수 있는 안내
    rheavy2 = admin.post("/api/shares", json={"title": "더 무거운 사진",
                                            "items": [dict(ITEMS13[0], photos=[big] * 4) for _ in range(14)]})
    check(rheavy2.status_code == 413, f"8MB 넘는 요청은 413 (실제 {rheavy2.status_code})")
    check("사진을 1~2장으로 줄이거나" in (rheavy2.get_json() or {}).get("error", ""), "413 안내 문구")

    home14 = admin.get("/").get_data(as_text=True)
    check('id="sharePhotos"' in home14, "링크 만들기 화면에 매물 사진 칸")
    check('inp.accept = "image/*"' in home14, "휴대폰 갤러리에서 고르는 파일 선택")
    check('toDataURL("image/jpeg"' in home14, "고를 때 JPEG로 줄인다(canvas)")
    check("400 / Math.max(w, h)" in home14, "긴 변 400px로 줄인다")
    check("SHARE_PHOTO_MAX = 4" in home14 and "photos = sharePhotosFor(key)" in home14,
          "매물마다 최대 4장·payload 에 photos 로 담는다")
    check("renderSharePhotos()" in home14, "고른 사진을 창에 바로 보여 준다")
    check("photoKeyFor" in home14 and "hydratePropertyPhotos" in home14,
          "매물사진첩에서 기존 사진을 자동으로 채운다")
    check("/api/property-photos" in home14, "사진첩 조회 API 를 부른다")
    check("copy.photo_key = photoKeyFor(key, it)" in home14, "매물 키(photo_key)를 함께 보낸다")
    check("PROP_PHOTOS_TOUCHED" in home14, "손님이 직접 고친 사진은 사진첩으로 덮어쓰지 않는다")


    print("[15] 매물 배지 — 썸네일 대각선 리본·모르는 값·큰 글씨형")
    ITEMS15 = [
        dict(ITEMS13[0], badge="추천"),
        dict(ITEMS13[1], badge="급매"),
        dict(ITEMS13[2], badge="계약완료"),
    ]
    j15 = make_share(admin, title="배지 시험", items=ITEMS15)
    code15, body15 = page(leaders.app.test_client(), j15["id"])
    check(code15 == 200, f"배지 브리핑 화면 {code15}")
    check(body15.count('class="rb"') == 3, "매물 3건 모두 리본")
    for b in ("추천", "급매", "계약완료"):
        check(f'data-badge="{b}"' in body15, f"리본에 '{b}'")
    check("transform:rotate(-45deg)" in body15, "리본은 45도 대각선")
    check('.cthumb .rb[data-badge="계약완료"]' in body15 and "background:#9AA1AF" in body15,
          "계약완료는 차분한 회색 톤")
    check('.cthumb .rb[data-badge="급매"]' in body15 and "background:#C0421C" in body15,
          "급매는 포인트 컬러")
    check('.cthumb .rb[data-badge="강추"]' in body15 and "background:#B8934A" in body15,
          "강추는 골드 톤")

    j15n = make_share(admin, title="배지 없음", items=[dict(ITEMS13[0])])
    coden, bodyn = page(leaders.app.test_client(), j15n["id"])
    check(coden == 200 and 'class="rb"' not in bodyn, "배지를 고르지 않으면 리본이 없다")

    j15x = make_share(admin, title="배지 이상값", items=[dict(ITEMS13[0], badge="광고")])
    codex, bodyx = page(leaders.app.test_client(), j15x["id"])
    check(codex == 200 and 'class="rb"' not in bodyx and "광고" not in bodyx.split("</style>")[1][:4000],
          "정해진 배지가 아니면 표시하지 않는다")

    j15L = make_share(admin, title="배지 큰글씨", items=[dict(ITEMS13[0], badge="최상")], layout="large")
    codeL, bodyL = page(leaders.app.test_client(), j15L["id"])
    check(codeL == 200 and 'class="btag" data-badge="최상"' in bodyL, "큰 글씨형에는 배지 칩으로")

    home15 = admin.get("/").get_data(as_text=True)
    for opt in ("추천", "급매", "강추", "최상", "무권리", "계약완료"):
        check(f'"{opt}"' in home15.split("SHARE_BADGE_OPTIONS")[1][:200], f"배지 선택지 '{opt}'")
    check("배지 없음" in home15, "'배지 없음'(빈 값) 선택지")
    check('sel.className = "phsel"' in home15, "매물마다 배지 셀렉트")
    check("copy.badge = SHARE_BADGES[key]" in home15, "고른 배지를 item.badge 로 보낸다")

    print("[16] 네이버 광고 보기 — 우리 매물에만, 번지 가리기를 끈 링크에서")
    ITEMS16 = [
        dict(ITEMS13[0], source_url="https://fin.land.naver.com/articles/2667892878"),
        dict(ITEMS13[1], source_url="https://new.land.naver.com/offices?articleNo=2667402500"),
    ]
    j16 = make_share(admin, title="광고 링크", items=ITEMS16, hide_exact_addr=False)
    code16, body16 = page(leaders.app.test_client(), j16["id"])
    check(code16 == 200, f"광고 링크 화면 {code16}")
    check(body16.count("네이버 광고 보기") == 1, "우리 매물에만 '네이버 광고 보기' 버튼")
    check("fin.land.naver.com/articles/2667892878" in body16, "우리 매물 네이버 광고로 연결")
    check("2667402500" not in body16 and "new.land.naver.com" not in body16,
          "타부동산(공동중개) 매물의 네이버 링크는 숨긴다(우회 계약 방지)")
    check("원문 보기" not in body16, "'원문 보기' 대신 '네이버 광고 보기'")
    j16h = make_share(admin, title="광고 링크 가림", items=ITEMS16)
    _, body16h = page(leaders.app.test_client(), j16h["id"])
    check(body16h.count("네이버 광고 보기") == 1 and "2667892878" in body16h,
          "번지 가리기 링크에도 우리 매물 광고 링크는 상세에 나온다")
    check("2667402500" not in body16h and "new.land.naver.com" not in body16h,
          "번지 가리기 링크에서도 타부동산 링크는 숨긴다")
    home16 = admin.get("/").get_data(as_text=True)
    check("번지 가리기가 켜져 있어도 상세 화면에 표시되며" in home16, "링크 만들기 창에 광고 버튼 안내")
    j16L = make_share(admin, title="광고 링크 큰글씨", items=ITEMS16, hide_exact_addr=False, layout="large")
    _, body16L = page(leaders.app.test_client(), j16L["id"])
    check(body16L.count("네이버 광고 보기") == 1 and "2667402500" not in body16L,
          "큰 글씨형도 우리 매물 광고만 보여 준다")

    print("[17] 매물사진첩(property_photos) — 공유 때 자동 저장·다음에 자동 채움")
    KEY = "mine:777"
    j17 = make_share(admin, title="사진첩 저장",
                     items=[dict(ITEMS13[0], photos=[TINY_JPEG, TINY_JPEG], photo_key=KEY)])
    r = admin.get("/api/property-photos?keys=" + KEY)
    check(r.status_code == 200, f"사진첩 조회 {r.status_code}")
    got = (r.get_json() or {}).get("items", {}).get(KEY) or []
    check(len(got) == 2 and got[0].startswith("data:image/jpeg;base64,"),
          "공유 때 붙인 사진 2장이 매물사진첩에 저장된다")

    make_share(admin, title="사진첩 유지", items=[dict(ITEMS13[0], photo_key=KEY)])
    got2 = admin.get("/api/property-photos?keys=" + KEY).get_json()["items"][KEY]
    check(len(got2) == 2, "사진 없이 다시 보낸 링크는 사진첩을 지우지 않는다")

    make_share(admin, title="사진첩 갱신",
               items=[dict(ITEMS13[0], photos=[TINY_JPEG] * 3, photo_key=KEY)])
    got3 = admin.get("/api/property-photos?keys=" + KEY).get_json()["items"][KEY]
    check(len(got3) == 3, "새로 담은 사진으로 갱신된다")

    # 매물번호 키 — photo_key가 없으면 article_no로 만든다(경제·주택 매물)
    make_share(admin, title="매물번호 키",
               items=[dict(ITEMS13[2], photos=[TINY_JPEG], article_no="2667402500")])
    gotA = admin.get("/api/property-photos?keys=article:2667402500").get_json()["items"]
    check(len(gotA.get("article:2667402500") or []) == 1, "매물번호(article:…)로도 사진첩에 쌓인다")

    make_share(admin, title="사진 검사", items=[dict(
        ITEMS13[0], photo_key="mine:778",
        photos=["data:text/plain;base64,aGk=", TINY_JPEG])])
    gotB = admin.get("/api/property-photos?keys=mine:778").get_json()["items"].get("mine:778") or []
    check(len(gotB) == 1, "사진이 아닌 값은 사진첩에 저장하지 않는다")

    check(admin.get("/api/property-photos?keys=mine:999999").get_json()["items"] == {},
          "저장된 사진이 없는 매물은 빈 목록")
    many = ",".join("mine:%d" % i for i in range(51))
    check(admin.get("/api/property-photos?keys=" + many).status_code == 400,
          "한 번에 51개 키는 400")
    check(leaders.app.test_client().get("/api/property-photos?keys=" + KEY).status_code == 401,
          "로그인 없이는 사진첩 조회 401")
    check(admin.get("/api/property-photos").status_code == 200, "키가 없으면 빈 결과 200")

    _, body17 = page(leaders.app.test_client(), j17["id"])
    check(KEY not in body17 and "photo_key" not in body17, "손님 화면에 내부 사진첩 키가 없다")
    check("매물 사진 2장" in body17, "사진첩에 저장된 사진이 손님 화면에도 보인다")

    hz = admin.get("/healthz").get_json()
    check(hz["ok"] is True, "healthz ok")
    check(hz["columns"]["ok"] is True and "table.property_photos" not in hz["columns"]["missing"],
          "healthz가 property_photos 표를 확인한다")

    print("[18] 컴팩트형 주소 표시 — 이름이 있어도 요약·펼침에 주소(가림 여부 그대로)")
    ITEMS18 = [
        {"mine": True, "name": "석촌동 274-2 1층 상가", "addr": "송파구 석촌동 274-2",
         "dong": "석촌동", "type": "상가", "trade": "월세", "price": "2,000/150",
         "pyeong": 15.0, "floor": "1/4", "memo": "대로변 코너. 주차 1대.",
         "lat": 37.5015, "lng": 127.0960},
        {"mine": False, "name": "방이동 122-17 3룸", "addr": "송파구 방이동 122-17",
         "dong": "방이동", "type": "사무실", "trade": "매매", "price": "12억",
         "area_excl": 99.0, "floor": "3/5", "lat": 37.5110, "lng": 127.1170},
    ]

    def row_of(body, idx):
        return body.split(f'<article class="crow" data-idx="{idx}"')[1].split("</article>")[0]

    # ① 번지 가리기를 끈 컴팩트 링크 — 전체 주소가 요약 줄과 펼침 맨 위에 보인다
    j18 = make_share(admin, title="컴팩트 주소", items=ITEMS18, hide_exact_addr=False)
    check(j18["layout"] == "compact", "컴팩트형 링크")
    code18, body18 = page(leaders.app.test_client(), j18["id"])
    check(code18 == 200, f"컴팩트 주소 화면 {code18}")
    r18 = row_of(body18, 1)
    check('class="cl2">석촌동 274-2 1층 상가<' in r18, "요약 물건명 줄은 그대로")
    check('<span class="caddr">송파구 석촌동 274-2</span>' in r18,
          "요약 물건명 아래 주소 줄에 전체 주소(가리기 끔)")
    check('<p class="caddr">📍 송파구 석촌동 274-2</p>' in r18,
          "펼침 맨 위 주소 줄에 전체 주소(가리기 끔)")
    check('<span class="caddr">송파구 방이동 122-17</span>' in row_of(body18, 2),
          "2번 매물도 주소 줄이 보인다")
    check('.clines .caddr{' in body18 and '.caddr{margin:10px 0 0' in body18,
          "요약 주소 줄(.clines .caddr)·펼침 주소 줄(.caddr) 스타일이 있다")

    # ② 번지 가리기를 켠 컴팩트 링크 — 마스킹된 주소만, 실제 번지는 어디에도 없다
    j18h = make_share(admin, title="컴팩트 주소 가림", items=ITEMS18, hide_exact_addr=True)
    check(j18h["hide_exact_addr"] is True, "번지 가리기 켜짐")
    code18h, body18h = page(leaders.app.test_client(), j18h["id"])
    check(code18h == 200, f"컴팩트 가림 화면 {code18h}")
    r18h = row_of(body18h, 1)
    check("274-2" not in body18h and "122-17" not in body18h,
          "가림 링크에는 실제 번지가 화면 어디에도 없다")
    check('<span class="caddr">송파구 석촌동 일대</span>' in r18h,
          "요약 주소 줄에는 마스킹된 주소(석촌동 일대)만")
    check('<p class="caddr">📍 송파구 석촌동 일대</p>' in r18h,
          "펼침 주소 줄에도 마스킹된 주소만")
    check('<span class="caddr">송파구 방이동 일대</span>' in row_of(body18h, 2),
          "2번 매물 주소도 마스킹된다")

    # ③ 물건명이 없거나 주소와 같으면 주소 줄을 겹쳐 넣지 않는다
    j18e = make_share(admin, title="컴팩트 주소 겹침", hide_exact_addr=False, items=[
        {"name": "", "addr": "송파구 잠실동 12-3", "type": "상가", "trade": "월세",
         "price": "1,000/100", "floor": "1/5"},
        {"name": "송파구 잠실동 12-3", "addr": "송파구 잠실동 12-3", "type": "상가",
         "trade": "월세", "price": "1,000/100", "floor": "1/5"},
    ])
    _, body18e = page(leaders.app.test_client(), j18e["id"])
    check('<span class="caddr">' not in body18e, "물건명=주소이거나 비어 있으면 요약 주소 줄을 겹치지 않는다")
    check(body18e.count('<p class="caddr">') == 2, "펼침 주소 줄은 두 매물 모두 한 번씩")

    print("\n모두 통과")


if __name__ == "__main__":
    main()
