"""건축물대장 표제부 PDF 저장 기능 시험.

실행: python3 tests/test_building_pdf.py
- 로그인 전에는 401 JSON(화면 잠금 회귀 확인)
- 로그인 후 POST /api/building/pdf 가 200 + application/pdf + 한글·면적이 들어간 PDF 바이트
"""

import io
import os
import re
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.dirname(HERE)

# 로컬 시험용 설정: 임시 폴더 DB(저장소의 leaders.db를 건드리지 않는다), http 쿠키 허용
_tmp = tempfile.mkdtemp(prefix="leaders_test_")
os.environ["DATA_DIR"] = _tmp
os.environ["ADMIN_PIN"] = "test-pin-1234"
os.environ["COOKIE_SECURE"] = "0"
os.environ.pop("DATABASE_URL", None)

sys.path.insert(0, APP_DIR)
import app as leaders  # noqa: E402

SAMPLE = {
    "address": "서울특별시 송파구 방이동 62-12",
    "jibun": "62-12",
    "dong": "방이동",
    "road_address": "서울특별시 송파구 위례성대로12길 7",
    "building": {
        "title": {
            "bldNm": "리더스빌딩",
            "regstrKindCdNm": "일반건축물",
            "platPlc": "서울특별시 송파구 방이동 62-12",
            "newPlatPlc": "서울특별시 송파구 위례성대로12길 7",
            "mainPurpsCdNm": "제2종근린생활시설",
            "etcPurps": "사무소, 소매점",
            "strctCdNm": "철근콘크리트구조",
            "roofCdNm": "철근콘크리트",
            "platArea": "232.6",
            "archArea": "138.4",
            "totArea": "612.35",
            "vlRatEstmTotArea": "598.1",
            "bcRat": "59.5",
            "vlRat": "257.2",
            "grndFlrCnt": "5",
            "ugrndFlrCnt": "1",
            "height": "18.4",
            "hhldCnt": "0",
            "hoCnt": "9",
            "rideUseElvtCnt": "1",
            "emgenUseElvtCnt": "0",
            "indrAutoUtcnt": "3",
            "oudrAutoUtcnt": "1",
            "pmsDay": "20150312",
            "stcnsDay": "20150601",
            "useAprDay": "20161118",
        },
        "floors": [
            {"gb": "지상", "floor": "5", "use": "사무소", "area": "112.0"},
            {"gb": "지하", "floor": "1", "use": "창고", "area": "95.2"},
            {"gb": "지상", "floor": "1", "use": "소매점", "area": "132.5"},
            {"gb": "지상", "floor": "2", "use": "사무소", "area": "138.4"},
        ],
    },
}


def check(cond, msg):
    if not cond:
        print(f"  ✗ {msg}")
        raise SystemExit(1)
    print(f"  ✓ {msg}")


def pdf_text(pdf_bytes):
    from pypdf import PdfReader
    r = PdfReader(io.BytesIO(pdf_bytes))
    return "\n".join((p.extract_text() or "") for p in r.pages), len(r.pages)


def main():
    leaders.app.config["TESTING"] = True
    c = leaders.app.test_client()

    print("[1] 로그인 전 잠금")
    r = c.post("/api/building/pdf", json=SAMPLE)
    check(r.status_code == 401, f"로그인 전 POST /api/building/pdf → 401 (실제 {r.status_code})")
    check((r.get_json() or {}).get("ok") is False, "401 응답은 ok=false JSON")

    print("[2] 로그인")
    r = c.post("/login", data={"pin": "test-pin-1234", "next": "/"}, follow_redirects=False)
    check(r.status_code in (302, 303), f"로그인 → 리다이렉트 (실제 {r.status_code})")

    print("[3] 표제부 + 층별개요 PDF")
    r = c.post("/api/building/pdf", json=SAMPLE)
    check(r.status_code == 200, f"POST /api/building/pdf → 200 (실제 {r.status_code})")
    body = r.data
    check(body[:4] == b"%PDF", "응답이 PDF 바이트로 시작")
    check(r.headers.get("Content-Type", "").startswith("application/pdf"),
          f"Content-Type application/pdf (실제 {r.headers.get('Content-Type')})")
    disp = r.headers.get("Content-Disposition", "")
    check("attachment" in disp and "filename*=UTF-8''" in disp, f"첨부 파일명 헤더: {disp}")
    check("%EA%B1%B4%EC%B6%95%EB%AC%BC%EB%8C%80%EC%9E%A5_" in disp,
          "파일명이 '건축물대장_…'로 인코딩됨")

    text, pages = pdf_text(body)
    for needle in ["리더스 부동산 행정사", "010-8913-1255", "02-423-7797",
                   "건축물대장", "표제부", "리더스빌딩", "대지면적", "232.6m²", "70.4평",
                   "연면적", "612.4m²", "건폐율", "59.5%", "용적률", "층별 개요",
                   "위례성대로12길 7", "2015.03.12", "2016.11.18",
                   "정부24·세움터"]:
        check(needle in text, f"PDF 글자에 '{needle}' 있음")
    check("㎡" not in text and "m²" in text, "면적은 m²(NanumGothic에 있는 글자)로 표시")
    # 층별개요는 지하 → 지상(1→5) 차례로 정리된다.
    floor_text = text.split("층별 개요")[-1]
    order = [floor_text.index(x) for x in ["창고", "소매점", "사무소"] if x in floor_text]
    check(len(order) == 3 and order == sorted(order), "층별개요가 지하 → 지상 순으로 정리됨")
    print(f"  · 쪽수 {pages}, 크기 {len(body):,} bytes")

    out_dir = os.path.join(os.path.dirname(APP_DIR), "downloads")
    if not os.path.isdir(out_dir):
        out_dir = HERE
    out = os.path.join(out_dir, "sample_building_표제부.pdf")
    with open(out, "wb") as f:
        f.write(body)
    print(f"  · 샘플 PDF: {out}")

    print("[4] 자료 없음 → 400")
    r = c.post("/api/building/pdf", json={"address": "방이동 62-12", "building": {"title": {}, "floors": []}})
    check(r.status_code == 400, f"표제부·층 모두 비면 400 (실제 {r.status_code})")

    print("[5] 층별개요만 있어도 PDF")
    r = c.post("/api/building/pdf", json={
        "address": "서울특별시 송파구 방이동 62-12", "jibun": "62-12", "dong": "방이동",
        "building": {"title": {}, "floors": SAMPLE["building"]["floors"]},
    })
    check(r.status_code == 200, "층별개요만 있어도 200")
    check(r.data[:4] == b"%PDF", "층별개요만 있어도 PDF")

    print("[6] 화면 잠금/기존 기능 회귀")
    r = c.get("/healthz")
    check(r.status_code == 200 and (r.get_json() or {}).get("ok") is True, "/healthz ok")
    r = c.get("/api/load")
    check(r.status_code == 200, "/api/load 200(로그인 상태)")
    c2 = leaders.app.test_client()
    r = c2.get("/api/load", headers={"Accept": "application/json"})
    check(r.status_code == 401, "로그인 없는 /api/load → 401")
    r = c2.get("/")
    check(r.status_code == 302 and "/login" in r.headers.get("Location", ""),
          "로그인 없는 화면 요청 → /login")
    r = c2.get("/s/nonexistent")
    check(r.status_code == 404, "손님 링크 공개 경로는 그대로 404")

    print("\n모두 통과")


if __name__ == "__main__":
    main()
