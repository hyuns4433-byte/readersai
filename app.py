"""리더스부동산 매물판 — 독립 웹서비스 (Render 배포용).

미니앱(`리더스 매물판`)과 같은 화면을 일반 웹사이트로 옮긴 판입니다.
- 저장소: DATABASE_URL(Postgres)이 있으면 Postgres, 없으면 로컬 SQLite(leaders.db)
- 지도: OpenStreetMap 임베드 (피클 전용 embed/googlemap 대체)
- 주소 좌표: 카카오 주소검색(KAKAO_REST_KEY, 선택) → OpenStreetMap Nominatim → 내장 동 중심
- 공공데이터: data.go.kr 인증키(DATA_KEY 환경변수 또는 화면의 '인증키 설정')
- 접속 잠금: 로그인한 팀원만 매물·경쟁 매물·공적장부를 본다. 손님은 추천 링크(/s/...)와 /healthz만 열린다.
- 로그인: ADMIN_PIN 환경변수 비밀번호로 입장한다(세션 쿠키, 30일 유지).

민감한 값은 코드에 넣지 않습니다. 모두 환경변수로만 받습니다.
"""

import io
import base64
import gzip
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import sqlite3
import statistics
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from concurrent.futures import TimeoutError as FuturesTimeout
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from html import escape as html_escape
from html import unescape as html_unescape

import requests
from flask import (Flask, Response, abort, jsonify, redirect, render_template,
                   request, session, url_for)
from werkzeug.middleware.proxy_fix import ProxyFix

APP_DIR = os.path.dirname(os.path.abspath(__file__))

# ---------------------------------------------------------------- 설정

DATABASE_URL = (os.environ.get("DATABASE_URL") or "").strip()
USE_PG = DATABASE_URL.startswith(("postgres://", "postgresql://"))

DATA_DIR = os.environ.get("DATA_DIR") or os.environ.get("RENDER_DISK_DIR") or APP_DIR
os.makedirs(DATA_DIR, exist_ok=True)
DB_PATH = os.path.join(DATA_DIR, "leaders.db")

ADMIN_PIN = (os.environ.get("ADMIN_PIN") or "").strip()
DATA_KEY_ENV = (os.environ.get("DATA_KEY") or "").strip()
KAKAO_REST_KEY = (os.environ.get("KAKAO_REST_KEY") or "").strip()
NOMINATIM_UA = os.environ.get(
    "NOMINATIM_UA", "LeadersRealEstateBoard/1.0 (Songpa listing board)"
)

app = Flask(__name__, template_folder=os.path.join(APP_DIR, "templates"))
app.json.ensure_ascii = False
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

# 세션 비밀키: 환경변수 SECRET_KEY 우선. 없으면 ADMIN_PIN + DATABASE_URL(없으면 DATA_KEY)로
# 고정 키를 만든다 — Render 임시 디스크가 재배포 때 비워져도, 워커·재배포가 달라도
# 같은 세션 키를 유지해야 로그인이 플리지 않는다.
def _secret_key():
    env = (os.environ.get("SECRET_KEY") or "").strip()
    if env:
        return env
    salt_src = "\x1f".join([ADMIN_PIN, DATABASE_URL or DATA_KEY_ENV])
    if ADMIN_PIN or DATABASE_URL or DATA_KEY_ENV:
        return hashlib.sha256(("leaders-home-v1\x1f" + salt_src).encode("utf-8")).hexdigest()
    path = os.path.join(DATA_DIR, ".secret_key")
    try:
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                v = f.read().strip()
            if v:
                return v
        v = os.urandom(32).hex()
        with open(path, "w", encoding="utf-8") as f:
            f.write(v)
        return v
    except OSError:
        return os.urandom(32).hex()


app.secret_key = _secret_key()

_GZIP_TYPES = ("application/json", "text/html", "text/css", "application/javascript", "text/javascript")


@app.after_request
def _gzip_response(resp):
    """글자 응답(JSON·HTML 등)을 gzip 으로 줄여 보낸다.

    임장지도 자료가 1MB 를 넘어 휴대폰에서 느리므로, 브라우저가 gzip 을 받겠다고 하면
    약 1/4 크기로 압축해 보낸다. 파일 내려받기(엑셀·PDF)처럼 그대로 흘려보내는 응답은 건드리지 않는다.
    """
    try:
        if resp.status_code != 200 or resp.direct_passthrough:
            return resp
        if "gzip" not in (request.headers.get("Accept-Encoding") or "").lower():
            return resp
        if resp.headers.get("Content-Encoding"):
            return resp
        mt = (resp.mimetype or "").lower()
        if mt not in _GZIP_TYPES and not mt.endswith("+json"):
            return resp
        data = resp.get_data()
        if len(data) < 800:
            return resp
        gz = gzip.compress(data, 5)
        if len(gz) >= len(data):
            return resp
        resp.set_data(gz)
        resp.headers["Content-Encoding"] = "gzip"
        resp.headers["Content-Length"] = str(len(gz))
        resp.headers["Vary"] = "Accept-Encoding"
    except Exception:
        pass
    return resp

app.config.update(
    SESSION_COOKIE_NAME="leaders_session",
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    # Render는 https로만 서비스한다. 로컬에서 http로 시험할 때는 COOKIE_SECURE=0.
    SESSION_COOKIE_SECURE=(os.environ.get("COOKIE_SECURE", "1") != "0"),
    PERMANENT_SESSION_LIFETIME=timedelta(days=30),
    MAX_CONTENT_LENGTH=8 * 1024 * 1024,
)

KST = timezone(timedelta(hours=9))
STATUSES = ["계약가능", "협의중", "보류", "완료", "노출종료"]
# 네이버 광고가 내려간 매물은 바로 지우지 않고 '노출종료'로 표시해 목록 맨 아래에 둔다.
# 표시한 날(gone_date)로부터 30일이 지난 것만 업데이트 때 정리(삭제)한다 — 수기 등록 매물은 제외.
LISTING_STATUS_GONE = "노출종료"
GONE_PURGE_DAYS = 30
# 경쟁 매물 노출 상태: 모니터링에 잡혀 있으면 '노출중', 계약·내림으로 표시하면 '노출종료'.
COMP_STATUSES = ["노출중", "노출종료"]
COMP_STATUS_ON = "노출중"
COMP_STATUS_GONE = "노출종료"
TYPES = ["상가", "사무실", "건물", "빌라"]
TRADES = ["월세", "매매"]
# 주택 탭: 건물 유형·거래 구분·노출 상태
HOUSE_TYPES = ["다세대", "다가구", "연립", "단독"]
HOUSE_DEALS = ["전세", "월세", "매매"]
HOUSE_STATUS_ON = "노출중"
HOUSE_STATUS_GONE = "노출종료"
SH_KIND = "단독·다가구 매매"
PYEONG = 3.305785

SIGUNGU_CD = "11710"  # 서울 송파구
DONG_CD = {
    "잠실동": "10100",
    "신천동": "10200",
    "풍납동": "10300",
    "송파동": "10400",
    "석촌동": "10500",
    "삼전동": "10600",
    "가락동": "10700",
    "문정동": "10800",
    "장지동": "10900",
    "방이동": "11100",
    "오금동": "11200",
    "거여동": "11300",
    "마천동": "11400",
}

# 좌표를 끝내 못 구했을 때만 쓰는 동 중심(대략값). 화면에도 '동 중심(근사)'으로 표시한다.
DONG_CENTER = {
    "잠실동": (37.5088, 127.0840),
    "신천동": (37.5160, 127.1020),
    "풍납동": (37.5280, 127.1120),
    "송파동": (37.5030, 127.1080),
    "석촌동": (37.5015, 127.0960),
    "삼전동": (37.5045, 127.0870),
    "가락동": (37.4935, 127.1180),
    "문정동": (37.4860, 127.1220),
    "장지동": (37.4780, 127.1260),
    "방이동": (37.5110, 127.1170),
    "오금동": (37.5030, 127.1280),
    "거여동": (37.4930, 127.1450),
    "마천동": (37.4960, 127.1520),
}

BRS_BASE = "https://apis.data.go.kr/1613000/BldRgstHubService"
RTMS_BASE = "https://apis.data.go.kr/1613000"

# ---------------------------------------------------------------- 저장소


_tls = threading.local()


def _conn():
    """스레드마다 하나씩 재사용하는 DB 연결."""
    if USE_PG:
        import psycopg2

        c = getattr(_tls, "pg", None)
        if c is None or c.closed:
            c = psycopg2.connect(DATABASE_URL)
            c.autocommit = False
            _tls.pg = c
        return c
    c = getattr(_tls, "sq", None)
    if c is None:
        c = sqlite3.connect(DB_PATH, timeout=20, check_same_thread=False)
        c.row_factory = sqlite3.Row
        c.isolation_level = None  # 자동 커밋(아래 tx()에서만 명시적 트랜잭션)
        _tls.sq = c
    return c


def _ph(sql):
    """SQLite식 '?' 자리표시자를 Postgres의 '%s'로 바꾼다."""
    return sql.replace("?", "%s") if USE_PG else sql


def _in_tx():
    return bool(getattr(_tls, "tx", False))


@contextmanager
def tx():
    """여러 문장을 한 트랜잭션으로 묶는다(경쟁 매물 동기화 등).

    안에서 다시 tx()를 열어도 되는 재진입형이다. seed → _save_competitors 처럼
    호출이 겹칠 때 SQLite가 'BEGIN within BEGIN'으로 깨지지 않게 한다.
    """
    depth = getattr(_tls, "tx", 0)
    if depth:
        _tls.tx = depth + 1
        try:
            yield
        finally:
            _tls.tx = depth
        return
    _tls.tx = 1
    c = _conn()
    if USE_PG:
        try:
            yield
            c.commit()
        except Exception:
            c.rollback()
            raise
        finally:
            _tls.tx = 0
        return
    c.execute("BEGIN")
    try:
        yield
        c.execute("COMMIT")
    except Exception:
        c.execute("ROLLBACK")
        raise
    finally:
        _tls.tx = 0


def _pg_reset():
    """죽은 Postgres 연결을 버린다(Neon/Supabase가 놀고 있는 연결을 끊는 경우 대비)."""
    c = getattr(_tls, "pg", None)
    _tls.pg = None
    try:
        if c is not None:
            c.close()
    except Exception:
        pass


def _pg_run(fn):
    """Postgres 작업을 한 번 재연결까지 견디게 감싼다."""
    import psycopg2

    for attempt in (1, 2):
        try:
            return fn()
        except (psycopg2.OperationalError, psycopg2.InterfaceError):
            _pg_reset()
            if attempt == 2:
                raise


def q(sql, params=()):
    """SELECT → dict 목록"""
    if USE_PG:
        from psycopg2.extras import RealDictCursor

        def run():
            c = _conn()
            cur = c.cursor(cursor_factory=RealDictCursor)
            try:
                cur.execute(_ph(sql), params)
                out = [dict(r) for r in cur.fetchall()]
            finally:
                cur.close()
            if not _in_tx():
                c.commit()
            return out

        return _pg_run(run)
    cur = _conn().execute(sql, params)
    return [dict(r) for r in cur.fetchall()]


def x(sql, params=(), many=None):
    """INSERT/UPDATE/DELETE → 영향받은 행 수"""
    if USE_PG:
        def run():
            c = _conn()
            cur = c.cursor()
            try:
                if many is None:
                    cur.execute(_ph(sql), params)
                    n = cur.rowcount
                else:
                    from psycopg2.extras import execute_batch
                    execute_batch(cur, _ph(sql), many, page_size=200)
                    n = len(many)
                if not _in_tx():
                    c.commit()
            except Exception:
                if not _in_tx():
                    try:
                        c.rollback()
                    except Exception:
                        pass
                raise
            finally:
                cur.close()
            return n

        return _pg_run(run)
    c = _conn()
    if many is None:
        return c.execute(sql, params).rowcount
    return c.executemany(sql, many).rowcount


def insert_id(sql, params=()):
    """INSERT 한 줄 → 새 id (Postgres는 RETURNING id)"""
    if USE_PG:
        def run():
            c = _conn()
            cur = c.cursor()
            try:
                cur.execute(_ph(sql) + " RETURNING id", params)
                v = cur.fetchone()[0]
                if not _in_tx():
                    c.commit()
            except Exception:
                if not _in_tx():
                    try:
                        c.rollback()
                    except Exception:
                        pass
                raise
            finally:
                cur.close()
            return v

        return _pg_run(run)
    return _conn().execute(sql, params).lastrowid


def now_iso():
    return datetime.now(KST).strftime("%Y-%m-%dT%H:%M:%S")


SCHEMA_SQLITE = [
    """CREATE TABLE IF NOT EXISTS listings (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL DEFAULT '',
        addr TEXT NOT NULL DEFAULT '',
        dong TEXT NOT NULL DEFAULT '',
        type TEXT NOT NULL DEFAULT '상가',
        trade TEXT NOT NULL DEFAULT '월세',
        price TEXT NOT NULL DEFAULT '',
        pyeong REAL,
        floor TEXT NOT NULL DEFAULT '',
        elevator TEXT NOT NULL DEFAULT '',
        memo TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT '계약가능',
        agent TEXT NOT NULL DEFAULT '',
        landlord TEXT NOT NULL DEFAULT '',
        landlord_phone TEXT NOT NULL DEFAULT '',
        tenant TEXT NOT NULL DEFAULT '',
        tenant_phone TEXT NOT NULL DEFAULT '',
        key_money TEXT NOT NULL DEFAULT '',
        note TEXT NOT NULL DEFAULT '',
        source_url TEXT NOT NULL DEFAULT '',
        gone_date TEXT NOT NULL DEFAULT '',
        lat REAL, lng REAL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS settings (k TEXT PRIMARY KEY, v TEXT)""",
    """CREATE TABLE IF NOT EXISTS lookups (
        key TEXT PRIMARY KEY, payload TEXT, fetched_at TEXT)""",
    """CREATE TABLE IF NOT EXISTS competitors (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        snap_date TEXT NOT NULL,
        article_no TEXT NOT NULL DEFAULT '',
        realtor TEXT NOT NULL DEFAULT '',
        dong TEXT NOT NULL DEFAULT '',
        addr TEXT NOT NULL DEFAULT '',
        lat REAL, lng REAL,
        type TEXT NOT NULL DEFAULT '',
        btype TEXT NOT NULL DEFAULT '',
        trade TEXT NOT NULL DEFAULT '',
        price TEXT NOT NULL DEFAULT '',
        area_excl REAL, pyeong REAL,
        floor TEXT NOT NULL DEFAULT '',
        dir TEXT NOT NULL DEFAULT '',
        confirm_date TEXT NOT NULL DEFAULT '',
        memo TEXT NOT NULL DEFAULT '',
        elevator TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT '노출중',
        gone_date TEXT NOT NULL DEFAULT '',
        source_url TEXT NOT NULL DEFAULT '',
        synced_at TEXT NOT NULL)""",
    """CREATE UNIQUE INDEX IF NOT EXISTS ux_comp ON competitors(snap_date, article_no)""",
    """CREATE INDEX IF NOT EXISTS idx_comp_date ON competitors(snap_date)""",
    """CREATE TABLE IF NOT EXISTS housing (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        article_no TEXT NOT NULL DEFAULT '',
        collect_date TEXT NOT NULL DEFAULT '',
        dong TEXT NOT NULL DEFAULT '',
        addr TEXT NOT NULL DEFAULT '',
        lat REAL, lng REAL,
        house_type TEXT NOT NULL DEFAULT '',
        deal TEXT NOT NULL DEFAULT '',
        price_txt TEXT NOT NULL DEFAULT '',
        deposit INTEGER, rent INTEGER,
        area_m2 REAL, area_py REAL,
        floor TEXT NOT NULL DEFAULT '',
        direction TEXT NOT NULL DEFAULT '',
        title TEXT NOT NULL DEFAULT '',
        desc_txt TEXT NOT NULL DEFAULT '',
        realtor TEXT NOT NULL DEFAULT '',
        source_url TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT '노출중',
        gone_date TEXT NOT NULL DEFAULT '',
        synced_at TEXT NOT NULL)""",
    """CREATE INDEX IF NOT EXISTS idx_housing_date ON housing(collect_date)""",
    """CREATE INDEX IF NOT EXISTS idx_housing_no ON housing(article_no)""",
    """CREATE INDEX IF NOT EXISTS idx_housing_dong ON housing(dong)""",
    """CREATE TABLE IF NOT EXISTS aura (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        kind TEXT NOT NULL DEFAULT 'want',
        post_no TEXT NOT NULL DEFAULT '',
        posted_at TEXT NOT NULL DEFAULT '',
        title TEXT NOT NULL DEFAULT '',
        content TEXT NOT NULL DEFAULT '',
        type TEXT NOT NULL DEFAULT '',
        trade TEXT NOT NULL DEFAULT '',
        price TEXT NOT NULL DEFAULT '',
        py REAL,
        dong TEXT NOT NULL DEFAULT '',
        realtor TEXT NOT NULL DEFAULT '',
        phone TEXT NOT NULL DEFAULT '',
        source_url TEXT NOT NULL DEFAULT '',
        author TEXT NOT NULL DEFAULT '',
        comments TEXT NOT NULL DEFAULT '',
        detail TEXT NOT NULL DEFAULT '',
        detail_at TEXT NOT NULL DEFAULT '',
        synced_at TEXT NOT NULL)""",
    """CREATE UNIQUE INDEX IF NOT EXISTS ux_aura ON aura(kind, post_no)""",
    """CREATE TABLE IF NOT EXISTS shares (
        id TEXT PRIMARY KEY,
        title TEXT NOT NULL DEFAULT '',
        payload TEXT NOT NULL,
        created_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS building_shares (
        id TEXT PRIMARY KEY,
        payload TEXT NOT NULL,
        created_at TEXT NOT NULL)""",
    # 매물사진첩 — 매물 하나(pkey)에 붙여 둔 사진 목록(JSON). 다음에 같은 매물을
    # 손님에게 보낼 때 공유 모달이 자동으로 채워 준다.
    """CREATE TABLE IF NOT EXISTS property_photos (
        pkey TEXT PRIMARY KEY,
        photos TEXT NOT NULL DEFAULT '[]',
        updated_at TEXT NOT NULL DEFAULT '')""",
    # 임대인 DB — 2026-12-23 황이사 스프레드시트 정리본(928행)을 담는 내부 전용 표.
    # 전화·현관/호실 비번이 들어 있어 로그인 잠금 안쪽에서만 쓰고, 손님 공유로는 내보내지 않는다.
    """CREATE TABLE IF NOT EXISTS landlord_records (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        record_key TEXT NOT NULL DEFAULT '',
        record_id TEXT NOT NULL DEFAULT '',
        record_date TEXT NOT NULL DEFAULT '',
        kind TEXT NOT NULL DEFAULT '',
        dong TEXT NOT NULL DEFAULT '',
        jibun_raw TEXT NOT NULL DEFAULT '',
        jibun_norm TEXT NOT NULL DEFAULT '',
        addr_std TEXT NOT NULL DEFAULT '',
        floor_unit TEXT NOT NULL DEFAULT '',
        landlord_name TEXT NOT NULL DEFAULT '',
        phone1 TEXT NOT NULL DEFAULT '',
        phone2 TEXT NOT NULL DEFAULT '',
        tenant_name TEXT NOT NULL DEFAULT '',
        tenant_phone TEXT NOT NULL DEFAULT '',
        door_password TEXT NOT NULL DEFAULT '',
        key_money_raw TEXT NOT NULL DEFAULT '',
        key_money REAL,
        deposit_raw TEXT NOT NULL DEFAULT '',
        deposit REAL,
        rent_raw TEXT NOT NULL DEFAULT '',
        rent REAL,
        maint_raw TEXT NOT NULL DEFAULT '',
        maint REAL,
        checked_date TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT '',
        memo_raw TEXT NOT NULL DEFAULT '',
        needs_check TEXT NOT NULL DEFAULT 'N',
        needs_check_reason TEXT NOT NULL DEFAULT '',
        building_name TEXT NOT NULL DEFAULT '',
        business_type TEXT NOT NULL DEFAULT '',
        area_py REAL,
        area_m2 REAL,
        area_contract_m2 REAL,
        ev TEXT NOT NULL DEFAULT '',
        parking TEXT NOT NULL DEFAULT '',
        period TEXT NOT NULL DEFAULT '',
        staff TEXT NOT NULL DEFAULT '',
        route TEXT NOT NULL DEFAULT '',
        listing_id INTEGER NOT NULL DEFAULT 0,
        source TEXT NOT NULL DEFAULT '',
        orig_sheet TEXT NOT NULL DEFAULT '',
        orig_row INTEGER,
        created_at TEXT NOT NULL DEFAULT '',
        updated_at TEXT NOT NULL DEFAULT '')""",
    """CREATE UNIQUE INDEX IF NOT EXISTS ux_landlord_key ON landlord_records(record_key)""",
    """CREATE INDEX IF NOT EXISTS idx_landlord_addr ON landlord_records(dong, jibun_norm)""",
    """CREATE INDEX IF NOT EXISTS idx_landlord_date ON landlord_records(record_date)""",
    """CREATE INDEX IF NOT EXISTS idx_landlord_listing ON landlord_records(listing_id)""",
]

SCHEMA_PG = [
    """CREATE TABLE IF NOT EXISTS listings (
        id SERIAL PRIMARY KEY,
        name TEXT NOT NULL DEFAULT '',
        addr TEXT NOT NULL DEFAULT '',
        dong TEXT NOT NULL DEFAULT '',
        type TEXT NOT NULL DEFAULT '상가',
        trade TEXT NOT NULL DEFAULT '월세',
        price TEXT NOT NULL DEFAULT '',
        pyeong DOUBLE PRECISION,
        floor TEXT NOT NULL DEFAULT '',
        elevator TEXT NOT NULL DEFAULT '',
        memo TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT '계약가능',
        agent TEXT NOT NULL DEFAULT '',
        landlord TEXT NOT NULL DEFAULT '',
        landlord_phone TEXT NOT NULL DEFAULT '',
        tenant TEXT NOT NULL DEFAULT '',
        tenant_phone TEXT NOT NULL DEFAULT '',
        key_money TEXT NOT NULL DEFAULT '',
        note TEXT NOT NULL DEFAULT '',
        source_url TEXT NOT NULL DEFAULT '',
        gone_date TEXT NOT NULL DEFAULT '',
        lat DOUBLE PRECISION, lng DOUBLE PRECISION,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS settings (k TEXT PRIMARY KEY, v TEXT)""",
    """CREATE TABLE IF NOT EXISTS lookups (
        key TEXT PRIMARY KEY, payload TEXT, fetched_at TEXT)""",
    """CREATE TABLE IF NOT EXISTS competitors (
        id SERIAL PRIMARY KEY,
        snap_date TEXT NOT NULL,
        article_no TEXT NOT NULL DEFAULT '',
        realtor TEXT NOT NULL DEFAULT '',
        dong TEXT NOT NULL DEFAULT '',
        addr TEXT NOT NULL DEFAULT '',
        lat DOUBLE PRECISION, lng DOUBLE PRECISION,
        type TEXT NOT NULL DEFAULT '',
        btype TEXT NOT NULL DEFAULT '',
        trade TEXT NOT NULL DEFAULT '',
        price TEXT NOT NULL DEFAULT '',
        area_excl DOUBLE PRECISION, pyeong DOUBLE PRECISION,
        floor TEXT NOT NULL DEFAULT '',
        dir TEXT NOT NULL DEFAULT '',
        confirm_date TEXT NOT NULL DEFAULT '',
        memo TEXT NOT NULL DEFAULT '',
        elevator TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT '노출중',
        gone_date TEXT NOT NULL DEFAULT '',
        source_url TEXT NOT NULL DEFAULT '',
        synced_at TEXT NOT NULL)""",
    """CREATE UNIQUE INDEX IF NOT EXISTS ux_comp ON competitors(snap_date, article_no)""",
    """CREATE INDEX IF NOT EXISTS idx_comp_date ON competitors(snap_date)""",
    """CREATE TABLE IF NOT EXISTS housing (
        id SERIAL PRIMARY KEY,
        article_no TEXT NOT NULL DEFAULT '',
        collect_date TEXT NOT NULL DEFAULT '',
        dong TEXT NOT NULL DEFAULT '',
        addr TEXT NOT NULL DEFAULT '',
        lat DOUBLE PRECISION, lng DOUBLE PRECISION,
        house_type TEXT NOT NULL DEFAULT '',
        deal TEXT NOT NULL DEFAULT '',
        price_txt TEXT NOT NULL DEFAULT '',
        deposit INTEGER, rent INTEGER,
        area_m2 DOUBLE PRECISION, area_py DOUBLE PRECISION,
        floor TEXT NOT NULL DEFAULT '',
        direction TEXT NOT NULL DEFAULT '',
        title TEXT NOT NULL DEFAULT '',
        desc_txt TEXT NOT NULL DEFAULT '',
        realtor TEXT NOT NULL DEFAULT '',
        source_url TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT '노출중',
        gone_date TEXT NOT NULL DEFAULT '',
        synced_at TEXT NOT NULL)""",
    """CREATE INDEX IF NOT EXISTS idx_housing_date ON housing(collect_date)""",
    """CREATE INDEX IF NOT EXISTS idx_housing_no ON housing(article_no)""",
    """CREATE INDEX IF NOT EXISTS idx_housing_dong ON housing(dong)""",
    """CREATE TABLE IF NOT EXISTS aura (
        id SERIAL PRIMARY KEY,
        kind TEXT NOT NULL DEFAULT 'want',
        post_no TEXT NOT NULL DEFAULT '',
        posted_at TEXT NOT NULL DEFAULT '',
        title TEXT NOT NULL DEFAULT '',
        content TEXT NOT NULL DEFAULT '',
        type TEXT NOT NULL DEFAULT '',
        trade TEXT NOT NULL DEFAULT '',
        price TEXT NOT NULL DEFAULT '',
        py DOUBLE PRECISION,
        dong TEXT NOT NULL DEFAULT '',
        realtor TEXT NOT NULL DEFAULT '',
        phone TEXT NOT NULL DEFAULT '',
        source_url TEXT NOT NULL DEFAULT '',
        author TEXT NOT NULL DEFAULT '',
        comments TEXT NOT NULL DEFAULT '',
        detail TEXT NOT NULL DEFAULT '',
        detail_at TEXT NOT NULL DEFAULT '',
        synced_at TEXT NOT NULL)""",
    """CREATE UNIQUE INDEX IF NOT EXISTS ux_aura ON aura(kind, post_no)""",
    """CREATE TABLE IF NOT EXISTS shares (
        id TEXT PRIMARY KEY,
        title TEXT NOT NULL DEFAULT '',
        payload TEXT NOT NULL,
        created_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS building_shares (
        id TEXT PRIMARY KEY,
        payload TEXT NOT NULL,
        created_at TEXT NOT NULL)""",
    # 매물사진첩 — 매물 하나(pkey)에 붙여 둔 사진 목록(JSON).
    """CREATE TABLE IF NOT EXISTS property_photos (
        pkey TEXT PRIMARY KEY,
        photos TEXT NOT NULL DEFAULT '[]',
        updated_at TEXT NOT NULL DEFAULT '')""",
    # 임대인 DB — 내부 전용 표(전화·현관/호실 비번). 로그인 잠금 안쪽에서만 쓴다.
    """CREATE TABLE IF NOT EXISTS landlord_records (
        id SERIAL PRIMARY KEY,
        record_key TEXT NOT NULL DEFAULT '',
        record_id TEXT NOT NULL DEFAULT '',
        record_date TEXT NOT NULL DEFAULT '',
        kind TEXT NOT NULL DEFAULT '',
        dong TEXT NOT NULL DEFAULT '',
        jibun_raw TEXT NOT NULL DEFAULT '',
        jibun_norm TEXT NOT NULL DEFAULT '',
        addr_std TEXT NOT NULL DEFAULT '',
        floor_unit TEXT NOT NULL DEFAULT '',
        landlord_name TEXT NOT NULL DEFAULT '',
        phone1 TEXT NOT NULL DEFAULT '',
        phone2 TEXT NOT NULL DEFAULT '',
        tenant_name TEXT NOT NULL DEFAULT '',
        tenant_phone TEXT NOT NULL DEFAULT '',
        door_password TEXT NOT NULL DEFAULT '',
        key_money_raw TEXT NOT NULL DEFAULT '',
        key_money DOUBLE PRECISION,
        deposit_raw TEXT NOT NULL DEFAULT '',
        deposit DOUBLE PRECISION,
        rent_raw TEXT NOT NULL DEFAULT '',
        rent DOUBLE PRECISION,
        maint_raw TEXT NOT NULL DEFAULT '',
        maint DOUBLE PRECISION,
        checked_date TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT '',
        memo_raw TEXT NOT NULL DEFAULT '',
        needs_check TEXT NOT NULL DEFAULT 'N',
        needs_check_reason TEXT NOT NULL DEFAULT '',
        building_name TEXT NOT NULL DEFAULT '',
        business_type TEXT NOT NULL DEFAULT '',
        area_py DOUBLE PRECISION,
        area_m2 DOUBLE PRECISION,
        area_contract_m2 DOUBLE PRECISION,
        ev TEXT NOT NULL DEFAULT '',
        parking TEXT NOT NULL DEFAULT '',
        period TEXT NOT NULL DEFAULT '',
        staff TEXT NOT NULL DEFAULT '',
        route TEXT NOT NULL DEFAULT '',
        listing_id INTEGER NOT NULL DEFAULT 0,
        source TEXT NOT NULL DEFAULT '',
        orig_sheet TEXT NOT NULL DEFAULT '',
        orig_row INTEGER,
        created_at TEXT NOT NULL DEFAULT '',
        updated_at TEXT NOT NULL DEFAULT '')""",
    """CREATE UNIQUE INDEX IF NOT EXISTS ux_landlord_key ON landlord_records(record_key)""",
    """CREATE INDEX IF NOT EXISTS idx_landlord_addr ON landlord_records(dong, jibun_norm)""",
    """CREATE INDEX IF NOT EXISTS idx_landlord_date ON landlord_records(record_date)""",
    """CREATE INDEX IF NOT EXISTS idx_landlord_listing ON landlord_records(listing_id)""",
]

_schema_ready = {"done": False}
_schema_lock = threading.Lock()


def _add_column(table, col):
    """운영 중인 DB에 칸을 하나 붙인다(이미 있으면 건너뛴다)."""
    try:
        if USE_PG:
            x(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {col} TEXT NOT NULL DEFAULT ''")
        else:
            have = {r["name"] for r in q(f"PRAGMA table_info({table})")}
            if col not in have:
                x(f"ALTER TABLE {table} ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
    except Exception as e:  # 이미 있거나 권한이 없어도 서비스는 뜨게 둔다
        app.logger.warning("%s.%s 마이그레이션 건너뜀: %s", table, col, e)


def _add_column_real(table, col):
    """운영 중인 DB에 숫자 칸(내 매물 좌표 lat·lng)을 하나 붙인다(이미 있으면 건너뛴다)."""
    try:
        if USE_PG:
            x(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {col} DOUBLE PRECISION")
        else:
            have = {r["name"] for r in q(f"PRAGMA table_info({table})")}
            if col not in have:
                x(f"ALTER TABLE {table} ADD COLUMN {col} REAL")
    except Exception as e:  # 이미 있거나 권한이 없어도 서비스는 뜨게 둔다
        app.logger.warning("%s.%s 마이그레이션 건너뜀: %s", table, col, e)


def migrate_listings():
    """이미 운영 중인 DB에 새 칸(임대인·임차인·전화·권리금·간략 메모·엘리베이터)을 자동으로 붙인다."""
    for col in ("landlord", "landlord_phone", "tenant", "tenant_phone", "key_money", "note"):
        _add_column("listings", col)
    _add_column("listings", "elevator")
    _add_column("listings", "gone_date")   # '노출종료'로 표시한 날 (30일 뒤 정리 기준)
    _add_column_real("listings", "lat")    # 임장지도 핀 좌표 (지번 주소로 지오코딩)
    _add_column_real("listings", "lng")
    _add_column("competitors", "elevator")


def migrate_competitors():
    """경쟁 매물에 노출 상태(status)·노출종료일(gone_date) 칸을 붙인다.

    기본값을 '노출중'으로 잡아야 이미 쌓인 경쟁 매물이 그대로 보인다.
    (운영 중인 Postgres·SQLite 둘 다 같은 결과가 되도록 따로 처리한다)
    """
    try:
        if USE_PG:
            x("ALTER TABLE competitors ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT '노출중'")
            x("ALTER TABLE competitors ADD COLUMN IF NOT EXISTS gone_date TEXT NOT NULL DEFAULT ''")
        else:
            have = {r["name"] for r in q("PRAGMA table_info(competitors)")}
            if "status" not in have:
                x("ALTER TABLE competitors ADD COLUMN status TEXT NOT NULL DEFAULT '노출중'")
            if "gone_date" not in have:
                x("ALTER TABLE competitors ADD COLUMN gone_date TEXT NOT NULL DEFAULT ''")
        # 예전에 빈 값으로 붙었을 수 있는 행을 정상 상태로 되돌린다.
        x("UPDATE competitors SET status='노출중' WHERE status IS NULL OR status=''")
        x("UPDATE competitors SET gone_date='' WHERE gone_date IS NULL")
    except Exception as e:  # 권한이 없어도 서비스는 뜨게 둔다
        app.logger.warning("competitors.status/gone_date 마이그레이션 건너뜀: %s", e)


def migrate_housing():
    """주택에 노출 상태(status)·노출종료일(gone_date) 칸을 붙인다.

    광고가 내려간 주택 매물도 지우지 않고 '노출종료'로 표시해 목록 맨 아래에 두고,
    30일이 지난 것만 업데이트 때 정리한다. 기본값 '노출중'이라 이미 쌓인 자료는 그대로 보인다.
    """
    try:
        if USE_PG:
            x("ALTER TABLE housing ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT '노출중'")
            x("ALTER TABLE housing ADD COLUMN IF NOT EXISTS gone_date TEXT NOT NULL DEFAULT ''")
        else:
            have = {r["name"] for r in q("PRAGMA table_info(housing)")}
            if "status" not in have:
                x("ALTER TABLE housing ADD COLUMN status TEXT NOT NULL DEFAULT '노출중'")
            if "gone_date" not in have:
                x("ALTER TABLE housing ADD COLUMN gone_date TEXT NOT NULL DEFAULT ''")
        x("UPDATE housing SET status='노출중' WHERE status IS NULL OR status=''")
        x("UPDATE housing SET gone_date='' WHERE gone_date IS NULL")
    except Exception as e:  # 권한이 없어도 서비스는 뜨게 둔다
        app.logger.warning("housing.status/gone_date 마이그레이션 건너뜀: %s", e)


def migrate_aura():
    """이미 쌓인 송파아우라 글에 상세(작성자·댓글·매물정보) 칸을 붙인다.

    수집을 시작하기 전(목록만 담던 때)에 만들어진 표에도 칸을 더해, 원본 보기에서
    본문·댓글을 보여 줄 수 있게 한다. 새 칸의 기본값은 빈 문자열이라 예전 글이
    깨지지 않고, 상세를 아직 안 읽은 글은 `/api/aura/pending`에 모인다.
    """
    for col in ("author", "comments", "detail", "detail_at"):
        _add_column("aura", col)


def migrate_landlords():
    """임대인 DB 표(2026-12-23 신설)의 색인을 보장한다(이미 있으면 건너뛴다)."""
    try:
        x("CREATE UNIQUE INDEX IF NOT EXISTS ux_landlord_key ON landlord_records(record_key)")
        x("CREATE INDEX IF NOT EXISTS idx_landlord_addr ON landlord_records(dong, jibun_norm)")
        x("CREATE INDEX IF NOT EXISTS idx_landlord_date ON landlord_records(record_date)")
        x("CREATE INDEX IF NOT EXISTS idx_landlord_listing ON landlord_records(listing_id)")
    except Exception as e:  # 권한이 없어도 서비스는 뜨게 둔다
        app.logger.warning("landlord_records 색인 마이그레이션 건너뜀: %s", e)


def init_db():
    if _schema_ready["done"]:
        return
    with _schema_lock:
        if _schema_ready["done"]:
            return
        for stmt in (SCHEMA_PG if USE_PG else SCHEMA_SQLITE):
            x(stmt)
        migrate_listings()
        migrate_competitors()
        migrate_housing()
        migrate_aura()
        migrate_shares()
        migrate_building_shares()
        migrate_landlords()
        _schema_ready["done"] = True
    seed_if_empty()


def get_setting(k, default=""):
    r = q("SELECT v FROM settings WHERE k=?", (k,))
    return r[0]["v"] if r else default


def set_setting(k, v):
    if v is None or v == "":
        x("DELETE FROM settings WHERE k=?", (k,))
    else:
        x(
            "INSERT INTO settings(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
            (k, v),
        )


def current_datakey():
    """화면에서 넣은 키가 우선, 없으면 DATA_KEY 환경변수."""
    return (get_setting("datakey") or "").strip() or DATA_KEY_ENV


# ---------------------------------------------------------------- 초기 자료


_seed_status = {"state": "pending", "error": ""}


def seed_if_empty():
    """처음 한 번만 seed_data.json(내 매물 21 + 12/11 경쟁 357)을 넣는다."""
    path = os.path.join(APP_DIR, "seed_data.json")
    if not os.path.exists(path):
        _seed_status["state"] = "no_seed_file"
        return
    try:
        lc = q("SELECT COUNT(*) AS n FROM listings")[0]["n"]
        cc = q("SELECT COUNT(*) AS n FROM competitors")[0]["n"]
        if lc > 0 or cc > 0:
            _seed_status["state"] = f"has_data:{lc}/{cc}"
            return
    except Exception as e:
        _seed_status["error"] = f"count:{e}"
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        _seed_status["state"] = "read_err"
        _seed_status["error"] = str(e)
        return

    now = now_iso()
    try:
        with tx():
            # 여러 워커가 동시에 떠도 충돌하지 않게 settings에 잠금용 행을 기록한다.
            x(
                "INSERT INTO settings(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                ("seeded_v3", now),
            )
            lc2 = q("SELECT COUNT(*) AS n FROM listings")[0]["n"]
            cc2 = q("SELECT COUNT(*) AS n FROM competitors")[0]["n"]
            if lc2 > 0 or cc2 > 0:
                _seed_status["state"] = f"has_data_tx:{lc2}/{cc2}"
                return
            for l in data.get("listings") or []:
                if not isinstance(l, dict):
                    continue
                pv = l.get("pyeong")
                try:
                    pv = float(pv) if pv not in (None, "") else None
                except (TypeError, ValueError):
                    pv = None
                x(
                    """INSERT INTO listings
                       (name,addr,dong,type,trade,price,pyeong,floor,memo,status,agent,source_url,created_at,updated_at)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        clean(l.get("name"), 80), clean(l.get("addr"), 120),
                        clean(l.get("dong"), 20),
                        l.get("type") if l.get("type") in TYPES else "상가",
                        l.get("trade") if l.get("trade") in TRADES else "월세",
                        clean(l.get("price"), 40), pv, clean(l.get("floor"), 20),
                        clean(l.get("memo"), 600),
                        l.get("status") if l.get("status") in STATUSES else "계약가능",
                        clean(l.get("agent"), 40), clean(l.get("source_url"), 400),
                        now, now,
                    ),
                )
            comp = data.get("competitors") or {}
            day = clean(comp.get("date"), 10)
            items = comp.get("items") or []
            if day and items:
                _save_competitors(day, items, mode="append")
        _seed_status["state"] = "seeded_ok"
    except Exception as e:  # 초기 자료가 깨져도 서비스는 뜨게 둔다
        _seed_status["state"] = "seed_err"
        _seed_status["error"] = str(e)
        app.logger.warning("seed 실패: %s", e)


# ---------------------------------------------------------------- 잡동사니


def clean(v, limit=300):
    return re.sub(r"\s+", " ", str(v or "")).strip()[:limit]


def pick(d, *keys):
    for k in keys:
        if k in d and d[k] not in (None, ""):
            return d[k]
    return ""


# ---------------------------------------------------------------- 엘리베이터 여부
# 값은 "있음" / "없음" / ""(미확인) 세 가지로만 저장한다.
_ELEV_NORM = {
    "있음": "있음", "있": "있음", "유": "있음", "o": "있음", "y": "있음",
    "yes": "있음", "true": "있음", "1": "있음",
    "없음": "없음", "없": "없음", "무": "없음", "x": "없음", "n": "없음",
    "no": "없음", "false": "없음", "0": "없음",
}

# 메모에서 판별할 때: ‘없음’ 쪽을 먼저 본다("엘베 없음"이 "엘베"에 먼저 걸리지 않게).
_ELEV_NONE_RE = re.compile(
    r"승강기\s*없|엘리베이터\s*없|엘리베이터\s*무|엘베\s*없|무\s*엘베|무\s*엘리|무\s*승강기"
    r"|(?:e/v|ev)\s*없", re.I)
_ELEV_YES_RE = re.compile(r"승강기|엘리베이터|엘베|(?<![a-z])e/v(?![a-z])|(?<![a-z])ev(?![a-z])", re.I)


def norm_elevator(v):
    """'있음' / '없음' / ''(미확인)으로 맞춘다. 그 외 값은 미확인."""
    s = re.sub(r"\s+", "", str(v if v is not None else ""))
    return _ELEV_NORM.get(s.lower(), "")


def elevator_from_text(text):
    """메모·특징 글에서 엘리베이터 여부를 알려 준다. 없으면 ''(미확인)."""
    s = str(text if text is not None else "")
    if not s.strip():
        return ""
    if _ELEV_NONE_RE.search(s):
        return "없음"
    if _ELEV_YES_RE.search(s):
        return "있음"
    return ""


def comp_elevator(it):
    """경쟁 매물 한 건의 엘리베이터 여부.

    el/elevator 값이 있으면 그대로 쓰고, 없으면 메모(s/설명)에서 판별한다.
    """
    if not isinstance(it, dict):
        return elevator_from_text(it)
    given = pick(it, "el", "elevator", "엘리베이터", "승강기")
    v = norm_elevator(given) or elevator_from_text(given)
    if v:
        return v
    return elevator_from_text(pick(it, "s", "desc", "memo", "특징", "description"))


def as_float(v):
    try:
        return float(str(v).replace(",", "").replace("㎡", "").replace("평", "").strip())
    except (TypeError, ValueError):
        return None


def article_no_text(url):
    """매물 원본 주소에서 네이버 매물번호(숫자)만 꺼낸다. 없으면 "".

    주소 모양이 여러 가지라 셋을 차례로 본다.
      https://fin.land.naver.com/articles/2667892878
      https://new.land.naver.com/offices?ms=2AJsXk,3znoDq,16&articleNo=2667402500
      https://new.land.naver.com/houses?articleNo=2667402500&foo=1
    """
    s = str(url or "").strip()
    if not s:
        return ""
    for pat in (r"[?&]articleNo=(\d{6,})", r"/articles/(\d{6,})", r"(\d{6,})\s*$"):
        m = re.search(pat, s, re.I)
        if m:
            return m.group(1)
    return ""


def row_dict(r):
    return {
        "id": r["id"], "name": r["name"], "addr": r["addr"], "dong": r["dong"],
        "type": r["type"], "trade": r["trade"], "price": r["price"],
        "pyeong": r["pyeong"], "floor": r["floor"],
        "elevator": norm_elevator(r.get("elevator")),
        "memo": r["memo"],
        "status": r["status"], "agent": r["agent"],
        "landlord": r["landlord"], "landlord_phone": r["landlord_phone"],
        "tenant": r["tenant"], "tenant_phone": r["tenant_phone"],
        "key_money": r["key_money"],
        "note": r["note"],
        "source_url": r["source_url"],
        "article_no": article_no_text(r["source_url"]),
        "gone_date": (r.get("gone_date") or ""),
        "lat": as_float(r.get("lat")),
        "lng": as_float(r.get("lng")),
        "created_at": r["created_at"],
        "updated_at": r["updated_at"],
    }


def article_no_of(url):
    """매물 원본 주소의 매물번호(숫자). 없으면 0.

    네이버 매물번호는 등록될 때마다 커지므로, 같은 날 등록된 매물끼리
    `최신 등록 순`을 가릴 때 쓴다(fin.land.naver.com/articles/2667892878).
    """
    no = article_no_text(url)
    return int(no) if no else 0


def listing_sort_key(r):
    """`내 매물` 정렬 키 — 활성 매물은 최신 등록 순, `노출종료`는 목록 맨 아래.

    등록일(created_at)이 같으면 매물번호가 큰 것(나중에 등록된 것)이 위로 온다.
    매물번호가 없는 매물(직접 등록)은 그 날 가장 최근에 넣은 것으로 보고 맨 위에 둔다.
    맨 앞 값이 1인 활성 매물이 0인 `노출종료`보다 위로 온다(reverse 정렬).
    """
    day = str(r["created_at"] or "")[:10]
    no = article_no_of(r["source_url"])
    live = 0 if str(r.get("status") or "") == LISTING_STATUS_GONE else 1
    return (live, day, no if no else 10 ** 13, int(r["id"] or 0))


def listing_rows(limit=400):
    """내 매물 전부를 최신 등록 순으로. limit 이 있으면 그만큼만."""
    rows = sorted(q("SELECT * FROM listings"), key=listing_sort_key, reverse=True)
    return rows[:limit] if limit else rows


def all_listings():
    return [row_dict(r) for r in listing_rows(400)]


def comp_item(r):
    return {
        "n": (r["article_no"] or article_no_text(r["source_url"])),
        "r": r["realtor"], "d": r["dong"], "a": r["addr"],
        "la": r["lat"], "ln": r["lng"], "t": r["type"], "b": r["btype"],
        "tr": r["trade"], "p": r["price"], "e": r["area_excl"], "py": r["pyeong"],
        "f": r["floor"], "dr": r["dir"], "cd": r["confirm_date"],
        "s": r["memo"],
        "el": norm_elevator(r.get("elevator")) or elevator_from_text(r["memo"]),
        "u": naver_article_url(r["article_no"], r["source_url"]), "sd": r["snap_date"],
        "st": (r.get("status") or COMP_STATUS_ON), "gd": (r.get("gone_date") or ""),
        "so": "",
    }


# `so` — ✨ 단독 표시('' 없음 · '1' 단독 · '2' 단독(추정)). 맨 뒤에 붙여 예전 저장본과도 맞춘다.
COMP_COLS = ["n", "r", "d", "a", "la", "ln", "t", "b", "tr", "p", "e", "py",
             "f", "dr", "cd", "s", "el", "u", "sd", "st", "gd", "so"]


# ---------------------------------------------------------------- 로그인

_fail = {}          # ip -> [실패 횟수, 첫 실패 시각]
_fail_lock = threading.Lock()


def _too_many(ip):
    with _fail_lock:
        rec = _fail.get(ip)
        if not rec:
            return False
        n, first = rec
        if time.time() - first > 600:
            _fail.pop(ip, None)
            return False
        return n >= 10


def _note_fail(ip):
    with _fail_lock:
        rec = _fail.get(ip)
        if not rec or time.time() - rec[1] > 600:
            _fail[ip] = [1, time.time()]
        else:
            rec[0] += 1


def _pin_matches(value):
    """비밀번호는 상수 시간으로 비교한다.

    `==`는 몇 번째 글자에서 다른지에 따라 걸리는 시간이 달라져, 응답 시간만 재도
    한 글자씩 맞춰 볼 수 있다. 길이·내용이 같아도 걸리는 시간이 같도록 compare_digest를 쓴다.
    """
    if not ADMIN_PIN:
        return False
    v = (value or "").strip()
    if not v:
        return False
    return hmac.compare_digest(v.encode("utf-8"), ADMIN_PIN.encode("utf-8"))


def is_admin():
    """관리자 세션인가. (자동 동기화용 X-Admin-Pin 헤더도 같은 비밀번호를 쓴다)"""
    if not ADMIN_PIN:
        return False
    if session.get("admin"):
        return True
    return _pin_matches(request.headers.get("X-Admin-Pin"))


def _client_ip():
    """로그인 잠금에 쓸 접속 IP.

    ProxyFix(x_for=1)가 프록시 한 단계만 믿고 채워 둔 remote_addr을 쓴다.
    X-Forwarded-For 맨 앞 값은 요청하는 쪽이 직접 적어 넣을 수 있어서, 그 값을 쓰면
    헤더만 바꿔 가며 잠금을 피해 계속 비밀번호를 넣어 볼 수 있다.
    """
    return (request.remote_addr or "").strip()


def _safe_next(nxt):
    """로그인 뒤 돌아갈 주소 — 이 사이트 안 경로만.

    `//evil.com`은 브라우저가 `https://evil.com`으로 알아듣기 때문에 `startswith('/')`만
    확인하면 로그인 화면이 바깥 사이트로 넘겨 주는 통로가 된다. 그래서 `//`, 역슬래시를 막는다.
    """
    nxt = (nxt or "").strip()
    if not nxt.startswith("/") or nxt.startswith("//") or "\\" in nxt:
        return "/"
    return nxt


# 로그인 없이 열어 두는 곳: 상태확인, 로그인/로그아웃, 손님 추천 링크, 정적 파일.
PUBLIC_ENDPOINTS = {
    "healthz", "login", "do_login", "logout",
    "view_share", "view_share_pdf", "share_unlock", "share_react", "static",
    "view_building_share", "view_building_share_pdf", "leaders_vcard",
}


def _wants_json():
    """API·fetch 요청인가(화면 이동이 아니라 JSON 401로 답할 대상)."""
    p = request.path or ""
    if p == "/api" or p.startswith("/api/"):
        return True
    if request.is_json:
        return True
    return "application/json" in (request.headers.get("Accept") or "")


@app.before_request
def _guard():
    """로그인한 팀원만 사이트에 들어온다.

    - 공개: healthz · login · logout · 손님 추천 링크(/s/...) · static
    - 나머지 API: 401 JSON
    - 일반 페이지: 로그인 화면으로 redirect(next=원래 경로)
    X-Admin-Pin 헤더(자동 동기화)도 is_admin()이 계속 인정한다.
    """
    ep = request.endpoint
    if ep in PUBLIC_ENDPOINTS:
        return None
    if is_admin():
        return None
    if _wants_json():
        return jsonify(ok=False, error="로그인이 필요합니다."), 401
    if ep is None:
        return None  # 없는 주소는 그대로 404
    return redirect(url_for("login", next=request.path))


@app.get("/login")
def login():
    if is_admin() and session.get("admin"):
        return redirect(url_for("index"))
    return render_template(
        "login.html",
        admin_pin_set=bool(ADMIN_PIN),
        error=request.args.get("e") or "",
        next=_safe_next(request.args.get("next")),
    )


@app.post("/login")
def do_login():
    if not ADMIN_PIN:
        return redirect(url_for("login", e="관리자 비밀번호(ADMIN_PIN)가 아직 설정되지 않았습니다. Render 환경변수에서 먼저 정해 주세요."))
    ip = _client_ip()
    if _too_many(ip):
        return redirect(url_for("login", e="시도가 너무 많습니다. 10분 뒤에 다시 해 주세요."))
    pin = (request.form.get("pin") or "").strip()
    if _pin_matches(pin):
        session.clear()          # 로그인 전에 들고 있던 세션 ID를 버린다(세션 고정 방지)
        session.permanent = True
        session["admin"] = True
        with _fail_lock:
            _fail.pop(ip, None)
        return redirect(_safe_next(request.form.get("next")))
    _note_fail(ip)
    return redirect(url_for("login", e="비밀번호가 맞지 않습니다.",
                            next=_safe_next(request.form.get("next"))))


@app.get("/logout")
@app.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("index"))


LISTING_NEW_COLS = ("landlord", "landlord_phone", "tenant", "tenant_phone", "key_money", "note",
                    "elevator", "gone_date", "lat", "lng")


def listing_columns():
    """listings 테이블에 실제로 있는 칸 이름(운영 DB 자동 마이그레이션 점검용)."""
    try:
        if USE_PG:
            rows = q("SELECT column_name AS name FROM information_schema.columns "
                     "WHERE table_name='listings'")
        else:
            rows = q("PRAGMA table_info(listings)")
        return {r["name"] for r in rows}
    except Exception:
        return set()


def competitor_columns():
    """competitors 테이블에 실제로 있는 칸 이름(노출 상태·종료일 칸 점검용)."""
    try:
        if USE_PG:
            rows = q("SELECT column_name AS name FROM information_schema.columns "
                     "WHERE table_name='competitors'")
        else:
            rows = q("PRAGMA table_info(competitors)")
        return {r["name"] for r in rows}
    except Exception:
        return set()


COMP_NEW_COLS = ("status", "gone_date")


def housing_columns():
    """housing 테이블에 실제로 있는 칸 이름(노출 상태·종료일 칸 점검용)."""
    try:
        if USE_PG:
            rows = q("SELECT column_name AS name FROM information_schema.columns "
                     "WHERE table_name='housing'")
        else:
            rows = q("PRAGMA table_info(housing)")
        return {r["name"] for r in rows}
    except Exception:
        return set()


def share_columns():
    """shares 테이블에 실제로 있는 칸 이름(공유 링크 칸 자동 마이그레이션 점검용)."""
    try:
        if USE_PG:
            rows = q("SELECT column_name AS name FROM information_schema.columns "
                     "WHERE table_name='shares'")
        else:
            rows = q("PRAGMA table_info(shares)")
        return {r["name"] for r in rows}
    except Exception:
        return set()


def building_share_columns():
    """building_shares 테이블에 실제로 있는 칸 이름(건축물대장 공유 끔/켬 칸 점검용)."""
    try:
        if USE_PG:
            rows = q("SELECT column_name AS name FROM information_schema.columns "
                     "WHERE table_name='building_shares'")
        else:
            rows = q("PRAGMA table_info(building_shares)")
        return {r["name"] for r in rows}
    except Exception:
        return set()


def table_exists(name):
    """표가 실제로 있는지(운영 Postgres·시험 SQLite 둘 다). healthz 점검용."""
    try:
        if USE_PG:
            rows = q("SELECT table_name AS name FROM information_schema.tables "
                     "WHERE table_name=?", (name,))
            return bool(rows)
        rows = q("SELECT name FROM sqlite_master WHERE type='table' AND name=?", (name,))
        return bool(rows)
    except Exception:
        return False


HOUSING_NEW_COLS = ("status", "gone_date")


@app.get("/healthz")
def healthz():
    try:
        init_db()
        q("SELECT 1 AS ok")
        cols = listing_columns()
        ccols = competitor_columns()
        hcols = housing_columns()
        try:
            import openpyxl  # noqa: F401 — 엑셀 저장이 실제로 동작할 수 있는지
            excel_ok = True
        except Exception:
            excel_ok = False
        missing = [c for c in LISTING_NEW_COLS if c not in cols]
        missing += [c for c in COMP_NEW_COLS if c not in ccols]
        missing += [f"shares.{c}" for c in SHARE_NEW_COLS if c not in share_columns()]
        missing += [f"building_shares.{c}" for c in BUILDING_SHARE_NEW_COLS
                    if c not in building_share_columns()]
        missing += [f"housing.{c}" for c in HOUSING_NEW_COLS if c not in hcols]
        missing += [f"table.{t}" for t in ("property_photos", "landlord_records") if not table_exists(t)]
        return jsonify(ok=True, db=("postgres" if USE_PG else "sqlite"), seed=_seed_status,
                       commit=(os.environ.get("RENDER_GIT_COMMIT") or "")[:7],
                       excel=excel_ok,
                       columns={"ok": not missing, "missing": missing})
    except Exception:
        # 이 주소는 로그인 없이 열린다. DB 오류 문구에는 접속 주소·계정 이름이 들어갈 수 있어
        # 화면에는 알리지 않고 서버 로그에만 남긴다.
        app.logger.exception("healthz 점검 실패")
        return jsonify(ok=False, error="check_failed"), 500


# ---------------------------------------------------------------- 손님 전용 공유
#
# 손님 브리핑 링크(/s/<sid>)는 로그인 없이 열린다. 그래서 여기서 만드는 화면·PDF에는
# '손님에게 보여도 되는 모양'으로 다듬은 값만 넘긴다. 특히 상세 번지수 가리기
# (hide_exact_addr)가 켜진 링크는 번지와 원문 링크를 지우고 좌표도 약 22m 옮긴 뒤,
# 그 자리를 중심으로 반경 50m 원을 그려서 화면 소스·지도 스크립트 어디에도 정확한
# 건물 위치가 남지 않게 한다(원 안에 실제 건물이 들어오되 한가운데는 비켜 놓는다).

SHARE_COLS = ("id", "title", "payload", "created_at", "client_name", "pin",
              "expires_at", "hide_exact_addr", "view_count", "last_viewed_at",
              "reactions_json", "cards", "layout", "is_active")
# healthz가 운영 DB에서 확인하는 칸 — 앱을 올렸는데 마이그레이션이 빠지면 바로 보이게.
SHARE_NEW_COLS = ("client_name", "pin", "expires_at", "hide_exact_addr", "view_count",
                  "last_viewed_at", "reactions_json", "cards", "layout", "is_active")

# 건축물대장 공유(/b/)도 대표님이 직접 끄고 켤 수 있게 같은 방식(끔/켬 칸)을 쓴다.
BUILDING_SHARE_COLS = ("id", "payload", "created_at", "is_active")
BUILDING_SHARE_NEW_COLS = ("is_active",)
# 손님 화면 모드 — 기본은 '컴팩트 리스트형'(바쁜 직장인 손님), 'large'는 어르신용 큰 글씨·약도 펼침형.
SHARE_LAYOUTS = ("compact", "large")
SHARE_LAYOUT_DEFAULT = "compact"
SHARE_EXPIRE_DEFAULT_DAYS = 14
SHARE_EXPIRE_MAX_DAYS = 365
SHARE_VIEW_DEDUPE_SEC = 1800   # 같은 손님이 30분 안에 새로고침해도 조회수는 한 번만
SHARE_OFFSET_M = 22.0          # 상세 번지를 가릴 때 원 중심을 옮기는 거리(대략)
SHARE_RADIUS_M = 50.0          # 가린 매물을 지도에 보여 줄 원의 반경(m)

# 손님이 목록에서 한눈에 보는 매물 사진 — 대표 1장 + 상세에 몇 장.
# 화면에서 400px 긴 변 JPEG로 줄여 보내지만, 서버에서도 크기를 다시 확인한다.
SHARE_MAX_PHOTOS = 4
SHARE_PHOTO_MAX_BYTES = 220_000     # 한 장(디코딩 후 바이트) 상한 ≈ 400px JPEG 3~4장분
SHARE_PAYLOAD_MAX_BYTES = 6_000_000  # 한 링크의 매물·사진 전체 상한
# 썸네일 왼쪽 위 대각선 리본 — 화면(share.html)이 값에 따라 색을 달리한다.
SHARE_BADGES = ("추천", "급매", "강추", "최상", "무권리", "계약완료")
_PHOTO_DATA_RE = re.compile(r"^data:image/(?:jpeg|jpg|png|webp);base64,", re.I)


def clean_share_photo(data):
    """손님 화면에 넣을 매물 사진 한 장(data URL)을 검사해 다듬는다.

    이미지 data URL만 받고, base64가 깨졌거나 한 장 상한(약 220KB)을 넘으면 버린다.
    화면에서 canvas 로 400px JPEG 를 만들기 때문에 보통은 30~60KB 안에 들어온다.
    """
    s = str(data or "").strip()
    if not s or len(s) > SHARE_PHOTO_MAX_BYTES * 2 or not _PHOTO_DATA_RE.match(s):
        return ""
    head, _, b64 = s.partition(",")
    b64 = re.sub(r"\s+", "", b64)
    try:
        raw = base64.b64decode(b64, validate=True)
    except Exception:
        return ""
    if not raw or len(raw) > SHARE_PHOTO_MAX_BYTES:
        return ""
    return f"{head},{b64}"


# ---------------------------------------------------------------- 매물사진첩
# 한 번 붙여 둔 매물 사진을 매물별로 기억해 두었다가, 다음에 같은 매물을 손님에게
# 보낼 때 공유 모달이 자동으로 채워 준다. 키(pkey)는 매물을 가리키는 안정적인 값이다.
#   mine:{id}           — 내 매물(리더스부동산, DB id가 그대로 남는다)
#   article:{번호}      — 네이버 매물번호(경쟁 매물·주택처럼 우리 DB id가 바뀌는 매물)
PROPERTY_KEY_RE = re.compile(r"^[a-z]{1,12}:[A-Za-z0-9._@:-]{1,80}$")
PROPERTY_PHOTO_MAX_KEYS = 50    # 한 번에 조회하는 매물 키 수


def clean_property_key(raw):
    """매물사진첩 키를 안전하게 다듬는다(모양이 틀리면 빈 값)."""
    s = str(raw or "").strip()
    if not s or len(s) > 100 or not PROPERTY_KEY_RE.match(s):
        return ""
    return s


def property_photo_key(item):
    """매물 한 건의 사진첩 키 — 화면이 보내 준 key를 먼저 믿고, 없으면 매물번호로 만든다."""
    key = clean_property_key(item.get("photo_key"))
    if key:
        return key
    no = re.sub(r"[^0-9A-Za-z_-]", "", str(item.get("article_no") or ""))
    if no:
        return f"article:{no}"
    return ""


def save_property_photos(items):
    """공유 링크에 첨부한 사진을 매물사진첩에 저장·갱신한다.

    사진이 한 장도 없는 매물은 건드리지 않는다. 사진을 빼고 보냈다고 해서 사진첩의
    사진까지 지워지면, 잠시 화면을 못 읽었을 때 애써 모아 둔 사진이 사라질 수 있다.
    """
    saved = 0
    now = now_iso()
    for it in items or []:
        if not isinstance(it, dict):
            continue
        photos = [p for p in (it.get("photos") or []) if isinstance(p, str)]
        if not photos:
            continue
        key = property_photo_key(it)
        if not key:
            continue
        payload = json.dumps(photos[:SHARE_MAX_PHOTOS], ensure_ascii=False)
        try:
            x("INSERT INTO property_photos(pkey, photos, updated_at) VALUES(?,?,?)"
              " ON CONFLICT(pkey) DO UPDATE SET photos=excluded.photos,"
              " updated_at=excluded.updated_at",
              (key, payload, now))
            saved += 1
        except Exception:
            app.logger.exception("매물사진첩 저장 실패: %s", key)
    return saved


def stored_property_photos(keys):
    """매물 키 목록의 사진첩 내용 → {키: [사진 data URL, ...]}."""
    keys = [k for k in (clean_property_key(v) for v in keys) if k][:PROPERTY_PHOTO_MAX_KEYS]
    if not keys:
        return {}
    marks = ",".join("?" for _ in keys)
    try:
        rows = q(f"SELECT pkey, photos FROM property_photos WHERE pkey IN ({marks})", tuple(keys))
    except Exception:
        app.logger.exception("매물사진첩 조회 실패")
        return {}
    out = {}
    for r in rows:
        try:
            photos = json.loads(r.get("photos") or "[]")
        except Exception:
            photos = []
        if not isinstance(photos, list):
            photos = []
        out[str(r.get("pkey"))] = [p for p in photos if isinstance(p, str)][:SHARE_MAX_PHOTOS]
    return out


@app.get("/api/property-photos")
def api_property_photos():
    """공유 모달이 미리 채울 매물 사진을 한 번에 가져간다(로그인한 팀원만).

    /api/property-photos?keys=mine:12,article:2667892878
    """
    init_db()
    raw = str(request.args.get("keys") or "")
    keys = [k for k in (v.strip() for v in raw.split(",")) if k]
    if not keys:
        return jsonify(ok=True, items={}, count=0, stored=0)
    if len(keys) > PROPERTY_PHOTO_MAX_KEYS:
        return jsonify(ok=False, error=f"한 번에 {PROPERTY_PHOTO_MAX_KEYS}개까지 볼 수 있습니다."), 400
    items = stored_property_photos(keys)
    return jsonify(ok=True, items=items, count=len(items),
                   stored=len([p for v in items.values() for p in v]))


def property_key_listed(key):
    """사진첩 키가 실제로 우리 매물을 가리키는지 확인한다.

    화면이 보낸 키를 그대로 믿으면 엉뚱한 키로 빈 사진첩 행이 계속 쌓인다.
    mine:{id} 는 내 매물, article:{매물번호} 는 경쟁 매물·주택에서 찾는다.
    """
    kind, _, val = str(key or "").partition(":")
    if kind == "mine":
        try:
            lid = int(val)
        except (TypeError, ValueError):
            return False
        try:
            return bool(q("SELECT id FROM listings WHERE id=?", (lid,)))
        except Exception:
            return False
    if kind == "article":
        no = re.sub(r"[^0-9A-Za-z_-]", "", val)
        if not no:
            return False
        try:
            if q("SELECT id FROM competitors WHERE article_no=? LIMIT 1", (no,)):
                return True
            return bool(q("SELECT id FROM housing WHERE article_no=? LIMIT 1", (no,)))
        except Exception:
            return False
    return False


def _photo_index(raw):
    """화면이 보낸 사진 순번(0부터) — 0 이상의 정수만 받는다(음수·소수·참거짓은 거른다)."""
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw if raw >= 0 else None
    if isinstance(raw, str) and re.fullmatch(r"\d{1,2}", raw.strip()):
        return int(raw.strip())
    return None


def _property_photos_remove(key, mode, index_raw=None):
    """매물사진첩에서 사진 한 장("delete" + index) 또는 전부("clear")를 지운다.

    응답: {ok, key, removed: 지운 장수, stored: 남은 장수}
    마지막 사진까지 지우면 빈 행을 남기지 않고 property_photos 행 자체를 지운다.
    """
    existing = stored_property_photos([key]).get(key) or []
    if mode == "delete":
        index = _photo_index(index_raw)
        if index is None:
            return jsonify(ok=False, error="몇 번째 사진을 지울지 index(0부터)를 숫자로 보내 주세요."), 400
        if not existing:
            return jsonify(ok=False, error="이 매물 사진첩에는 지울 사진이 없습니다."), 404
        if index >= len(existing):
            return jsonify(ok=False, error="지울 사진을 찾지 못했습니다. 사진첩을 새로 불러온 뒤 다시 해 주세요."), 400
        remaining = existing[:index] + existing[index + 1:]
        removed = 1
    else:
        remaining = []
        removed = len(existing)
    try:
        if remaining:
            x("UPDATE property_photos SET photos=?, updated_at=? WHERE pkey=?",
              (json.dumps(remaining[:SHARE_MAX_PHOTOS], ensure_ascii=False), now_iso(), key))
        else:
            x("DELETE FROM property_photos WHERE pkey=?", (key,))
    except Exception:
        app.logger.exception("매물사진첩 삭제 실패: %s", key)
        return jsonify(ok=False, error="사진첩에서 지우지 못했습니다. 잠시 뒤 다시 해 주세요."), 500
    return jsonify(ok=True, key=key, removed=removed, stored=len(remaining),
                   photos_max=SHARE_MAX_PHOTOS)


@app.post("/api/property-photos")
def api_property_photos_save():
    """📸 매물사진 정리함에서 고른 사진(최대 4컷)을 그 매물의 사진첩에 붙이거나 지운다.

    사진은 이미 화면(브라우저)에서 400px JPEG로 줄여 보낸다 — 고화질 원본은 올리지도,
    쌓지도 않는다. 서버는 형식·크기를 다시 확인하고 매물 하나에 SHARE_MAX_PHOTOS(4)장까지만
    남긴다. 저장한 사진은 손님 브리핑의 공유 모달이 같은 키로 그대로 불러 쓴다.

    body: {key: "mine:12"|"article:2667892878", photos: ["data:image/jpeg;base64,…"],
           mode: "replace"(기본) | "append"}
          사진 지우기: {key, mode: "delete", index: 0부터} → 그 사진 한 장만
                       {key, mode: "clear"} → 그 매물 사진첩 전부 비우기
    """
    init_db()
    d = request.get_json(silent=True) or {}
    mode = str(d.get("mode") or "").strip().lower()
    removing = mode in ("clear", "delete")
    key = clean_property_key(d.get("key"))
    if not key:
        return jsonify(ok=False, error=("지울 매물을 먼저 골라 주세요." if removing
                                        else "사진을 붙일 매물을 먼저 골라 주세요.")), 400
    if not property_key_listed(key):
        return jsonify(ok=False, error="그 매물을 매물판에서 찾지 못했습니다. 매물을 다시 골라 주세요."), 404
    if removing:
        return _property_photos_remove(key, mode, d.get("index"))
    raw = d.get("photos")
    if not isinstance(raw, list) or not raw:
        return jsonify(ok=False, error="저장할 사진이 없습니다."), 400
    photos = [p for p in (clean_share_photo(v) for v in raw[:SHARE_MAX_PHOTOS * 3]) if p]
    if not photos:
        return jsonify(ok=False, error="사진 형식을 읽지 못했습니다. JPEG·PNG·WebP 사진만 붙일 수 있습니다."), 400
    photos = photos[:SHARE_MAX_PHOTOS]
    if mode == "append":
        keep = stored_property_photos([key]).get(key) or []
        merged = list(keep)
        for p in photos:
            if p not in merged:
                merged.append(p)
        photos = merged[:SHARE_MAX_PHOTOS]
    saved = save_property_photos([{"photo_key": key, "photos": photos}])
    if not saved:
        return jsonify(ok=False, error="사진첩에 저장하지 못했습니다. 잠시 뒤 다시 해 주세요."), 500
    return jsonify(ok=True, key=key, stored=len(photos), photos_max=SHARE_MAX_PHOTOS)


@app.delete("/api/property-photos")
def api_property_photos_delete():
    """매물사진첩에서 사진을 지운다(DELETE 메서드).

    DELETE /api/property-photos?key=mine:12&index=1  → 1번(index, 0부터) 사진 한 장만
    DELETE /api/property-photos?key=mine:12          → 그 매물 사진첩 전부 비우기
    body에 JSON {key, index}로 보내도 된다.
    POST /api/property-photos의 mode:"delete"|"clear"와 같은 일을 한다.
    """
    init_db()
    d = request.get_json(silent=True) or {}
    key = clean_property_key(d.get("key") or request.args.get("key"))
    if not key:
        return jsonify(ok=False, error="지울 매물을 먼저 골라 주세요."), 400
    if not property_key_listed(key):
        return jsonify(ok=False, error="그 매물을 매물판에서 찾지 못했습니다. 매물을 다시 골라 주세요."), 404
    if "index" in d:
        mode, raw_index = "delete", d.get("index")
    elif "index" in request.args:
        mode, raw_index = "delete", request.args.get("index")
    else:
        mode, raw_index = "clear", None
    return _property_photos_remove(key, mode, raw_index)


# ---------------------------------------------------------------- 리더스 명함 3종
# 2026-12-14 대표님이 주신 실제 명함 그대로. 손님 브리핑과 연락처(.vcf)에 골라 넣는다.
# 주현지 대표는 '리더스부동산 대표 · 공인중개사', 황재현 이사는 '공인중개사 · 행정사'로
# 역할이 다르므로 한 사람의 직함에 두 자격을 붙이지 않는다.
LEADERS_CARDS = {
    "joo_commercial": {
        "key": "joo_commercial",
        "label": "주현지 대표 (상업용)",
        "kind": "commercial",
        "org": "리더스부동산",
        "name": "주현지",
        "suffix": "대표",
        "role": "공인중개사",
        "mobile": "010-8913-1255",
        "mobile_tel": "01089131255",
        "office": "02-423-7797",
        "office_tel": "024237797",
        "email": "bujaju@naver.com",
        "blog": "상업용전문중개 리더스",
        "addr": "서울시 송파구 가락로 79, 106호",
        "addr_note": "건물 뒤편 주차장 · 도착 전 전화 주시면 차단기를 열어 드립니다",
        "tags": ["상가·업무시설·건물 임대/매매", "프랜차이즈·점포개발·상권분석",
                 "리더스부동산 × 리더스행정사"],
        "quote": "부동산중개에 진심 — 성공 창업을 위해 안전하게, 리더스행정사가 인허가·권리를 함께 봅니다.",
        "vcf_title": "리더스부동산 대표 · 공인중개사",
        "vcf_note": ("상업용 부동산 전문 중개(상가·업무시설·건물 임대/매매, "
                     "프랜차이즈·점포개발·상권분석). 리더스행정사 황재현 행정사와 협업해 "
                     "인허가·권리분석까지 함께 확인합니다. 블로그: 상업용전문중개 리더스. "
                     "건물 뒤편 주차장 — 도착 전 전화 주시면 차단기를 열어 드립니다."),
        "vcf_file": "leaders_joo_hyunji_commercial.vcf",
    },
    "joo_housing": {
        "key": "joo_housing",
        "label": "주현지 대표 (주택용)",
        "kind": "housing",
        "org": "리더스부동산",
        "name": "주현지",
        "suffix": "대표",
        "role": "공인중개사",
        "mobile": "010-8913-1255",
        "mobile_tel": "01089131255",
        "office": "02-423-7797",
        "office_tel": "024237797",
        "email": "assabuja@naver.com",
        "blog": "",
        "addr": "서울시 송파구 가락로 79, 1F",
        "addr_note": "전화 주시면 찾아오시는 길과 주차를 안내해 드립니다",
        "tags": ["주택 전세·월세", "주택 매매", "상담 환영"],
        "quote": "정직하고 꼼꼼하게 — 주택 전세·월세·매매도 편하게 물어보세요.",
        "vcf_title": "리더스부동산 대표 · 공인중개사",
        "vcf_note": ("주택 전세·월세·매매 중개. 서울 송파구 가락로 79, 1F. "
                     "문의 010-8913-1255 / 02-423-7797."),
        "vcf_file": "leaders_joo_hyunji_housing.vcf",
    },
    "hwang": {
        "key": "hwang",
        "label": "황재현 이사 (행정사·상업용)",
        "kind": "commercial",
        "org": "리더스부동산 · 리더스행정사",
        "name": "황재현",
        "suffix": "이사",
        "role": "공인중개사 · 행정사",
        "mobile": "010-4433-9192",
        "mobile_tel": "01044339192",
        "office": "02-423-7797",
        "office_tel": "024237797",
        "email": "hyunscar@naver.com",
        "blog": "황's 법과부동산 이야기",
        "addr": "서울시 송파구 가락로 79, 106호",
        "addr_note": "건물 뒤편 주차장 · 도착 전 전화 주시면 차단기를 열어 드립니다",
        "tags": ["상가·업무시설·건물 임대/매매", "점포개발 및 상권분석",
                 "인허가 및 권리계약", "권리분석까지 한번에"],
        "quote": "부동산중개에 진심 — 성공 창업을 위해 안전하게, 행정사가 직접 책임 중개합니다.",
        "vcf_title": "공인중개사 · 행정사 (이사)",
        "vcf_note": ("상가·업무시설·건물 임대/매매, 점포개발·상권분석, 인허가·권리계약·권리분석. "
                     "블로그: 황's 법과부동산 이야기. 건물 뒤편 주차장 — 도착 전 전화 주시면 "
                     "차단기를 열어 드립니다."),
        "vcf_file": "leaders_hwang_jaehyun.vcf",
    },
}
LEADERS_CARD_ORDER = ("joo_commercial", "joo_housing", "hwang")
DEFAULT_SHARE_CARDS = ("joo_commercial",)


def normalize_share_cards(raw):
    """손님이 고른 명함 키 목록을 안전하게 다듬는다.

    없거나(옛 링크·옛 화면), 빈 목록이거나, 모르는 키뿐이면 기본값(주현지 상업용)으로
    돌아간다. 화면·연락처(.vcf)는 늘 이 결과의 순서를 따른다.
    """
    if isinstance(raw, str):
        s = raw.strip()
        if s.startswith("["):
            try:
                raw = json.loads(s)
            except Exception:
                raw = [s]
        else:
            raw = [s] if s else []
    if not isinstance(raw, (list, tuple, set)):
        raw = []
    picked = {str(k).strip() for k in raw if isinstance(k, (str, int))}
    out = [k for k in LEADERS_CARD_ORDER if k in picked]
    return out or list(DEFAULT_SHARE_CARDS)


def _share_cards(row):
    """공유 링크에 담긴 명함 키 목록(옛 링크는 기본값)."""
    return normalize_share_cards(row.get("cards") if hasattr(row, "get") else None)


def _share_card_views(keys):
    """화면에 넘길 명함 정보(키 + 실제 내용)."""
    return [dict(LEADERS_CARDS[k]) for k in normalize_share_cards(keys)]


def _share_housing_only(keys):
    """주택용 명함만 골랐는지 — 신뢰 띠·카톡 문구·안내문을 주택 손님에 맞춘다."""
    return normalize_share_cards(keys) == ["joo_housing"]


def normalize_share_layout(raw):
    """손님 화면 모드(compact·large)를 안전하게 다듬는다.

    없거나(옛 링크·옛 화면) 모르는 값이면 기본 '컴팩트 리스트형'으로 연다.
    'large'는 어르신 손님용 큰 글씨·약도 펼침형이다.
    """
    s = str(raw if raw is not None else "").strip().lower()
    if s in SHARE_LAYOUTS:
        return s
    if s in ("big", "elder", "senior", "큰글씨", "어르신"):
        return "large"
    return SHARE_LAYOUT_DEFAULT


def _share_layout(row):
    """공유 링크에 담긴 화면 모드(옛 링크는 컴팩트 기본)."""
    return normalize_share_layout(row.get("layout") if hasattr(row, "get") else None)


def migrate_shares():
    """이미 운영 중인 DB의 shares 표에 손님 브리핑용 칸을 붙인다.

    손님 공유는 예전부터 `id·title·payload·created_at` 네 칸만 썼다. 고객명·비밀번호·
    유효기간·번지 가리기·조회수·반응을 담으려면 칸이 더 필요한데, 운영 중인 표라
    지우고 다시 만들 수 없다. 그래서 SQLite(PRAGMA로 확인)와 Postgres(IF NOT EXISTS)
    각각에 맞는 방법으로 없는 칸만 붙이고, 이미 쌓인 링크는 기본값으로 그대로 남긴다.
    """
    cols = (
        ("client_name", "TEXT", "''"),
        ("pin", "TEXT", "''"),
        ("expires_at", "TEXT", "''"),
        ("hide_exact_addr", "INTEGER", "1"),
        ("view_count", "INTEGER", "0"),
        ("last_viewed_at", "TEXT", "''"),
        ("reactions_json", "TEXT", "'{}'"),
        # 명함 선택(JSON 목록). 옛 링크는 주현지 대표 상업용 명함만 나오던 화면 그대로.
        ("cards", "TEXT", "'[\"joo_commercial\"]'"),
        # 화면 모드. 2026-12-15 개편 전에 만든 링크는 새 기본값(컴팩트 리스트형)으로 연다.
        ("layout", "TEXT", "'compact'"),
        # 끔/켬. 대표님이 버튼으로 직접 끄기 전까지 예전에 보낸 링크는 모두 열린 상태(1)다.
        ("is_active", "INTEGER", "1"),
    )
    try:
        if USE_PG:
            for name, typ, dflt in cols:
                x(f"ALTER TABLE shares ADD COLUMN IF NOT EXISTS {name} {typ} NOT NULL DEFAULT {dflt}")
        else:
            have = {r["name"] for r in q("PRAGMA table_info(shares)")}
            for name, typ, dflt in cols:
                if name not in have:
                    x(f"ALTER TABLE shares ADD COLUMN {name} {typ} NOT NULL DEFAULT {dflt}")
    except Exception as e:  # 칸을 못 붙여도 예전처럼 링크는 열리게 둔다
        app.logger.warning("shares 새 칸 마이그레이션 건너뜀: %s", e)


def migrate_building_shares():
    """건축물대장 공유(/b/) 표에도 끔/켬 칸(is_active)을 붙인다.

    기본값을 1로 잡아야 이미 보낸 링크가 그대로 열린다. 칸을 못 붙여도
    (_share_active가 기본을 '켜짐'으로 읽으므로) 링크는 계속 열린다.
    """
    try:
        if USE_PG:
            x("ALTER TABLE building_shares ADD COLUMN IF NOT EXISTS is_active INTEGER NOT NULL DEFAULT 1")
        else:
            have = {r["name"] for r in q("PRAGMA table_info(building_shares)")}
            if "is_active" not in have:
                x("ALTER TABLE building_shares ADD COLUMN is_active INTEGER NOT NULL DEFAULT 1")
        x("UPDATE building_shares SET is_active=1 WHERE is_active IS NULL")
    except Exception as e:
        app.logger.warning("building_shares.is_active 마이그레이션 건너뜀: %s", e)


# 상세 번지수 가리기: '석촌동 274-2' → '석촌동 일대', '방이동 122-17 3룸' → '방이동 일대 3룸'
# 동·가·로·길 이름 뒤에 붙은 지번만 지운다. 번지 뒤에 '길'·'호'가 붙은 도로명(예: 45길)은
# 숫자만 지우면 이름이 깨지므로 건드리지 않는다.
_LOT_IN_DONG_RE = re.compile(
    r"((?:[가-힣]{1,10}(?:동|가|로|길))\s+)\d{1,4}(?:-\d{1,4})?(?:\s*번지)?(?=\s|$|[,)]|·|\|)"
)
# 동 이름 없이 남은 '122-17' 같은 지번. 전화번호(010-8913-1255)는 세 마디라 걸리지 않는다.
_BARE_LOT_RE = re.compile(r"(?<![\d-])\d{1,4}-\d{1,4}(?![\d-])")


def mask_lot(text):
    """지번(274-2)을 '일대'로 바꿔 정확한 건물을 가린다."""
    s = str(text or "")
    if not s:
        return s
    s = _LOT_IN_DONG_RE.sub(r"\1일대", s)
    return _BARE_LOT_RE.sub("일대", s)


def _offset_coords(lat, lng, seed):
    """좌표를 결정적으로 약 22m 옮긴다(같은 링크·같은 매물이면 늘 같은 자리).

    이 자리를 중심으로 반경 50m 원을 그리면 실제 건물은 늘 원 안에 들어오고,
    원의 한가운데는 건물에서 22m 비켜 있어 핀만으로 건물을 특정할 수는 없다.
    옮기는 거리가 22m라 같은 동·블록을 벗어나지 않는다.
    """
    try:
        lat = float(lat)
        lng = float(lng)
    except (TypeError, ValueError):
        return None, None
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0):
        return None, None
    if lat == 0 and lng == 0:
        return None, None
    h = hashlib.sha256(f"{seed}|{lat:.6f}|{lng:.6f}".encode("utf-8")).digest()
    ang = (int.from_bytes(h[:4], "big") / 0xFFFFFFFF) * 2 * math.pi
    dlat = (SHARE_OFFSET_M * math.cos(ang)) / 111320.0
    dlng = (SHARE_OFFSET_M * math.sin(ang)) / max(1e-6, 111320.0 * math.cos(math.radians(lat)))
    return round(lat + dlat, 6), round(lng + dlng, 6)


def _share_row(sid):
    """공유 링크 한 줄. 새 칸이 아직 없으면 예전 칸만으로 다시 읽는다."""
    try:
        rows = q(f"SELECT {', '.join(SHARE_COLS)} FROM shares WHERE id=?", (sid,))
    except Exception:
        app.logger.exception("shares 조회 실패 — 예전 칸만으로 다시 읽습니다")
        rows = q("SELECT id, title, payload, created_at FROM shares WHERE id=?", (sid,))
    return rows[0] if rows else None


def _share_items(row):
    try:
        items = json.loads(row.get("payload") or "[]")
    except Exception:
        items = []
    return [it for it in items if isinstance(it, dict)] if isinstance(items, list) else []


def _share_pin(row):
    return str(row.get("pin") or "").strip()


def _share_hide(row):
    """상세 번지수 가리기 여부(기본 켜짐)."""
    v = row.get("hide_exact_addr")
    if v is None or v == "":
        return True
    try:
        return bool(int(v))
    except (TypeError, ValueError):
        return True


def _share_expired(row):
    exp = str(row.get("expires_at") or "").strip()
    return bool(exp) and now_iso() > exp


# 대표님이 '끄기'를 누를 때 손님이 보는 안내. 매물·주소·PDF는 한 글자도 보이지 않는다.
SHARE_REVOKED_MESSAGE = "만료된 공유 링크입니다. 리더스부동산에 문의해 주세요."


def _flag_on(v, default=True):
    """DB의 0/1 칸을 불리언으로. 값이 없으면 default(모르면 '켜짐'으로 둔다)."""
    if v is None or v == "":
        return default
    if isinstance(v, bool):
        return v
    try:
        return bool(int(v))
    except (TypeError, ValueError):
        return str(v).strip().lower() not in ("", "0", "false", "no", "off", "n", "nil", "none")


def _share_active(row):
    """매물 브리핑 링크가 켜져 있는가(칸이 없는 옛 표는 켜짐)."""
    return _flag_on(row.get("is_active") if hasattr(row, "get") else None, True)


def _share_unlocked(sid):
    return bool(session.get("share_unlocked_" + sid))


def _share_reactions(row):
    try:
        d = json.loads(row.get("reactions_json") or "{}")
    except Exception:
        return {}
    return d if isinstance(d, dict) else {}


def _share_reactions_for(view_items, reactions):
    """화면에 넘길 반응(있는 항목만, 번호는 1부터)."""
    out = {}
    for k, v in reactions.items():
        try:
            idx = int(k)
        except (TypeError, ValueError):
            continue
        if not isinstance(v, dict) or idx < 1 or idx > len(view_items):
            continue
        out[str(idx)] = {
            "want": bool(v.get("want")),
            "pass": bool(v.get("pass")),
            "note": str(v.get("note") or ""),
        }
    return out


def _share_view_items(items, sid, hide):
    """손님에게 보여도 되는 모양으로 다듬은 매물 목록.

    hide가 켜져 있으면 이름·주소·메모의 지번을 '일대'로 바꾸고, 좌표를 약 22m 옮긴다
    (지도에서는 그 자리에 반경 50m 원을 그린다). 타 부동산(공동중개) 매물의 원문 링크는
    우회 계약 방지를 위해 항상 지우고, 우리 매물(mine)의 네이버 광고 링크는 상세 화면에
    표시되도록 유지한다.
    """
    out = []
    for i, it in enumerate(items, 1):
        name = str(it.get("name") or "")
        addr = str(it.get("addr") or "")
        memo = str(it.get("memo") or "")
        url = str(it.get("source_url") or "")
        lat, lng = it.get("lat"), it.get("lng")
        if hide:
            name, addr, memo = mask_lot(name), mask_lot(addr), mask_lot(memo)
            if not it.get("mine"):
                url = ""
            lat, lng = _offset_coords(lat, lng, f"{sid}|{i}")
        out.append({
            "idx": i,
            "mine": bool(it.get("mine")),
            "name": name,
            "addr": addr,
            "dong": str(it.get("dong") or ""),
            "type": str(it.get("type") or ""),
            "trade": str(it.get("trade") or ""),
            "price": str(it.get("price") or ""),
            "pyeong": it.get("pyeong"),
            "area_excl": it.get("area_excl"),
            "floor": str(it.get("floor") or ""),
            "memo": memo,
            "key_money": str(it.get("key_money") or ""),
            "elevator": str(it.get("elevator") or ""),
            "source_url": url,
            "lat": lat,
            "lng": lng,
            "photos": [p for p in (it.get("photos") or [])
                       if isinstance(p, str)][:SHARE_MAX_PHOTOS],
            "badge": str(it.get("badge") or "") if str(it.get("badge") or "") in SHARE_BADGES else "",
        })
    return out


def _reaction_summary(reactions, items):
    """공유 현황에 쓰는 반응 요약(보고싶어요·패스·메모 수 + 항목별 내역)."""
    rows = []
    want_n = pass_n = note_n = 0
    for k in sorted(reactions, key=lambda s: (len(str(s)), str(s))):
        try:
            idx = int(k)
        except (TypeError, ValueError):
            continue
        r = reactions.get(k)
        if not isinstance(r, dict):
            continue
        want, pas = bool(r.get("want")), bool(r.get("pass"))
        note = str(r.get("note") or "")
        want_n += 1 if want else 0
        pass_n += 1 if pas else 0
        note_n += 1 if note else 0
        name = ""
        if 1 <= idx <= len(items):
            it = items[idx - 1]
            name = str(it.get("name") or it.get("addr") or "")
        rows.append({"idx": idx, "name": name, "want": want, "pass": pas,
                     "note": note, "at": str(r.get("at") or "")})
    return {"want_count": want_n, "pass_count": pass_n, "notes_count": note_n, "items": rows}


def _share_kakao_text(title, url, count, client_name="", pin="", expires_at="", cards=None):
    """카톡에 그대로 붙여 넣을 브리핑 문구 — 핵심 4줄 + 링크.

    링크는 맨 끝에 '한 번만' 적는다. 카카오톡은 메시지 끝의 링크를 OG 미리보기 카드로
    펼쳐 주므로, 링크를 중간에 또 넣으면 카드 대신 링크 글자만 늘어놓은 메시지처럼 보인다.

    2026-12-15 개편: 열 줄이 넘던 문구가 말풍선을 가득 채워 정작 링크 카드가 아래로
    밀렸다. 손님이 한눈에 읽는 제목·건수·신뢰·행동 한 줄로 줄이고, 계약 문의 안내는
    같은 줄 끝에 붙였다.

    cards 로 고른 명함에 맞춰 신뢰 문구를 바꾼다. 주택용 명함만 골랐는데 행정사 협업을
    내세우면 이상하므로, 그때는 공인중개사가 직접 확인했다고만 적는다.
    """
    cards = normalize_share_cards(cards)
    who = (client_name or "").strip()
    if who and not who.endswith("님"):
        who += "님"
    bits = [f"추천 매물 {count}건"]
    if pin:
        bits.append(f"🔒 비밀번호 {pin}")
    if expires_at:
        bits.append(f"{expires_at[:10].replace('-', '.')}까지")
    if _share_housing_only(cards):
        trust = "공인중개사가 권리·건축물대장을 직접 확인했습니다."
    else:
        trust = "리더스부동산 공인중개사 × 리더스행정사 행정사가 함께 확인했습니다."
    lines = [
        f"[리더스부동산] {title}",
        (who + ", " if who else "") + " · ".join(bits),
        trust,
        "⭐ 보고 싶은 매물은 체크해 '방문 신청' · 문의 010-8913-1255 · 계약 문의는 담당 중개사에게",
        url,
    ]
    return "\n".join(lines)


def _share_base_url():
    return request.host_url.rstrip("/")


def _count_share_view(row):
    """조회수 +1, 마지막 열람 시각 기록. 30분 안의 새로고침은 세지 않는다."""
    sid = str(row.get("id") or "")
    if not sid:
        return False
    key = "share_seen_" + sid
    now = time.time()
    try:
        last = float(session.get(key) or 0)
    except (TypeError, ValueError):
        last = 0.0
    if now - last < SHARE_VIEW_DEDUPE_SEC:
        return False
    try:
        x("UPDATE shares SET view_count=COALESCE(view_count,0)+1, last_viewed_at=? WHERE id=?",
          (now_iso(), sid))
    except Exception:
        app.logger.warning("공유 조회수 기록 실패: %s", sid)
        return False
    session[key] = now
    return True


@app.errorhandler(413)
def too_large(e):
    """사진이 너무 많아 요청 자체가 큰 경우 — 화면에 읽을 수 있는 안내를 준다."""
    if _wants_json():
        return jsonify(ok=False, error="보내는 사진이 너무 많습니다. 사진을 1~2장으로 줄이거나 매물 수를 줄여 주세요."), 413
    return "보내는 자료가 너무 큽니다.", 413


@app.post("/api/shares")
def create_share():
    init_db()
    d = request.get_json(silent=True) or {}
    raw_items = d.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        return jsonify(ok=False, error="공유할 매물을 1건 이상 선택해 주세요."), 400
    if len(raw_items) > 50:
        return jsonify(ok=False, error="한 번에 50건까지 공유할 수 있습니다."), 400
    items = []
    for it in raw_items:
        if not isinstance(it, dict):
            continue
        lat = as_float(it.get("lat"))
        lng = as_float(it.get("lng"))
        raw_url = clean(it.get("source_url"), 400) if it.get("mine") else ""
        if raw_url and not re.match(r"^https?://", raw_url, re.I):
            raw_url = ""
        raw_photos = it.get("photos") or it.get("thumb") or []
        if isinstance(raw_photos, str):
            raw_photos = [raw_photos]
        photos = []
        if isinstance(raw_photos, (list, tuple)):
            for p in list(raw_photos)[:SHARE_MAX_PHOTOS * 3]:
                if len(photos) >= SHARE_MAX_PHOTOS:
                    break
                one = clean_share_photo(p)
                if one:
                    photos.append(one)
        badge = clean(it.get("badge"), 10)
        if badge not in SHARE_BADGES:
            badge = ""
        items.append({
            "mine": bool(it.get("mine")),
            "name": clean(it.get("name"), 80),
            "addr": clean(it.get("addr"), 160),
            "dong": clean(it.get("dong"), 20),
            "type": clean(it.get("type"), 20),
            "trade": clean(it.get("trade"), 10),
            "price": clean(it.get("price"), 40),
            "pyeong": as_float(it.get("pyeong")),
            "area_excl": as_float(it.get("area_excl")),
            "floor": clean(it.get("floor"), 20),
            "memo": clean(it.get("memo"), 400),
            "key_money": clean(it.get("key_money"), 40),
            "elevator": norm_elevator(it.get("elevator")),
            "source_url": raw_url,
            "lat": lat if lat else None,
            "lng": lng if lng else None,
            "photos": photos,
            "badge": badge,
            # 매물사진첩 키 — 손님 화면에는 넘기지 않고 서버에서만 쓴다.
            "photo_key": property_photo_key(it),
        })
    if not items:
        return jsonify(ok=False, error="유효한 매물이 없습니다."), 400
    if len(json.dumps(items, ensure_ascii=False)) > SHARE_PAYLOAD_MAX_BYTES:
        return jsonify(ok=False, error="사진이 너무 많습니다. 매물 수를 줄이거나 사진을 1~2장으로 줄여 주세요."), 400

    # 고객명·비밀번호·유효기간·번지 가리기 (모두 선택. 예전처럼 {title, items}만 보내도 된다)
    client_name = clean(d.get("client_name"), 40)
    pin = clean(d.get("pin"), 8)
    if pin and not re.fullmatch(r"\d{4}", pin):
        return jsonify(ok=False, error="비밀번호는 숫자 4자리로 정해 주세요."), 400
    try:
        days = int(d.get("expires_days", SHARE_EXPIRE_DEFAULT_DAYS))
    except (TypeError, ValueError):
        days = SHARE_EXPIRE_DEFAULT_DAYS
    days = max(0, min(days, SHARE_EXPIRE_MAX_DAYS))
    expires_at = ("" if days == 0 else
                  (datetime.now(KST) + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S"))
    hv = d.get("hide_exact_addr", False)
    if hv is None:
        hide = False
    elif isinstance(hv, str):
        hide = hv.strip().lower() not in ("", "0", "false", "no", "off", "n")
    else:
        hide = bool(hv)

    title = clean(d.get("title"), 80) or f"추천 매물 {len(items)}건"
    cards = normalize_share_cards(d.get("cards"))
    layout = normalize_share_layout(d.get("layout"))
    sid = secrets.token_urlsafe(6).replace("-", "a").replace("_", "b")
    now = now_iso()
    x(
        "INSERT INTO shares(id, title, payload, created_at, client_name, pin, expires_at,"
        " hide_exact_addr, view_count, last_viewed_at, reactions_json, cards, layout)"
        " VALUES(?,?,?,?,?,?,?,?,0,'','{}',?,?)",
        (sid, title, json.dumps(items, ensure_ascii=False), now, client_name, pin,
         expires_at, 1 if hide else 0, json.dumps(cards, ensure_ascii=False), layout),
    )
    # 첨부한 사진을 매물사진첩에도 쌓아 둔다 — 다음에 같은 매물을 보낼 때 자동으로 채워진다.
    try:
        save_property_photos(items)
    except Exception:
        app.logger.exception("매물사진첩 자동 저장 건너뜀: %s", sid)
    url = f"{_share_base_url()}/s/{sid}"
    return jsonify(
        ok=True, id=sid, url=url, count=len(items),
        client_name=client_name, has_pin=bool(pin), expires_at=expires_at,
        hide_exact_addr=bool(hide), cards=cards, layout=layout,
        kakao_text=_share_kakao_text(title, url, len(items), client_name, pin, expires_at, cards),
    )


@app.get("/api/shares")
def list_shares():
    """최근에 손님에게 보낸 브리핑 링크와 그 반응(로그인한 팀원만)."""
    init_db()
    try:
        rows = q(f"SELECT {', '.join(SHARE_COLS)} FROM shares"
                 " ORDER BY created_at DESC, id DESC LIMIT 60")
    except Exception:
        app.logger.exception("shares 목록 조회 실패 — 예전 칸만으로 다시 읽습니다")
        rows = q("SELECT id, title, payload, created_at FROM shares"
                 " ORDER BY created_at DESC, id DESC LIMIT 60")
    base = _share_base_url()
    out = []
    for r in rows:
        items = _share_items(r)
        title = r.get("title") or f"추천 매물 {len(items)}건"
        pin = _share_pin(r)
        expires_at = str(r.get("expires_at") or "")
        try:
            views = int(r.get("view_count") or 0)
        except (TypeError, ValueError):
            views = 0
        url = f"{base}/s/{r.get('id')}"
        cards = _share_cards(r)
        out.append({
            "kind": "s",
            "id": r.get("id"),
            "url": url,
            "title": title,
            "client_name": str(r.get("client_name") or ""),
            "created_at": str(r.get("created_at") or ""),
            "count": len(items),
            "view_count": views,
            "last_viewed_at": str(r.get("last_viewed_at") or ""),
            "expires_at": expires_at,
            "expired": _share_expired(r),
            "active": _share_active(r),
            "has_pin": bool(pin),
            "hide_exact_addr": _share_hide(r),
            "cards": cards,
            "layout": _share_layout(r),
            "reactions": _reaction_summary(_share_reactions(r), items),
            "kakao_text": _share_kakao_text(title, url, len(items),
                                            str(r.get("client_name") or ""), pin, expires_at, cards),
        })
    # 건축물대장 공유(/b/)도 같은 화면에서 끄고 켤 수 있게 함께 돌려준다.
    building = []
    try:
        brows = q(f"SELECT {', '.join(BUILDING_SHARE_COLS)} FROM building_shares"
                  " ORDER BY created_at DESC, id DESC LIMIT 60")
    except Exception:
        app.logger.exception("building_shares 목록 조회 실패 — 예전 칸만으로 다시 읽습니다")
        brows = q("SELECT id, payload, created_at FROM building_shares"
                  " ORDER BY created_at DESC, id DESC LIMIT 60")
    for r in brows:
        try:
            payload = json.loads(r.get("payload") or "{}")
        except Exception:
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        label, addr, unit_n, floor_n = _building_share_label(payload)
        base_b = f"{base}/b/{r.get('id')}"
        building.append({
            "kind": "b",
            "id": r.get("id"),
            "url": base_b,
            "pdf_url": base_b + ".pdf",
            "title": label,
            "address": addr,
            "created_at": str(r.get("created_at") or ""),
            "count": unit_n,
            "floor_count": floor_n,
            "active": _flag_on(r.get("is_active"), True),
            "expired": False,
        })
    return jsonify(ok=True, items=out, building=building, count=len(out),
                   building_count=len(building))


@app.delete("/api/shares/<sid>")
def delete_share(sid):
    """브리핑 링크를 지운다(= 손님에게 보낸 링크를 닫는다)."""
    init_db()
    sid = clean(sid, 32)
    if not _share_row(sid):
        return jsonify(ok=False, error="이미 없거나 닫힌 링크입니다."), 404
    x("DELETE FROM shares WHERE id=?", (sid,))
    return jsonify(ok=True, id=sid)


# 손님 링크 종류 — 화면에서는 s(매물 브리핑) / b(건축물대장).
SHARE_KIND_ALIASES = {
    "s": "s", "share": "s", "listing": "s", "listing-share": "s", "listing_share": "s",
    "b": "b", "building": "b", "building-share": "b", "building_share": "b",
}


def _share_wanted_active(raw, current):
    """요청 값 → 바꿀 상태. active를 안 보내면 지금 상태를 뒤집는다(끄기/다시 켜기)."""
    if raw is None:
        return not current
    return _flag_on(raw, True)


@app.post("/api/shares/<kind>/<share_id>/status")
def set_share_status(kind, share_id):
    """손님 링크를 끄거나 다시 켠다(대표님이 직접 버튼으로만 바꾼다).

    매물 상태가 '완료'·'노출종료'로 바뀐다 해도 링크는 자동으로 꺼지지 않는다.
    body: {"active": true|false} — 없으면 지금 상태의 반대로 바꾼다.
    """
    init_db()
    if not is_admin():
        return jsonify(ok=False, error="로그인이 필요합니다."), 401
    k = SHARE_KIND_ALIASES.get(str(kind or "").strip().lower())
    if not k:
        return jsonify(ok=False, error="알 수 없는 링크 종류입니다."), 400
    share_id = clean(share_id, 32)
    d = request.get_json(silent=True) or {}
    raw = d.get("active", request.form.get("active"))
    if not share_id:
        return jsonify(ok=False, error="링크 주소가 맞지 않습니다."), 400
    base = _share_base_url()
    try:
        if k == "s":
            row = _share_row(share_id)
            if not row:
                return jsonify(ok=False, error="이미 없거나 닫힌 링크입니다."), 404
            active = _share_wanted_active(raw, _share_active(row))
            x("UPDATE shares SET is_active=? WHERE id=?", (1 if active else 0, share_id))
            return jsonify(ok=True, kind="s", id=share_id, active=active,
                           url=f"{base}/s/{share_id}")
        p = _get_building_share(share_id)
        if not p:
            return jsonify(ok=False, error="이미 없거나 닫힌 링크입니다."), 404
        active = _share_wanted_active(raw, _building_active(p))
        x("UPDATE building_shares SET is_active=? WHERE id=?", (1 if active else 0, share_id))
        return jsonify(ok=True, kind="b", id=share_id, active=active,
                       url=f"{base}/b/{share_id}", pdf_url=f"{base}/b/{share_id}.pdf")
    except Exception:
        app.logger.exception("공유 링크 상태 바꾸기 실패: %s/%s", k, share_id)
        return jsonify(ok=False, error="링크 상태를 바꾸지 못했습니다. 잠시 뒤 다시 시도해 주세요."), 500


@app.delete("/api/shares/building/<bid>")
def delete_building_share(bid):
    """건축물대장 공유 링크를 지운다(테스트·잘못 만든 링크 정리용)."""
    init_db()
    bid = clean(bid, 16)
    if not _get_building_share(bid):
        return jsonify(ok=False, error="이미 없거나 닫힌 링크입니다."), 404
    x("DELETE FROM building_shares WHERE id=?", (bid,))
    return jsonify(ok=True, id=bid)


def _share_page(sid, row):
    """공유 링크 화면을 상태(만료·비밀번호·정상)에 맞춰 그린다."""
    items = _share_items(row)
    card_keys = _share_cards(row)
    ctx = {
        "not_found": False, "expired": False, "revoked": False, "locked": False,
        "pin_error": False,
        "sid": sid,
        "title": row.get("title") or f"추천 매물 {len(items)}건",
        "created_at": str(row.get("created_at") or "")[:10],
        "client_name": str(row.get("client_name") or ""),
        "hide_exact_addr": _share_hide(row),
        "has_pin": bool(_share_pin(row)),
        "expires_at": str(row.get("expires_at") or ""),
        "count": len(items),
        "cards": _share_card_views(card_keys),
        "housing_only": _share_housing_only(card_keys),
        "layout": _share_layout(row),
        "items": [], "reactions": {}, "map_items": [],
    }
    if not _share_active(row):
        # 대표님이 손님 링크를 꺼 둠 — 주소·매물·사진·PDF 무엇도 내보내지 않고 안내만 한다.
        ctx.update({"revoked": True, "title": "리더스 홈", "client_name": "",
                    "count": 0, "items": [], "reactions": {}, "map_items": [],
                    "has_pin": False, "expires_at": ""})
        return render_template("share.html", **ctx), 410
    if _share_expired(row):
        ctx["expired"] = True
        return render_template("share.html", **ctx), 410
    if _share_pin(row) and not _share_unlocked(sid):
        ctx["locked"] = True
        ctx["pin_error"] = bool(request.args.get("e"))
        return render_template("share.html", **ctx)
    _count_share_view(row)
    hide = _share_hide(row)
    view_items = _share_view_items(items, sid, hide)
    ctx["items"] = view_items
    ctx["reactions"] = _share_reactions_for(view_items, _share_reactions(row))
    # 지도에 넘기는 값 — hide가 켜진 링크는 '핀'이 아니라 '반경 50m 원'으로 그린다.
    # 원 반경은 item마다 적어 두어 화면 스크립트가 hide 값을 따로 알 필요가 없게 한다.
    ctx["map_items"] = [
        {"idx": it["idx"], "name": it["name"] or it["addr"] or "매물",
         "lat": it["lat"], "lng": it["lng"],
         "hide": bool(hide), "radius": SHARE_RADIUS_M if hide else 0}
        for it in view_items if it.get("lat") and it.get("lng")
    ]
    return render_template("share.html", **ctx)


@app.get("/s/<sid>")
def view_share(sid):
    init_db()
    sid = clean(sid, 32)
    row = _share_row(sid)
    if not row:
        return render_template(
            "share.html", not_found=True, expired=False, revoked=False, locked=False,
            pin_error=False,
            sid="", title="리더스 홈", created_at="", client_name="", hide_exact_addr=True,
            has_pin=False, expires_at="", count=0, items=[], reactions={}, map_items=[],
            cards=[], housing_only=False, layout=SHARE_LAYOUT_DEFAULT,
        ), 404
    return _share_page(sid, row)


@app.post("/s/<sid>/unlock")
def share_unlock(sid):
    """손님이 4자리 비밀번호를 넣으면 그 브라우저 세션에서만 링크를 열어 준다."""
    init_db()
    sid = clean(sid, 32)
    row = _share_row(sid)
    if not row or not _share_active(row) or _share_expired(row):
        return redirect(url_for("view_share", sid=sid))
    pin = _share_pin(row)
    if not pin:
        session["share_unlocked_" + sid] = True
        return redirect(url_for("view_share", sid=sid))
    ip = _client_ip()
    fkey = f"share:{sid}:{ip}"
    if _too_many(fkey):
        return redirect(url_for("view_share", sid=sid, e="many"))
    body = request.get_json(silent=True) or {}
    given = clean(request.form.get("pin") or body.get("pin"), 8)
    if given and hmac.compare_digest(given.encode("utf-8"), pin.encode("utf-8")):
        with _fail_lock:
            _fail.pop(fkey, None)
        session["share_unlocked_" + sid] = True
        return redirect(url_for("view_share", sid=sid))
    _note_fail(fkey)
    return redirect(url_for("view_share", sid=sid, e="pin"))


@app.post("/s/<sid>/react")
def share_react(sid):
    """손님의 '⭐ 보고싶어요 / 패스 / 한 줄 메모'를 링크에 쌓아 둔다."""
    init_db()
    sid = clean(sid, 32)
    row = _share_row(sid)
    if not row:
        return jsonify(ok=False, error="링크를 찾을 수 없습니다."), 404
    if not _share_active(row):
        return jsonify(ok=False, error=SHARE_REVOKED_MESSAGE), 410
    if _share_expired(row):
        return jsonify(ok=False, error="열람 기간이 끝난 링크입니다."), 410
    if _share_pin(row) and not _share_unlocked(sid):
        return jsonify(ok=False, error="비밀번호를 먼저 입력해 주세요."), 403
    items = _share_items(row)
    d = request.get_json(silent=True) or {}
    try:
        idx = int(d.get("idx", d.get("item", 0)))
    except (TypeError, ValueError):
        idx = 0
    if idx < 1 or idx > len(items):
        return jsonify(ok=False, error="매물 번호가 맞지 않습니다."), 400
    action = clean(d.get("action"), 10)
    if action not in ("want", "pass", "note"):
        if "want" in d:
            action = "want"
        elif "pass" in d:
            action = "pass"
        elif "note" in d:
            action = "note"
    reactions = _share_reactions(row)
    cur = {"want": False, "pass": False, "note": "", "at": ""}
    if isinstance(reactions.get(str(idx)), dict):
        cur.update({k: v for k, v in reactions[str(idx)].items() if k in cur})
    if action == "note":
        cur["note"] = clean(d.get("note"), 200)
    elif action in ("want", "pass"):
        raw = d.get(action, d.get("value", True))
        if isinstance(raw, str):
            on = raw.strip().lower() not in ("", "0", "false", "no", "off", "n")
        else:
            on = bool(raw)
        cur[action] = on
        if on:  # 보고싶어요와 패스는 하나만 남는다
            cur["pass" if action == "want" else "want"] = False
    else:
        return jsonify(ok=False, error="어떤 반응인지 알 수 없습니다."), 400
    cur["at"] = now_iso()
    if cur["want"] or cur["pass"] or cur["note"]:
        reactions[str(idx)] = cur
    else:
        reactions.pop(str(idx), None)
    x("UPDATE shares SET reactions_json=? WHERE id=?",
      (json.dumps(reactions, ensure_ascii=False), sid))
    saved = reactions.get(str(idx))
    return jsonify(
        ok=True, idx=idx,
        item={"want": bool((saved or {}).get("want")), "pass": bool((saved or {}).get("pass")),
              "note": str((saved or {}).get("note") or "")},
        summary=_reaction_summary(reactions, items),
    )


LEADERS_VCARD_NAME = "leaders_joo_hyeonji.vcf"   # 옛 링크·버튼 호환용 이름(기본 상업용)


def _vcard_fold(line, limit=72):
    """vCard 3.0 은 한 줄을 75바이트 안으로 접는다(이어지는 줄은 공백으로 시작).

    한국어는 한 글자가 3바이트라 금방 넘친다. 글자 경계에서만 자른다.
    """
    out, cur = [], ""
    for ch in line:
        if len((cur + ch).encode("utf-8")) > limit:
            out.append(cur)
            cur = " " + ch
        else:
            cur += ch
    out.append(cur)
    return out


def _leaders_vcard_body(base_url="", card_key="joo_commercial"):
    """손님 휴대폰 연락처에 그대로 저장되는 리더스 명함(3종 중 고른 한 장).

    주현지 대표(상업용·주택용)와 황재현 이사의 이름·직함·번호·메일·주소가 서로 다르므로
    카드마다 따로 만든다. 모르는 card 값은 기본(주현지 상업용)으로 돌린다.
    """
    key = card_key if card_key in LEADERS_CARDS else "joo_commercial"
    c = LEADERS_CARDS[key]
    url = (base_url or "").rstrip("/")
    surname, given = (c["name"][:1], c["name"][1:])
    org = c["org"]
    lines = [
        "BEGIN:VCARD",
        "VERSION:3.0",
        f"N:{surname};{given};;;",
        f"FN:{c['name']} ({org.split(' · ')[0]})",
        f"ORG:{org}",
        f"TITLE:{c['vcf_title']}",
        f"TEL;TYPE=CELL:{c['mobile']}",
        f"TEL;TYPE=WORK,VOICE:{c['office']}",
        f"EMAIL;TYPE=WORK:{c['email']}",
        f"ADR;TYPE=WORK:;;{c['addr']};송파구;서울특별시;;대한민국",
        f"NOTE:{c['vcf_note']}",
    ]
    if url:
        lines.append(f"URL:{url}/")
    lines.append("END:VCARD")
    return "".join(part + "\r\n" for line in lines for part in _vcard_fold(line))


@app.get("/leaders.vcf")
def leaders_vcard():
    """고른 리더스 명함을 휴대폰 연락처로 저장(.vcf). 로그인 없이 받을 수 있다.

    /leaders.vcf?card=joo_housing 처럼 카드를 고른다. 값이 없거나 모르는 값이면
    예전처럼 주현지 대표 상업용 명함을 준다(옛 링크·버튼도 그대로 동작).
    """
    key = clean(request.args.get("card"), 32) or "joo_commercial"
    if key not in LEADERS_CARDS:
        key = "joo_commercial"
    resp = app.response_class(_leaders_vcard_body(_share_base_url(), key),
                              mimetype="text/vcard")
    resp.headers["Content-Type"] = "text/vcard; charset=utf-8"
    fname = LEADERS_CARDS[key]["vcf_file"]
    resp.headers["Content-Disposition"] = f'attachment; filename="{fname}"'
    resp.headers["Cache-Control"] = "public, max-age=3600"
    return resp


def _pdf_font():
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    if "Nanum" in pdfmetrics.getRegisteredFontNames():
        return "Nanum"
    font_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonts", "NanumGothic.ttf")
    if os.path.exists(font_path):
        pdfmetrics.registerFont(TTFont("Nanum", font_path))
        return "Nanum"
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    pdfmetrics.registerFont(UnicodeCIDFont("HYGothic-Medium"))
    return "HYGothic-Medium"


def _build_share_pdf(title, items, created_at="", client_name="", cards=None):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    font = _pdf_font()
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf, pagesize=A4,
        leftMargin=15 * mm, rightMargin=15 * mm,
        topMargin=16 * mm, bottomMargin=16 * mm,
        title=title or "리더스 홈 추천 매물",
    )
    ink = colors.HexColor("#111827")
    muted = colors.HexColor("#4b5563")
    teal = colors.HexColor("#0f766e")
    tint = colors.HexColor("#f8fafc")

    st_shop = ParagraphStyle("shop", fontName=font, fontSize=13.5, textColor=teal, leading=17, spaceAfter=1)
    st_brand = ParagraphStyle("brand", fontName=font, fontSize=9, textColor=muted, leading=12)
    st_contact = ParagraphStyle("contact", fontName=font, fontSize=9.5, textColor=ink, leading=13.5)
    st_title = ParagraphStyle("title", fontName=font, fontSize=16, textColor=ink, leading=21, spaceAfter=2, spaceBefore=8)
    st_sub = ParagraphStyle("sub", fontName=font, fontSize=9.5, textColor=muted, leading=13, spaceAfter=10)
    st_it_title = ParagraphStyle("it_title", fontName=font, fontSize=11.5, textColor=ink, leading=16)
    st_it_tag = ParagraphStyle("it_tag", fontName=font, fontSize=9, textColor=teal, leading=13, alignment=2)
    st_addr = ParagraphStyle("addr", fontName=font, fontSize=9.5, textColor=muted, leading=13, spaceBefore=2, spaceAfter=3)
    st_price = ParagraphStyle("price", fontName=font, fontSize=12.5, textColor=teal, leading=16, spaceAfter=3)
    st_spec = ParagraphStyle("spec", fontName=font, fontSize=9.5, textColor=ink, leading=13, spaceAfter=2)
    st_memo = ParagraphStyle("memo", fontName=font, fontSize=9, textColor=muted, leading=13, spaceBefore=3)
    st_foot = ParagraphStyle("foot", fontName=font, fontSize=8.5, textColor=muted, leading=12, alignment=1, spaceBefore=8)

    story = [
        Paragraph("리더스부동산 · 리더스행정사" if not _share_housing_only(cards)
                  else "리더스부동산", st_shop),
        Paragraph("대표 공인중개사 주현지 · 행정사 황재현 · 송파구 상가·사무실·건물"
                  if not _share_housing_only(cards)
                  else "대표 공인중개사 주현지 · 송파구 주택 전세·월세·매매", st_brand),
        Spacer(1, 3 * mm),
    ]

    # 연락처 · 바로 연결 (PDF 뷰어에서 누르면 전화)
    w = A4[0] - 30 * mm
    contact_tbl = Table(
        [[Paragraph(
            "<link href='tel:01089131255' color='#0f766e'><b>☎ 리더스부동산 연결 · 010-8913-1255</b></link>"
            "<font color='#9ca3af'>&#160;&#160;|&#160;&#160;</font>"
            "<font color='#4b5563'>사무실 </font>"
            "<link href='tel:024237797' color='#0f766e'><b>02-423-7797</b></link>",
            st_contact)]],
        colWidths=[w],
    )
    contact_tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), tint),
        ("BOX", (0, 0), (-1, -1), 0.9, teal),
        ("LEFTPADDING", (0, 0), (-1, -1), 9),
        ("RIGHTPADDING", (0, 0), (-1, -1), 9),
        ("TOPPADDING", (0, 0), (-1, -1), 7),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
    ]))
    story.append(contact_tbl)
    story += [
        Paragraph(html_escape(title or f"추천 매물 {len(items)}건"), st_title),
        Paragraph(html_escape(f"총 {len(items)}건" + (f" · {created_at}" if created_at else "")), st_sub),
    ]
    if client_name:
        who = client_name if client_name.endswith("님") else client_name + "님"
        story.append(Paragraph(html_escape(f"{who}께 드리는 추천 매물 브리핑입니다."), st_sub))
    for idx, it in enumerate(items, 1):
        name = html_escape(str(it.get("name") or it.get("addr") or "추천 매물"))
        tag = html_escape(" · ".join(x for x in [it.get("type"), it.get("trade")] if x))
        addr = html_escape(str(it.get("addr") or ""))
        price = html_escape(str(it.get("price") or "-"))
        unit = "매매가" if it.get("trade") == "매매" else "보증금 / 월세"

        specs = []
        py = it.get("pyeong")
        ae = it.get("area_excl")
        if py:
            specs.append(f"전용 {float(py):.1f}평 ({float(py) * 3.305785:.1f}m²)")
        elif ae:
            specs.append(f"전용 {float(ae) / 3.305785:.1f}평 ({float(ae):.1f}m²)")
        if it.get("floor"):
            specs.append(f"층 {it['floor']}")
        if it.get("key_money"):
            specs.append(f"권리금 {it['key_money']}")
        if it.get("elevator"):
            specs.append(f"엘리베이터 {it['elevator']}")
        if it.get("dong"):
            specs.append(str(it["dong"]))

        inner = [
            [
                Paragraph(f"{idx}. {name}", st_it_title),
                Paragraph(tag, st_it_tag),
            ]
        ]
        if addr:
            inner.append([Paragraph(addr, st_addr), ""])
        inner.append([Paragraph(f"{price}  <font size='8.5' color='#4b5563'>({unit})</font>", st_price), ""])
        if specs:
            inner.append([Paragraph(html_escape(" · ".join(specs)), st_spec), ""])
        if it.get("memo"):
            inner.append([Paragraph(html_escape(str(it["memo"])), st_memo), ""])
        if it.get("source_url"):
            u_esc = html_escape(str(it["source_url"]))
            inner.append([Paragraph(f"<font color='#0f766e'><link href='{u_esc}'>원문 보기: {u_esc}</link></font>", st_memo), ""])

        tbl = Table(inner, colWidths=[w * 0.72, w * 0.28])
        style_cmds = [
            ("BOX", (0, 0), (-1, -1), 1.0, ink),
            ("BACKGROUND", (0, 0), (-1, 0), tint),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 9),
            ("RIGHTPADDING", (0, 0), (-1, -1), 9),
            ("TOPPADDING", (0, 0), (-1, 0), 7),
            ("BOTTOMPADDING", (0, -1), (-1, -1), 7),
            ("TOPPADDING", (0, 1), (-1, -1), 2),
            ("BOTTOMPADDING", (0, 0), (-1, -2), 2),
        ]
        for r_i in range(1, len(inner)):
            style_cmds.append(("SPAN", (0, r_i), (1, r_i)))
        tbl.setStyle(TableStyle(style_cmds))
        story.append(tbl)
        story.append(Spacer(1, 5 * mm))

    story.append(Paragraph(
        "리더스공인중개사사무소 · 리더스행정사 · 문의 시 매물 번호를 말씀해 주세요<br/>"
        "<link href='tel:01089131255' color='#0f766e'>휴대폰 010-8913-1255</link>"
        " · <link href='tel:024237797' color='#0f766e'>사무실 02-423-7797</link>",
        st_foot))
    doc.build(story)
    return buf.getvalue()


@app.get("/s/<sid>.pdf")
def view_share_pdf(sid):
    """브리핑 PDF — 화면과 똑같이 만료·비밀번호·번지 가리기를 지킨다."""
    init_db()
    sid = clean(sid, 32)
    row = _share_row(sid)
    if not row:
        abort(404)
    if not _share_active(row):
        abort(410)
    if _share_expired(row):
        abort(410)
    if _share_pin(row) and not _share_unlocked(sid):
        return redirect(url_for("view_share", sid=sid))  # 비밀번호는 화면에서 받는다
    title = row.get("title") or f"추천 매물 {len(_share_items(row))}건"
    items = _share_view_items(_share_items(row), sid, _share_hide(row))
    pdf_bytes = _build_share_pdf(title, items, str(row.get("created_at") or "")[:10],
                                 str(row.get("client_name") or ""),
                                 cards=_share_cards(row))
    fname = re.sub(r'[\\/:*?"<>|]+', "_", title).strip() or "leaders_listings"
    disp = f"attachment; filename=\"leaders_{sid}.pdf\"; filename*=UTF-8''{urllib.parse.quote(fname + '.pdf')}"
    return Response(pdf_bytes, mimetype="application/pdf", headers={"Content-Disposition": disp})


# ---------------------------------------------------------------- 건축물대장 · 표제부 PDF

# 표제부에서 PDF로 옮기는 항목. 화면(templates/index.html TITLE_FIELDS)과 같은 이름·차례다.
BUILDING_TITLE_FIELDS = [
    ("bldNm", "건물명", ""),
    ("regstrKindCdNm", "대장 종류", ""),
    ("platPlc", "대지위치", ""),
    ("newPlatPlc", "도로명 주소", ""),
    ("mainPurpsCdNm", "주용도", ""),
    ("etcPurps", "기타용도", ""),
    ("strctCdNm", "구조", ""),
    ("roofCdNm", "지붕", ""),
    ("platArea", "대지면적", "area"),
    ("archArea", "건축면적", "area"),
    ("totArea", "연면적", "area"),
    ("vlRatEstmTotArea", "용적률산정 연면적", "area"),
    ("bcRat", "건폐율", "pct"),
    ("vlRat", "용적률", "pct"),
    ("grndFlrCnt", "지상층수", "floor"),
    ("ugrndFlrCnt", "지하층수", "floor"),
    ("height", "높이", "meter"),
    ("hhldCnt", "세대수", "num"),
    ("hoCnt", "호수", "num"),
    ("rideUseElvtCnt", "승용 승강기", "num"),
    ("emgenUseElvtCnt", "비상용 승강기", "num"),
    ("indrAutoUtcnt", "옥내 주차", "num"),
    ("oudrAutoUtcnt", "옥외 주차", "num"),
    ("pmsDay", "허가일", "date"),
    ("stcnsDay", "착공일", "date"),
    ("useAprDay", "사용승인일", "date"),
]


def _pdf_num(v):
    """'1,234.5' 같은 값에서 숫자만 뽑는다."""
    s = re.sub(r"[^0-9.\-]", "", str(v if v is not None else ""))
    try:
        return float(s)
    except ValueError:
        return 0.0


def _pdf_value(v, kind=""):
    """표제부·층별개요 값을 PDF에 넣을 글자로 바꾼다.

    면적은 화면처럼 '1,234.5m² (373.5평)'으로 함께 적는다. ㎡(U+33A1)는
    NanumGothic에 글자가 없어 네모로 나오므로 m²를 쓴다(공유 PDF와 같은 방식).
    """
    s = re.sub(r"\s+", " ", str(v if v is not None else "")).strip()
    s = s.strip(" ,").strip()  # 공공데이터의 '근린생활시설,' 같은 끝 쉼표를 정리한다
    if not s:
        return ""
    if kind == "area":
        n = _pdf_num(s)
        return f"{n:,.1f}m² ({n / PYEONG:,.1f}평)" if n else s
    if kind == "pct":
        n = _pdf_num(s)
        return f"{n:g}%" if n else s
    if kind == "floor":
        n = _pdf_num(s)
        return f"{int(n)}층" if n else s
    if kind == "meter":
        n = _pdf_num(s)
        return f"{n:g}m" if n else s
    if kind == "num":
        n = _pdf_num(s)
        return f"{int(n):,}" if n else s
    if kind == "date" and re.fullmatch(r"\d{8}", s):
        return f"{s[:4]}.{s[4:6]}.{s[6:]}"
    return s


def _building_title_rows(title):
    """표제부 dict → [[항목, 값], ...] (값이 있는 항목만)."""
    rows = []
    for key, label, kind in BUILDING_TITLE_FIELDS:
        raw = title.get(key)
        if raw is None:
            continue
        if str(raw).strip() in ("", "0"):
            continue
        val = _pdf_value(raw, kind)
        if val:
            rows.append([label, val])
    return rows


def _floor_order(f):
    """층별개요를 지하(깊은 층부터) → 지상(1층부터) → 옥탑 차례로 정렬하는 키."""
    gb = str(f.get("gb") or "")
    fn = str(f.get("floor") or "")
    n = _pdf_num(fn)
    if "지하" in gb or "지하" in fn or fn.startswith("지"):
        return (1, -abs(n))
    if "옥" in gb or "옥" in fn:
        return (3, n)
    return (2, n)


# ---------------------------------------------------------------- 건축물대장 전유부

# 집합건물은 호실이 수백~수천 개다. 브라우저로 보내는 자료와 PDF가 지나치게 커지지
# 않게 호실 수·페이지 수를 제한하고, 넘치면 화면에 '앞부분만'이라고 적는다.
EXPOS_UNIT_CAP = 400
EXPOS_AREA_PAGE_ROWS = 100
EXPOS_AREA_MAX_PAGES = 6
EXPOS_MAX_PAGES = 3
HOUSE_PRICE_CAP = 200

# 부동산공시가격알리미(realtyprice.kr) 공동주택가격. 문서화된 OpenAPI는 아니지만
# 사이트가 자기 화면에서 쓰는 내부 JSON 주소가 인증키·세션 없이 서버에서 바로 열린다.
RP_BASE = "https://www.realtyprice.kr/notice"
# 사이트 첫 화면(대표님이 실제로 열어 쓰는 주소)과 공동주택가격 열람(모바일) 화면.
RP_MAIN_URL = "https://www.realtyprice.kr/notice/main/main.do#"
RP_SEARCH_URL = "https://www.realtyprice.kr/notice/m/town/search.htm"
RP_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
         "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")
RP_CACHE_TTL = 6 * 3600      # 동별 단지 목록을 6시간 기억한다
RP_HO_CAP = 40               # 한 번에 가격을 받아 볼 호실 수
RP_DEADLINE = 20.0           # 공시가격 조회 전체에 주는 시간(초)


def _won_kr(n):
    """원 단위 금액 → '3억 5,000만' 같은 읽기 쉬운 표기(1억 미만은 '5,000만')."""
    n = int(round(n or 0))
    if n <= 0:
        return ""
    eok, rest = divmod(n, 100_000_000)
    man, won_rest = divmod(rest, 10_000)
    if eok:
        return f"{eok}억" + (f" {man:,}만" if man else "")
    if man:
        return f"{man:,}만"
    return f"{won_rest:,}"


def _house_prices(items, cap=HOUSE_PRICE_CAP):
    """getBrHsprcInfo(공동주택가격) 응답 → 동·호별 공시가격 목록.

    한 호실에 기준일이 다른 자료가 여러 벌 올 수 있어 (동, 호)마다 기준일이 가장
    늦은 한 건만 남긴다. 공동주택이 아니면 빈 목록을 돌려준다 — 오류가 아니다.
    """
    best = {}
    for it in items or []:
        if not isinstance(it, dict):
            continue
        price = _pdf_num(it.get("hsprc") or it.get("주택가격"))
        if price <= 0:
            continue
        dong = str(it.get("dongNm") or "").strip()
        ho = str(it.get("hoNm") or "").strip()
        crtn = str(it.get("crtnDay") or "").strip()
        bld_nm = str(it.get("bldNm") or "").strip()
        # 동·호가 없는 자료(단지·동 단위)도 건물명이 다르면 따로 남긴다.
        key = _expos_key(dong, ho) + ((bld_nm,) if not ho else ())
        if key in best and best[key].get("_crtn", "") >= crtn:
            continue
        best[key] = {
            "dong": dong,
            "ho": ho,
            "bldNm": bld_nm,
            "bylotCnt": str(it.get("bylotCnt") or "").strip(),
            "price": int(round(price)),
            "crtnDay": (_pdf_value(crtn, "date") if re.fullmatch(r"\d{8}", crtn) else crtn),
            "_crtn": crtn,
        }
    rows = sorted(best.values(),
                  key=lambda r: (r["dong"], _pdf_num(re.sub(r"[^0-9.\-]", "", r["ho"])), r["ho"]))
    for r in rows:
        r.pop("_crtn", None)
        r["priceTxt"] = _won_kr(r["price"])
        r["priceNum"] = f"{r['price']:,}"
    return {"rows": rows[:cap], "count": len(rows), "truncated": len(rows) > cap}


_rp_cache = {}          # 법정동 → (받은 시각, 단지 목록)
_rp_price_cache = {}    # (동, 본번, 부번, 호, 건물명) → (받은 시각, 결과)
_rp_lock = threading.Lock()


def _rp_list(payload):
    """realtyprice JSON → 행 목록. 응답 모양이 두 가지(행 배열 / {model:{list}})다."""
    if isinstance(payload, list):
        return [x for x in payload if isinstance(x, dict)]
    if isinstance(payload, dict):
        for holder in (payload.get("model"), payload.get("modelMap"), payload):
            if isinstance(holder, dict):
                lst = holder.get("list")
                if isinstance(lst, list):
                    return [x for x in lst if isinstance(x, dict)]
    return []


def _rp_post(path, data, budget=6.0):
    """부동산공시가격알리미(realtyprice.kr) 내부 조회. 실패하면 빈 목록.

    사이트가 자기 화면(공동주택가격 열람)에서 쓰는 JSON 주소라 인증키·로그인 없이
    서버에서 바로 열린다. 응답이 늦거나 막히면 예외 대신 빈 목록을 돌려준다.
    """
    try:
        r = requests.post(
            RP_BASE + path, data=data, timeout=(3.0, max(1.2, min(8.0, budget))),
            headers={"User-Agent": RP_UA,
                     "Referer": RP_BASE + "/m/town/search.htm",
                     "X-Requested-With": "XMLHttpRequest"},
        )
        if r.status_code >= 400:
            return []
        return _rp_list(r.json())
    except Exception:
        return []


def _rp_dong_rows(dong, budget=14.0):
    """한 법정동의 공동주택 단지 목록(단지명·지번·단지코드). 6시간 기억한다.

    반환: (목록, 조회성공여부). 동 하나가 1,000건이 넘어 6~7초 걸리므로
    한 번 받은 동은 다시 받지 않는다(같은 동 다른 지번 조회도 바로 답한다).
    """
    now = time.time()
    with _rp_lock:
        hit = _rp_cache.get(dong)
    if hit and now - hit[0] < RP_CACHE_TTL:
        return hit[1], True
    code = DONG_CD.get(dong) or ""
    if not code:
        return [], False
    raw = _rp_post("/m/town/getApt.do", {
        "search_gbn": "2", "search_detail_gbn": "2",
        "sido": SIGUNGU_CD[:2], "sigungu": SIGUNGU_CD[2:5],
        "reg": SIGUNGU_CD, "road_reg": SIGUNGU_CD,
        "eub": code, "dongri": code,
        "search_name": "", "search_bun": "",
        "notice_date": "",
    }, budget)
    out = []
    for it in raw:
        bun = str(it.get("SBUN1") or "").strip()
        if not bun:
            continue
        out.append({
            "apt": str(it.get("APT_CODE") or "").strip(),
            "name": str(it.get("MOD_APT_NAME") or "").strip(),
            "bun": bun,
            "ji": str(it.get("SBUN2") or "").strip(),
            "notice": str(it.get("NOTICE_DATE") or "").strip(),
            "pnu": str(it.get("SPNU") or "").strip(),
            "jibun": str(it.get("FULL_BJD_NAME") or "").strip(),
            "road": str(it.get("FULL_ROAD_NAME") or "").strip(),
        })
    if out:
        with _rp_lock:
            _rp_cache[dong] = (now, out)
    return out, bool(out)


def _rp_match_apt(rows, bun, ji, bld_nm=""):
    """지번(본번·부번)이 꼭 맞는 단지. 여럿이면 건물명이 겹치는 것을 고른다."""
    cands = [r for r in rows if r["bun"] == bun and r["ji"] == ji]
    if not cands:
        return None
    if len(cands) > 1 and bld_nm:
        key = re.sub(r"\s+", "", bld_nm).lower()
        for c in cands:
            if key and key in re.sub(r"\s+", "", c["name"]).lower():
                return c
    return cands[0]


def _rp_amount(v):
    """'     192,000,000' 같은 금액 문자열 → 원 단위 정수."""
    raw = re.sub(r"[^0-9]", "", str(v or ""))
    try:
        return int(raw)
    except ValueError:
        return 0


def _rp_year_price(rows):
    """getPriceYear 응답 → (금년, 전년). 기준일이 가장 늦은 두 줄을 쓴다."""
    parsed = []
    for it in rows:
        amt = _rp_amount(it.get("NOTICE_AMT"))
        if amt <= 0:
            continue
        parsed.append({
            "crtn": str(it.get("NOTICE_DATE_NAME") or "").strip(),
            "date": str(it.get("NOTICE_DATE") or "").strip(),
            "price": amt,
            "area": _pdf_num(it.get("PRIV_AREA")),
            "dong": str(it.get("DONG_NAME") or "").strip(),
            "ho": str(it.get("HO_NAME") or "").strip(),
            "apt": str(it.get("APT_NAME") or "").strip(),
            "jibun": str(it.get("SHORT_ADDR_NAME") or "").strip(),
            "road": str(it.get("FULL_ROAD_NAME") or "").strip(),
        })
    parsed.sort(key=lambda x: x["date"], reverse=True)
    return parsed


def _rp_town_rows(apt, ho="", deadline=None, cap=RP_HO_CAP):
    """단지의 호별 공시가격(금년·전년). ho를 주면 그 호만 받는다."""
    deadline = deadline or (time.time() + RP_DEADLINE)
    want = _expos_key("", ho)[1] if ho else ""
    dongs = _rp_post("/m/town/getDong.do",
                     {"notice_date": apt["notice"], "apt_code": apt["apt"],
                      "dong_code": ""}, 4.0)
    dong_codes = [(str(x.get("CODE") or "").strip(), str(x.get("NAME") or "").strip())
                  for x in dongs if str(x.get("CODE") or "").strip()][:4]
    if not dong_codes:
        dong_codes = [("1", "1")]

    targets, seen = [], set()
    for dc, dn in dong_codes:
        if time.time() > deadline - 2.0:
            break
        for it in _rp_post("/m/town/getHo.do",
                           {"notice_date": apt["notice"], "apt_code": apt["apt"],
                            "dong_code": dc}, 4.0):
            hc = str(it.get("CODE") or "").strip()
            hn = str(it.get("NAME") or "").strip()
            if not hc:
                continue
            if want and _expos_key("", hn)[1] != want:
                continue
            k = (dc, hc)
            if k in seen:
                continue
            seen.add(k)
            targets.append({"dc": dc, "dn": dn, "hc": hc, "ho": hn,
                            "seq": str(it.get("KTOWN_HO_SEQ") or "").strip()})
    total = len(targets)
    targets = targets[:cap]

    def one(t):
        rows = _rp_post("/m/town/getPriceYear.do",
                        {"notice_date": apt["notice"], "apt_code": apt["apt"],
                         "dong_code": t["dc"], "ho_code": t["hc"]}, 5.0)
        years = _rp_year_price(rows)
        if not years:
            return None
        cur = years[0]
        prev = years[1] if len(years) > 1 else {}
        out = {
            "dong": t["dn"], "ho": t["ho"], "seq": t["seq"],
            "area": cur.get("area") or 0,
            "crtn": cur.get("crtn") or "", "price": cur["price"],
            "priceTxt": _won_kr(cur["price"]), "priceNum": f"{cur['price']:,}",
            "prevCrtn": prev.get("crtn") or "", "prevPrice": prev.get("price") or 0,
        }
        if out["prevPrice"]:
            d = out["price"] - out["prevPrice"]
            out["prevTxt"] = _won_kr(out["prevPrice"])
            out["prevNum"] = f"{out['prevPrice']:,}"
            out["diff"] = d
            out["diffTxt"] = ("+" if d > 0 else ("-" if d < 0 else "")) + _won_kr(abs(d))
        return out

    rows = []
    if targets:
        pool = ThreadPoolExecutor(max_workers=6)
        futs = {pool.submit(one, t): t for t in targets}
        try:
            for fut in as_completed(futs, timeout=max(2.0, deadline - time.time())):
                try:
                    r = fut.result()
                except Exception:
                    r = None
                if r:
                    rows.append(r)
        except FuturesTimeout:
            pass
        pool.shutdown(wait=False)
    rows.sort(key=lambda r: (r["dong"], _pdf_num(re.sub(r"[^0-9.\-]", "", r["ho"])), r["ho"]))
    return rows, total


def town_prices(dong, bun, ji, ho="", bld_nm="", deadline=None):
    """부동산공시가격알리미(realtyprice.kr)에서 이 지번의 공동주택가격을 받는다.

    공동주택(아파트·연립·다세대)이면 단지명·동·호와 금년/전년 공시가격을,
    아니면 state='none'을 돌려준다(오류가 아니다).
    """
    deadline = deadline or (time.time() + RP_DEADLINE)
    apt_rows, reachable = _rp_dong_rows(
        dong, min(14.0, max(2.0, deadline - time.time() - 2.0)))
    apt = _rp_match_apt(apt_rows, bun, ji, bld_nm)
    if not apt:
        return {"state": "none" if reachable else "slow", "apt": {}, "rows": [],
                "total": 0, "link": RP_MAIN_URL,
                "search": RP_SEARCH_URL,
                "note": "" if reachable else "공시가격 알리미 응답이 느려 조회하지 못했습니다."}
    rows, total = _rp_town_rows(apt, ho, deadline)
    note = ""
    if not rows:
        note = "공시가격 알리미에 이 단지의 호별 가격이 없습니다."
    elif total > len(rows):
        note = f"호실이 많아 앞 {len(rows)}개만 받았습니다(전체 {total}개)."
    return {
        "state": "ok" if rows else "empty_price",
        "apt": {"name": apt["name"], "apt": apt["apt"], "jibun": apt["jibun"],
                "road": apt["road"], "notice": apt["notice"],
                # 알리미 단지 화면(동·호를 고르면 연도별 가격과 산정기초자료 버튼이 나온다).
                "view": (f"{RP_BASE}/m/town/detail.do?apt_code={apt['apt']}"
                         f"&notice_date={apt['notice']}&gubun=town")},
        "rows": rows, "total": total or len(rows), "note": note,
        "link": RP_MAIN_URL, "search": RP_SEARCH_URL,
    }


def _expos_gb(row):
    """전유공용면적 행의 전유/공용 구분 이름. 코드값만 와도 받아 준다."""
    nm = str((row or {}).get("exposPubuseGbCdNm") or "").strip()
    if nm:
        return nm
    cd = str((row or {}).get("exposPubuseGbCd") or "").strip()
    return {"1": "전유", "2": "공용"}.get(cd, "")


def _expos_key(dong, ho):
    """호실 묶음 키 — 띄어쓰기와 끝의 '호' 표기 차이만 맞춘다('503' = '503호')."""
    d = re.sub(r"\s+", "", str(dong or ""))
    h = re.sub(r"\s+", "", str(ho or ""))
    if h.endswith("호") and len(h) > 1:
        h = h[:-1]
    return (d, h)


def _expos_floor(row):
    """층 표기 — flrNoNm이 비어 있으면 flrNo 숫자로 '12층'·'지1층'을 만든다."""
    nm = str((row or {}).get("flrNoNm") or "").strip()
    if nm:
        return nm
    raw = (row or {}).get("flrNo")
    try:
        n = int(str(raw).strip())
    except (TypeError, ValueError):
        return str(raw or "").strip()
    if n < 0:
        return f"지{abs(n)}층"
    return f"{n}층" if n else ""


def _expos_units(expos_items, area_items, cap=EXPOS_UNIT_CAP):
    """전유부(getBrExposInfo)·전유공용면적(getBrExposPubuseAreaInfo) → 호실별 정리.

    같은 동·호의 행을 하나로 묶어 전유면적 + 공용면적 = 합계를 낸다. 면적은 ㎡ 숫자만
    담고 평 환산은 화면·PDF에서 한다. 전유부 자료가 아예 없으면(일반건축물 등)
    빈 목록을 돌려준다 — 오류가 아니다.
    """
    units, order = {}, []

    def slot(dong, ho):
        k = _expos_key(dong, ho)
        u = units.get(k)
        if u is None:
            u = {"dong": str(dong or "").strip(), "ho": str(ho or "").strip(),
                 "floor": "", "use": "", "etc": "", "strct": "",
                 "exclu": 0.0, "pubuse": 0.0, "areaRows": 0}
            units[k] = u
            order.append(k)
        return u

    for it in expos_items or []:
        if not isinstance(it, dict):
            continue
        if not (str(it.get("dongNm") or "").strip() or str(it.get("hoNm") or "").strip()):
            continue  # 동·호가 모두 빈 행은 호실이 아니다
        u = slot(it.get("dongNm"), it.get("hoNm"))
        u["floor"] = u["floor"] or _expos_floor(it)
        u["use"] = u["use"] or str(it.get("mainPurpsCdNm") or "").strip()
        u["etc"] = u["etc"] or str(it.get("etcPurps") or "").strip()
        u["strct"] = u["strct"] or str(it.get("strctCdNm") or "").strip()

    for it in area_items or []:
        if not isinstance(it, dict):
            continue
        if not (str(it.get("dongNm") or "").strip() or str(it.get("hoNm") or "").strip()):
            continue
        u = slot(it.get("dongNm"), it.get("hoNm"))
        area = _pdf_num(it.get("area"))
        u["floor"] = u["floor"] or _expos_floor(it)
        u["use"] = u["use"] or str(it.get("mainPurpsCdNm") or "").strip()
        u["etc"] = u["etc"] or str(it.get("etcPurps") or "").strip()
        u["strct"] = u["strct"] or str(it.get("strctCdNm") or "").strip()
        if area <= 0:
            continue
        # 이름이 비어 있으면 전유로 본다(전유공용면적은 전유·공용 두 갈래뿐이다).
        if "공용" in _expos_gb(it):
            u["pubuse"] += area
        else:
            u["exclu"] += area
        u["areaRows"] += 1

    def sort_key(u):
        return (u["dong"], _pdf_num(re.sub(r"[^0-9.\-]", "", u["ho"])), u["ho"], u["floor"])

    out = [units[k] for k in order]
    out.sort(key=sort_key)
    for u in out:
        u["exclu"] = round(u["exclu"], 2)
        u["pubuse"] = round(u["pubuse"], 2)
        u["total"] = round(u["exclu"] + u["pubuse"], 2)

    return {
        "units": out[:cap],
        "count": len(out),
        "areaRows": sum(u["areaRows"] for u in out),
        "truncated": len(out) > cap,
        "total": 0,
        "partial": False,
    }


def _expos_filter_units(units, query):
    """전유부 목록에서 '203호'·'A동' 같은 검색어로 호실을 고른다.

    꼭 맞는 호가 있으면 그것만, 없으면 이름 일부가 걸리는 호를 돌려준다.
    아무것도 걸리지 않으면 고르지 않은 것으로 보고 전체를 그대로 둔다.
    반환: (호실 목록, 실제로 걸러졌으면 그 검색어, 아니면 "")
    """
    q = re.sub(r"\s+", "", str(query or "")).lower()
    if not q or not units:
        return list(units or []), ""
    qh = q[:-1] if q.endswith("호") else q
    exact, loose = [], []
    for u in units:
        ho = re.sub(r"\s+", "", str(u.get("ho") or "")).lower()
        dong = re.sub(r"\s+", "", str(u.get("dong") or "")).lower()
        h = ho[:-1] if ho.endswith("호") else ho
        if q in (ho, dong + ho) or q == dong or (qh and qh == h):
            exact.append(u)
        elif q in dong + ho:
            loose.append(u)
    hits = exact or loose
    if not hits:
        return list(units or []), ""  # 걸리는 호가 없으면 빈 문서 대신 전체를 둔다
    return hits, q


def _fetch_pages(url, bp, rows, max_pages, stop_at, first_budget, page_budget, try_once=False):
    """같은 조회를 totalCount까지 보고 장을 이어 받는다(시한 안에서).

    반환: (items, totalCount, resultCode, resultMsg)
    첫 장이 응답 지연으로 비면 남은 시간 안에서 한 번 더 보낸다(try_once=True).
    """
    out, total, code, msg = [], 0, None, ""
    attempts = 2 if try_once else 1
    for page in range(1, max_pages + 1):
        budget = min(first_budget if page == 1 else page_budget, stop_at - time.time())
        if budget < 0.8:
            break
        while True:
            c, m, items, n = _call_page(
                url, dict(bp, numOfRows=str(rows), pageNo=str(page)), budget)
            attempts -= 1
            if str(c) in ("00", "000") or attempts <= 0:
                break
            left = min(budget, stop_at - time.time())
            if left < 1.0:
                break
            budget = left
        if str(c) not in ("00", "000"):
            if code is None:
                code, msg = c, m
            break
        if code is None:
            code, msg = c, ""
        if page == 1:
            total = n
        out.extend(items)
        if not items or (total and len(out) >= total):
            break
        if time.time() > stop_at:
            break
    return out, total, code, msg


def _fetch_expos(bp, key, deadline):
    """전유부·전유공용면적을 조회해 호실별로 정리한다.

    집합건물이 아니면 두 조회 모두 비어 오는데, 그때는 오류가 아니라 빈 목록이다.
    호실이 많은 건물은 totalCount를 보고 다음 장을 이어 받되, 스스로 시한을 잡는다.
    전유 27.47·공용 8.16 같은 면적은 전유공용면적 조회에서만 오므로 그 조회를
    먼저 보내고 첫 장에 시간을 넉넉히 준다(12세대 다세대는 한 장에 다 들어온다).
    반환: (resultCode, resultMsg, {"units": [...], "count": n, ...})
    """
    started = time.time()
    stop_at = min(started + 9.5, deadline - 0.5)

    # 호실 목록과 면적은 서로 독립이라 두 조회를 동시에 보낸다(대단지는 한 조회가 3~4초).
    def page(url, params, rows, pages, first, later):
        return _fetch_pages(url, params, rows, pages, stop_at, first, later,
                            try_once=True)

    inner = ThreadPoolExecutor(max_workers=2)
    f_area = inner.submit(page, f"{BRS_BASE}/getBrExposPubuseAreaInfo", bp,
                          EXPOS_AREA_PAGE_ROWS, EXPOS_AREA_MAX_PAGES, 7.0, 2.5)
    f_expos = inner.submit(page, f"{BRS_BASE}/getBrExposInfo", bp, 200,
                           EXPOS_MAX_PAGES, 7.0, 2.5)
    expos, expos_total, e_code, e_msg = f_expos.result()
    area, area_total, a_code, a_msg = f_area.result()
    inner.shutdown(wait=False)

    ok_e = str(e_code) in ("00", "000")
    ok_a = str(a_code) in ("00", "000")
    if ok_e or ok_a:
        code, msg = "00", ""
    else:
        code, msg = e_code or a_code, e_msg or a_msg

    payload = _expos_units(expos, area)
    payload["total"] = expos_total or payload["count"]
    # 호실이 아주 많은 건물(대단지 아파트 등)은 일부만 받는다. 그 사실을 화면에 적는다.
    payload["partial"] = bool(expos_total and expos_total > payload["count"])
    payload["areaPartial"] = bool(area_total and area_total > len(area))
    if str(code) in ("00", "000"):
        code, msg = "00", ""
        payload["error"] = ""
        payload["state"] = "ok" if payload["units"] else "empty"
    else:
        payload["error"] = msg or "전유부를 조회하지 못했습니다."
        # 일부만 받았으면 받은 만큼은 쓴다(면적이 빈 호는 화면에서 따로 안내한다).
        payload["state"] = "partial" if payload["units"] else "slow"
    return code, msg, payload


def _build_building_pdf(address, jibun, road, title, floors, issued_at="", expos=None):
    """건축물대장 표제부·층별개요·전유부를 손님에게 보낼 PDF로 만든다."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import (KeepTogether, Paragraph, SimpleDocTemplate,
                                    Spacer, Table, TableStyle)

    font = _pdf_font()
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf, pagesize=A4,
        leftMargin=13 * mm, rightMargin=13 * mm,
        topMargin=13 * mm, bottomMargin=15 * mm,
        title="건축물대장 표제부", author="리더스부동산 · 행정사",
    )
    ink = colors.HexColor("#111827")
    muted = colors.HexColor("#4b5563")
    teal = colors.HexColor("#0f766e")
    tint = colors.HexColor("#f1f5f9")
    grid = colors.HexColor("#d1d5db")
    w = A4[0] - 26 * mm

    st_shop = ParagraphStyle("b_shop", fontName=font, fontSize=13.5, textColor=teal, leading=17)
    st_brand = ParagraphStyle("b_brand", fontName=font, fontSize=8.8, textColor=muted, leading=12)
    st_contact = ParagraphStyle("b_contact", fontName=font, fontSize=9.2, textColor=ink, leading=13)
    st_title = ParagraphStyle("b_title", fontName=font, fontSize=17, textColor=ink, leading=22, spaceBefore=7)
    st_addr = ParagraphStyle("b_addr", fontName=font, fontSize=11.5, textColor=ink, leading=16,
                             wordWrap="CJK", spaceBefore=2)
    st_meta = ParagraphStyle("b_meta", fontName=font, fontSize=9, textColor=muted, leading=13, wordWrap="CJK")
    st_sec = ParagraphStyle("b_sec", fontName=font, fontSize=11.5, textColor=teal, leading=15)
    st_lab = ParagraphStyle("b_lab", fontName=font, fontSize=8.8, textColor=muted, leading=12, wordWrap="CJK")
    st_val = ParagraphStyle("b_val", fontName=font, fontSize=9.2, textColor=ink, leading=12.5, wordWrap="CJK")
    st_th = ParagraphStyle("b_th", fontName=font, fontSize=9, textColor=muted, leading=12)
    st_td = ParagraphStyle("b_td", fontName=font, fontSize=9.2, textColor=ink, leading=12.5, wordWrap="CJK")
    st_foot = ParagraphStyle("b_foot", fontName=font, fontSize=8.3, textColor=muted, leading=12,
                             alignment=1, spaceBefore=6)

    story = [
        Paragraph("리더스부동산 · 행정사", st_shop),
        Paragraph("리더스공인중개사사무소 · 송파구 상가·사무실·건물 · 행정사", st_brand),
        Spacer(1, 2.5 * mm),
    ]

    contact_tbl = Table(
        [[Paragraph(
            "<link href='tel:01089131255' color='#0f766e'><b>☎ 리더스부동산 연결 · 010-8913-1255</b></link>"
            "<font color='#9ca3af'>&#160;&#160;|&#160;&#160;</font>"
            "<font color='#4b5563'>사무실 </font>"
            "<link href='tel:024237797' color='#0f766e'><b>02-423-7797</b></link>",
            st_contact)]],
        colWidths=[w],
    )
    contact_tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f8fafc")),
        ("BOX", (0, 0), (-1, -1), 0.9, teal),
        ("LEFTPADDING", (0, 0), (-1, -1), 9),
        ("RIGHTPADDING", (0, 0), (-1, -1), 9),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]))
    story.append(contact_tbl)

    expos_units = [u for u in ((expos or {}).get("units") or []) if isinstance(u, dict)]

    story.append(Paragraph("건축물대장 · 표제부" + (" · 전유부" if expos_units else ""), st_title))
    if address:
        story.append(Paragraph(html_escape(address), st_addr))
    meta = []
    if jibun:
        meta.append(f"지번 {html_escape(jibun)}")
    if road and road != address:
        meta.append(f"도로명 {html_escape(road)}")
    meta.append(f"발급일시 {html_escape(issued_at or datetime.now(KST).strftime('%Y-%m-%d %H:%M'))}")
    story.append(Paragraph(" · ".join(meta), st_meta))
    story.append(Spacer(1, 4 * mm))

    def section(label):
        t = Table([[Paragraph(html_escape(label), st_sec)]], colWidths=[w])
        t.setStyle(TableStyle([
            ("LINEBELOW", (0, 0), (-1, -1), 1.2, teal),
            ("LEFTPADDING", (0, 0), (-1, -1), 0),
            ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ("TOPPADDING", (0, 0), (-1, -1), 8),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ]))
        return t

    rows = _building_title_rows(title)
    if rows:
        # 4열(항목·값 두 쌍) 표. 항목이 홀수면 마지막 칸을 비워 둔다.
        pairs = []
        for i in range(0, len(rows), 2):
            left = rows[i]
            right = rows[i + 1] if i + 1 < len(rows) else ["", ""]
            pairs.append([
                Paragraph(html_escape(left[0]), st_lab), Paragraph(html_escape(left[1]), st_val),
                Paragraph(html_escape(right[0]), st_lab), Paragraph(html_escape(right[1]), st_val),
            ])
        tbl = Table(pairs, colWidths=[w * 0.18, w * 0.32, w * 0.18, w * 0.32], repeatRows=0)
        style = [
            ("GRID", (0, 0), (-1, -1), 0.4, grid),
            ("BOX", (0, 0), (-1, -1), 0.9, ink),
            ("BACKGROUND", (0, 0), (0, -1), tint),
            ("BACKGROUND", (2, 0), (2, -1), tint),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LEFTPADDING", (0, 0), (-1, -1), 5),
            ("RIGHTPADDING", (0, 0), (-1, -1), 5),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ]
        tbl.setStyle(TableStyle(style))
        story.append(KeepTogether([section("표제부"), Spacer(1, 1.5 * mm), tbl]))
    else:
        story.append(section("표제부"))
        story.append(Paragraph("표제부 자료가 없습니다.", st_meta))

    if floors:
        floors = sorted(floors, key=_floor_order)
        head = [Paragraph(html_escape(x), st_th) for x in ("구분", "층", "주용도", "면적")]
        body = [head]
        for f in floors[:60]:
            body.append([
                Paragraph(html_escape(f.get("gb") or ""), st_td),
                Paragraph(html_escape(f.get("floor") or ""), st_td),
                Paragraph(html_escape(f.get("use") or ""), st_td),
                Paragraph(html_escape(_pdf_value(f.get("area"), "area")), st_td),
            ])
        ftbl = Table(body, colWidths=[w * 0.16, w * 0.14, w * 0.40, w * 0.30], repeatRows=1)
        ftbl.setStyle(TableStyle([
            ("GRID", (0, 0), (-1, -1), 0.4, grid),
            ("BOX", (0, 0), (-1, -1), 0.9, ink),
            ("BACKGROUND", (0, 0), (-1, 0), tint),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LEFTPADDING", (0, 0), (-1, -1), 5),
            ("RIGHTPADDING", (0, 0), (-1, -1), 5),
            ("TOPPADDING", (0, 0), (-1, -1), 3.5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
        ]))
        story.append(Spacer(1, 3 * mm))
        head_flow = [section(f"층별 개요 · {len(floors)}개 층"), Spacer(1, 1.5 * mm)]
        if len(body) <= 22:
            # 짧은 표는 제목과 같이 두어 쪽 아래에 제목만 남지 않게 한다.
            story.append(KeepTogether(head_flow + [ftbl]))
        else:
            story += head_flow
            story.append(ftbl)

    if expos_units:
        # 전유면적·공용면적은 ㎡와 평을 두 줄로 적는다(표 폭을 지키면서 둘 다 보이게).
        def area_cell(v):
            n = _pdf_num(v)
            if not n:
                return Paragraph("-", st_td)
            return Paragraph(f"{n:,.1f}m²<br/><font color='#4b5563'>{n / PYEONG:,.1f}평</font>", st_td)

        # 머리글은 두 줄짜리라 <br/>를 그대로 쓴다(아래 값들은 html_escape 한다).
        head = [Paragraph(x, st_th) for x in
                ("동·호", "층", "용도", "전유면적<br/>(m²/평)", "공용면적<br/>(m²/평)", "합계<br/>(m²/평)")]
        body = [head]
        sum_e = sum_p = 0.0
        for u in expos_units[:EXPOS_UNIT_CAP]:
            name = " ".join(x for x in (u.get("dong") or "", u.get("ho") or "") if x).strip() or "-"
            use = u.get("use") or ""
            if u.get("etc"):
                use = f"{use} ({u['etc']})" if use else u["etc"]
            e, p = _pdf_num(u.get("exclu")), _pdf_num(u.get("pubuse"))
            sum_e += e
            sum_p += p
            body.append([
                Paragraph(html_escape(name), st_td),
                Paragraph(html_escape(u.get("floor") or ""), st_td),
                Paragraph(html_escape(use), st_td),
                area_cell(e), area_cell(p), area_cell(e + p),
            ])
        if len(expos_units) > 1:
            total_p = ParagraphStyle("b_total", parent=st_td, fontName=font)
            body.append([
                Paragraph(f"합계 · {len(expos_units)}개 호실", total_p),
                Paragraph("", total_p), Paragraph("", total_p),
                area_cell(sum_e), area_cell(sum_p), area_cell(sum_e + sum_p),
            ])
        etbl = Table(body, colWidths=[w * 0.20, w * 0.09, w * 0.23, w * 0.16, w * 0.16, w * 0.16],
                     repeatRows=1)
        e_style = [
            ("GRID", (0, 0), (-1, -1), 0.4, grid),
            ("BOX", (0, 0), (-1, -1), 0.9, ink),
            ("BACKGROUND", (0, 0), (-1, 0), tint),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("ALIGN", (3, 0), (-1, -1), "RIGHT"),
            ("LEFTPADDING", (0, 0), (-1, -1), 4),
            ("RIGHTPADDING", (0, 0), (-1, -1), 4),
            ("TOPPADDING", (0, 0), (-1, -1), 3),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ]
        if len(expos_units) > 1:
            e_style.append(("BACKGROUND", (0, -1), (-1, -1), tint))
        etbl.setStyle(TableStyle(e_style))
        label = f"전유부 · {len(expos_units)}개 호실"
        if (expos or {}).get("filter"):
            label += f" · '{expos['filter']}'"
        story.append(Spacer(1, 3 * mm))
        if len(body) <= 12:
            # 짧은 표는 제목과 함께 두어 쪽 아래에 제목만 남지 않게 한다.
            story.append(KeepTogether([section(label), Spacer(1, 1.5 * mm), etbl]))
        else:
            story += [section(label), etbl]

    story.append(Paragraph(
        "※ 본 자료는 건축물대장 조회 요약본이며, 공적 증명서 발급은 정부24·세움터를 이용해 주세요.",
        st_foot))
    story.append(Paragraph(
        "리더스공인중개사사무소 · 문의 시 위 주소를 말씀해 주세요<br/>"
        "<link href='tel:01089131255' color='#0f766e'>휴대폰 010-8913-1255</link>"
        " · <link href='tel:024237797' color='#0f766e'>사무실 02-423-7797</link>",
        st_foot))

    def _page_foot(canv, _doc):
        canv.saveState()
        canv.setFont(font, 7.5)
        canv.setFillColor(muted)
        canv.drawString(13 * mm, 8 * mm, "리더스부동산 · 행정사 · 010-8913-1255 · 02-423-7797")
        canv.drawRightString(A4[0] - 13 * mm, 8 * mm, f"{canv.getPageNumber()}쪽")
        canv.restoreState()

    doc.build(story, onFirstPage=_page_foot, onLaterPages=_page_foot)
    return buf.getvalue()


@app.post("/api/building/pdf")
def building_pdf():
    """공적장부에서 조회한 건축물대장 표제부·층별개요를 손님에게 보낼 PDF로 만든다.

    화면(BEFORE_REQUEST `_guard`)이 /api/*를 로그인 전용으로 막고, 여기서도 한 번 더
    확인해 401 JSON으로 답한다.
    """
    init_db()
    if not is_admin():
        return jsonify(ok=False, error="로그인이 필요합니다."), 401

    d = request.get_json(silent=True) or {}
    p = _building_request(d)
    if not _building_title_rows(p["title"]) and not p["floors"] and not p["expos"]["units"]:
        return jsonify(ok=False, error="표제부·층별개요·전유부 자료가 없습니다. 주소를 먼저 조회해 주세요."), 400

    issued = datetime.now(KST).strftime("%Y-%m-%d %H:%M")

    try:
        pdf_bytes = _build_building_pdf(p["address"], p["jibun"], p["road_address"],
                                        p["title"], p["floors"], issued, p["expos"])
    except Exception as e:  # noqa: BLE001 — PDF 라이브러리 오류를 500 JSON으로 돌려준다
        app.logger.exception("building pdf failed")
        return jsonify(ok=False, error=f"PDF를 만들지 못했습니다. ({type(e).__name__})"), 500

    fname = _building_file_name(p["dong"], p["jibun"], p["title"], p["address"])
    disp = ("attachment; filename=\"building.pdf\"; "
            f"filename*=UTF-8''{urllib.parse.quote(fname)}")
    return Response(pdf_bytes, mimetype="application/pdf",
                    headers={"Content-Disposition": disp, "Cache-Control": "no-store"})


# ---------------------------------------------------------------- 건축물대장 손님 공유

# 손님 링크 ID에 쓰는 글자(0·o·1·l 처럼 헷갈리는 글자는 뺏다).
BID_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"


def _new_bid():
    """손님 링크용 8자리 ID. 이미 쓰는 ID면 다시 뽑는다."""
    for _ in range(8):
        bid = "".join(secrets.choice(BID_ALPHABET) for _ in range(8))
        if not q("SELECT 1 AS y FROM building_shares WHERE id=?", (bid,)):
            return bid
    return "".join(secrets.choice(BID_ALPHABET) for _ in range(8))


def _building_request(d):
    """요청 JSON → 저장·PDF에 쓰는 건축물대장 자료(주소·표제부·층별개요·전유부)."""
    b = d.get("building") if isinstance(d.get("building"), dict) else {}
    raw_title = b.get("title") if isinstance(b.get("title"), dict) else {}
    raw_floors = b.get("floors") if isinstance(b.get("floors"), list) else []
    raw_expos = b.get("expos") if isinstance(b.get("expos"), dict) else {}
    raw_units = raw_expos.get("units") if isinstance(raw_expos.get("units"), list) else []

    title = {str(k): clean(v, 200) for k, v in raw_title.items()
             if isinstance(v, (str, int, float)) and not isinstance(v, bool)}
    floors = []
    for it in raw_floors[:80]:
        if not isinstance(it, dict):
            continue
        floors.append({
            "gb": clean(it.get("gb"), 20),
            "floor": clean(it.get("floor"), 20),
            "use": clean(it.get("use"), 60),
            "area": clean(it.get("area"), 40),
        })

    units = []
    for it in raw_units[:EXPOS_UNIT_CAP]:
        if not isinstance(it, dict):
            continue
        u = {
            "dong": clean(it.get("dong"), 30),
            "ho": clean(it.get("ho"), 30),
            "floor": clean(it.get("floor"), 20),
            "use": clean(it.get("use"), 60),
            "etc": clean(it.get("etc"), 80),
            "strct": clean(it.get("strct"), 60),
            "exclu": clean(it.get("exclu"), 20),
            "pubuse": clean(it.get("pubuse"), 20),
            "total": clean(it.get("total"), 20),
        }
        if not (u["dong"] or u["ho"] or u["exclu"] or u["pubuse"]):
            continue
        units.append(u)

    # 호실을 골랐으면 그 호만 담는다(없는 호를 적었으면 전체를 그대로 둔다).
    want = clean(d.get("expos_filter") or raw_expos.get("filter"), 30)
    units, picked = _expos_filter_units(units, want)

    # 문서 첫머리 주소는 대장에 적힌 대지위치를 쓴다(지오코더가 돌려준 긴 주소 대신).
    address = (clean(title.get("platPlc"), 160) or clean(d.get("address"), 160)
               or clean(title.get("newPlatPlc"), 160))
    return {
        "address": address,
        "jibun": clean(d.get("jibun"), 40),
        "dong": clean(d.get("dong"), 20),
        "road_address": clean(d.get("road_address"), 160) or clean(title.get("newPlatPlc"), 160),
        "title": title,
        "floors": floors,
        "expos": {"units": units, "filter": picked},
    }


def _building_file_name(dong, jibun, title, address):
    """내려받는 파일 이름: 건축물대장_{동}{번지}.pdf."""
    base = f"{dong}{jibun}" if (dong and jibun) else (
        (title or {}).get("bldNm") or (title or {}).get("platPlc") or address or "건축물대장")
    base = re.sub(r"[\\/:*?\"<>|]+", "_", str(base))
    base = re.sub(r"\s+", "", base)[:60] or "건축물대장"
    return f"건축물대장_{base}.pdf"


def _get_building_share(bid):
    """건축물대장 공유 자료 1건(없으면 None).

    is_active(끔/켬) 칸이 아직 없는 표에서는 예전처럼 세 칸만 읽고 '켜짐'으로 본다.
    """
    bid = clean(bid, 16)
    if not bid:
        return None
    try:
        rows = q(f"SELECT {', '.join(BUILDING_SHARE_COLS)} FROM building_shares WHERE id=?", (bid,))
    except Exception:
        app.logger.exception("building_shares 조회 실패 — 예전 칸만으로 다시 읽습니다")
        rows = q("SELECT id, payload, created_at FROM building_shares WHERE id=?", (bid,))
    if not rows:
        return None
    r = rows[0]
    try:
        payload = json.loads(r["payload"])
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    payload["id"] = r["id"]
    payload["created_at"] = r["created_at"] or ""
    payload["is_active"] = r.get("is_active")
    return payload


def _building_active(p):
    """건축물대장 공유 링크가 켜져 있는가(칸이 없는 옛 자료는 켜짐)."""
    return _flag_on((p or {}).get("is_active") if isinstance(p, dict) else None, True)


def _building_share_label(payload):
    """공유 링크 관리 목록에 보일 건축물대장 한 줄 — 건물명 · 대지위치, 호실·층 수."""
    payload = payload if isinstance(payload, dict) else {}
    b = payload.get("building") if isinstance(payload.get("building"), dict) else {}
    title = b.get("title") if isinstance(b.get("title"), dict) else {}
    name = str(title.get("bldNm") or "").strip()
    addr = (str(payload.get("address") or "").strip()
            or str(title.get("platPlc") or "").strip())
    label = f"{name} · {addr}" if (name and addr) else (name or addr or "건축물대장")
    expos = b.get("expos") if isinstance(b.get("expos"), dict) else {}
    units = expos.get("units") if isinstance(expos.get("units"), list) else []
    floors = b.get("floors") if isinstance(b.get("floors"), list) else []
    return label, addr, len(units), len(floors)


@app.post("/api/building/shares")
def create_building_share():
    """표제부·층별개요를 손님이 열 수 있는 링크로 저장한다(로그인 전용)."""
    init_db()
    if not is_admin():
        return jsonify(ok=False, error="로그인이 필요합니다."), 401

    d = request.get_json(silent=True) or {}
    p = _building_request(d)
    if not _building_title_rows(p["title"]) and not p["floors"] and not p["expos"]["units"]:
        return jsonify(ok=False, error="공유할 표제부·층별개요·전유부 자료가 없습니다. 주소를 먼저 조회해 주세요."), 400

    bid = _new_bid()
    x(
        "INSERT INTO building_shares(id, payload, created_at) VALUES(?,?,?)",
        (bid, json.dumps({
            "address": p["address"], "jibun": p["jibun"], "dong": p["dong"],
            "road_address": p["road_address"],
            "building": {"title": p["title"], "floors": p["floors"], "expos": p["expos"]},
        }, ensure_ascii=False), now_iso()),
    )
    base = request.host_url.rstrip("/")
    return jsonify(ok=True, id=bid, url=f"{base}/b/{bid}", pdf_url=f"{base}/b/{bid}.pdf")


def _expos_view_units(expos):
    """전유부 → 손님 페이지에 그릴 호실 줄. 면적은 ㎡와 평을 따로 담는다."""
    out = []
    for u in ((expos or {}).get("units") or []):
        if not isinstance(u, dict):
            continue

        def txt(key):
            n = _pdf_num(u.get(key))
            return (f"{n:,.1f}", f"{n / PYEONG:,.1f}") if n else ("", "")

        e, ep = txt("exclu")
        p, pp = txt("pubuse")
        t, tp = txt("total")
        use = u.get("use") or ""
        if u.get("etc"):
            use = f"{use} ({u['etc']})" if use else u["etc"]
        out.append({
            "name": " ".join(x for x in (u.get("dong") or "", u.get("ho") or "") if x).strip() or "-",
            "floor": u.get("floor") or "",
            "use": use,
            "exclu": e, "exclu_py": ep,
            "pubuse": p, "pubuse_py": pp,
            "total": t, "total_py": tp,
        })
    return out


def _expos_sums(view_units):
    """손님 페이지 전유부의 합계 줄(전유/공용/합계의 ㎡와 평)."""
    e = sum(_pdf_num(u.get("exclu")) for u in view_units)
    p = sum(_pdf_num(u.get("pubuse")) for u in view_units)
    return {
        "exclu": f"{e:,.1f}" if e else "", "exclu_py": f"{e / PYEONG:,.1f}" if e else "",
        "pubuse": f"{p:,.1f}" if p else "", "pubuse_py": f"{p / PYEONG:,.1f}" if p else "",
        "total": f"{e + p:,.1f}" if (e or p) else "",
        "total_py": f"{(e + p) / PYEONG:,.1f}" if (e or p) else "",
    }


@app.post("/api/building/expos/unit")
def building_expos_unit():
    """한 호실의 전유·공용면적만 다시 받는다.

    호실이 수백 개인 건물은 전유공용면적을 다 받을 수 없어 화면에 일부 호실의 면적이
    비어 있다. 손님에게 보낼 호를 골랐을 때 그 호만 hoNm으로 다시 조회해 채운다.
    (전유부 조회는 hoNm을 걸러 주지 않지만 전유공용면적 조회는 걸러 준다.)
    """
    init_db()
    if not is_admin():
        return jsonify(ok=False, error="로그인이 필요합니다."), 401

    key = current_datakey()
    if not key:
        return jsonify(ok=False, error="인증키가 연결되지 않았습니다."), 400

    d = request.get_json(silent=True) or {}
    dong = clean(d.get("dong"), 30)
    jibun = clean(d.get("jibun"), 20)
    bun, ji = "", "0000"
    m = re.match(r"(\d+)(?:\s*-\s*(\d+))?", jibun)
    if dong in DONG_CD and m:
        bun = m.group(1).zfill(4)
        ji = (m.group(2) or "0").zfill(4)
    else:
        d2, b2, j2 = parse_bjdong(clean(d.get("address"), 160))
        dong, bun, ji = d2, b2, j2
    if dong not in DONG_CD or not bun:
        return jsonify(ok=False, error="주소의 동·번지를 알 수 없습니다."), 400

    ho = clean(d.get("hoNm"), 30)
    if not ho:
        return jsonify(ok=False, error="호수를 알려 주세요."), 400

    bp = {"serviceKey": key, "sigunguCd": SIGUNGU_CD, "bjdongCd": DONG_CD[dong],
          "platGbCd": "0", "bun": bun, "ji": ji, "_type": "json"}
    dong_nm = clean(d.get("dongNm"), 30)
    if dong_nm:
        bp["dongNm"] = dong_nm

    unit, last_code, last_msg = None, None, ""
    want_key = _expos_key("", ho)
    started = time.time()
    stop_at = started + 12.0
    base = {k: v for k, v in bp.items() if k != "dongNm"}

    def pick(rows):
        return [u for u in _expos_units([], rows)["units"]
                if _expos_key("", u["ho"]) == want_key]

    # 1) 건물 전체 면적을 받아 그 호를 찾는다. 한 장에 넉넉히 잡으면 12세대 다세대는
    #    24행이라 한 번에 다 들어온다(좁은 hoNm 질의는 대장이 오히려 느릴 때가 있다).
    area, _area_total, code, msg = _fetch_pages(
        f"{BRS_BASE}/getBrExposPubuseAreaInfo", base, 200, 3,
        min(stop_at, time.time() + 9.0), 7.5, 2.5, try_once=True)
    last_code, last_msg = code, msg
    hit = pick(area)
    if hit:
        unit = hit[0]

    # 2) 그 안에 없으면(호실이 아주 많은 건물) 호 표기 '203'/'203호'와 동명을 바꿔 가며
    #    좁혀 다시 받는다.
    if not unit and time.time() < stop_at - 2.5:
        for want in (ho, re.sub(r"\s*호$", "", ho)):
            for dn in ((dong_nm, "") if dong_nm else ("",)):
                if not want or time.time() > stop_at - 2.0:
                    continue
                params = dict(base, hoNm=want)
                if dn:
                    params["dongNm"] = dn
                area, _t, code, msg = _fetch_pages(
                    f"{BRS_BASE}/getBrExposPubuseAreaInfo", params, 100, 2,
                    min(stop_at, time.time() + 6.0), 5.0, 2.0)
                last_code, last_msg = code, msg
                hit = pick(area)
                if hit:
                    unit = hit[0]
                    break
            if unit:
                break

    if not unit:
        # 대장이 응답하지 않은 것과 '그 호가 없음'을 구분해 알린다.
        if str(last_code) not in ("00", "000"):
            return jsonify(ok=False,
                           error="대장 응답이 느려 이 호실 면적을 받지 못했습니다. 잠시 뒤 다시 시도해 주세요."), 502
        return jsonify(ok=False,
                       error="대장에서 이 호실의 전유·공용면적을 찾지 못했습니다."), 404
    return jsonify(ok=True, unit=unit)


@app.post("/api/building/townprice")
def building_town_price():
    """부동산공시가격알리미(realtyprice.kr)로 공동주택 공시가격을 받는다.

    인증키가 필요 없는 공개 자료라 data.go.kr 키와 상관없이 조회한다. 집합건물이면
    동·호와 금년/전년 가격을, 일반건축물이면 state='none'을 돌려준다(오류가 아니다).
    """
    init_db()
    if not is_admin():
        return jsonify(ok=False, error="로그인이 필요합니다."), 401

    d = request.get_json(silent=True) or {}
    dong = clean(d.get("dong"), 30)
    jibun = clean(d.get("jibun"), 20)
    bun, ji = "", "0000"
    m = re.match(r"(\d+)(?:\s*-\s*(\d+))?", jibun)
    if dong in DONG_CD and m:
        bun = m.group(1).zfill(4)
        ji = (m.group(2) or "0").zfill(4)
    else:
        d2, b2, j2 = parse_bjdong(clean(d.get("address"), 160))
        dong, bun, ji = d2, b2, j2
    if dong not in DONG_CD or not bun:
        return jsonify(ok=False, error="주소의 동·번지를 알 수 없습니다."), 400

    ho = clean(d.get("hoNm") or d.get("filter"), 30)
    bld = clean(d.get("bldNm"), 60)
    ck = (dong, bun, ji, _expos_key("", ho)[1] if ho else "",
          re.sub(r"\s+", "", bld).lower())
    now = time.time()
    with _rp_lock:
        hit = _rp_price_cache.get(ck)
    if hit and now - hit[0] < 1800:
        out = dict(hit[1])
        out["ok"] = True
        out["cached"] = True
        return jsonify(**out)

    res = town_prices(dong, bun, ji, ho, bld, now + RP_DEADLINE)
    res["ok"] = True
    res["dong"], res["jibun"], res["ho"] = dong, jibun, ho
    if res.get("state") == "ok":
        with _rp_lock:
            _rp_price_cache[ck] = (now, dict(res))
    return jsonify(**res)


@app.get("/b/<bid>")
def view_building_share(bid):
    """손님에게 보낸 건축물대장 표제부·전유부 페이지(로그인 없이 열린다)."""
    init_db()
    p = _get_building_share(bid)
    if not p:
        return render_template("building_share.html", not_found=True, revoked=False, bid="",
                               address="", jibun="", road="", issued="",
                               title_rows=[], floors=[], floor_count=0, pdf_url="",
                               expos_units=[], expos_count=0, expos_filter="",
                               expos_sum={}), 404
    if not _building_active(p):
        # 대표님이 꺼 둔 링크 — 대장·주소·PDF를 한 줄도 보여 주지 않고 안내만 한다.
        return render_template("building_share.html", not_found=False, revoked=True, bid="",
                               address="", jibun="", road="", issued="",
                               title_rows=[], floors=[], floor_count=0, pdf_url="",
                               expos_units=[], expos_count=0, expos_filter="",
                               expos_sum={}), 410

    b = p.get("building") or {}
    title = b.get("title") if isinstance(b.get("title"), dict) else {}
    raw_floors = b.get("floors") if isinstance(b.get("floors"), list) else []

    floors = []
    for f in sorted([x for x in raw_floors if isinstance(x, dict)], key=_floor_order):
        gb = str(f.get("gb") or "")
        fl = str(f.get("floor") or "")
        floors.append({
            "gb": gb,
            "floor": fl + ("" if fl.endswith("층") else "층") if fl else "",
            "use": str(f.get("use") or ""),
            "area": _pdf_value(f.get("area"), "area"),
        })

    view_units = _expos_view_units(b.get("expos"))
    expos_meta = b.get("expos") if isinstance(b.get("expos"), dict) else {}
    return render_template(
        "building_share.html",
        not_found=False,
        bid=p["id"],
        address=p.get("address") or "",
        jibun=p.get("jibun") or "",
        road=p.get("road_address") or "",
        issued=(p.get("created_at") or "").replace("T", " ")[:16],
        title_rows=_building_title_rows(title),
        floors=floors,
        floor_count=len(raw_floors),
        expos_units=view_units,
        expos_count=len(view_units) or int(expos_meta.get("count") or 0),
        expos_filter=expos_meta.get("filter") or "",
        expos_sum=_expos_sums(view_units),
        pdf_url=f"/b/{p['id']}.pdf",
    )


@app.get("/b/<bid>.pdf")
def view_building_share_pdf(bid):
    """손님이 링크에서 바로 내려받는 표제부·전유부 PDF(로그인 없이 열린다)."""
    init_db()
    p = _get_building_share(bid)
    if not p:
        abort(404)
    if not _building_active(p):
        abort(410)
    b = p.get("building") or {}
    title = b.get("title") if isinstance(b.get("title"), dict) else {}
    floors = b.get("floors") if isinstance(b.get("floors"), list) else []
    expos = b.get("expos") if isinstance(b.get("expos"), dict) else {}
    issued = (p.get("created_at") or "").replace("T", " ")[:16]

    try:
        pdf_bytes = _build_building_pdf(p.get("address") or "", p.get("jibun") or "",
                                        p.get("road_address") or "", title, floors, issued, expos)
    except Exception:  # noqa: BLE001 — 손님 화면에는 PDF 오류를 500으로만 알린다
        app.logger.exception("building share pdf failed")
        abort(500)

    fname = _building_file_name(p.get("dong"), p.get("jibun"), title, p.get("address"))
    disp = ("attachment; filename=\"building.pdf\"; "
            f"filename*=UTF-8''{urllib.parse.quote(fname)}")
    return Response(pdf_bytes, mimetype="application/pdf",
                    headers={"Content-Disposition": disp, "Cache-Control": "no-store"})


# ---------------------------------------------------------------- 화면


def initial_payload():
    """첫 화면에 바로 그릴 자료(가볍게)."""
    items = all_listings()
    counts = {s: 0 for s in STATUSES}
    for it in items:
        counts[it["status"]] = counts.get(it["status"], 0) + 1
    key = current_datakey()
    comp = {"date": "", "total": 0}
    cte, cparams, _ = _comp_recent_cte()
    if cte:
        try:
            comp = {"date": "all",
                    "total": q(cte + "SELECT COUNT(*) AS n FROM dedup WHERE rn=1", cparams)[0]["n"]}
        except Exception:
            comp = {"date": "", "total": 0}
    return dict(
        listings=items,
        counts=counts,
        total=len(items),
        statuses=STATUSES,
        types=TYPES,
        trades=TRADES,
        dongs=list(DONG_CD.keys()),
        has_key=bool(key),
        key_hint=("끝자리 " + key[-4:]) if key else "",
        office="리더스부동산",
        comp=comp,
        admin=is_admin(),
        admin_pin_set=bool(ADMIN_PIN),
        data_key_env=bool(DATA_KEY_ENV),
    )


@app.get("/")
def index():
    init_db()
    try:
        initial = initial_payload()
        total = initial["total"]
    except Exception:
        initial, total = None, 0
    return render_template(
        "index.html",
        initial=initial,
        total=total,
        admin=is_admin(),
        admin_pin_set=bool(ADMIN_PIN),
        db_kind=("Postgres" if USE_PG else "SQLite"),
    )


@app.get("/api/load")
def load():
    init_db()
    return jsonify(**initial_payload())


# ---------------------------------------------------------------- 송파아우라


def _aura_realtor_name(row):
    """게시글 한 건에서 올린 부동산(중개업소) 이름을 꺼낸다."""
    if not isinstance(row, dict):
        return ""
    for k in ("r", "realtor", "부동산", "중개업소", "office", "agent"):
        v = clean(row.get(k), 80)
        if v:
            return v
    return ""


def aura_summary_payload(want_rows=None, have_rows=None, updated_at=None, my_rows=None):
    """게시글 목록 → /api/aura/summary 응답(화면이 그대로 그리는 모양).

    게시글 수집이 붙기 전에는 목록이 비어 있어 ready=false(‘연동 전’)로 답한다.
    - want.rows: 구합니다 글 [{date,type,trade,price,py,dong,title,author,realtor,url,ncom,has_detail}]
    - have.rows: 매물있어요 글 [{date,dong,type,trade,price,py,title,author,realtor,url,ncom}]
    - my.rows: 리더스 구합니다(마이페이지 ‘댓글달린내글’ — 우리가 올린 구합니다 글)
               [{..., author, comments:[{a,r,t,x}], ncom, detail}]
    - realtors: 이 기간 글을 올린 부동산 이름 목록(많이 올린 곳부터, 같으면 가나다순)
    - have.by_dong: {동: {유형: 건수, total: 건수}}
    각 행의 부동산은 `r`·`realtor` 두 이름으로 함께 넣어 화면·필터가 둘 다 읽는다.
    type 은 AURA_TYPES 중 하나(원룸·투룸·쓰리룸·포룸·상가·사무실·건물·주택),
    py 는 희망/전용 평수(숫자, 예: 18.1).
    """
    want_rows = [dict(r) for r in (want_rows or []) if isinstance(r, dict)]
    have_rows = [dict(r) for r in (have_rows or []) if isinstance(r, dict)]
    my_rows = [dict(r) for r in (my_rows or []) if isinstance(r, dict)]
    for r in want_rows + have_rows + my_rows:
        name = _aura_realtor_name(r)
        r["r"] = name
        r["realtor"] = name
        # 화면이 `확인필요`로 표시할 빈 칸. 유형·거래·금액·지역·평수 순서.
        r["miss"] = [k for k in ("type", "trade", "price", "dong", "py")
                     if not str(r.get(k) or "").strip()]
        r["ncom"] = int(r.get("ncom") or len(r.get("comments") or []))

    counts = {}
    for r in want_rows + have_rows:
        if r["realtor"]:
            counts[r["realtor"]] = counts.get(r["realtor"], 0) + 1
    realtors = [n for n, _ in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]

    by_dong = {}
    for r in have_rows:
        d = clean(r.get("dong"), 20)
        if not d:
            continue
        cell = by_dong.setdefault(d, {})
        t = clean(r.get("type"), 20)
        if t:
            cell[t] = cell.get(t, 0) + 1
        cell["total"] = cell.get("total", 0) + 1

    return dict(
        ok=True,
        ready=bool(want_rows or have_rows or my_rows),
        updated_at=updated_at,
        source="송파아우라(property2016.cafe24.com)",
        types=["원룸", "투룸", "쓰리룸", "포룸", "상가", "사무실", "건물·주택"],
        trades=["월세", "전세", "매매"],
        py_bands=["~10평", "10~20평", "20~30평", "30평 이상"],
        realtors=realtors,
        want={"rows": want_rows},
        have={"rows": have_rows, "by_dong": by_dong},
        my={"rows": my_rows, "total": len(my_rows),
            "comments": sum(r["ncom"] for r in my_rows)},
    )


@app.get("/api/aura/summary")
def aura_summary():
    """송파아우라(property2016.cafe24.com) 게시판 요약 — DB(aura)에서 읽어 그린다.

    화면(`송파아우라` 탭)은 aura_summary_payload() 모양에 맞춰 그려진다. 게시글이
    하나도 없으면 ready=false 로 답해 화면이 `연동 전` 안내를 보여 준다.
    """
    init_db()
    want, have = _aura_rows("want"), _aura_rows("have")
    my = _aura_rows("my", full=True)
    last = q("SELECT MAX(synced_at) AS s FROM aura")
    updated = (last[0]["s"] if last and last[0]["s"] else "")
    return jsonify(aura_summary_payload(want, have, updated_at=updated, my_rows=my))


AURA_TYPES = ["원룸", "투룸", "쓰리룸", "포룸", "상가", "사무실", "건물·주택"]
AURA_TRADES = ["월세", "전세", "매매"]
AURA_KINDS = ("want", "have", "my")  # want=구합니다, have=매물있어요, my=리더스 구합니다
AURA_DONGS = ["잠실동", "신천동", "풍남동", "송파동", "석촌동", "삼전동", "가라동",
              "문정동", "장지동", "방이동", "오금동", "거여동", "마천동"]
# 유형을 고르지 않고 올린 글도 제목·본문에 확실한 단서가 있을 때만 유형을 읽는다.
# 상가/사무실처럼 업종만 보고 단정할 수 없는 글(예: `[|] 1층 2층 동물병원 구합니다`)은
# 유형을 비워 두고 화면의 `확인필요` 칸에서 모아 본다.



def _aura_type(v, text=""):
    """아우라 카테고리/종류 → 화면 유형(원룸·투룸·쓰리룸·포룸·상가·사무실·건물·주택)."""
    for src in (v, text):
        s = re.sub(r"\s+", "", str(src or ""))
        if not s:
            continue
        if s in AURA_TYPES:
            return s
        if "상가주택" in s or "주상" in s:
            return "건물·주택"
        if "원룸" in s or "1룸" in s:
            return "원룸"
        if "쓰리룸" in s or "3룸" in s:
            return "쓰리룸"
        if "투룸" in s or "2룸" in s:
            return "투룸"
        if "포룸" in s or "방4" in s or "방5" in s or "방6" in s:
            return "포룸"
        if "상가" in s:
            return "상가"
        if "사무실" in s:
            return "사무실"
        if any(k in s for k in ("아파트", "단독", "다가구", "다세대", "벌라", "연립", "빌딩",
                                "오피스텔", "재건축", "재개발", "분양권", "토지", "임야",
                                "공장", "창고", "전원", "놀가", "펜션")):
            return "건물·주택"
    return ""


def _aura_trade(v, text=""):
    """거래유형 → 월세·전세·매매."""
    for src in (v, text):
        s = re.sub(r"\s+", "", str(src or ""))
        if not s:
            continue
        if "매매" in s:
            return "매매"
        if "전세" in s:
            return "전세"
        if "월세" in s or "연세" in s:
            return "월세"
    return ""


def _aura_dong(v):
    """'서울 송파구 잠실동' → '잠실동'. 법정동 13개 이름으로 맞추고, 못 맞추면 적힌 대로 둔다.

    구합니다 글의 희망지역은 '잠,삼석'처럼 동 이름이 아니라 범위로 적히기도 해서,
    법정동으로 맞춰지지 않으면 원문을 그대로 쓴다(지역 칸에 보이게).
    """
    raw = clean(re.sub(r"\s+", " ", str(v or "")).strip(), 20)
    s = re.sub(r"\s+", "", str(v or ""))
    if not s:
        return ""
    if "잠실" in s:
        return "잠실동"
    for d in AURA_DONGS:
        if d in s:
            return d
    for d in AURA_DONGS:
        stem = d[:-1]
        # '송파구'를 '송파동'으로 잘못 읽지 않게, 구·시·군 이름은 동으로 바꾸지 않는다.
        if stem in s and not re.search(stem + r"(구|시|군)", s):
            return d
    return raw


def _aura_py(v, text=""):
    """평수 숫자만 뽑는다. '63㎡ 19평' → 19.0, '10~20%'은 앞 숫자."""
    m = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*평", str(v or ""))
    if m:
        return round(float(m.group(1)), 1)
    m2 = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*㎡", str(v or ""))
    if m2:
        return round(float(m2.group(1)) / PYEONG, 1)
    m = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*(?:~|-)?\s*([0-9]+(?:\.[0-9]+)?)?\s*평", str(text or ""))
    if m:
        return round(float(m.group(1)), 1)
    return None


AURA_COLS = ("kind", "post_no", "posted_at", "title", "content", "type", "trade",
             "price", "py", "dong", "realtor", "phone", "source_url",
             "author", "comments", "detail", "detail_at", "synced_at")
AURA_INSERT = "INSERT INTO aura (%s) VALUES (%s)" % (
    ",".join(AURA_COLS), ",".join(["?"] * len(AURA_COLS)))

# 게시판 이름 → 종류. my = 마이페이지 `댓글달린내글`(우리가 올린 구합니다 글 +
# 달린 댓글)로, `리더스 구합니다` 화면이 이 글들을 보여 준다.
AURA_KIND_ALIASES = {
    "want": "want", "구합니다": "want", "buy": "want", "need": "want",
    "have": "have", "매물있어요": "have", "매물있습니다": "have", "sale": "have",
    "sale_all": "have",
    "my": "my", "mine": "my", "리더스": "my", "리더스구합니다": "my",
    "댓글달린내글": "my", "sale_my": "my",
}
# 화면 종류 → 송파아우라 게시판(bo_table)
AURA_BOARD_OF = {"want": "buy", "have": "sale_all", "my": "buy"}
# 송파아우라 게시판(bo_table) → 화면 종류 (원본 보기 주소에 쓰는 이름)
AURA_BOARD_OF_INV = {"buy": "want", "sale_all": "have", "sale_my": "my"}


def _aura_kind(v):
    return AURA_KIND_ALIASES.get(re.sub(r"\s+", "", str(v or "")).lower(), "")


def aura_open_url(u):
    """송파아우라 글 주소 → 로그인 뒤 그 글로 바로 들어가는 주소.

    로그인하지 않은 브라우저에서 글 주소를 그대로 열면 권한 경고 뒤 로그인 화면으로
    가는데, `login.php?url=글주소` 는 로그인 전이면 로그인 화면을 거쳐 그 글로,
    로그인 상태면 곧바로 그 글로 온다. (리더스 홈 화면 쪽 auraSourceUrl 과 같은 규칙)
    """
    s = str(u or "").strip()
    if not s:
        return ""
    p = urllib.parse.urlsplit(s)
    if p.hostname and p.hostname.lower().endswith("property2016.cafe24.com"):
        inner = p.path or "/"
        if p.query:
            inner += "?" + p.query
        return "%s://%s/bbs/login.php?url=%s" % (
            p.scheme or "https", p.netloc, urllib.parse.quote(inner, safe=""))
    return s


def _aura_comments(v):
    """댓글 목록 → [{a:작성자, r:부동산/전화, t:시각, x:내용}]

    수집기는 댓글을 객체 목록으로 보내거나 `작성자|부동산|시각|내용` 한 줄씩 보낼 수 있다.
    저장·표시에 필요한 네 칸으로 맞춘다(내용이 빈 댓글은 버린다).
    """
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except Exception:
            v = [line for line in v.splitlines() if line.strip()]
    if not isinstance(v, list):
        return []
    out = []
    for c in v[:80]:
        if isinstance(c, str):
            parts = [p.strip() for p in c.split("|")]
            while len(parts) < 4:
                parts.append("")
            c = dict(a=parts[0], r=parts[1], t=parts[2], x="|".join(parts[3:]))
        if not isinstance(c, dict):
            continue
        text = clean(pick(c, "text", "content", "x", "내용", "body"), 1500)
        if not text:
            continue
        out.append(dict(
            a=clean(pick(c, "a", "name", "author", "작성자", "글쓴이"), 40),
            r=clean(pick(c, "r", "realtor", "부동산", "업체", "office"), 80),
            t=clean(pick(c, "t", "date", "time", "시각", "작성일"), 30),
            x=text,
        ))
    return out


def _aura_detail(v):
    """상세 페이지에서 읽은 덧붙임 정보(주소·층·면적·입주·특징·조회수·휴대폰 등)."""
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except Exception:
            return {}
    if not isinstance(v, dict):
        return {}
    out = {}
    for k, val in list(v.items())[:30]:
        key = clean(k, 30)
        if not key:
            continue
        if isinstance(val, list):
            items = [clean(i, 200) for i in val[:20]]
            items = [i for i in items if i]
            if items:
                out[key] = items
        else:
            s = clean(val, 300)
            if s:
                out[key] = s
    return out


def _aura_dump(v):
    """dict/list → DB에 넣을 JSON 글자(비면 빈 문자열)."""
    if not v:
        return ""
    try:
        return json.dumps(v, ensure_ascii=False)
    except Exception:
        return ""


def _aura_load(v, kind):
    """저장해 둔 JSON 글자 → list/dict. 깨졌으면 빈 값."""
    empty = {} if kind is dict else []
    if not v:
        return empty
    try:
        d = json.loads(v)
    except Exception:
        return empty
    return d if isinstance(d, kind) else empty


def _norm_aura(it, now):
    """게시글 한 건 → aura 레코드(dict). kind 는 want·have·my."""
    kind = _aura_kind(pick(it, "kind", "k", "게시판")) or "want"
    no = clean(pick(it, "no", "post_no", "wr_id", "idx", "n", "번호"), 40)
    title = clean(pick(it, "title", "제목", "t"), 200)
    body = clean(pick(it, "text", "content", "내용", "desc", "memo"), 2000)
    if not (no or title):
        return None
    posted = clean(pick(it, "date", "posted_at", "작성일", "d"), 10)
    m = re.search(r"(\d{2})-(\d{2})", posted or "")
    if m and len(posted) <= 5:
        posted = f"{AURA_BASE_YEAR}-{m.group(1)}-{m.group(2)}"
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", posted or ""):
        posted = datetime.now(KST).date().isoformat()
    realtor = clean(pick(it, "realtor", "r", "부동산", "중개업소"), 60)
    phone = clean(pick(it, "phone", "전화", "tel"), 30)
    author = clean(pick(it, "author", "작성자", "글쓴이", "대표자"), 40)
    raw_type = pick(it, "type", "유형", "종류", "카테고리", "ht")
    raw_trade = pick(it, "trade", "거래", "거래유형", "tr")
    price = clean(pick(it, "price", "금액", "가격", "p"), 60)
    py = as_float(pick(it, "py", "평수", "area_py", "평"))
    if not py:
        py = _aura_py(pick(it, "area", "면적", "건물면적", "대지면적", "e"), title + " " + body)
    # 상세 페이지를 열었는가: detail·comments 키를 함께 보내면(비어 있어도) 읽은 것으로 본다.
    opened = any(k in it for k in ("detail", "extra", "comments", "댓글", "detail_at"))
    detail_at = clean(pick(it, "detail_at", "상세수집"), 40) or (now if opened else "")
    return dict(
        kind=kind, post_no=no, posted_at=posted, title=title, content=body,
        type=_aura_type(raw_type, title + " " + body),
        trade=_aura_trade(raw_trade, title + " " + body),
        price=price, py=py,
        dong=_aura_dong(pick(it, "dong", "동", "지역", "소재지")),
        realtor=realtor, phone=phone,
        source_url=clean(pick(it, "url", "source_url", "링크", "u"), 400),
        author=author,
        comments=_aura_dump(_aura_comments(pick(it, "comments", "댓글", "c"))),
        detail=_aura_dump(_aura_detail(pick(it, "detail", "extra", "상세"))),
        detail_at=detail_at,
        synced_at=now,
    )


AURA_BASE_YEAR = "2026"


def _aura_fill(view):
    """비어 있는 유형·거래·평수를 제목·본문 단서로 한 번 더 읽어 채운다.

    게시판에서 유형·거래를 고르지 않고 올린 글은 저장할 때 그 칸이 비어 있다. 제목·본문에
    확실한 단서(예: `투룸 전세 구합니다`, `실평80평이상`)가 있으면 읽어 채우고, 상가·사무실
    처럼 업종만으로 단정할 수 없으면 비워 둔다. 그래도 비어 있는 칸은 화면이 `확인필요`로
    표시하고 `확인필요` 칸에서 모아 본다. 저장된 값은 건드리지 않는다.
    """
    blob = " ".join(str(view.get(k) or "") for k in ("title", "text", "price"))
    if not view.get("type"):
        view["type"] = _aura_type("", blob)
    if not view.get("trade"):
        view["trade"] = _aura_trade("", blob)
    if not view.get("py"):
        view["py"] = _aura_py("", blob)
    return view


def _aura_ncom(comments, detail):
    """댓글 수: 모은 댓글 글 수와, 목록에서 읽어 둔 `댓글수` 중 큰 값.

    남의 글은 댓글 내용이 보이지 않아 목록의 숫자만 있는 경우가 있다.
    """
    try:
        hint = int((detail or {}).get("댓글수") or 0)
    except (TypeError, ValueError):
        hint = 0
    return max(len(comments or []), hint)


def _aura_rows(kind, full=False):
    """aura 테이블에서 한 종류를 최신순으로 읽는다.

    full=True 면 댓글·매물정보까지 함께 준다(리더스 구합니다·원본 보기). 목록용에서는
    댓글 수(ncom)·상세 수집 여부(has_detail)만 준다.
    """
    rows = q(
        "SELECT * FROM aura WHERE kind=? "
        "ORDER BY posted_at DESC, LENGTH(post_no) DESC, post_no DESC",
        (kind,),
    )
    out = []
    for r in rows:
        comments = _aura_load(r.get("comments"), list)
        detail = _aura_load(r.get("detail"), dict)
        # 목록에서 읽은 댓글 수('댓글 [3] 개')를 상세 칸에 담아 오면, 댓글 내용을 모으지 못한
        # 남의 글도 댓글이 있다는 것을 화면에 보여 줄 수 있다.
        view = _aura_fill(dict(
            no=r["post_no"], date=r["posted_at"], type=r["type"], trade=r["trade"],
            price=r["price"], py=r["py"], dong=r["dong"], title=r["title"],
            text=r["content"], realtor=r["realtor"], r=r["realtor"],
            phone=r["phone"], url=r["source_url"],
            author=r.get("author") or "", ncom=_aura_ncom(comments, detail),
            has_detail=bool(r.get("detail_at")), detail_at=r.get("detail_at") or "",
        ))
        if full:
            view["comments"] = comments
            view["detail"] = detail
        out.append(view)
    return out


def _aura_merge(rec, old):
    """목록만 다시 보낸 글이 상세(본문·댓글·연락처)를 지우지 않게, 비어 온 칸은 예전 값으로."""
    for k in ("title", "content", "type", "trade", "price", "dong", "realtor",
              "phone", "author", "comments", "detail", "detail_at", "source_url"):
        if not rec.get(k) and old.get(k):
            rec[k] = old[k]
    if not rec.get("py") and old.get("py"):
        rec["py"] = old["py"]
    return rec


def _save_aura(items, mode="append"):
    """게시글을 저장한다. 같은 (kind, post_no) 는 새 값으로 갈아끼운다.

    mode=replace 면 들어온 kind 의 기존 글을 먼저 지우고 새로 싣는다.
    """
    now = now_iso()
    recs, seen = [], set()
    for it in items:
        if not isinstance(it, dict):
            continue
        rec = _norm_aura(it, now)
        if rec is None:
            continue
        sig = (rec["kind"], rec["post_no"])
        if sig in seen:
            continue
        seen.add(sig)
        recs.append(rec)
    with tx():
        if mode == "replace":
            kinds = sorted({r["kind"] for r in recs})
            for k in kinds:
                x("DELETE FROM aura WHERE kind=?", (k,))
        for i, rec in enumerate(recs):
            old = q("SELECT * FROM aura WHERE kind=? AND post_no=?",
                    (rec["kind"], rec["post_no"]))
            if old:
                recs[i] = rec = _aura_merge(rec, old[0])
            x("DELETE FROM aura WHERE kind=? AND post_no=?", (rec["kind"], rec["post_no"]))
        if recs:
            x(AURA_INSERT, many=[tuple(r[c] for c in AURA_COLS) for r in recs])
        # 보관 기간: 구합니다 30일, 매물있어요 7일. 리더스 구합니다(내 글)는 1년 둔다.
        today = datetime.now(KST).date()
        x("DELETE FROM aura WHERE kind='want' AND posted_at < ?",
          ((today - timedelta(days=29)).isoformat(),))
        x("DELETE FROM aura WHERE kind='have' AND posted_at < ?",
          ((today - timedelta(days=6)).isoformat(),))
        x("DELETE FROM aura WHERE kind='my' AND posted_at < ?",
          ((today - timedelta(days=364)).isoformat(),))
    counts = {k: q("SELECT COUNT(*) AS n FROM aura WHERE kind=?", (k,))[0]["n"]
              for k in AURA_KINDS}
    return len(recs), counts


@app.get("/api/aura")
def aura_list():
    """송파아우라 글 목록(구합니다·매물있어요·리더스 구합니다) — 확인용 JSON."""
    init_db()
    want, have = _aura_rows("want"), _aura_rows("have")
    my = _aura_rows("my", full=True)
    return jsonify(ok=True, total=len(want) + len(have) + len(my),
                   want=dict(total=len(want), rows=want),
                   have=dict(total=len(have), rows=have),
                   my=dict(total=len(my), rows=my))


@app.get("/api/aura/post/<kind>/<no>")
def aura_post(kind, no):
    """원본 보기 — 모아 둔 그 글의 본문·작성자·댓글·매물정보(리더스 홈 안 팝업용).

    서버가 property2016.cafe24.com에 직접 접속할 수 없어(Cafe24 안티봇 JS 챌린지),
    30분 수집이 저장한 내용을 그대로 준다. 수집 전이면 404. 화면은 `open_url`로
    송파아우라 원문에도 갈 수 있다.
    """
    init_db()
    k = _aura_kind(kind) or "want"
    no = clean(no, 40)
    row = q("SELECT * FROM aura WHERE kind=? AND post_no=?", (k, no))
    if not row:
        return jsonify(ok=False, error="아직 모으지 않은 글입니다.", kind=k, no=no,
                       url="", open_url=""), 404
    r = row[0]
    comments = _aura_load(r.get("comments"), list)
    detail = _aura_load(r.get("detail"), dict)
    return jsonify(
        ok=True, kind=k, no=r["post_no"], date=r["posted_at"], title=r["title"],
        text=r["content"], author=r.get("author") or "", realtor=r["realtor"],
        phone=r["phone"], type=r["type"], trade=r["trade"], price=r["price"],
        py=r["py"], dong=r["dong"], comments=comments,
        ncom=_aura_ncom(comments, detail),
        detail=detail, detail_at=r.get("detail_at") or "",
        url=r["source_url"], open_url=aura_open_url(r["source_url"]),
        board=AURA_BOARD_OF.get(k, "buy"), synced_at=r.get("synced_at") or "",
    )


@app.get("/api/aura/pending")
def aura_pending():
    """상세(본문·댓글·매물정보)를 아직 안 읽은 글 — 수집기가 하나씩 열어 채운다.

    detail_at 이 빈 글이 대상이다. 최근 글부터 채우도록 최신순으로 준다.
    """
    init_db()
    try:
        limit = max(1, min(200, int(request.args.get("limit") or 40)))
    except (TypeError, ValueError):
        limit = 40
    kinds = []
    for k in str(request.args.get("kind") or "want,have").split(","):
        kk = _aura_kind(k)
        if kk and kk not in kinds:
            kinds.append(kk)
    if not kinds:
        kinds = ["want", "have"]
    ph = ",".join(["?"] * len(kinds))
    rows = q(
        "SELECT kind, post_no AS no, source_url AS url, posted_at AS date, title "
        "FROM aura WHERE detail_at='' AND kind IN (%s) "
        "ORDER BY posted_at DESC, LENGTH(post_no) DESC, post_no DESC LIMIT %d" % (ph, limit),
        tuple(kinds),
    )
    items = [dict(kind=r["kind"], no=r["no"], url=r["url"], date=r["date"],
                  title=r["title"],
                  open_url=aura_open_url(r["url"])) for r in rows]
    return jsonify(ok=True, pending=len(items), items=items)


@app.get("/aura/original/<bo_table>/<wr_id>")
def aura_original(bo_table, wr_id):
    """송파아우라 원문을 리더스 홈 안 페이지로 연다(로그인한 팀원만).

    `/aura/original/buy/5907802` 모양으로 열린다. 서버가 원문에 직접 못 들어가므로
    30분 수집이 저장해 둔 본문·댓글·상세를 보여 주고, 원문으로 가는 링크를 함께 준다.
    """
    init_db()
    kind = AURA_BOARD_OF_INV.get(clean(bo_table, 30)) or _aura_kind(bo_table) or "want"
    no = clean(wr_id, 40)
    row = q("SELECT * FROM aura WHERE kind=? AND post_no=?", (kind, no))
    post = None
    if row:
        r = row[0]
        _comments = _aura_load(r.get("comments"), list)
        _detail = _aura_load(r.get("detail"), dict)
        post = dict(
            kind=kind, no=r["post_no"], date=r["posted_at"], title=r["title"],
            text=r["content"], author=r.get("author") or "", realtor=r["realtor"],
            phone=r["phone"], type=r["type"], trade=r["trade"], price=r["price"],
            py=r["py"], dong=r["dong"],
            comments=_comments,
            ncom=_aura_ncom(_comments, _detail),
            detail=_detail,
            detail_at=r.get("detail_at") or "",
            url=r["source_url"], open_url=aura_open_url(r["source_url"]),
        )
    return render_template("aura_post.html", post=post, kind=kind, no=no,
                           board=clean(bo_table, 30),
                           open_url=aura_open_url(
                               "https://property2016.cafe24.com/bbs/board.php?bo_table=%s&wr_id=%s"
                               % (AURA_BOARD_OF.get(kind, "buy"), no)))


@app.post("/api/aura/sync")
def aura_sync():
    """{items:[{kind,no,date,type,trade,price,py,dong,title,text,realtor,phone,url}], mode}

    10분 간격 새 글 확인이 X-Admin-Pin 헤더와 함께 밀어 넣으면 `송파아우라` 탭에 보인다.
    mode=replace 면 그 종류(want/have)의 기존 글을 지우고 통째로 다시 싣는다.
    """
    init_db()
    d = request.get_json(silent=True) or {}
    items = d.get("items")
    if not isinstance(items, list) or not items:
        return jsonify(ok=False, error="items가 비어 있습니다."), 400
    if len(items) > 2000:
        return jsonify(ok=False, error="한 번에 2000건까지 저장합니다. 나춰 보내 주세요."), 400
    mode = "replace" if str(d.get("mode") or "").lower() == "replace" else "append"
    synced, counts = _save_aura(items, mode)
    return jsonify(ok=True, mode=mode, synced=synced, counts=counts,
                   synced_at=now_iso())



# ---------------------------------------------------------------- 내 매물


@app.post("/api/listings")
def create_listing():
    init_db()
    d = request.get_json(silent=True) or {}
    name = clean(d.get("name"), 80) or clean(d.get("addr"), 80)
    if not name:
        return jsonify(ok=False, error="물건명이나 주소를 적어 주세요."), 400
    now = now_iso()
    try:
        pyeong = float(str(d.get("pyeong")).replace("평", "").strip()) if str(d.get("pyeong") or "").strip() else None
    except ValueError:
        pyeong = None
    status = d.get("status") if d.get("status") in STATUSES else "계약가능"
    typ = d.get("type") if d.get("type") in TYPES else "상가"
    trade = d.get("trade") if d.get("trade") in TRADES else "월세"
    new_id = insert_id(
        """INSERT INTO listings
           (name,addr,dong,type,trade,price,pyeong,floor,elevator,memo,status,agent,
            landlord,landlord_phone,tenant,tenant_phone,key_money,note,source_url,
            gone_date,created_at,updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (name, clean(d.get("addr"), 120), clean(d.get("dong"), 20), typ, trade,
         clean(d.get("price"), 40), pyeong, clean(d.get("floor"), 20),
         norm_elevator(d.get("elevator")),
         clean(d.get("memo"), 600), status, clean(d.get("agent"), 40),
         clean(d.get("landlord"), 100), clean(d.get("landlord_phone"), 40),
         clean(d.get("tenant"), 100), clean(d.get("tenant_phone"), 40),
         clean(d.get("key_money"), 40),
         clean(d.get("note"), 500),
         clean(d.get("source_url"), 400),
         (now[:10] if status == LISTING_STATUS_GONE else ""), now, now),
    )
    row = q("SELECT * FROM listings WHERE id=?", (new_id,))[0]
    return jsonify(ok=True, item=row_dict(row))


@app.post("/api/listings/<int:lid>")
def update_listing(lid):
    init_db()
    d = request.get_json(silent=True) or {}
    rows = q("SELECT * FROM listings WHERE id=?", (lid,))
    if not rows:
        return jsonify(ok=False, error="매물을 찾을 수 없습니다."), 404
    fields, params = [], []
    for k, lim in (("name", 80), ("addr", 120), ("dong", 20), ("price", 40),
                   ("floor", 20), ("memo", 600), ("agent", 40), ("source_url", 400),
                   ("landlord", 100), ("landlord_phone", 40),
                   ("tenant", 100), ("tenant_phone", 40), ("key_money", 40),
                   ("note", 500)):
        if k in d:
            fields.append(f"{k}=?")
            params.append(clean(d[k], lim))
    if "type" in d and d["type"] in TYPES:
        fields.append("type=?"); params.append(d["type"])
    if "trade" in d and d["trade"] in TRADES:
        fields.append("trade=?"); params.append(d["trade"])
    if "status" in d and d["status"] in STATUSES:
        fields.append("status=?"); params.append(d["status"])
        # '노출종료'로 바꾸면 종료일을 오늘로 적고, 다시 활성 상태로 돌리면 종료일을 비운다.
        if d["status"] == LISTING_STATUS_GONE:
            fields.append("gone_date=?")
            params.append(clean(d.get("gone_date"), 10) or now_iso()[:10])
        else:
            fields.append("gone_date=?"); params.append("")
    if "elevator" in d:
        fields.append("elevator=?"); params.append(norm_elevator(d["elevator"]))
    if "pyeong" in d:
        try:
            pv = float(str(d["pyeong"]).replace("평", "").strip()) if str(d["pyeong"] or "").strip() else None
        except ValueError:
            pv = None
        fields.append("pyeong=?"); params.append(pv)
    if fields:
        fields.append("updated_at=?"); params.append(now_iso())
        params.append(lid)
        x(f"UPDATE listings SET {', '.join(fields)} WHERE id=?", params)
    row = q("SELECT * FROM listings WHERE id=?", (lid,))[0]
    return jsonify(ok=True, item=row_dict(row))


@app.delete("/api/listings/<int:lid>")
def delete_listing(lid):
    init_db()
    x("DELETE FROM listings WHERE id=?", (lid,))
    return jsonify(ok=True, deleted=lid)


def _norm_article_nos(raw):
    """본문의 article_nos 를 매물번호 목록으로 정리한다(공백 제거·중복 제거)."""
    if isinstance(raw, (str, int)):
        raw = [raw]
    if not isinstance(raw, list):
        return []
    out = []
    for v in raw:
        s = re.sub(r"\s+", "", str(v if v is not None else ""))[:40]
        if s and s not in out:
            out.append(s)
    return out


@app.post("/api/listings/mark-gone")
def listings_mark_gone():
    """네이버 광고가 내려간 내 매물을 '노출종료'로 표시한다(지우지 않는다).

    본문: {"date": "2026-12-14", "article_nos": ["2667892878", ...]}
      → source_url 에 그 매물번호가 들어 있는 내 매물만 status='노출종료', gone_date=date
    undo: true 를 보내면 '계약가능'으로 되돌리고 gone_date 를 비운다.
    직접 등록한 매물(source_url 없음)은 매물번호가 없어 여기서 바뀌지 않고 남는다.
    """
    init_db()
    if not is_admin():
        return jsonify(ok=False, error="관리자만 표시할 수 있습니다."), 403
    d = request.get_json(silent=True) or {}
    undo = bool(d.get("undo"))
    day = clean(d.get("date"), 10)
    if not undo and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day or ""):
        return jsonify(ok=False, error="date는 2026-12-14 형식으로 보내 주세요."), 400
    if undo:
        day = ""
    nos = _norm_article_nos(d.get("article_nos"))
    if not nos:
        return jsonify(ok=False, error="article_nos가 비어 있습니다."), 400
    if len(nos) > 3000:
        return jsonify(ok=False, error="한 번에 3000건까지 표시할 수 있습니다."), 400

    status = "계약가능" if undo else LISTING_STATUS_GONE
    # 네이버 매물번호(source_url 끝 숫자)로 연동된 내 매물만 찾는다.
    by_no = {}
    for r in q("SELECT id, source_url FROM listings"):
        no = article_no_of(r["source_url"])
        if no:
            by_no.setdefault(str(no), []).append(r["id"])
    ids = []
    for no in nos:
        ids.extend(by_no.get(no, []))
    updated = 0
    with tx():
        for i in range(0, len(ids), 400):
            chunk = ids[i:i + 400]
            marks = ",".join(["?"] * len(chunk))
            updated += x(
                f"UPDATE listings SET status=?, gone_date=?, updated_at=? WHERE id IN ({marks})",
                tuple([status, day, now_iso()] + chunk),
            )
    return jsonify(ok=True, date=day, status=status, updated=updated,
                   requested=len(nos), ids=ids, synced_at=now_iso())


@app.get("/api/listings.xlsx")
def listings_xlsx():
    """내 매물 전체를 엑셀(.xlsx)로 내려준다. 로그인한 팀원만(공개 목록에 넣지 않는다)."""
    init_db()
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    cols = [
        ("상태", 10), ("물건명", 26), ("동", 9), ("주소", 34), ("유형", 8),
        ("거래", 8), ("가격", 14), ("권리금(만원)", 13), ("전용평수", 10), ("층", 8),
        ("엘리베이터", 11),
        ("임대인", 12), ("임대인 전화번호", 17), ("임차인", 12), ("임차인 전화번호", 17),
        ("매물 설명", 40), ("간략 메모(내부용)", 32), ("담당", 10),
        ("원본 링크", 34), ("네이버매물번호", 14), ("등록일", 12), ("수정일", 12),
    ]
    rows = listing_rows(0)

    wb = Workbook()
    ws = wb.active
    ws.title = "내 매물"
    ws.append([c[0] for c in cols])

    head_font = Font(bold=True, color="FFFFFFFF")
    head_fill = PatternFill("solid", fgColor="FF0F766E")
    for i in range(1, len(cols) + 1):
        cell = ws.cell(row=1, column=i)
        cell.font = head_font
        cell.fill = head_fill
        cell.alignment = Alignment(horizontal="center", vertical="center")
    for i, (_, w) in enumerate(cols, 1):
        ws.column_dimensions[get_column_letter(i)].width = w

    for r in rows:
        ws.append([
            r["status"], r["name"], r["dong"], r["addr"], r["type"], r["trade"],
            r["price"], r["key_money"],
            (float(r["pyeong"]) if r["pyeong"] is not None else ""),
            r["floor"], r.get("elevator") or "",
            r["landlord"], r["landlord_phone"], r["tenant"], r["tenant_phone"],
            r["memo"], r["note"], r["agent"], r["source_url"],
            (article_no_text(r["source_url"]) or ""),
            (r["created_at"] or "")[:10], (r["updated_at"] or "")[:10],
        ])
        row_i = ws.max_row
        for col_i in (16, 17, 19):
            ws.cell(row=row_i, column=col_i).alignment = Alignment(wrap_text=True, vertical="top")
        ws.cell(row=row_i, column=9).number_format = "0.0"

    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(cols))}{max(ws.max_row, 1)}"

    buf = io.BytesIO()
    wb.save(buf)
    fname = "leaders_listings_" + datetime.now(KST).strftime("%Y%m%d") + ".xlsx"
    return Response(
        buf.getvalue(),
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f'attachment; filename="{fname}"',
            "Cache-Control": "no-store",
        },
    )


@app.post("/api/settings")
def settings():
    init_db()
    d = request.get_json(silent=True) or {}
    if "datakey" in d:
        key = str(d.get("datakey") or "").strip()
        if key and (len(key) < 20 or " " in key):
            return jsonify(ok=False, error="인증키 형식이 아닙니다. 공공데이터포털에서 복사한 키를 그대로 넣어 주세요."), 400
        set_setting("datakey", key)
    key = current_datakey()
    return jsonify(ok=True, has_key=bool(key),
                   key_hint=("끝자리 " + key[-4:]) if key else "",
                   data_key_env=bool(DATA_KEY_ENV))


# ---------------------------------------------------------------- 좌표

_geo_cache = {}
_geo_lock = threading.Lock()


def _kakao(qq):
    if not KAKAO_REST_KEY:
        return None
    try:
        r = requests.get(
            "https://dapi.kakao.com/v2/local/search/address.json",
            params={"query": qq, "size": 1},
            headers={"Authorization": "KakaoAK " + KAKAO_REST_KEY},
            timeout=4,
        )
        if r.status_code != 200:
            return None
        docs = (r.json() or {}).get("documents") or []
        if not docs:
            return None
        d0 = docs[0]
        lat, lng = float(d0.get("y")), float(d0.get("x"))
        road = ((d0.get("road_address") or {}).get("address_name")) or ""
        jibun = ((d0.get("address") or {}).get("address_name")) or ""
        return {
            "address": jibun or road or qq,
            "road": road,
            "lat": lat, "lng": lng, "source": "카카오 주소검색",
        }
    except Exception:
        return None


def _nominatim(qq):
    try:
        r = requests.get(
            "https://nominatim.openstreetmap.org/search",
            params={"q": qq, "format": "jsonv2", "limit": 1, "countrycodes": "kr",
                    "accept-language": "ko"},
            headers={"User-Agent": NOMINATIM_UA},
            timeout=6,
        )
        if r.status_code != 200:
            return None
        arr = r.json() or []
        if not arr:
            return None
        a0 = arr[0]
        return {
            "address": a0.get("display_name") or qq,
            "road": "",
            "lat": float(a0["lat"]), "lng": float(a0["lon"]),
            "source": "OpenStreetMap Nominatim",
        }
    except Exception:
        return None


def _looks_full(addr):
    return "송파" in addr or addr.startswith("서울")


def geocode(addr):
    """주소 → 좌표. 카카오(키 있을 때) → Nominatim → 내장 동 중심(근사)."""
    addr = clean(addr, 120)
    if not addr:
        return None
    key = re.sub(r"\s+", "", addr)
    with _geo_lock:
        hit = _geo_cache.get(key)
    if hit:
        return dict(hit)

    queries = [addr]
    if not _looks_full(addr):
        queries.append("서울 송파구 " + addr)
    dong = parse_bjdong(addr)[0]

    out = None
    for qq in queries:
        out = _kakao(qq)
        if out:
            break
    if not out:
        for qq in queries:
            out = _nominatim(qq)
            if out:
                break
    if not out and dong in DONG_CENTER:
        lat, lng = DONG_CENTER[dong]
        out = {
            "address": addr, "road": "", "lat": lat, "lng": lng,
            "source": "동 중심(근사)", "approx": True,
        }
    if not out:
        return None

    # 카카오/OSM이 '송파구' 없이 다른 동을 잡는 경우를 막는다.
    if dong and out.get("address") and dong not in out["address"] and not out.get("approx"):
        pass  # 주소 표기는 그대로 두되, 아래 검증 결과는 살린다
    with _geo_lock:
        _geo_cache[key] = out
    return dict(out)


# ---------------------------------------------------------------- 공공데이터


def parse_doc(text, status=200):
    text = (text or "").strip()
    if not text:
        return None, "빈 응답", []
    if text[0] in "{[":
        try:
            j = json.loads(text)
        except Exception:
            return None, "응답을 읽지 못했습니다.", []
        if "OpenAPI_ServiceResponse" in j:
            hdr = (j["OpenAPI_ServiceResponse"] or {}).get("cmmMsgHeader") or {}
            return (hdr.get("returnReasonCode") or str(status)), \
                (hdr.get("returnAuthMsg") or hdr.get("errMsg") or "인증 오류"), []
        resp = j.get("response") or j
        header = resp.get("header") or {}
        body = resp.get("body") or {}
        code = header.get("resultCode") or header.get("ResultCode")
        msg = header.get("resultMsg") or header.get("ResultMsg")
        items = body.get("items")
        if isinstance(items, dict):
            items = items.get("item")
        if items is None:
            items = []
        if isinstance(items, dict):
            items = [items]
        return code, msg, [i for i in items if isinstance(i, dict)]
    try:
        root = ET.fromstring(text)
    except Exception:
        return None, "응답을 읽지 못했습니다.", []
    code = msg = None
    items = []
    for el in root.iter():
        tag = el.tag.split("}")[-1]
        if tag == "resultCode" and code is None:
            code = el.text
        elif tag == "resultMsg" and msg is None:
            msg = el.text
        elif tag == "returnAuthMsg" and msg is None:
            msg = el.text
        elif tag == "returnReasonCode" and code is None:
            code = el.text
        elif tag == "item":
            items.append({c.tag.split("}")[-1]: (c.text or "").strip() for c in el})
    return code, msg, items


KEY_ERROR_CODES = {"20", "21", "22", "30", "31", "32", "33", "34", "35", "36", "37", "38", "39"}
KEY_ERROR_TXT = {
    "30": "등록되지 않은 인증키입니다. 설정에서 키를 다시 확인해 주세요.",
    "22": "일일 조회 한도를 넘었습니다. 내일 다시 시도해 주세요.",
    "20": "요청에 인증키가 없습니다. 설정에서 키를 넣어 주세요.",
}


def call(url, params, budget_s=3.5):
    try:
        r = requests.get(url, params=params, timeout=(3.0, budget_s))
        return parse_doc(r.text, r.status_code)
    except requests.Timeout:
        return None, "응답 지연", []
    except Exception as e:  # noqa: BLE001 — 화면에는 실패 종류만 알린다
        return None, f"요청 실패({type(e).__name__})", []


def call_retry(url, params, budget_s=6.0, tries=2):
    """응답이 늦은 건축물대장 조회를 한 번 더 보낸다(면적·표제부가 비지 않게)."""
    out = None
    for i in range(max(1, tries)):
        out = call(url, params, budget_s)
        if str(out[0]) in ("00", "000") or i == tries - 1:
            return out
        time.sleep(0.15)
    return out


def _call_page(url, params, budget_s=3.5):
    """call()처럼 부르되 totalCount까지 함께 돌려준다(전유공용면적 장 넘김용).

    반환: (resultCode, resultMsg, items, totalCount)
    """
    try:
        r = requests.get(url, params=params, timeout=(3.0, budget_s))
    except requests.Timeout:
        return None, "응답 지연", [], 0
    except Exception as e:
        return None, f"요청 실패({type(e).__name__})", [], 0
    code, msg, items = parse_doc(r.text, r.status_code)
    text = r.text or ""
    m = re.search(r'"totalCount"\s*:\s*"?(\d+)"?', text) or \
        re.search(r"<totalCount>\s*(\d+)\s*</totalCount>", text)
    return code, msg, items, (int(m.group(1)) if m else 0)


def parse_bjdong(text):
    """주소에서 (법정동, 번, 지)를 뽑는다. '방이동 62-12', '잠실동 12' 등."""
    dm = re.search(r"([가-힣]{1,6}동)", text or "")
    if not dm:
        return "", "", "0000"
    dong = dm.group(1)
    rest = (text or "")[dm.end():]
    jm = re.match(r"의?\s*(?:산\s*)?(\d+)(?:\s*-\s*(\d+))?", rest)
    if not jm:
        return dong, "", "0000"
    return dong, jm.group(1).zfill(4), (jm.group(2) or "0").zfill(4)


def jibun_match(jb, bun, ji):
    if not jb:
        return False
    m = re.match(r"(\d+)(?:-(\d+))?", jb)
    if not m:
        return False
    if int(m.group(1)) != int(bun):
        return False
    sub = m.group(2)
    if sub is None or ji == "0000":
        return True
    return int(sub) == int(ji)


def won(v):
    raw = str(v or "").replace(",", "").strip()
    if not raw.isdigit():
        return str(v or "")
    n = int(raw)
    if n >= 10000:
        eok, man = divmod(n, 10000)
        return f"{eok}억" + (f" {man:,}만" if man else "")
    return f"{n:,}만"


def deal_row(it, kind):
    def g(*keys):
        for k in keys:
            if it.get(k) not in (None, ""):
                return str(it.get(k)).strip()
        return ""

    amount = g("dealAmount", "거래금액")
    deposit = g("deposit", "보증금액")
    rent = g("monthlyRent", "월세금액")
    if deposit:
        money = f"{won(deposit)} / {won(rent)}" if rent else won(deposit)
    elif amount:
        money = won(amount)
    else:
        money = ""

    # 건물 면적: 상업·업무용은 건물면적(buildingAr), 연립·다세대는 전용면적(excluUseAr),
    # 단독·다가구는 연면적(totalFloorAr). 셋 다 "면적 환산 평당 매매가"의 분모가 된다.
    area_raw = g("buildingAr", "excluUseAr", "건물면적", "전용면적", "연면적", "totalFloorAr")
    area_num = as_float(area_raw)
    try:
        area_txt = f"{float(area_raw):.1f}㎡" if area_raw else ""
    except ValueError:
        area_txt = area_raw
    area_py = round(area_num / PYEONG, 1) if area_num else None

    y, m, d = g("dealYear", "년"), g("dealMonth", "월"), g("dealDay", "일")
    date = "-".join(x for x in (y, m.zfill(2) if m else "", d.zfill(2) if d else "") if x)

    plottage = as_float(g("plottageAr", "대지면적"))
    land_share = as_float(g("landAr", "대지권면적"))
    total_floor = as_float(g("totalFloorAr"))
    amt = as_float(amount)
    land_txt = f"{plottage:,.1f}㎡" if plottage else ""
    land_py = round(plottage / PYEONG, 1) if plottage else None
    land_share_txt = f"{land_share:,.1f}㎡" if land_share else ""
    land_share_py = round(land_share / PYEONG, 1) if land_share else None
    floor_txt = f"{total_floor:,.1f}㎡" if total_floor else ""
    floor_py = round(total_floor / PYEONG, 1) if total_floor else None
    per_py = None
    if plottage and amt and plottage > 0:
        per_py = int(round(amt / (plottage / PYEONG)))
    sale_per_py = None
    if area_num and amt and area_num > 0:
        sale_per_py = int(round(amt / (area_num / PYEONG)))

    return {
        "kind": kind, "money": money, "area": area_txt, "areaPy": area_py,
        "floor": g("floor", "층"), "dong": g("umdNm", "법정동"),
        "jibun": g("jibun", "지번"),
        # 주용도(제1종근린생활 등)와 건물유형(일반/집합, 연립/다세대, 단독/다가구)을 나눠 내린다.
        "use": g("buildingUse", "건물주용도", "mainPurpsCdNm"),
        "buildingType": g("buildingType", "houseType", "건물유형"),
        # 실거래가 API의 거래구분 필드는 dealingGbn(중개거래/직거래)이다.
        "dealType": g("dealingGbn", "dealType", "거래구분"),
        "seller": g("slerGbn", "매도자"), "buyer": g("buyerGbn", "매수자"),
        "landUse": g("landUse", "용도지역"),
        "date": date, "canceled": bool(g("cdealType", "해제여부")),
        "land": land_txt, "landPy": land_py,
        "landShare": land_share_txt, "landSharePy": land_share_py,
        "floorAr": floor_txt, "floorPy": floor_py,
        "perPyeongNum": per_py, "perPyeong": won(per_py) if per_py else "",
        "salePerPyeongNum": sale_per_py, "salePerPyeong": won(sale_per_py) if sale_per_py else "",
        "buildYear": g("buildYear", "건축년도"),
    }


def price_stats(deals, field="perPyeongNum"):
    groups = {}
    for d in deals:
        p = d.get(field)
        if p:
            groups.setdefault(d["kind"], []).append(p)
    out = {}
    for kind, arr in groups.items():
        arr = sorted(arr)
        n = len(arr)
        mid = arr[n // 2] if n % 2 else int(round((arr[n // 2 - 1] + arr[n // 2]) / 2))
        out[kind] = {"n": n, "avg": int(round(sum(arr) / n)), "mid": mid,
                     "min": arr[0], "max": arr[-1]}
    return out


def land_stats(deals):
    return price_stats(deals, "perPyeongNum")


def sale_stats(deals):
    """건물 연면적·전용면적 환산 평당 매매가 통계(만원/평)."""
    return price_stats(deals, "salePerPyeongNum")


def recent_months(n=3):
    now = datetime.now(KST)
    out = []
    y, m = now.year, now.month
    for i in range(n):
        mm = m - i
        yy = y
        while mm <= 0:
            mm += 12
            yy -= 1
        out.append(f"{yy}{mm:02d}")
    return out


def lookup_public(addr, key, deadline):
    geo = geocode(addr)
    full = (geo or {}).get("address") or addr
    notes = []
    key_err = ""

    # 지번은 사용자가 적은 주소에서 먼저 뽑는다(지오코더가 도로명만 돌려주는 경우가 있다).
    dong, bun, ji = parse_bjdong(addr)
    if not bun:
        d2, b2, j2 = parse_bjdong(full)
        if d2 and b2:
            dong, bun, ji = d2, b2, j2
    if not dong:
        dong, bun, ji = parse_bjdong(full)
    if dong and dong not in DONG_CD:
        notes.append(f"{dong}은(는) 송파구 법정동 목록에 없어 건축물대장은 조회하지 않았습니다.")

    tasks = []
    road = ""
    rm = re.search(r"([가-힣A-Za-z0-9]+(?:로|길))\s*\d", addr)
    if rm:
        road = rm.group(1)

    if dong in DONG_CD and bun:
        bp = {
            "serviceKey": key, "sigunguCd": SIGUNGU_CD, "bjdongCd": DONG_CD[dong],
            "platGbCd": "0", "bun": bun, "ji": ji, "pageNo": "1", "_type": "json",
        }
        tasks.append(("title", f"{BRS_BASE}/getBrTitleInfo", dict(bp, numOfRows="5")))
        tasks.append(("floors", f"{BRS_BASE}/getBrFlrOulnInfo", dict(bp, numOfRows="60")))
        tasks.append(("hsprc", f"{BRS_BASE}/getBrHsprcInfo", dict(bp, numOfRows="100")))
    elif dong in DONG_CD:
        notes.append("번지를 알 수 없습니다. '방이동 62-12'처럼 번지까지 넣으면 건축물대장 표제부·층별개요를 같이 보여 드립니다.")

    series = [
        ("상업·업무용 매매", "RTMSDataSvcNrgTrade", "getRTMSDataSvcNrgTrade", 3),
        ("연립·다세대 매매", "RTMSDataSvcRHTrade", "getRTMSDataSvcRHTrade", 3),
        (SH_KIND, "RTMSDataSvcSHTrade", "getRTMSDataSvcSHTrade", 3),
    ]
    for label, svc, op, n in series:
        for ym in recent_months(n):
            tasks.append((
                f"{label}|{ym}", f"{RTMS_BASE}/{svc}/{op}",
                {"serviceKey": key, "LAWD_CD": SIGUNGU_CD, "DEAL_YMD": ym,
                 "numOfRows": "80", "pageNo": "1", "_type": "json"},
            ))

    results = {}
    budget = max(1.0, min(11.0, deadline - time.time()))
    # 건축물대장(표제부·층별개요·전유부·공시가격)과 실거래가를 워커 풀에서 나눈다.
    # 한 풀에 몰아 넣으면 느린 실거래가 조회가 전유부 워커를 잡아먹어 면적이 빈다.
    brs_tasks = [(n, u, p) for n, u, p in tasks if p.get("sigunguCd") == SIGUNGU_CD
                 and "bjdongCd" in p]
    rtms_tasks = [(n, u, p) for n, u, p in tasks if (n, u, p) not in brs_tasks]
    brs_pool = ThreadPoolExecutor(max_workers=4)
    rtms_pool = ThreadPoolExecutor(max_workers=8)
    futs = {}
    if dong in DONG_CD and bun:
        # 전유부는 가장 오래 걸리고 가장 먼저 필요한 자료라 워커를 먼저 잡게 한다.
        futs[brs_pool.submit(_fetch_expos, bp, key, deadline)] = "expos"
    for name, url, params in brs_tasks:
        futs[brs_pool.submit(call_retry, url, params, 6.0, 2)] = name
    for name, url, params in rtms_tasks:
        futs[rtms_pool.submit(call, url, params, 3.5)] = name
    try:
        for fut in as_completed(futs, timeout=budget):
            results[futs[fut]] = fut.result()
    except FuturesTimeout:
        pass
    missing = [futs[f] for f in futs if f not in results and not f.done()]
    skipped = len([m for m in missing if "|" not in m])
    skipped_deals = len([m for m in missing if "|" in m])
    brs_pool.shutdown(wait=False)
    rtms_pool.shutdown(wait=False)

    key_errs = {}
    ok_any = False
    for name in sorted(results):
        code, msg, _ = results[name]
        if str(code) in ("00", "000"):
            ok_any = True
        elif str(code) in KEY_ERROR_CODES:
            key_errs[name] = (str(code), msg)
    if key_errs and not ok_any:
        first_code, first_msg = next(iter(key_errs.values()))
        key_err = KEY_ERROR_TXT.get(first_code) or (first_msg or "인증 오류가 발생했습니다.")

    building = {"title": {}, "floors": [],
                "title_state": "skipped",
                "expos": {"units": [], "count": 0, "areaRows": 0, "truncated": False,
                          "state": "skipped"},
                "house_prices": {"rows": [], "count": 0, "truncated": False}}
    if not key_err:
        t_code, t_msg, t_items = results.get("title", (None, "", []))
        if t_items:
            building["title"] = dict(t_items[0])
            building["title_state"] = "ok"
        elif str(t_code) not in ("00", "000"):
            building["title_state"] = "error"
            if t_msg:
                notes.append(f"건축물대장 표제부: {t_msg}")
        elif "title" in results:
            building["title_state"] = "empty"
            notes.append("건축물대장 표제부에 이 번지 건물이 없습니다. 지번을 확인해 주세요.")

        f_code, f_msg, f_items = results.get("floors", (None, "", []))
        building["floors"] = [
            {
                "floor": i.get("flrNoNm") or i.get("flrNo") or "",
                "gb": i.get("flrGbCdNm") or "",
                "use": i.get("mainPurpsCdNm") or "",
                "area": i.get("area") or "",
            }
            for i in f_items
        ]

        # 전유부(호실별 전유·공용면적). 일반건축물이면 비어 오는 것이 정상이다.
        e_code, e_msg, e_payload = results.get("expos", (None, "", {}))
        if isinstance(e_payload, dict):
            try:
                building["expos"]["state"] = e_payload.get("state") or (
                    "ok" if e_payload.get("units") else "empty")
            except Exception:  # noqa: BLE001 — 상태 표시는 있으면 좋은 정도다
                pass
            if e_payload.get("units"):
                building["expos"] = e_payload

        # 공동주택가격(대장 기준 공시가격). 공동주택이 아니면 비어 오는 것이 정상이다.
        h_code, h_msg, h_items = results.get("hsprc", (None, "", []))
        building["house_prices"] = _house_prices(h_items)

    deals = []
    dong_only = False
    sh_scope = False
    label_key_errs = {}
    if not key_err:
        for name in sorted(results):
            if "|" not in name:
                continue
            label, ym = name.split("|", 1)
            code, msg, items = results[name]
            if str(code) in KEY_ERROR_CODES:
                label_key_errs[label] = str(code)
                continue
            if str(code) not in ("00", "000") and msg:
                notes.append(f"{label} {ym}: {msg}")
                continue
            pool_items, exact = [], []
            for it in items:
                umd = str(it.get("umdNm") or "").strip()
                jb = str(it.get("jibun") or "").strip().replace(" ", "")
                rd = str(it.get("roadnm") or "").strip().replace(" ", "")
                if dong:
                    if umd and umd != dong:
                        continue
                    pool_items.append(it)
                    if bun and jibun_match(jb, bun, ji):
                        exact.append(it)
                elif road and rd and rd == road:
                    pool_items.append(it)
            if label == SH_KIND:
                chosen = pool_items
                if chosen:
                    sh_scope = True
            elif dong and bun:
                if exact:
                    chosen = exact
                else:
                    chosen = pool_items
                    dong_only = True
            else:
                chosen = pool_items
            for it in chosen:
                deals.append(deal_row(it, label))

    if key_err:
        notes = [key_err]
        building = {"title": {}, "floors": [],
                    "expos": {"units": [], "count": 0, "areaRows": 0, "truncated": False},
                    "house_prices": {"rows": [], "count": 0, "truncated": False}}
    elif not dong and not road:
        notes.append("동이나 도로명을 알 수 없어 실거래가를 조회하지 않았습니다. '방이동 62-12'처럼 지번을 넣어 주세요.")
    elif not dong and road:
        notes.append(f"지번이 없어 {road} 인근(같은 도로) 거래만 모았습니다. '방이동 62-12'처럼 지번을 넣으면 그 건물 중심으로 보여 드립니다.")
    if dong_only:
        bun_txt = str(int(bun)) if bun else ""
        notes.append(f"{dong} {bun_txt}번지와 지번이 꼭 맞는 거래가 없어 {dong} 전체 최근 거래를 보여 드립니다. 거래마다 지번을 함께 적었습니다.")
    if skipped and not key_err:
        notes.append(f"시간이 모자라 건축물대장 {skipped}건의 조회를 마치지 못했습니다. 다시 조회하면 더 채워집니다.")
    if skipped_deals and not key_err:
        notes.append(f"시간이 모자라 실거래가 {skipped_deals}건의 조회를 건너뛰었습니다. 다시 조회하면 더 채워집니다.")

    seen, uniq = set(), []
    for d in deals:
        k = (d["money"], d["area"], d["floor"], d["date"], d["kind"], d["jibun"])
        if k in seen:
            continue
        seen.add(k)
        uniq.append(d)
    uniq.sort(key=lambda d: d["date"], reverse=True)

    shown, per_kind = [], {}
    for d in uniq:
        n = per_kind.get(d["kind"], 0)
        if n >= 10:
            continue
        per_kind[d["kind"]] = n + 1
        shown.append(d)

    sh_code = label_key_errs.get(SH_KIND, "")
    if sh_code == "30":
        sh_status = "unregistered"
    elif sh_code:
        sh_status = "error"
    else:
        sh_status = ""

    return {
        "address": full,
        "geo": geo,
        "dong": dong,
        "jibun": (f"{int(bun)}" + (f"-{int(ji)}" if ji != "0000" else "")) if bun else "",
        "building": building,
        "deals": shown[:30],
        "land_py": land_stats(uniq),
        "sale_py": sale_stats(uniq),
        "sh_trade": sh_status,
        "sh_scope": "dong" if sh_scope else "",
        "notes": notes,
        "key_error": bool(key_err),
    }


@app.post("/api/lookup")
def lookup():
    init_db()
    d = request.get_json(silent=True) or {}
    addr = clean(d.get("address"), 120)
    if not addr:
        return jsonify(ok=False, error="조회할 주소를 적어 주세요."), 400
    if len(addr) < 3:
        return jsonify(ok=False, error="주소를 조금 더 자세히 적어 주세요. 예: 방이동 62-12"), 400
    if "송파" not in addr and not re.search(r"[가-힣]동|\d", addr):
        return jsonify(ok=False, error="'송파구 ○○동 12-3'처럼 주소를 적어 주세요."), 400

    key = current_datakey()
    cache_key = re.sub(r"\s+", "", addr)
    fresh = bool(d.get("refresh"))
    row = q("SELECT payload, fetched_at FROM lookups WHERE key=?", (cache_key,))
    if row and not fresh:
        try:
            saved = json.loads(row[0]["payload"])
            age = datetime.now(KST) - datetime.strptime(row[0]["fetched_at"], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=KST)
            same_key_state = bool(saved.get("has_key")) == bool(key)
            # sale_py·건물유형 등 보강 항목이 없는 예전 캐시는 한 번 더 조회하게 둔다.
            fresh_shape = isinstance(saved.get("sale_py"), dict)
            if age < timedelta(hours=6) and same_key_state and fresh_shape:
                saved["cached"] = True
                saved["fetched_at"] = row[0]["fetched_at"]
                saved["has_key"] = bool(key)
                return jsonify(ok=True, result=saved)
        except Exception:
            pass

    started = time.time()
    deadline = started + 14.0
    started_iso = datetime.now(KST).strftime("%Y-%m-%dT%H:%M:%S")

    if not key:
        geo = geocode(addr)
        full = (geo or {}).get("address") or addr
        nd, nb, nj = parse_bjdong(addr)
        if not nb:
            nd2, nb2, nj2 = parse_bjdong(full)
            if nd2 and nd2 == nd:
                nb, nj = nb2, nj2
        if not nd:
            nd, nb, nj = parse_bjdong(full)
        result = {
            "address": full, "geo": geo, "dong": nd,
            "jibun": (f"{int(nb)}" + (f"-{int(nj)}" if nj != "0000" else "")) if nb else "",
            "stage": "no_key",
            "building": {"title": {}, "floors": [],
                         "expos": {"units": [], "count": 0, "areaRows": 0, "truncated": False},
                         "house_prices": {"rows": [], "count": 0, "truncated": False}},
            "deals": [], "land_py": {}, "sale_py": {}, "sh_trade": "", "sh_scope": "",
            "notes": [
                "공공데이터포털 인증키가 아직 연결되지 않았습니다.",
                "지금은 주소 좌표만 확인했습니다. 오른쪽 위 '인증키 설정'에서 키를 넣으면 건축물대장(표제부·층별개요·전유부·공시가격)과 단독·다가구/상업·업무용/연립다세대 실거래가가 한 화면에 나옵니다.",
            ],
        }
    else:
        part = lookup_public(addr, key, deadline)
        result = dict(part)
        result["stage"] = "full"
        if not part.get("key_error"):
            if not part["deals"]:
                result["notes"].append("최근 3개월 실거래가 자료에서 이 주소의 거래를 찾지 못했습니다. 계약월 기준 자료라 신고 전 거래는 아직 없을 수 있습니다.")
            if (part["building"].get("title_state") == "empty" and part["dong"]):
                result["notes"].append("건축물대장 표제부가 비어 있습니다. 지번 주소로 다시 조회해 보세요.")

    result["has_key"] = bool(key)
    result["fetched_at"] = started_iso
    result["cached"] = False
    try:
        x(
            "INSERT INTO lookups(key,payload,fetched_at) VALUES(?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET payload=excluded.payload, fetched_at=excluded.fetched_at",
            (cache_key, json.dumps(result, ensure_ascii=False), started_iso),
        )
    except Exception:
        pass
    return jsonify(ok=True, result=result)


# ---------------------------------------------------------------- 경쟁 매물


def _comp_recent_cte():
    """최근 30일 경쟁 매물 CTE. 매물번호가 같으면 최신 날짜 1건만 남긴다(rn=1).

    같은 주소·같은 물건에 여러 부동산이 올린 매물은 매물번호(article_no)가 다르므로
    각각 한 건씩 모두 남는다 — 주소로는 절대 합치지 않는다.
    매물번호가 빈 행만 부동산·동·주소·거래·가격이 모두 같은 것끼리 한 건으로 본다.
    반환: (CTE SQL, 파라미터, 30일 시작일)
    """
    last = q("SELECT MAX(snap_date) AS d FROM competitors")
    latest = (last[0]["d"] if last and last[0]["d"] else "") or ""
    if not latest:
        return "", (), ""
    cutoff = (datetime.strptime(latest, "%Y-%m-%d").date() - timedelta(days=29)).isoformat()
    cte = (
        "WITH recent AS (SELECT * FROM competitors WHERE snap_date >= ?), "
        "dedup AS (SELECT *, ROW_NUMBER() OVER (PARTITION BY "
        "CASE WHEN article_no <> '' THEN 'n:' || article_no "
        "ELSE 's:' || realtor || '|' || dong || '|' || addr || '|' || trade || '|' || price "
        "END ORDER BY snap_date DESC, id DESC) AS rn FROM recent) "
    )
    return cte, (cutoff,), cutoff


# ---------------------------------------------------------------- ✨ 단독 매물
#
# 같은 주소·좌표에 부동산 1곳 또는 2곳만 올라와 있으면 `단독`으로 본다.
# 우리(`내 매물`)와 경쟁 부동산을 함께 세어 서로 다른 중개업소(realtor) 수를 센다 — 같은 업소가 여러 건 올려도 1곳이다.
# 번지가 없어 주소를 특정할 수 없을 때는 같은 동·위치(건물명) 글자로 묶어 `단독(추정)`으로 본다.
# 화면(`경쟁 매물` 탭)이 `so` 칸을 그대로 배지·필터로 쓴다: '' 없음 · '1' 단독 · '2' 단독(추정) · '3' 단독(2곳).

_SOLO_CACHE = {"stamp": None, "counts": {}}
_SOLO_LOCK = threading.Lock()

_ROAD_SOLO_RE = re.compile(
    r"([가-힣]{2,8}(?:로|길)(?:\d+)?(?:길)?)\s*(\d{1,4}(?:-\d{1,4})?)(?![가-힣\d-])"
)
# 동·가·로·길 이름에 붙은 숫자(45길·오금로17길)는 번지가 아니다.
_LOT_SOLO_RE = re.compile(r"(?<![가-힣\d-])(\d{1,4}(?:-\d{1,4})?)(?![가-힣\d-])")
_DONG_SOLO_RE = re.compile(r"([가-힣]{2,4}동)")
# 로마자로 적은 동(Bangi-dong·Jamsil-dong)도 같은 동으로 본다.
_ROMAN_DONG_RE = re.compile(r"([A-Za-z]{3,12})[\s-]*dong\b", re.I)
_DONG_ROMAN = {
    "jamsil": "잠실동", "sincheon": "신천동", "pungnap": "풍납동", "songpa": "송파동",
    "seokchon": "석촌동", "samjeon": "삼전동", "garak": "가락동", "munjeong": "문정동",
    "jangji": "장지동", "bangi": "방이동", "ogeum": "오금동", "geoyeo": "거여동",
    "macheon": "마천동",
}


def _solo_text_dong(a):
    """주소 글자에 적힌 동 — 한글(석촌동) 또는 로마자(Bangi-dong)."""
    m = _DONG_SOLO_RE.search(a)
    if m:
        return m.group(1)
    m = _ROMAN_DONG_RE.search(a)
    if m:
        return _DONG_ROMAN.get(m.group(1).lower(), "")
    return ""


def _solo_norm(addr):
    """주소 비교용 글자 — 시·구 이름과 띄어쓰기·번지 표기 차이를 지운다."""
    s = re.sub(r"\s+", " ", str(addr or "")).strip()
    s = re.sub(r"^(서울특별시|서울시|서울)\s*", "", s)
    s = re.sub(r"^송파구\s*", "", s)
    s = re.sub(r"\s*-\s*", "-", s)
    s = s.replace("번지", "")
    return re.sub(r"\s+", " ", s).strip()


def _solo_coord_key(lat, lng):
    """좌표 열쇠 — 송파구 일대의 유효한 위경도만 약 1m 격자(소수 5자리)로 묶는다.

    같은 집을 어떤 매물은 지번(삼전동 39-14), 어떤 매물은 도로명(백제고분로31길 41)으로
    적어도 좌표가 같으면 한 묶음이 되도록 하는 연결 열쇠다. 송파구 밖(0·0 포함)은 쓰지 않는다.
    """
    la, ln = as_float(lat), as_float(lng)
    if la is None or ln is None:
        return ""
    if not (37.4 <= la <= 37.6 and 127.0 <= ln <= 127.2):
        return ""
    return "C:%s,%s" % (round(la, 5), round(ln, 5))


def _solo_keys(dong, addr, lat=None, lng=None):
    """이 매물이 가리킬 수 있는 주소 열쇠들(동 표기가 서로 달라도 같은 집으로 엮이게).

    - 도로명+건물번호(백제고분로7길 53) → ['A:백제고분로7길 53']
    - 동+지번(잠실동 242-9) → 주소에 적힌 동·자료의 동 두 가지를 모두 열쇠로 준다
      (자료의 동 칸이 틀리게 들어온 매물도 같은 집으로 묶이도록).
    - 번지가 없으면 주소에 적힌 글자 그대로(오금로17길·좌표없음) → ['B:오금로17길'] (추정)
    - 좌표가 송파구 일대 유효 범위면 `C:위도,경도`(소수 5자리) 열쇠를 맨 뒤에 더한다 —
      지번·도로명 표기가 달라도 같은 좌표면 한 묶음으로 엮인다. 주소가 비어도 좌표 열쇠는 남는다.
    """
    a = _solo_norm(addr)
    keys = []
    if a:
        field_dong = str(dong or "").strip()
        text_dong = _solo_text_dong(a)
        m = _ROAD_SOLO_RE.search(a)
        if m:
            road = re.sub(r"\s+", "", m.group(1))
            keys = ["A:%s %s" % (road, m.group(2))]
        else:
            m = _LOT_SOLO_RE.search(a)
            if m:
                dongs = []
                for d in (text_dong, field_dong):
                    if d and d not in dongs:
                        dongs.append(d)
                if dongs:
                    keys = ["A:%s %s" % (d, m.group(1)) for d in dongs]
            if not keys:
                # 번지도 동도 없는 주소(위치 미확인·도로명만) — 적힌 글자가 같으면 같은 곳으로 본다.
                keys = ["B:" + a]
    ck = _solo_coord_key(lat, lng)
    if ck and ck not in keys:
        keys.append(ck)
    return keys


def _solo_key(dong, addr):
    """(첫 열쇠, 번지까지 확인했는지) — 한 가지 열쇠만 볼 때 쓴다."""
    keys = _solo_keys(dong, addr)
    if not keys:
        return "", False
    return keys[0], keys[0].startswith("A:")


def _solo_stamp():
    """자료가 바뀌었는지 싼 값으로 확인하는 지문(건수·노출종료 건수·마지막 저장 시각)."""
    try:
        c = q("SELECT COUNT(*) AS n, MAX(synced_at) AS s FROM competitors")[0]
        cg = q("SELECT COUNT(*) AS n FROM competitors WHERE status=?", (COMP_STATUS_GONE,))[0]
        ln = q("SELECT COUNT(*) AS n, MAX(updated_at) AS u FROM listings")[0]
        lg = q("SELECT COUNT(*) AS n FROM listings WHERE status=?", (LISTING_STATUS_GONE,))[0]
        return (c["n"], c["s"] or "", cg["n"], ln["n"], ln["u"] or "", lg["n"])
    except Exception:
        return None


def solo_counts():
    """주소별 중개업소 수 — 최근 30일 경쟁 매물(매물번호 병합·노출중) + 내 매물(노출종료 제외).

    한 매물이 여러 열쇠를 가질 수 있어(주소에 적힌 동·자료의 동·좌표) 열쇠들을 한 묶음으로 엮은 뒤
    묶음 안에 올라온 서로 다른 중개업소(realtor) 수를 센다 — 같은 업소가 여러 건 올려도 1곳이다.
    내 매물은 '리더스부동산' 한 곳으로 세고, 업소 이름이 빈 경쟁 매물은 행마다 다른 업소로 센다.
    목록을 그릴 때마다 다시 세지 않도록 자료 지문(_solo_stamp)이 같으면 기억한 값을 쓴다.
    """
    stamp = _solo_stamp()
    if stamp is not None:
        with _SOLO_LOCK:
            if _SOLO_CACHE["stamp"] == stamp:
                return _SOLO_CACHE["counts"]
    rows = []
    try:
        cte, cparams, _cutoff = _comp_recent_cte()
        if cte:
            rows = [r for r in q(cte + "SELECT dong, addr, lat, lng, status, realtor FROM dedup WHERE rn=1", cparams)
                    if str(r["status"] or COMP_STATUS_ON) != COMP_STATUS_GONE]
    except Exception:
        rows = []
    try:
        rows += [dict(r, realtor="리더스부동산") for r in q("SELECT dong, addr, status FROM listings")
                 if str(r["status"] or "") != LISTING_STATUS_GONE]
    except Exception:
        pass
    parent = {}
    realtors = {}

    def find(k):
        root = k
        while parent.get(root, root) != root:
            root = parent[root]
        while parent.get(k, k) != k:
            parent[k], k = root, parent[k]
        return root

    seen = []
    for idx, r in enumerate(rows):
        keys = _solo_keys(r["dong"], r["addr"], r.get("lat"), r.get("lng"))
        if not keys:
            continue
        rt = str(r.get("realtor") or "").strip() or ("_anon_%d" % idx)
        root = find(keys[0])
        for k in keys[1:]:
            rk = find(k)
            if rk != root:
                parent[rk] = root
                realtors.setdefault(root, set()).update(realtors.pop(rk, set()))
        root = find(keys[0])
        realtors.setdefault(root, set()).add(rt)
        seen.append(keys)
    counts = {}
    for keys in seen:
        n = len(realtors.get(find(keys[0]), ()))
        for k in keys:
            counts[k] = n
    if stamp is not None:
        with _SOLO_LOCK:
            _SOLO_CACHE["stamp"] = stamp
            _SOLO_CACHE["counts"] = counts
    return counts


def comp_solo(addr, dong, status="", counts=None, lat=None, lng=None):
    """이 매물의 단독 표시 — '' 없음 · '1' 단독 · '2' 단독(추정) · '3' 단독(2곳).

    묶음에 중개업소가 1곳만 올렸으면 주소 확인 시 '1', 번지 없이 추정이면 '2',
    같은 묶음에 업소 2곳만 올렸으면 '3'. 3곳 이상이면 단독이 아니다('').
    """
    if str(status or COMP_STATUS_ON) == COMP_STATUS_GONE:
        return ""
    keys = _solo_keys(dong, addr, lat, lng)
    if not keys:
        return ""
    counts = solo_counts() if counts is None else counts
    n = counts.get(keys[0], 0)
    if n == 1:
        return "1" if keys[0].startswith("A:") else "2"
    if n == 2:
        return "3"
    return ""


def comp_payload(day="", limit=2500, offset=0):
    """경쟁 매물 목록.

    - day 가 없거나 "all" 이면: 최근 30일을 매물번호(article_no) 기준으로 합쳐 1건씩만.
    - day 가 날짜(2026-12-11)면: 그 날짜(snap_date) 자료만.
    """
    limit = max(1, min(int(limit or 2500), 3000))
    offset = max(0, int(offset or 0))
    day = clean(day, 10)
    cte, cparams, cutoff = _comp_recent_cte()
    if not cte:
        return dict(ok=True, date="", dates=[], total=0, cols=COMP_COLS,
                    items=[], offset=0, limit=limit,
                    by_realtor=[], by_dong={}, by_type={}, by_trade={}, synced_at="")

    per_day = [
        {"date": r["snap_date"], "total": r["n"]}
        for r in q(
            "SELECT snap_date, COUNT(*) AS n FROM competitors WHERE snap_date >= ? "
            "GROUP BY snap_date ORDER BY snap_date DESC", (cutoff,)
        )
    ]
    merged_total = q(cte + "SELECT COUNT(*) AS n FROM dedup WHERE rn=1", cparams)[0]["n"]
    dates_out = [{"date": "all", "total": merged_total}] + per_day

    if not day or day == "all":
        prefix, source, params = cte, "FROM dedup WHERE rn=1", cparams
        # 활성 매물은 최신순(수집일 → 매물번호 → id), 계약·종료(노출종료) 매물은 목록 맨 아래로.
        order = ("ORDER BY CASE WHEN status='노출종료' THEN 1 ELSE 0 END, "
                 "snap_date DESC, LENGTH(article_no) DESC, article_no DESC, id DESC")
        day_out = "all"
    elif re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        prefix, source, params = "", "FROM competitors WHERE snap_date=?", (day,)
        order = ("ORDER BY CASE WHEN status='노출종료' THEN 1 ELSE 0 END, "
                 "snap_date DESC, LENGTH(article_no) DESC, article_no DESC, id DESC")
        day_out = day
    else:
        return dict(ok=True, date="", dates=dates_out, total=0, cols=COMP_COLS,
                    items=[], offset=0, limit=limit,
                    by_realtor=[], by_dong={}, by_type={}, by_trade={}, synced_at="")

    def one(select_sql, tail=""):
        return q(f"{prefix} {select_sql} {source} {tail}".strip(), params)

    total = one("SELECT COUNT(*) AS n")[0]["n"]
    rows = q(
        f"{prefix} SELECT * {source} {order} LIMIT ? OFFSET ?",
        params + (limit, offset),
    )
    scounts = solo_counts()
    items_out = []
    for r in rows:
        it = comp_item(r)
        it["so"] = comp_solo(r["addr"], r["dong"], r["status"], scounts, r["lat"], r["lng"])
        items_out.append([it[k] for k in COMP_COLS])
    by_realtor = [
        {"name": r["realtor"], "n": r["n"]}
        for r in one("SELECT realtor, COUNT(*) AS n", "GROUP BY realtor")
    ]
    by_realtor.sort(key=lambda x: (-x["n"], x["name"]))
    by_dong = {r["dong"]: r["n"] for r in one("SELECT dong, COUNT(*) AS n", "GROUP BY dong")}
    by_type = {r["type"]: r["n"] for r in one("SELECT type, COUNT(*) AS n", "GROUP BY type")}
    by_trade = {r["trade"]: r["n"] for r in one("SELECT trade, COUNT(*) AS n", "GROUP BY trade")}
    last = one("SELECT MAX(synced_at) AS s")
    return dict(
        ok=True, date=day_out, dates=dates_out, total=total, cols=COMP_COLS,
        items=items_out,
        offset=offset, limit=limit,
        by_realtor=by_realtor, by_dong=by_dong, by_type=by_type, by_trade=by_trade,
        synced_at=(last[0]["s"] if last and last[0]["s"] else ""),
    )


@app.get("/api/competitors")
def competitors_list():
    init_db()
    day = clean(request.args.get("date"), 10)
    try:
        offset = max(0, int(request.args.get("offset") or 0))
    except ValueError:
        offset = 0
    try:
        limit = int(request.args.get("limit") or 2500)
    except ValueError:
        limit = 2500
    return jsonify(**comp_payload(day, limit, offset))


def _norm_comp(it, day, now):
    realtor = clean(pick(it, "r", "realtor", "중개업소", "agent"), 80)
    no = clean(pick(it, "n", "no", "article_no", "매물번호"), 40)
    if not realtor and not no:
        return None
    lat = as_float(pick(it, "la", "lat", "latitude", "위도"))
    lng = as_float(pick(it, "ln", "lng", "lon", "longitude", "경도"))
    return (
        day, no, realtor,
        clean(pick(it, "d", "dong", "동"), 20),
        clean(pick(it, "a", "addr", "address", "위치", "주소"), 160),
        lat if lat else None, lng if lng else None,
        clean(pick(it, "t", "type", "유형"), 20),
        clean(pick(it, "b", "btype", "건물유형"), 30),
        clean(pick(it, "tr", "trade", "거래"), 10),
        clean(pick(it, "p", "price", "가격"), 40),
        as_float(pick(it, "e", "area_excl", "전용면적", "전용㎡")),
        as_float(pick(it, "py", "pyeong", "전용평수", "전용평")),
        clean(pick(it, "f", "floor", "층"), 20),
        clean(pick(it, "dr", "dir", "향"), 10),
        clean(pick(it, "cd", "confirm", "확인일"), 10),
        clean(pick(it, "s", "desc", "memo", "설명"), 160),
        comp_elevator(it),
        clean(pick(it, "u", "url", "source_url", "원본"), 400),
        now,
        COMP_STATUS_ON,   # 모니터링에 다시 잡힌 매물은 항상 '노출중'으로 되돌린다
        "",               # gone_date 도 비운다
    )


COMP_INSERT = """INSERT INTO competitors
   (snap_date,article_no,realtor,dong,addr,lat,lng,type,btype,trade,price,
    area_excl,pyeong,floor,dir,confirm_date,memo,elevator,source_url,synced_at,
    status,gone_date)
   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"""


def _save_competitors(day, items, mode="replace"):
    """그 날짜의 경쟁 매물을 저장한다.

    중복은 매물번호(article_no)로만 가린다. 같은 주소·같은 물건에 다른 부동산이
    올린 매물은 매물번호가 다르므로 부동산마다 한 줄씩 모두 저장한다.
    매물번호가 없는 자료만 부동산·주소·거래·가격이 같은 줄을 한 번으로 줄인다.
    """
    now = now_iso()
    recs, seen, seen_no = [], set(), set()
    for it in items:
        if not isinstance(it, dict):
            continue
        rec = _norm_comp(it, day, now)
        if rec is None:
            continue
        if rec[1]:
            # (snap_date, article_no) 는 유일 — 같은 번호가 한 배치에 두 번 오면 한 줄만 남긴다.
            if rec[1] in seen_no:
                continue
            seen_no.add(rec[1])
        else:
            sig = (rec[2], rec[3], rec[4], rec[9], rec[10])
            if sig in seen:
                continue
            seen.add(sig)
        recs.append(rec)
    with tx():
        if mode == "replace":
            x("DELETE FROM competitors WHERE snap_date=?", (day,))
        else:
            # 같은 매물번호가 이미 있으면 지우고 새 값으로 넣는다(append = 최신값 갱신).
            nos = [r[1] for r in recs if r[1]]
            for i in range(0, len(nos), 400):
                chunk = nos[i:i + 400]
                marks = ",".join(["?"] * len(chunk))
                x(f"DELETE FROM competitors WHERE snap_date=? AND article_no IN ({marks})",
                  tuple([day] + chunk))
        if recs:
            x(COMP_INSERT, many=recs)
        # 30일 롤링 보관: 기준일 포함 최근 30일만 남기고 31일차 이전 데이터 자동 삭제
        cutoff = (datetime.strptime(day, "%Y-%m-%d").date() - timedelta(days=29)).isoformat()
        x("DELETE FROM competitors WHERE snap_date < ?", (cutoff,))
    total = q("SELECT COUNT(*) AS n FROM competitors WHERE snap_date=?", (day,))[0]["n"]
    return len(recs), total


@app.post("/api/competitors/sync")
def competitors_sync():
    """{date, items:[...], mode} — 그 날짜의 경쟁 매물을 저장/갱신한다.

    매일 낮 12시 모니터링이 끝난 뒤 이 주소로 밀어 넣으면 웹에서도 최신이 된다.
    """
    init_db()
    d = request.get_json(silent=True) or {}
    day = clean(d.get("date"), 10)
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day or ""):
        return jsonify(ok=False, error="date는 2026-12-11 형식으로 보내 주세요."), 400
    items = d.get("items")
    if not isinstance(items, list) or not items:
        return jsonify(ok=False, error="items가 비어 있습니다."), 400
    if len(items) > 3000:
        return jsonify(ok=False, error="한 번에 3000건까지 저장합니다. 날짜를 나눠 보내 주세요."), 400
    mode = "append" if str(d.get("mode") or "").lower() == "append" else "replace"
    synced, total = _save_competitors(day, items, mode)
    return jsonify(ok=True, date=day, mode=mode, synced=synced, total=total,
                   synced_at=now_iso())


@app.post("/api/competitors/mark-gone")
def competitors_mark_gone():
    """경쟁 매물을 계약·노출종료로 표시한다.

    본문: {"date": "2026-12-12", "article_nos": ["12345", ...]}
      → 그 매물번호들의 status='노출종료', gone_date=date
    undo: true 를 같이 보내면 반대로 '노출중'으로 되돌린다.
    (같은 매물번호가 다시 /api/competitors/sync 로 들어오면 자동으로 노출중이 된다)
    """
    init_db()
    if not is_admin():
        return jsonify(ok=False, error="관리자만 표시할 수 있습니다."), 403
    d = request.get_json(silent=True) or {}
    undo = bool(d.get("undo"))
    day = clean(d.get("date"), 10)
    if not undo and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day or ""):
        return jsonify(ok=False, error="date는 2026-12-12 형식으로 보내 주세요."), 400
    if undo:
        day = ""

    raw = d.get("article_nos")
    if isinstance(raw, (str, int)):
        raw = [raw]
    if not isinstance(raw, list) or not raw:
        return jsonify(ok=False, error="article_nos가 비어 있습니다."), 400
    nos = []
    for v in raw:
        s = str(v if v is not None else "").strip()[:40]
        if s and s not in nos:
            nos.append(s)
    if not nos:
        return jsonify(ok=False, error="article_nos가 비어 있습니다."), 400
    if len(nos) > 3000:
        return jsonify(ok=False, error="한 번에 3000건까지 표시할 수 있습니다."), 400

    status = COMP_STATUS_ON if undo else COMP_STATUS_GONE
    updated = 0
    with tx():
        for i in range(0, len(nos), 400):
            chunk = nos[i:i + 400]
            marks = ",".join(["?"] * len(chunk))
            updated += x(
                f"UPDATE competitors SET status=?, gone_date=? WHERE article_no IN ({marks})",
                tuple([status, day] + chunk),
            )
    return jsonify(ok=True, date=day, status=status, updated=updated,
                   requested=len(nos), article_nos=nos, synced_at=now_iso())


# ---------------------------------------------------------------- 주택
#
# 송파구 주택(다세대·다가구·연립·단독) 전세·월세·매매. 매일 낮 12시 모니터링이 모은
# 자료를 POST /api/housing/sync 로 밀어 넣고, `주택` 탭은 GET /api/housing 으로 읽는다.
# 경쟁 매물과 같은 방식: 30일만 보관하고, 같은 매물번호는 한 건으로 합친다.


def _housing_cutoff(days=30):
    """가장 최근 수집일을 기준으로 최근 N일 구간을 잡는다. (없으면 "", "")"""
    last = q("SELECT MAX(collect_date) AS d FROM housing")
    latest = (last[0]["d"] if last and last[0]["d"] else "") or ""
    if not latest:
        return "", ""
    cutoff = (datetime.strptime(latest, "%Y-%m-%d").date()
              - timedelta(days=max(1, int(days)) - 1)).isoformat()
    return cutoff, latest


FIN_ARTICLE_URL = "https://fin.land.naver.com/articles/"


def naver_article_url(no, url):
    """네이버 매물 원본 주소. 매물번호가 있으면 지금 바로 열리는 주소로 만든다.

    2026-12 중순부터 `new.land.naver.com/houses?…&articleNo=…` 나
    `…/offices?…&articleNo=…` 는 articleNo 를 버리고 그 동네 목록만 열어,
    `원본`을 눌러도 매물 상세가 뜨지 않았다(구 PC 부동산도 12월 23일 종료).
    네이버가 매물 상세를 옮긴 `fin.land.naver.com/articles/{매물번호}` 는 그대로 열린다.
    """
    no = re.sub(r"\s+", "", str(no or ""))
    if re.fullmatch(r"\d{6,}", no):
        return FIN_ARTICLE_URL + no
    return str(url or "").strip()


def housing_item(r):
    return {
        "no": (r["article_no"] or article_no_text(r["source_url"])),
        "date": r["collect_date"], "dong": r["dong"], "addr": r["addr"],
        "lat": r["lat"], "lng": r["lng"], "htype": r["house_type"], "deal": r["deal"],
        "price": r["price_txt"], "deposit": r["deposit"], "rent": r["rent"],
        "m2": r["area_m2"], "py": r["area_py"], "floor": r["floor"], "dir": r["direction"],
        "title": r["title"], "desc": r["desc_txt"], "realtor": r["realtor"],
        "url": naver_article_url(r["article_no"], r["source_url"]), "status": r["status"],
        "st": (r.get("status") or HOUSE_STATUS_ON), "gd": (r.get("gone_date") or ""),
    }


def housing_payload(days=30, include_all=False):
    """주택 목록 + 동·유형·거래별 건수. include_all=True 면 기간 없이 전부."""
    cutoff, _latest = _housing_cutoff(days)
    if include_all:
        source, params, cutoff_out = "FROM housing", (), ""
    elif cutoff:
        source, params, cutoff_out = "FROM housing WHERE collect_date >= ?", (cutoff,), cutoff
    else:
        return dict(ok=True, mode="30d", days=days, cutoff="", total=0, items=[],
                    by_dong={}, by_type={}, by_deal={}, updated_at="",
                    types=HOUSE_TYPES, deals=HOUSE_DEALS)
    # 활성 매물은 최신순, 계약·종료(노출종료) 매물은 목록 맨 아래로
    # 최신순: 수집일 → 매물번호(등록이 늦을수록 큰 번호) → id
    rows = q(
        f"SELECT * {source} ORDER BY CASE WHEN status='노출종료' THEN 1 ELSE 0 END, "
        "collect_date DESC, LENGTH(article_no) DESC, article_no DESC, id DESC",
        params,
    )
    items = [housing_item(r) for r in rows]
    by_dong, by_type, by_deal = {}, {}, {}
    for it in items:
        if it["dong"]:
            by_dong[it["dong"]] = by_dong.get(it["dong"], 0) + 1
        if it["htype"]:
            by_type[it["htype"]] = by_type.get(it["htype"], 0) + 1
        if it["deal"]:
            by_deal[it["deal"]] = by_deal.get(it["deal"], 0) + 1
    last = q(f"SELECT MAX(synced_at) AS s {source}", params)
    return dict(
        ok=True, mode=("all" if include_all else "30d"), days=days, cutoff=cutoff_out,
        total=len(items), items=items,
        by_dong=by_dong, by_type=by_type, by_deal=by_deal,
        types=HOUSE_TYPES, deals=HOUSE_DEALS,
        updated_at=(last[0]["s"] if last and last[0]["s"] else ""),
    )


@app.get("/api/housing")
def housing_list():
    """주택 목록. ?days=30(기본) 또는 ?days=all(전체)."""
    init_db()
    raw = (request.args.get("days") or "30").strip().lower()
    include_all = raw in ("all", "0", "전체")
    days = 30
    if not include_all:
        try:
            days = max(1, min(int(raw), 365))
        except ValueError:
            days = 30
    return jsonify(**housing_payload(days, include_all))


def _money_man(v):
    """'2억 3,000' · '23000' · 23000 → 23000(만원). 못 읽으면 None."""
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        try:
            return int(round(float(v)))
        except (TypeError, ValueError):
            return None
    s = re.sub(r"[,\s원]", "", str(v))
    if not s:
        return None
    m = re.fullmatch(r"(\d+(?:\.\d+)?)억(?:([\d.]+))?", s)
    if m:
        return int(round(float(m.group(1)) * 10000 + float(m.group(2) or 0)))
    m = re.fullmatch(r"\d+(?:\.\d+)?", s)
    if m:
        return int(round(float(s)))
    return None


def _house_type(v, text=""):
    """다세대·다가구·연립·단독 중 하나로 맞춘다. 못 정하면 ''."""
    for src in (v, text):
        s = re.sub(r"\s+", "", str(src or ""))
        for k in HOUSE_TYPES:
            if k in s:
                return k
        if "빌라" in s or "연립주택" in s:
            return "다세대"
    return ""


def _house_deal(v, text=""):
    """전세·월세·매매 중 하나로 맞춘다. 못 정하면 ''."""
    for src in (v, text):
        s = re.sub(r"\s+", "", str(src or ""))
        if "매매" in s:
            return "매매"
        if "반전세" in s:
            return "월세"
        if "전세" in s:
            return "전세"
        if "월세" in s:
            return "월세"
    return ""


HOUSING_INSERT = """INSERT INTO housing
   (article_no,collect_date,dong,addr,lat,lng,house_type,deal,price_txt,deposit,rent,
    area_m2,area_py,floor,direction,title,desc_txt,realtor,source_url,status,gone_date,synced_at)
   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"""


def _norm_housing(it, day, now):
    no = clean(pick(it, "n", "no", "article_no", "매물번호", "게시글번호"), 40)
    title = clean(pick(it, "title", "제목", "매물명", "name", "t"), 120)
    desc = clean(pick(it, "desc", "desc_txt", "특징", "설명", "memo", "s"), 600)
    addr = clean(pick(it, "a", "addr", "address", "주소", "위치"), 160)
    realtor = clean(pick(it, "r", "realtor", "부동산", "중개업소", "agent"), 80)
    if not (no or title or addr):
        return None
    price = clean(pick(it, "p", "price", "price_txt", "가격", "금액"), 40)
    dep = _money_man(pick(it, "deposit", "보증금"))
    rent = _money_man(pick(it, "rent", "월세", "월임대료"))
    if dep is None and rent is None and price:
        if "/" in price:
            head, tail = price.split("/", 1)
            dep, rent = _money_man(head), _money_man(tail)
        else:
            dep = _money_man(price)
    m2 = as_float(pick(it, "e", "area_m2", "전용면적", "면적", "㎡", "m2"))
    py = as_float(pick(it, "py", "pyeong", "area_py", "전용평", "평"))
    if not py and m2:
        py = round(m2 / PYEONG, 1)
    if not m2 and py:
        m2 = round(py * PYEONG, 1)
    lat = as_float(pick(it, "la", "lat", "latitude", "위도"))
    lng = as_float(pick(it, "ln", "lng", "lon", "longitude", "경도"))
    return (
        no, day,
        clean(pick(it, "d", "dong", "동"), 20),
        addr,
        lat if lat else None, lng if lng else None,
        _house_type(pick(it, "ht", "house_type", "건물유형"), title + " " + desc),
        _house_deal(pick(it, "tr", "deal", "거래", "거래유형"), title + " " + desc),
        price, dep, rent, m2, py,
        clean(pick(it, "f", "floor", "층"), 20),
        clean(pick(it, "dr", "dir", "direction", "향", "방향"), 12),
        title, desc, realtor,
        naver_article_url(no, clean(pick(it, "u", "url", "source_url", "원본", "링크"), 400)),
        HOUSE_STATUS_ON, "", now,
    )


def _save_housing(day, items, mode="replace"):
    """그 날짜의 주택 매물을 저장한다. append 는 같은 매물번호를 새 값으로 갈아끼운다."""
    now = now_iso()
    recs, seen = [], set()
    for it in items:
        if not isinstance(it, dict):
            continue
        rec = _norm_housing(it, day, now)
        if rec is None:
            continue
        # 중복은 매물번호로만 가린다. 같은 주소에 다른 부동산이 올린 매물은
        # 매물번호가 다르므로 부동산마다 한 줄씩 모두 남긴다.
        # 매물번호가 없을 때만 동·주소·거래·가격·부동산·제목이 모두 같은 줄을 줄인다.
        if rec[0]:
            sig = ("n", rec[0])
        else:
            sig = ("s", rec[2], rec[3], rec[7], rec[8], rec[17], rec[15])
        if sig in seen:
            continue
        seen.add(sig)
        recs.append(rec)
    with tx():
        if mode == "replace":
            x("DELETE FROM housing WHERE collect_date=?", (day,))
        nos = [r[0] for r in recs if r[0]]
        for i in range(0, len(nos), 400):
            chunk = nos[i:i + 400]
            marks = ",".join(["?"] * len(chunk))
            x(f"DELETE FROM housing WHERE article_no IN ({marks})", tuple(chunk))
        if recs:
            x(HOUSING_INSERT, many=recs)
        # 30일 롤링 보관: 기준일 포함 최근 30일만 남긴다.
        cutoff = (datetime.strptime(day, "%Y-%m-%d").date() - timedelta(days=29)).isoformat()
        x("DELETE FROM housing WHERE collect_date < ?", (cutoff,))
    total = q("SELECT COUNT(*) AS n FROM housing WHERE collect_date=?", (day,))[0]["n"]
    return len(recs), total


@app.post("/api/housing/sync")
def housing_sync():
    """{date, items:[...], mode:"append"|"replace"} — 그 날짜의 주택 매물을 저장한다.

    매일 낮 12시 모니터링이 끝난 뒤 X-Admin-Pin 헤더와 함께 밀어 넣으면 웹에 반영된다.
    item 키는 짧은 이름(n·d·a·ht·tr·p·e·py·f·dr·u)과 긴 이름(article_no·dong·addr …) 모두 받는다.
    """
    init_db()
    d = request.get_json(silent=True) or {}
    day = clean(d.get("date"), 10)
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day or ""):
        return jsonify(ok=False, error="date는 2026-12-13 형식으로 보내 주세요."), 400
    items = d.get("items")
    if not isinstance(items, list) or not items:
        return jsonify(ok=False, error="items가 비어 있습니다."), 400
    if len(items) > 3000:
        return jsonify(ok=False, error="한 번에 3000건까지 저장합니다. 날짜를 나눠 보내 주세요."), 400
    mode = "append" if str(d.get("mode") or "").lower() == "append" else "replace"
    synced, total = _save_housing(day, items, mode)
    return jsonify(ok=True, date=day, mode=mode, synced=synced, total=total,
                   synced_at=now_iso())


@app.post("/api/housing/mark-gone")
def housing_mark_gone():
    """광고가 내려간 주택 매물을 '노출종료'로 표시한다(지우지 않는다).

    본문: {"date": "2026-12-14", "article_nos": ["2667...", ...]}
      → 주택에서 그 매물번호들의 status='노출종료', gone_date=date
    undo: true 를 보내면 '노출중'으로 되돌리고 gone_date 를 비운다.
    (같은 매물이 /api/housing/sync 로 다시 들어오면 자동으로 '노출중'이 된다)
    """
    init_db()
    if not is_admin():
        return jsonify(ok=False, error="관리자만 표시할 수 있습니다."), 403
    d = request.get_json(silent=True) or {}
    undo = bool(d.get("undo"))
    day = clean(d.get("date"), 10)
    if not undo and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day or ""):
        return jsonify(ok=False, error="date는 2026-12-14 형식으로 보내 주세요."), 400
    if undo:
        day = ""
    nos = _norm_article_nos(d.get("article_nos"))
    if not nos:
        return jsonify(ok=False, error="article_nos가 비어 있습니다."), 400
    if len(nos) > 3000:
        return jsonify(ok=False, error="한 번에 3000건까지 표시할 수 있습니다."), 400

    status = HOUSE_STATUS_ON if undo else HOUSE_STATUS_GONE
    updated = 0
    with tx():
        for i in range(0, len(nos), 400):
            chunk = nos[i:i + 400]
            marks = ",".join(["?"] * len(chunk))
            updated += x(
                f"UPDATE housing SET status=?, gone_date=? WHERE article_no IN ({marks})",
                tuple([status, day] + chunk),
            )
    return jsonify(ok=True, date=day, status=status, updated=updated,
                   requested=len(nos), article_nos=nos, synced_at=now_iso())


@app.post("/api/purge-gone")
def purge_gone():
    """`노출종료`로 표시한 지 30일이 지난 매물을 정리(삭제)한다.

    본문(둘 다 생략 가능): {"date": "2026-12-14", "days": 30}
      → 경쟁 매물·주택·내 매물에서 status='노출종료' 이고 gone_date 가
        `date - days` 이전인 행을 지운다.
    내 매물은 네이버 매물번호(source_url)로 연동된 것만 대상이다 — 직접 등록한
    매물은 매물번호가 없어 남는다. 매일 12시 업데이트 끝에 한 번 부르면 된다.
    """
    init_db()
    if not is_admin():
        return jsonify(ok=False, error="관리자만 정리할 수 있습니다."), 403
    d = request.get_json(silent=True) or {}
    base = clean(d.get("date"), 10) or datetime.now(KST).strftime("%Y-%m-%d")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", base):
        return jsonify(ok=False, error="date는 2026-12-14 형식으로 보내 주세요."), 400
    try:
        days = max(1, int(d.get("days") or GONE_PURGE_DAYS))
    except (TypeError, ValueError):
        days = GONE_PURGE_DAYS
    cutoff = (datetime.strptime(base, "%Y-%m-%d").date() - timedelta(days=days)).isoformat()

    deleted = {"competitors": 0, "housing": 0, "listings": 0}
    with tx():
        deleted["competitors"] = x(
            "DELETE FROM competitors WHERE status=? AND gone_date<>'' AND gone_date<=?",
            (COMP_STATUS_GONE, cutoff),
        )
        deleted["housing"] = x(
            "DELETE FROM housing WHERE status=? AND gone_date<>'' AND gone_date<=?",
            (HOUSE_STATUS_GONE, cutoff),
        )
        rows = q(
            "SELECT id, source_url FROM listings "
            "WHERE status=? AND gone_date<>'' AND gone_date<=?",
            (LISTING_STATUS_GONE, cutoff),
        )
        ids = [r["id"] for r in rows if article_no_of(r["source_url"])]
        for i in range(0, len(ids), 400):
            chunk = ids[i:i + 400]
            marks = ",".join(["?"] * len(chunk))
            deleted["listings"] += x(f"DELETE FROM listings WHERE id IN ({marks})", tuple(chunk))
    return jsonify(ok=True, date=base, days=days, cutoff=cutoff, deleted=deleted,
                   synced_at=now_iso())


# ---------------------------------------------------------------- 네이버 매물번호 조회
#
# 매물번호 하나(또는 네이버부동산 링크)로 `내 매물`·`경쟁 매물`·`주택`을 한 번에 찾는다.
# 화면 위 조회줄이 GET /api/article-lookup 을 부르고, DB에 없으면 네이버 매물 페이지의
# 제목·설명만 살짝 읽어 와 "아직 우리 DB에 없는 매물"임을 보여 준다. 읽기는 실패해도
# 조회 자체를 깨뜨리지 않는다.

ARTICLE_NO_RE = re.compile(r"(?<!\d)(\d{6,})(?!\d)")


def article_no_in(text):
    """입력에서 네이버 매물번호(6자리 이상 숫자)를 꺼낸다. 못 찾으면 ''.

    숫자만(`2664323309`), fin·m·new.land 링크(`/articles/2664323309`,
    `/article/info/2664323309`, `?articleNo=2664323309`), "매물 2664323309"처럼
    글 속에 번호만 있는 경우까지 받는다. 주소에서 번호를 꺼내는 규칙은
    위의 `article_no_text` 것을 그대로 쓰고, 여기서는 숫자만 입력하거나
    글 속에 넣은 경우를 더 받아 준다.
    """
    s = re.sub(r"\s+", "", str(text or ""))
    if not s:
        return ""
    if re.fullmatch(r"\d{6,}", s):
        return s
    no = article_no_text(s)
    if no:
        return no
    m = ARTICLE_NO_RE.search(s)
    return m.group(1) if m else ""


NAVER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36")


_META_CHARSET_RE = re.compile(
    r"""<meta[^>]+charset\s*=\s*["']?\s*([A-Za-z0-9_\-]+)""", re.I)


def _page_text(r, limit=400000):
    """응답 본문을 글자로 꺼낸다(앞 limit 바이트만).

    서버가 Content-Type에 charset을 안 적어 주면 requests는 ISO-8859-1로 읽어,
    UTF-8 한글이 깨진다. 그때는 본문 앞 4KB의 <meta charset>을 보고,
    그것도 없으면 UTF-8로 읽는다.
    """
    raw = getattr(r, "content", None) or b""
    if not raw:
        # 내용이 없는 시험용 응답 등 — 이미 글자로 받아 둔 것이 있으면 그대로 쓴다.
        return (getattr(r, "text", "") or "")[:limit]
    raw = raw[:limit]
    enc = (getattr(r, "encoding", "") or "").strip()
    if not enc or enc.lower() in ("iso-8859-1", "latin-1", "latin1"):
        m = _META_CHARSET_RE.search(raw[:4096].decode("ascii", "ignore"))
        enc = (m.group(1) if m else "") or "utf-8"
    try:
        return raw.decode(enc, errors="replace")
    except (LookupError, UnicodeError):
        # 모르는 charset 이름이거나 바이트가 그 charset과 맞지 않을 때 — UTF-8로 한 번 더
        return raw.decode("utf-8", errors="replace")


def _og_value(html_text, *names):
    """<meta property="og:title" content="..."> 같은 값을 꺼낸다(속성 순서 무관)."""
    for name in names:
        n = re.escape(name)
        for pat in (
            r"""<meta[^>]+(?:property|name)=["']""" + n + r"""["'][^>]*content=["']([^"']*)""",
            r"""<meta[^>]+content=["']([^"']*)["'][^>]*(?:property|name)=["']""" + n + r"""["']""",
        ):
            m = re.search(pat, html_text, re.I)
            if m:
                v = re.sub(r"\s+", " ", html_unescape(m.group(1))).strip()
                if v:
                    return v
    return ""


def naver_article_preview(no):
    """네이버 매물 페이지에서 제목·설명만 읽어 본다. 어떤 이유든 실패하면 조용히 포기.

    네이버부동산은 로그인·차단 화면을 돌려 줄 수 있어, 4초 안에 못 읽으면 그만둔다.
    이 함수는 조회 API를 절대 실패시키지 않는다 — 결과의 external.ok 로만 알린다.
    """
    url = FIN_ARTICLE_URL + str(no)
    out = {"ok": False, "url": url, "title": "", "description": "", "error": ""}
    try:
        r = requests.get(
            url,
            headers={"User-Agent": NAVER_UA, "Accept-Language": "ko-KR,ko;q=0.9"},
            timeout=4,
        )
    except Exception as e:
        out["error"] = "네이버에 연결하지 못했습니다"
        app.logger.info("매물 미리보기 연결 실패 %s: %s", no, e)
        return out
    if r.status_code != 200:
        out["error"] = "네이버 응답 " + str(r.status_code)
        return out
    text = _page_text(r)
    out["title"] = _og_value(text, "og:title", "twitter:title")
    out["description"] = _og_value(text, "og:description", "description")
    out["ok"] = bool(out["title"] or out["description"])
    if not out["ok"]:
        out["error"] = "페이지에서 매물 정보를 읽지 못했습니다"
    return out


def _art_area(py=None, m2=None):
    """평·㎡ 둘 다 돌려준다. 하나만 있으면 환산한다. (평, ㎡)"""
    p = as_float(py)
    m = as_float(m2)
    if not p and m:
        p = m / PYEONG
    if not m and p:
        m = p * PYEONG
    return (round(p, 1) if p else None, round(m, 1) if m else None)


def _art_listing(r, no):
    py, m2 = _art_area(r.get("pyeong"))
    real = article_no_in(r.get("source_url")) or no
    return {
        "kind": "listing", "kind_label": "내 매물",
        "id": r["id"], "article_no": real, "exact": real == no,
        "name": r["name"], "addr": r["addr"], "dong": r["dong"],
        "type": r["type"], "trade": r["trade"], "price": r["price"],
        "pyeong": py, "m2": m2, "floor": r["floor"],
        "status": r["status"] or "", "gone": r["status"] == LISTING_STATUS_GONE,
        "realtor": "", "agent": r["agent"] or "",
        "memo": r["memo"] or "", "date": str(r["updated_at"] or "")[:10],
        "source_url": r["source_url"] or "",
        "naver_url": FIN_ARTICLE_URL + real,
    }


def _art_comp(r, no):
    py, m2 = _art_area(r.get("pyeong"), r.get("area_excl"))
    real = str(r["article_no"] or "").strip() or article_no_in(r.get("source_url")) or no
    return {
        "kind": "competitor", "kind_label": "경쟁 매물",
        "id": r["id"], "article_no": real, "exact": real == no,
        "name": "", "addr": r["addr"], "dong": r["dong"],
        "type": r["btype"] or r["type"], "trade": r["trade"], "price": r["price"],
        "pyeong": py, "m2": m2, "floor": r["floor"],
        "status": r["status"] or COMP_STATUS_ON,
        "gone": (r["status"] or "") == COMP_STATUS_GONE,
        "realtor": r["realtor"], "agent": "",
        "memo": r["memo"] or "", "date": r["snap_date"] or "",
        "source_url": r["source_url"] or "",
        "naver_url": FIN_ARTICLE_URL + real,
    }


def _art_house(r, no):
    py, m2 = _art_area(r.get("area_py"), r.get("area_m2"))
    real = str(r["article_no"] or "").strip() or article_no_in(r.get("source_url")) or no
    return {
        "kind": "housing", "kind_label": "주택",
        "id": r["id"], "article_no": real, "exact": real == no,
        "name": r["title"], "addr": r["addr"], "dong": r["dong"],
        "type": r["house_type"], "trade": r["deal"], "price": r["price_txt"],
        "pyeong": py, "m2": m2, "floor": r["floor"],
        "status": r["status"] or HOUSE_STATUS_ON,
        "gone": (r["status"] or "") == HOUSE_STATUS_GONE,
        "realtor": r["realtor"], "agent": "",
        "memo": r["desc_txt"] or "", "date": r["collect_date"] or "",
        "source_url": r["source_url"] or "",
        "naver_url": FIN_ARTICLE_URL + real,
    }


def _art_latest(rows, limit=20):
    """같은 매물번호의 여러 날 자료는 가장 최근(먼저 온) 한 건만 남긴다."""
    out, seen = [], set()
    for r in rows:
        key = str(r.get("article_no") or "").strip() or "id:" + str(r.get("id"))
        if key in seen:
            continue
        seen.add(key)
        out.append(r)
        if len(out) >= limit:
            break
    return out


def _art_order(items):
    """매물번호가 꼭 맞는 것 먼저, 그 안에서는 최신순."""
    items.sort(key=lambda it: str(it.get("date") or ""), reverse=True)
    items.sort(key=lambda it: 0 if it.get("exact") else 1)
    return items


def _article_lookup_payload(raw):
    """매물번호·네이버 링크 하나로 내 매물·경쟁 매물·주택을 찾은 결과(딕셔너리).

    `/api/article-lookup` 과 `/api/smart-match`(매물번호만 넣었을 때)가 함께 쓴다.
    번호를 못 읽으면 ok:false + error 만 담아 돌려주고(부르는 쪽이 400), 찾지 못해도
    200 + found:false 로 답하며 그때만 네이버 페이지의 제목·설명을 시도해 본다.
    """
    no = article_no_in(raw)
    if not no:
        return {"ok": False,
                "error": "네이버부동산 매물번호(숫자 6자리 이상) 또는 매물 링크를 입력해 주세요."}

    like = "%" + no + "%"
    lrows = q(
        "SELECT * FROM listings WHERE source_url LIKE ? ORDER BY id DESC", (like,)
    )
    crows = q(
        "SELECT * FROM competitors WHERE article_no=? OR source_url LIKE ? "
        "ORDER BY snap_date DESC, id DESC", (no, like)
    )
    hrows = q(
        "SELECT * FROM housing WHERE article_no=? OR source_url LIKE ? "
        "ORDER BY collect_date DESC, id DESC", (no, like)
    )

    listings_out = _art_order([_art_listing(r, no) for r in _art_latest(lrows)])
    comps_out = _art_order([_art_comp(r, no) for r in _art_latest(crows)])
    houses_out = _art_order([_art_house(r, no) for r in _art_latest(hrows)])
    total = len(listings_out) + len(comps_out) + len(houses_out)

    naver_url = FIN_ARTICLE_URL + no
    if total:
        external = {"ok": False, "url": naver_url, "title": "", "description": "",
                    "skipped": True}
    else:
        external = naver_article_preview(no)
        external["skipped"] = False

    return dict(
        ok=True, q=raw, article_no=no, naver_url=naver_url,
        found=total > 0, total=total,
        counts={"listings": len(listings_out), "competitors": len(comps_out),
                "housing": len(houses_out)},
        listings=listings_out, competitors=comps_out, housing=houses_out,
        external=external,
    )


@app.get("/api/article-lookup")
def article_lookup():
    """?q=매물번호 또는 네이버 링크 → 내 매물·경쟁 매물·주택에서 찾은 결과.

    로그인은 `_guard`(before_request)가 다른 /api/* 와 똑같이 막는다.
    찾지 못해도 200 + found:false 로 답하고, 그때만 네이버 페이지의 제목·설명을
    시도해 본다(실패하면 external.ok:false).
    """
    init_db()
    raw = (request.args.get("q") or "").strip()
    payload = _article_lookup_payload(raw)
    if payload.get("ok") is False:
        return jsonify(**payload), 400
    return jsonify(**payload)


# ---------------------------------------------------------------- 말로 한 번에 조건 매칭
#
# "석촌동 15평 2천에 150" 처럼 말로 하거나 글로 적은 조건을 읽어, 내 매물·경쟁 매물·주택을
# 한 번에 훑어 조건에 맞는 매물을 점수순으로 돌려준다. 화면 위 조회줄의 🎤 말로 찾기와
# 조회 버튼이 GET /api/smart-match 를 부르고, 매물번호·네이버 링크만 넣으면
# /api/article-lookup 과 똑같은 결과를 mode:"article" 로 준다.

SMART_TOP = 30                     # 한 번에 돌려주는 매물 수(종류별·전체 모두)

# 동네 이름 — 긴 이름부터 찾아야 '석촌고분역'이 '석촌'으로 잘리지 않는다.
SMART_DONG_ALIASES = (
    ("석촌고분역", "석촌동"), ("석촌고분", "석촌동"), ("석촌역", "석촌동"),
    ("석촌동", "석촌동"), ("석촌", "석촌동"),
    ("잠실새내", "잠실동"), ("잠실나루", "잠실동"), ("잠실역", "잠실동"),
    ("잠실동", "잠실동"), ("잠실", "잠실동"),
    ("방이역", "방이동"), ("방이동", "방이동"), ("방이", "방이동"),
    ("송리단길", "송파동"), ("송파동", "송파동"),
    ("삼전역", "삼전동"), ("삼전동", "삼전동"), ("삼전", "삼전동"),
    ("가락시장", "가락동"), ("가락동", "가락동"), ("가락", "가락동"),
    ("문정역", "문정동"), ("문정동", "문정동"), ("문정", "문정동"),
    ("장지역", "장지동"), ("장지동", "장지동"), ("장지", "장지동"),
    ("거여역", "거여동"), ("거여동", "거여동"), ("거여", "거여동"),
    ("마천동", "마천동"), ("마천", "마천동"),
    ("오금역", "오금동"), ("오금동", "오금동"), ("오금", "오금동"),
    ("풍납동", "풍납동"), ("풍납", "풍납동"),
    ("신천동", "신천동"), ("신천", "신천동"),
)

# 매물 유형 — 같은 계열끼리 묶어 비교한다(빌라=다세대, 근린상가=상가 …).
SMART_TYPE_ALIASES = (
    ("오피스텔", "오피스텔"), ("쓰리룸", "쓰리룸"), ("투룸", "투룸"), ("원룸", "원룸"),
    ("다가구", "다가구"), ("다세대", "다세대"), ("빌라", "다세대"), ("연립", "다세대"),
    ("단독주택", "단독"), ("단독", "단독"), ("아파트", "아파트"),
    ("사무실", "사무실"), ("오피스", "사무실"), ("사무", "사무실"),
    ("상가", "상가"), ("근린", "상가"), ("상점", "상가"), ("점포", "상가"),
    ("주택", "주택"), ("건물", "건물"), ("공장", "공장"), ("창고", "창고"),
)

SMART_STOPWORDS = {
    "에", "에서", "으로", "로", "는", "은", "이", "가", "를", "을", "의", "와", "과",
    "좀", "매물", "물건", "찾아", "찾아줘", "찾아서", "구해", "구해줘", "해줘", "해",
    "주세요", "보여줘", "보여", "추천", "추천해줘", "검색", "검색해줘", "조건", "정도",
    "짜리", "내외", "안팎", "근처", "근방", "부근", "일대", "쪽", "지역", "하나", "한",
    "번", "한번", "그", "저", "안", "중", "곳", "거", "것", "수", "때", "가능",
    "가능한", "있는", "있", "이상", "이하", "미만", "정하고", "원", "만원", "만",
    "천", "억", "없음", "있는거", "해주세요", "대해", "대한", "보조", "및", "혹은",
    "또는", "아무", "아무거나", "적당한", "적당히", "싼", "좋은",
}

# 금액 한 덩이 — '1억5천', '2천', '5000만', '2억 3,000', '150' 을 모두 한 번에 잡는다.
_MEXP = (r"(\d+(?:[.,]\d+)?\s*(?:억|천만|천|백만|백|만)?"
         r"(?:\s*\d+(?:[.,]\d+)?\s*(?:억|천|백|만)?)?)")

MAINT_RE = re.compile(r"관\s*리\s*비|관\s*비")
PY_RE_RANGE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:~|-|부터|에서)\s*(\d+(?:\.\d+)?)\s*평")
PY_RE_DAE = re.compile(r"(\d+(?:\.\d+)?)\s*평대")
PY_RE_MIN = re.compile(r"(\d+(?:\.\d+)?)\s*평\s*(?:이상|넘|초과|위쪽|위)")
PY_RE_MAX = re.compile(r"(\d+(?:\.\d+)?)\s*평\s*(?:이하|미만|아래|안쪽|까지)")
PY_RE_ONE = re.compile(r"(\d+(?:\.\d+)?)\s*평(?:짜리|정도|내외|안팎)?")


def _smart_money(text):
    """'1억5천'·'2천'·'5000만'·'150'·'2억 3,000' → 만원(int). 못 읽으면 None.

    부동산에서 쓰는 말 그대로 읽는다: 억=10,000만, 천=1,000만, 백=100만, 만=1만.
    '2천에 150' 은 보증금 2,000만 · 월세 150만이다.
    """
    s = re.sub(r"[,\s원]", "", str(text or ""))
    if not s or not re.search(r"\d", s):
        return None
    total, found = 0.0, False
    m = re.search(r"(\d+(?:\.\d+)?)억", s)
    if m:
        total += float(m.group(1)) * 10000.0
        s = s[:m.start()] + s[m.end():]
        found = True
    for pat, units in ((r"(\d+(?:\.\d+)?)(천만|천|백만|백)",
                        {"천만": 10000, "천": 1000, "백만": 100, "백": 100}),
                       (r"(\d+(?:\.\d+)?)만", {"만": 1})):
        while True:
            m = re.search(pat, s)
            if not m:
                break
            unit = units[m.group(2)] if m.lastindex and m.lastindex >= 2 else 1
            total += float(m.group(1)) * unit
            s = s[:m.start()] + s[m.end():]
            found = True
    m = re.search(r"(\d+(?:\.\d+)?)", s)
    if m:
        total += float(m.group(1))
        found = True
    return int(round(total)) if found else None


def _smart_norm_text(v):
    """주소·건물명을 견줄 때 쓰는 글 — 띄어쓰기·괄호·대소문자·'서울/송파구' 차이를 없앤다."""
    s = str(v or "").lower()
    s = re.sub(r"[\s\u00a0]+", "", s)
    s = re.sub(r"[()\[\]{}·,.'\"“”‘’]", "", s)
    for pre in ("서울특별시", "서울시", "서울", "송파구"):
        s = s.replace(pre, "")
    return s


def _man_label(v):
    """만원 값을 '2,000만'·'1억 5,000만' 처럼 읽기 좋게."""
    if v is None:
        return ""
    v = int(v)
    if v >= 10000:
        eok, rest = divmod(v, 10000)
        return f"{eok:,}억" + (f" {rest:,}만" if rest else "")
    return f"{v:,}만"


def _smart_price(price, trade=""):
    """매물 가격 글 → (보증금, 월세, 매매가) (모두 만원).

    '4,000/300' · '1억 5,000/700' · '매매 25억' · '2억 3,000'(전세) 를 읽는다.
    """
    raw = str(price or "")
    dep = rent = sale = None
    if "/" in raw:
        head, tail = raw.split("/", 1)
        dep, rent = _smart_money(head), _smart_money(tail)
        return dep, rent, sale
    v = _smart_money(re.sub(r"(매매|전세|월세|보증금|반전세)", "", raw))
    kind = _smart_trade_family(trade)
    if not kind:
        kind = ("매매" if "매매" in raw else ("전세" if "전세" in raw else ""))
    if kind == "매매":
        sale = v
    else:
        dep = v
    return dep, rent, sale


def _smart_trade_family(v):
    """'반전세'는 월세, '전세'·'매매'는 그대로 — 거래 종류 하나로 맞춘다."""
    s = re.sub(r"\s+", "", str(v or ""))
    if "반전세" in s:
        return "월세"
    if "매매" in s:
        return "매매"
    if "전세" in s:
        return "전세"
    if "월세" in s or "임대" in s:
        return "월세"
    return ""


def _smart_type_family(v):
    """매물 유형 글 → 비교용 계열(상가·사무실·다세대 …). 못 정하면 ''."""
    s = re.sub(r"\s+", "", str(v or ""))
    if not s:
        return ""
    for alias, fam in SMART_TYPE_ALIASES:
        if alias in s:
            return fam
    return ""


def _smart_type_same(a, b):
    """두 유형 계열이 같은 매물로 볼 만한가. '주택'은 주택 계열 전체를 뜻한다."""
    if not (a and b):
        return False
    if a == b:
        return True
    house = {"다세대", "다가구", "단독", "주택", "아파트"}
    if a in house and b in house:
        return True
    return False


def _smart_trade_in(text):
    """말/글에서 거래 조건을 읽는다('반전세'는 월세)."""
    return _smart_trade_family(text)


def _maint_in(text):
    """메모·가격 글에서 관리비(만원)를 읽는다. '없음/포함'은 0, 못 읽으면 None."""
    s = str(text or "")
    m = MAINT_RE.search(s)
    if not m:
        m2 = re.search(r"(?:^|[\s,(])관\s*(\d+)", s)
        return int(m2.group(1)) if m2 else None
    tail = s[m.end():m.end() + 24]
    if re.search(r"(없|무료|포함)", tail):
        return 0
    mm = re.search(r"(\d+(?:[.,]\d+)?)\s*(만|천|만원|원)?", tail)
    if not mm:
        return None
    v = _smart_money(mm.group(0))
    if v and re.search(r"원", mm.group(0)) and not re.search(r"만|천", mm.group(0)):
        v = int(round(v / 10000.0))
    return v


def _cut(s, m):
    """정규식이 잡은 부분을 지운 글자(앞뒤는 한 칸 띄운다)."""
    return s[:m.start()] + " " + s[m.end():]


def _smart_take_maint(s):
    """관리비 조건을 읽고 지운다. (값, 이하 조건인지, 남은 글)"""
    m = MAINT_RE.search(s)
    if not m:
        return None, False, s
    tail = s[m.end():m.end() + 24]
    limit = bool(re.search(r"(이하|미만|까지|안쪽)", tail))
    if re.search(r"(없|무료|0원|포함)", tail):
        return 0, True, s[:m.start()] + " " + s[m.end():]
    mm = re.search(r"(\d+(?:[.,]\d+)?)\s*(만|천|만원|원)?", tail)
    if not mm:
        return None, limit, s[:m.start()] + " " + s[m.end():]
    v = _smart_money(mm.group(0))
    if v and re.search(r"원", mm.group(0)) and not re.search(r"만|천", mm.group(0)):
        v = int(round(v / 10000.0))
    return v, limit, s[:m.start()] + " " + s[m.end() + mm.end():]


def _smart_take_pyeong(s):
    """전용평 조건을 읽고 지운다. (dict 또는 None, 남은 글)"""
    m = PY_RE_RANGE.search(s)
    if m:
        a, b = float(m.group(1)), float(m.group(2))
        lo, hi = min(a, b), max(a, b)
        return ({"min": round(lo, 1), "max": round(hi, 1),
                 "target": round((lo + hi) / 2.0, 1),
                 "label": f"{m.group(1)}~{m.group(2)}평"}, _cut(s, m))
    m = PY_RE_DAE.search(s)
    if m:
        n = float(m.group(1))
        return ({"min": round(n - 0.5, 1), "max": round(n + 4.5, 1),
                 "target": round(n + 2.0, 1), "label": m.group(0).strip()}, _cut(s, m))
    m = PY_RE_MIN.search(s)
    if m:
        n = float(m.group(1))
        return ({"min": round(n, 1), "max": None, "target": round(n, 1),
                 "label": f"{m.group(1)}평 이상"}, _cut(s, m))
    m = PY_RE_MAX.search(s)
    if m:
        n = float(m.group(1))
        return ({"min": None, "max": round(n, 1), "target": round(n, 1),
                 "label": f"{m.group(1)}평 이하"}, _cut(s, m))
    m = PY_RE_ONE.search(s)
    if m:
        n = float(m.group(1))
        return ({"min": round(n * 0.75, 1), "max": round(n * 1.25, 1),
                 "target": round(n, 1), "label": f"{m.group(1)}평"}, _cut(s, m))
    return None, s


def _smart_take_floor(s):
    """층 조건을 읽고 지운다. (dict 또는 None, 남은 글)"""
    m = re.search(r"지하\s*(?:(\d+)\s*층|층)", s)
    if m:
        return ({"kind": "basement", "n": int(m.group(1)) if m.group(1) else None,
                 "label": "지하"}, _cut(s, m))
    m = re.search(r"(\d+)\s*층\s*(?:이상|위쪽|위)", s)
    if m:
        return ({"kind": "min", "n": int(m.group(1)),
                 "label": f"{m.group(1)}층 이상"}, _cut(s, m))
    m = re.search(r"(\d+)\s*층\s*(?:이하|아래)", s)
    if m:
        return ({"kind": "max", "n": int(m.group(1)),
                 "label": f"{m.group(1)}층 이하"}, _cut(s, m))
    m = re.search(r"(\d+)\s*층", s)
    if m:
        return ({"kind": "exact", "n": int(m.group(1)),
                 "label": f"{m.group(1)}층"}, _cut(s, m))
    m = re.search(r"지하(?!철|도|수|차|주)", s)
    if m:
        return ({"kind": "basement", "n": None, "label": "지하"}, _cut(s, m))
    return None, s


def _smart_take_money(s):
    """보증금·월세·전세가·매매가를 읽고 지운다. (보증금, 월세, 매매가, 남은 글)"""
    dep = rent = sale = None
    for kind, pat in (("dep", r"보증금\s*"), ("rent", r"월세\s*"),
                      ("dep", r"전세(?:가|금)?\s*"), ("sale", r"매매(?:가|시세)?\s*")):
        m = re.search(pat + _MEXP, s)
        if not m:
            continue
        v = _smart_money(m.group(1))
        if kind == "rent":
            rent = v
        elif kind == "sale":
            sale = v
        else:
            dep = v
        s = _cut(s, m)
    if dep is None and rent is None and sale is None:
        m = re.search(_MEXP + r"\s*/\s*" + _MEXP, s)
        if m:
            dep, rent = _smart_money(m.group(1)), _smart_money(m.group(2))
            s = _cut(s, m)
    if dep is None and rent is None and sale is None:
        m = re.search(_MEXP + r"\s*에\s*" + _MEXP, s)
        if m:
            dep, rent = _smart_money(m.group(1)), _smart_money(m.group(2))
            s = _cut(s, m)
    return dep, rent, sale, s


# ── 주소 읽기 ──────────────────────────────────────────────────────────
# "삼전동 180-22"·"157의 4"·"백제고분로32길 3"·"금양빌딩"처럼 주소로 말해도 찾게,
# 평수·금액을 읽기 전에 주소를 먼저 떼어 낸다.

# 주소 숫자 뒤에 이 말이 붙으면 주소가 아니라 조건(평수·층·금액·범위)이다.
_ADDR_UNIT_AFTER = re.compile(
    r"^\s*(?:평|층|억|천만|천|백만|백|만원|만|원|%|~|[-–]|이하|이상|미만|넘|까지|정도|대|에)")

# 도로명 — '가락로 79', '백제고분로32길 3', '석촌호수로 18길 7', '올림픽로10길 18'
_ROAD_RE = re.compile(
    r"([가-힣]{1,10}(?:대로|로))(?:\s*(\d{1,3})\s*길)?\s*(\d{1,4})?(?:\s*[-–]\s*(\d{1,4}))?")

SMART_BLDG_SUFFIX = ("빌딩", "타워", "센터", "플라자", "프라자", "스퀘어", "몰", "메디컬")


def _smart_road_parts(text):
    """글에서 도로명 주소 하나 — '백제고분로32길 3' → street '백제고분로32길', no '3'.

    번지(숫자)나 '…길' 숫자가 붙은 것만 도로명으로 본다('석촌역대로 전용20' 같은 메모는 버린다).
    """
    for m in _ROAD_RE.finditer(str(text or "")):
        name = m.group(1) or ""
        num1, no, sub = m.group(2), m.group(3), m.group(4)
        if not (num1 or no):
            continue
        if len(name) < 3 or name.endswith("으로"):
            continue
        street = name + (num1 or "") + ("길" if num1 else "")
        no = no or ""
        sub = sub or ""
        return {
            "name": name, "street": street, "no": no, "sub": sub,
            "raw": m.group(0),
            "label": street + ((" " + no + ("-" + sub if sub else "")) if no else ""),
        }
    return None


def _smart_jibun_parts(text):
    """글에서 지번 하나 — '157-4' → ('157','4'), '방이동 68' → ('68','')."""
    s = str(text or "")
    m = re.search(r"(?<!\d)(\d{1,4})[-–](\d{1,4})(?!\d)", s)
    if m:
        return {"main": str(int(m.group(1))), "sub": str(int(m.group(2))), "raw": m.group(0)}
    m = re.search(r"(?<!\d)(\d{1,4})(?!\d)", s)
    if m:
        return {"main": str(int(m.group(1))), "sub": "", "raw": m.group(0)}
    return None


def _smart_is_bldg(tok):
    """건물 이름처럼 끝나는 낱말인가 — '금양빌딩' ✓, '빌딩' ✗."""
    s = str(tok or "")
    return any(s.endswith(suf) and len(s) > len(suf) for suf in SMART_BLDG_SUFFIX)


def _smart_take_addr(s):
    """말/글에서 도로명·지번 주소를 먼저 읽고 지운다. (주소 dict, 남은 글)"""
    a = {"jibun": [], "road": []}
    rest = s

    rp = _smart_road_parts(rest)
    if rp:
        a["road"].append(rp)
        rest = rest.replace(rp["raw"], " ", 1)

    for pat in (r"(?<!\d)(\d{1,4})\s*[-–]\s*(\d{1,4})(?!\d)(?:\s*번\s*지)?",
                r"(?<!\d)(\d{1,4})\s*(?:의|다시|대시)\s*(\d{1,4})(?!\d)(?:\s*번\s*지)?"):
        m = re.search(pat, rest)
        if not m or _ADDR_UNIT_AFTER.match(rest[m.end():]):
            continue
        a["jibun"].append({"main": str(int(m.group(1))), "sub": str(int(m.group(2))),
                           "label": f"{int(m.group(1))}-{int(m.group(2))}"})
        rest = _cut(rest, m)
        break

    if not a["jibun"]:
        m = re.search(r"(?<!\d)(\d{1,4})\s*번\s*지", rest)
        if m and not _ADDR_UNIT_AFTER.match(rest[m.end():]):
            a["jibun"].append({"main": str(int(m.group(1))), "sub": "",
                               "label": str(int(m.group(1)))})
            rest = _cut(rest, m)

    if not a["jibun"] and not a["road"]:
        # '방이동 62'·'삼전동 180 22'(음성 인식이 '-'를 빠뜨림) — 동네 뒤 숫자는 지번으로 본다.
        for alias, _dong in SMART_DONG_ALIASES:
            m = re.search(re.escape(alias) + r"\s*(\d{1,3})(?!\d)", rest)
            if not m or _ADDR_UNIT_AFTER.match(rest[m.end():]):
                continue
            main = str(int(m.group(1)))
            sub, end = "", m.end()
            m2 = re.match(r"\s*(\d{1,4})(?!\d)", rest[m.end():])
            if m2 and not _ADDR_UNIT_AFTER.match(rest[m.end() + m2.end():]):
                sub = str(int(m2.group(1)))
                end = m.end() + m2.end()
            a["jibun"].append({"main": main, "sub": sub,
                               "label": f"{main}-{sub}" if sub else main})
            rest = rest[:m.start(1)] + " " + rest[end:]
            break

    return a, rest


def _smart_addr_hit(it, a):
    """주소 조건에 맞으면 (점수, 보여 줄 말, 'jibun'|'road'). 정확히 같은 번지 72, 부분 36~50."""
    best = None

    def keep(v):
        nonlocal best
        if best is None or v[0] > best[0]:
            best = v

    texts = [str(it.get("addr") or ""),
             " ".join(str(it.get(k) or "") for k in ("name", "memo", "realtor", "agent"))]
    for idx, t in enumerate(texts):
        strict = idx > 0          # 이름·메모에 우연히 적힌 숫자까지 끌어오지 않는다
        n = _smart_norm_text(t)
        if not n:
            continue
        rp = _smart_road_parts(n)
        jt = n
        if rp:
            jt = n.replace(rp["raw"], " ")
            for want in a.get("road") or []:
                if rp["street"] != want["street"]:
                    continue
                if rp["no"] == want["no"] and rp["sub"] == want["sub"]:
                    return (72, want["label"], "road")
                # 번지를 빠뜨렸거나('백제고분로45길') '32-17'을 '32'로만 말한 경우만 부분으로
                if (not want["no"] or (rp["no"] and rp["no"] == want["no"])
                        or (not rp["no"] and not strict)):
                    keep((44, want["label"], "road"))
        jp = _smart_jibun_parts(jt)
        if jp and (not strict or jp["sub"]):
            for want in a.get("jibun") or []:
                if jp["main"] != want["main"]:
                    continue
                if want["sub"] and jp["sub"] == want["sub"]:
                    return (72, want["label"], "jibun")
                if not want["sub"]:
                    # '방이동 62'처럼 번지만 말했을 때 — 62-12까지 보여 준다.
                    keep((50, want["label"], "jibun"))
                elif not jp["sub"]:
                    keep((36, want["label"], "jibun"))
    return best


def parse_smart_match_query(q):
    """말/글로 적은 조건을 뜯어 딕셔너리로.

    읽는 것: 주소(지번·도로명·건물명), 동네(송파구 13개 동 + 줄임말·역이름), 유형, 거래,
    전용평수, 보증금·월세·전세가·매매가(억/천/백/만), 관리비, 층·지하·엘리베이터, 나머지 키워드.
    """
    raw = str(q or "").strip()
    s = re.sub(r"\s+", " ", raw.replace("송파구", " ").replace("서울", " "))
    p = {
        "q": raw, "dongs": [], "types": [], "keywords": [], "trade": "",
        "pyeong": None, "deposit": None, "rent": None, "sale": None,
        "maint": None, "maint_limit": False, "floor": None, "elevator": None,
        "addr": {"jibun": [], "road": []}, "bldg": [],
    }

    p["maint"], p["maint_limit"], s = _smart_take_maint(s)
    # 주소를 평수·금액보다 먼저 뗀다 — '180-22'의 180이 보증금으로 읽히지 않게.
    p["addr"], s = _smart_take_addr(s)
    p["pyeong"], s = _smart_take_pyeong(s)
    p["floor"], s = _smart_take_floor(s)
    p["deposit"], p["rent"], p["sale"], s = _smart_take_money(s)

    p["trade"] = _smart_trade_in(raw)
    if not p["trade"] and (p["rent"] is not None or (p["deposit"] is not None and p["sale"] is None)):
        # '2천에 150'처럼 보증금·월세를 나란히 적었으면 월세 매물이다.
        if p["rent"] is not None:
            p["trade"] = "월세"
    # 거래 낱말은 조건으로 이미 읽었으니 키워드로 또 세지 않는다.
    s = re.sub(r"(반전세|전세|월세|매매|보증금)", " ", s)

    # 남은 금액 하나 — 거래를 알면 그 자리에 넣는다(모르면 보증금).
    # 한 자리 숫자('1')는 금액으로 안 본다 — 그런 말은 보통 잘못 들린 것이다.
    m = re.search(_MEXP, s)
    if m:
        v = _smart_money(m.group(1))
        if v and v >= 10:
            if p["trade"] == "매매" and p["sale"] is None:
                p["sale"] = v
            elif p["trade"] == "전세" and p["deposit"] is None:
                p["deposit"] = v
            elif p["deposit"] is None:
                p["deposit"] = v
            elif p["rent"] is None and p["deposit"] is not None and v < p["deposit"]:
                # '보증금 2천에 150'처럼 뒤에 작은 수가 오면 월세다.
                p["rent"] = v
                p["trade"] = p["trade"] or "월세"
            elif p["rent"] is None and p["trade"] == "월세":
                p["rent"] = v
            s = _cut(s, m)

    # 엘리베이터(엘베) — '엘베 없는'까지 받는다.
    if re.search(r"엘리베이터\s*없|엘베\s*없|엘리\s*없", s):
        p["elevator"] = False
        s = re.sub(r"(엘리베이터|엘베|엘리)\s*없(음|는|이)?", " ", s)
    elif re.search(r"엘리베이터|엘베", s):
        p["elevator"] = True
        s = re.sub(r"엘리베이터|엘베", " ", s)

    for alias, dong in SMART_DONG_ALIASES:
        if alias in s:
            if dong not in p["dongs"]:
                p["dongs"].append(dong)
            s = s.replace(alias, " ")
    for alias, fam in SMART_TYPE_ALIASES:
        if alias in s:
            if fam not in p["types"]:
                p["types"].append(fam)
            s = s.replace(alias, " ")

    for tok in re.split(r"[^0-9A-Za-z가-힣]+", s):
        tok = tok.strip()
        if not tok or tok in SMART_STOPWORDS:
            continue
        if re.fullmatch(r"[\d,.\s]+", tok):
            continue
        if len(tok) == 1 and tok not in ("역",):
            continue
        if tok not in p["keywords"]:
            p["keywords"].append(tok)

    # 건물명 — '금양빌딩'·'금양 빌딩'처럼 끝이 건물 이름인 낱말은 따로 잡는다.
    i = 0
    while i < len(p["keywords"]):
        tok = p["keywords"][i]
        nxt = p["keywords"][i + 1] if i + 1 < len(p["keywords"]) else ""
        want, used = tok, 1
        if not _smart_is_bldg(tok) and nxt and _smart_is_bldg(tok + nxt):
            want, used = tok + nxt, 2
        if _smart_is_bldg(want):
            p["bldg"].append(want)
            del p["keywords"][i:i + used]
        else:
            i += 1

    if not p["trade"] and p["rent"] is not None:
        p["trade"] = "월세"
    if not p["trade"] and p["sale"] is not None:
        p["trade"] = "매매"
    return p


SMART_COND_WORDS = (
    "평", "보증금", "월세", "관리비", "관리", "전세", "매매", "동", "층", "지하",
    "상가", "사무", "원룸", "투룸", "쓰리룸", "빌라", "오피스텔", "다세대", "다가구",
    "단독", "주택", "건물", "엘베", "엘리베이터", "억", "천", "만", "이상", "이하",
)


def is_article_query(q):
    """매물번호·네이버 링크만 넣었나 — 조건 낱말이 없어야 매물번호 조회로 본다."""
    s = str(q or "").strip()
    if not s:
        return False
    if re.match(r"(?i)^https?://", s):
        return bool(article_no_in(s))
    if re.fullmatch(r"\d{6,}", s):
        return True
    if article_no_in(s) and not any(w in s for w in SMART_COND_WORDS):
        return True
    return False


def _smart_chips(p):
    """읽어 낸 조건을 화면 위 알약(chip) 글자로."""
    chips = []
    for d in p["dongs"]:
        chips.append("📍 " + d)
    for j in (p.get("addr") or {}).get("jibun") or []:
        chips.append("📌 " + j["label"])
    for r in (p.get("addr") or {}).get("road") or []:
        chips.append("📌 " + r["label"])
    for b in p.get("bldg") or []:
        chips.append("🏢 " + b)
    for t in p["types"]:
        chips.append(t)
    if p["trade"]:
        chips.append(p["trade"])
    if p["pyeong"]:
        chips.append(p["pyeong"]["label"])
    if p["deposit"] is not None:
        if p["trade"] == "전세":
            chips.append("전세 " + _man_label(p["deposit"]) + " 이하")
        else:
            chips.append("보증금 " + _man_label(p["deposit"]) + " 이하")
    if p["rent"] is not None:
        chips.append("월세 " + _man_label(p["rent"]) + " 이하")
    if p["sale"] is not None:
        chips.append("매매가 " + _man_label(p["sale"]) + " 이하")
    if p["maint"] is not None:
        chips.append("관리비 " + (_man_label(p["maint"]) if p["maint"] else "없음")
                     + (" 이하" if p["maint_limit"] else ""))
    if p["floor"]:
        chips.append(p["floor"]["label"])
    if p["elevator"] is True:
        chips.append("엘리베이터")
    elif p["elevator"] is False:
        chips.append("엘리베이터 없음")
    for kw in p["keywords"]:
        chips.append("#" + kw)
    return chips


def _smart_floor_num(v):
    """매물의 층 글('1/5'·'B1/7'·'지하1층') → ('층'|'지하', 숫자). 못 읽으면 (None, None)."""
    s = re.sub(r"\s+", "", str(v or ""))
    if not s:
        return (None, None)
    if s[0] in "Bb" or "지하" in s:
        m = re.search(r"(\d+)", s)
        return ("지하", int(m.group(1)) if m else None)
    m = re.match(r"(\d+)", s)
    if m:
        return ("층", int(m.group(1)))
    return (None, None)


def _smart_listing_item(r):
    dep, rent, sale = _smart_price(r["price"], r["trade"])
    py, m2 = _art_area(r.get("pyeong"))
    no = article_no_in(r["source_url"])
    return {
        "kind": "listing", "kind_label": "내 매물", "id": r["id"], "article_no": no,
        "name": r["name"], "addr": r["addr"], "dong": r["dong"],
        "type": r["type"], "trade": r["trade"], "price": r["price"],
        "pyeong": py, "m2": m2, "floor": r["floor"],
        "status": r["status"] or "", "gone": (r["status"] or "") == LISTING_STATUS_GONE,
        "realtor": "", "agent": r["agent"] or "",
        "memo": r["memo"] or "", "date": str(r["updated_at"] or "")[:10],
        "deposit": dep, "rent": rent, "sale": sale,
        "maint": _maint_in(" ".join([r["memo"] or "", r["price"] or "", r["note"] or ""])),
        "elevator": (norm_elevator(r.get("elevator"))
                     or elevator_from_text((r["memo"] or "") + " " + (r["note"] or ""))),
        "source_url": r["source_url"] or "",
        "naver_url": naver_article_url(no, r["source_url"]),
    }


def _smart_comp_item(r):
    dep, rent, sale = _smart_price(r["price"], r["trade"])
    py, m2 = _art_area(r.get("pyeong"), r.get("area_excl"))
    no = str(r["article_no"] or "").strip() or article_no_in(r.get("source_url"))
    return {
        "kind": "competitor", "kind_label": "경쟁 매물", "id": r["id"], "article_no": no,
        "name": "", "addr": r["addr"], "dong": r["dong"],
        "type": r["btype"] or r["type"], "trade": r["trade"], "price": r["price"],
        "pyeong": py, "m2": m2, "floor": r["floor"],
        "status": r["status"] or COMP_STATUS_ON,
        "gone": (r["status"] or "") == COMP_STATUS_GONE,
        "realtor": r["realtor"], "agent": "",
        "memo": r["memo"] or "", "date": r["snap_date"] or "",
        "deposit": dep, "rent": rent, "sale": sale,
        "maint": _maint_in(" ".join([r["memo"] or "", r["price"] or ""])),
        "elevator": norm_elevator(r.get("elevator")) or elevator_from_text(r["memo"]),
        "source_url": r["source_url"] or "",
        "naver_url": naver_article_url(no, r["source_url"]),
    }


def _smart_house_item(r):
    dep, rent, sale = _smart_price(r["price_txt"], r["deal"])
    if r.get("deposit") is not None:
        dep = int(r["deposit"])
    if r.get("rent") is not None:
        rent = int(r["rent"])
    py, m2 = _art_area(r.get("area_py"), r.get("area_m2"))
    no = str(r["article_no"] or "").strip() or article_no_in(r.get("source_url"))
    return {
        "kind": "housing", "kind_label": "주택", "id": r["id"], "article_no": no,
        "name": r["title"], "addr": r["addr"], "dong": r["dong"],
        "type": r["house_type"], "trade": r["deal"], "price": r["price_txt"],
        "pyeong": py, "m2": m2, "floor": r["floor"],
        "status": r["status"] or HOUSE_STATUS_ON,
        "gone": (r["status"] or "") == HOUSE_STATUS_GONE,
        "realtor": r["realtor"], "agent": "",
        "memo": r["desc_txt"] or "", "date": r["collect_date"] or "",
        "deposit": dep, "rent": rent, "sale": sale,
        "maint": _maint_in(" ".join([r["desc_txt"] or "", r["title"] or ""])),
        "elevator": elevator_from_text(" ".join([r["title"] or "", r["desc_txt"] or ""])),
        "source_url": r["source_url"] or "",
        "naver_url": naver_article_url(no, r["source_url"]),
    }


def _smart_candidates():
    """지금 광고 중인 매물 전부 — 내 매물·경쟁 매물(최신 스냅숏)·주택(최근 30일)."""
    out = []
    for r in q("SELECT * FROM listings ORDER BY id DESC"):
        if (r.get("status") or "") == LISTING_STATUS_GONE:
            continue
        out.append(_smart_listing_item(r))

    cte, cparams, _cutoff = _comp_recent_cte()
    if cte:
        rows = q(
            cte + "SELECT * FROM dedup WHERE rn=1 AND status<>? "
            "ORDER BY snap_date DESC, id DESC",
            cparams + (COMP_STATUS_GONE,),
        )
        out.extend(_smart_comp_item(r) for r in rows)

    hcut, _latest = _housing_cutoff(30)
    hsql = "SELECT * FROM housing WHERE status<>?"
    hparams = [HOUSE_STATUS_GONE]
    if hcut:
        hsql += " AND collect_date>=?"
        hparams.append(hcut)
    hrows = q(hsql + " ORDER BY collect_date DESC, id DESC", tuple(hparams))
    for r in _art_latest(hrows, limit=5000):
        out.append(_smart_house_item(r))
    return out


def _smart_has_filter(p):
    """동네·유형·거래·평수·금액·관리비·층·엘리베이터 중 읽어 낸 조건이 있나."""
    return bool(p["dongs"] or p["types"] or p["trade"] or p["pyeong"]
                or p["deposit"] is not None or p["rent"] is not None
                or p["sale"] is not None or p["maint"] is not None
                or p["floor"] or p["elevator"] is not None
                or p.get("bldg")
                or (p.get("addr") or {}).get("jibun") or (p.get("addr") or {}).get("road"))


def _smart_match_score(it, p):
    """조건에 맞으면 (점수, 이유) 를, 아니면 None 을 돌려준다.

    동네·거래·유형은 어긋나면 빼고, 평수·보증금·월세는 조금 넘는 것까지 남기되
    가까울수록 높은 점수를 준다. 관리비는 밝혀진 것이 목표의 1.3배를 넘을 때만 뺀다.
    """
    score = 40.0
    why = []
    dong = str(it.get("dong") or "")
    addr = str(it.get("addr") or "")
    hay = " ".join(str(it.get(k) or "") for k in
                   ("name", "addr", "memo", "realtor", "agent", "type"))

    # 주소(지번·도로명)를 말했으면 그 주소의 매물만 — 정확히 같은 번지가 가장 위.
    addr_cond = p.get("addr") or {}
    addr_got = None
    if addr_cond.get("jibun") or addr_cond.get("road"):
        addr_got = _smart_addr_hit(it, addr_cond)
        if not addr_got:
            return None

    if p["dongs"]:
        if not any((d in dong) or (d in addr) for d in p["dongs"]):
            # 도로명이 정확히 같은 매물이면 동네 이름이 조금 달라도 보여 준다.
            if not (addr_got and addr_got[2] == "road"):
                return None
        else:
            score += 30
            why.append(dong or p["dongs"][0])

    # 같은 조건이면 우리 매물을 먼저 보여 준다.
    if it.get("kind") == "listing":
        score += 3

    if addr_got:
        score += addr_got[0]
        why.append(addr_got[1])

    # 건물명('금양빌딩')을 말했으면 그 이름이 주소·매물명·메모에 있는 것만.
    if p.get("bldg"):
        hay_n = _smart_norm_text(hay)
        bhit = [b for b in p["bldg"] if _smart_norm_text(b) in hay_n]
        if not bhit:
            return None
        score += 26
        why.append(bhit[0])

    if p["trade"]:
        got = _smart_trade_family(it.get("trade"))
        if got and got != p["trade"]:
            return None
        score += 12 if got == p["trade"] else 2

    if p["types"]:
        fam = _smart_type_family(it.get("type"))
        if fam:
            if not any(_smart_type_same(fam, w) for w in p["types"]):
                return None
            score += 15
            why.append(fam)
        else:
            score += 2

    pj = p["pyeong"]
    if pj:
        py = it.get("pyeong")
        if py is not None:
            py = float(py)
            lo = pj.get("min")
            hi = pj.get("max")
            if lo is not None and py < lo - 0.05:
                return None
            if hi is not None and py > hi + 0.05:
                return None
            center = pj.get("target") or ((lo + hi) / 2.0 if lo and hi else py)
            span = 1.0
            if lo is not None and hi is not None:
                span = max(0.5, (hi - lo) / 2.0)
            close = max(0.0, 1.0 - abs(py - center) / (span * 1.6))
            score += 8 + 14 * close
            why.append(f"{py:g}평")

    if p["deposit"] is not None and it.get("deposit") is not None:
        v, t = float(it["deposit"]), float(p["deposit"])
        if v > t * 1.3:
            return None
        if v <= t:
            score += 12
            why.append("보증금 " + _man_label(v))
        else:
            score += 5

    if p["sale"] is not None and it.get("sale") is not None:
        v, t = float(it["sale"]), float(p["sale"])
        if v > t * 1.15:
            return None
        score += 14 if v <= t else 6
        if v <= t:
            why.append("매매가 " + _man_label(v))

    if p["rent"] is not None and it.get("rent") is not None:
        v, t = float(it["rent"]), float(p["rent"])
        if v > max(t * 1.2, t + 10):
            return None
        if v <= t:
            score += 15
            why.append("월세 " + _man_label(v))
        else:
            score += 6
            why.append("월세 " + _man_label(v) + "(조금 넘음)")

    if p["maint"] is not None:
        mv = it.get("maint")
        if mv is not None:
            if mv > p["maint"] * 1.3:
                return None
            if mv <= p["maint"]:
                score += 8
                why.append("관리비 " + (_man_label(mv) if mv else "없음"))
            else:
                score += 2
        else:
            score += 1

    fl = p["floor"]
    if fl:
        kind, n = _smart_floor_num(it.get("floor"))
        want = fl["kind"]
        if want == "basement":
            if kind == "층":
                return None
            if kind == "지하":
                score += 10
                why.append("지하")
        elif want == "exact":
            if kind == "지하":
                return None
            if kind == "층":
                if n != fl["n"]:
                    return None
                score += 10
                why.append(f"{n}층")
        elif want == "min":
            if kind == "지하":
                return None
            if kind == "층":
                if n < fl["n"]:
                    return None
                score += 8
        elif want == "max":
            if kind == "층":
                if n > fl["n"]:
                    return None
                score += 8

    if p["elevator"] is True:
        ev = str(it.get("elevator") or "")
        if "없" in ev:
            return None
        if "있" in ev:
            score += 8
            why.append("엘리베이터")
    elif p["elevator"] is False:
        ev = str(it.get("elevator") or "")
        if "있" in ev:
            return None
        score += 4

    hits = [k for k in p["keywords"] if k in hay or _smart_norm_text(k) in _smart_norm_text(hay)]
    if hits:
        score += min(18, 6 * len(hits))
        why.extend(hits[:2])
    elif p["keywords"] and not _smart_has_filter(p):
        # 조건 없이 낱말만 적었을 때는 그 낱말이 있는 매물만 보여 준다.
        return None

    return score, why


@app.get("/api/smart-match")
def smart_match():
    """?q=말로 한 조건 또는 매물번호 → 조건에 맞는 매물(점수순) 또는 매물번호 조회 결과.

    로그인은 `_guard`(before_request)가 다른 /api/* 와 똑같이 막는다.
    매물번호·네이버 링크만 넣으면 /api/article-lookup 과 같은 결과에 mode:"article" 을 붙여 준다.
    주소("삼전동 180-22"·"백제고분로32길 3"·"금양빌딩")만 말해도 그 주소의 매물을 찾는다.
    """
    init_db()
    raw = (request.args.get("q") or "").strip()
    if not raw:
        return jsonify(ok=False, error="검색할 매물번호나 조건을 입력해 주세요."), 400

    if is_article_query(raw):
        payload = _article_lookup_payload(raw)
        if payload.get("ok") is False:
            return jsonify(**payload), 400
        return jsonify(dict(payload, mode="article"))

    parsed = parse_smart_match_query(raw)
    chips = _smart_chips(parsed)
    matched = []
    if _smart_has_filter(parsed) or parsed["keywords"]:
        for it in _smart_candidates():
            got = _smart_match_score(it, parsed)
            if not got:
                continue
            score, why = got
            it["score"] = round(score, 1)
            it["why"] = why
            matched.append(it)
    matched.sort(key=lambda it: (-it["score"], str(it.get("date") or "")))

    by_kind = {"listing": [], "competitor": [], "housing": []}
    for it in matched:
        by_kind[it["kind"]].append(it)
    counts = {"listings": len(by_kind["listing"]),
              "competitors": len(by_kind["competitor"]),
              "housing": len(by_kind["housing"])}
    items = matched[:SMART_TOP]
    note = ""
    if not _smart_has_filter(parsed) and not parsed["keywords"]:
        note = ("조건을 알아듣지 못했습니다. '석촌동 157-4'처럼 주소만 말하거나 "
                "'삼전역 20평 월세 100 이하'처럼 동네·평수·금액을 함께 말해 주세요.")
    return jsonify(
        ok=True, mode="match", q=raw, parsed=parsed, summary_chips=chips,
        total=len(matched), shown=len(items), counts=counts, items=items,
        listings=by_kind["listing"][:SMART_TOP],
        competitors=by_kind["competitor"][:SMART_TOP],
        housing=by_kind["housing"][:SMART_TOP],
        note=note,
    )


# ---------------------------------------------------------------- 🧮 수지분석 · 📸 사진정리함
#
# 2026-12-16 대표님 요청으로 피클 미니앱 두 개를 리더스 홈 안으로 옮겨 왔다.
#   · 🧮 리더스 상담·수지분석 계산기 — /calc
#   · 📸 매물사진 주소정리함          — /photo
#
# 미니앱은 저마다 자기 파일(parcel_cache.db·photos.db)과 고정 스냅샷(market_data 4,577건)을
# 들고 있었지만, 여기서는 리더스 홈이 이미 쓰는 표를 그대로 읽는다. 대표님이 방금 넣은
# 매물이 곧바로 시세에 반영되고, 사진첩은 손님 브리핑의 공유 모달과 같은 표
# (property_photos)를 함께 쓴다. 사진 원본은 서버로 올리지 않는다 — 화면에서 400px
# JPEG로 줄인 사진 가운데 고른 최대 4컷만 매물별로 남긴다(용량·속도 보호).

CALC_TYPES = ["빌라·다세대", "다가구·단독", "상가", "사무실", "건물", "오피스텔"]
CALC_TRADES = ["매매", "전세", "월세"]
CALC_PY_BANDS = [
    ("all", "전체", None, None),
    ("py5", "5평 미만", None, 5),
    ("py10", "5~10평", 5, 10),
    ("py15", "10~15평", 10, 15),
    ("py20", "15~20평", 15, 20),
    ("py30", "20~30평", 20, 30),
    ("py99", "30평 이상", 30, None),
]
CALC_DIR_BANDS = [
    ("all", "전체", None),
    ("south", "남향계열", {"남향", "남동향", "남서향"}),
    ("ew", "동·서향", {"동향", "서향"}),
    ("north", "북향계열", {"북향", "북동향", "북서향"}),
]
CALC_AGE_BANDS = [
    ("all", "전체", None, None),
    ("new", "5년 이내(신축)", None, 5),
    ("mid", "5~15년(준신축)", 5, 15),
    ("old", "15년 이상(구축)", 15, None),
]
CALC_LAND_BANDS = [
    ("all", "전체", None, None),
    ("l3", "3평 미만", None, 3),
    ("l5", "3~5평", 3, 5),
    ("l8", "5~8평", 5, 8),
    ("l99", "8평 이상", 8, None),
]
CALC_FLOOR_BANDS = [("전체", "전체 층"), ("지하", "지하"), ("1층", "1층"),
                    ("2층", "2층"), ("3층↑", "3층↑")]
CALC_CONTRACT_BANDS = [("all", "전체"), ("new", "신규"), ("renew", "갱신"),
                       ("unknown", "구분 없음")]
CALC_FLOOR_CATS = ("지하", "1층", "2층", "3층↑")
CALC_PARCEL_TTL_DAYS = 90
CALC_DONGS = ["송파 전체", "석촌동"] + [d for d in DONG_CD if d != "석촌동"]


def calc_in_band(v, lo, hi):
    """값이 [lo, hi) 구간에 드는가. 값이 없으면 '전체' 구간에서만 참."""
    if v is None or v == "":
        return lo is None and hi is None
    try:
        v = float(v)
    except (TypeError, ValueError):
        return lo is None and hi is None
    if lo is not None and v < lo:
        return False
    if hi is not None and v >= hi:
        return False
    return True


def calc_median(vals, nd=1):
    """중위값(없으면 None). 시세는 평균보다 중위가 덜 흔들린다."""
    nums = []
    for v in vals:
        if v in (None, ""):
            continue
        try:
            nums.append(float(v))
        except (TypeError, ValueError):
            continue
    if not nums:
        return None
    return round(statistics.median(nums), nd)


def calc_type_family(*texts):
    """매물 유형 글 → 시세 탭의 유형 하나(빌라·다세대·다가구·단독·상가·사무실·건물·오피스텔)."""
    s = " ".join(re.sub(r"\s+", "", str(t or "")) for t in texts if t)
    if not s:
        return ""
    if "오피스텔" in s:
        return "오피스텔"
    if "사무실" in s or "업무시설" in s or "오피스" in s:
        return "사무실"
    if "상가" in s or "근생" in s or "근린생활" in s or "점포" in s or "상업" in s:
        return "상가"
    if "다가구" in s or "단독" in s:
        return "다가구·단독"
    if any(k in s for k in ("빌라", "다세대", "연립", "주택", "아파트")):
        return "빌라·다세대"
    if "건물" in s or "빌딩" in s:
        return "건물"
    return ""


def calc_trade_kind(trade, dep=None, rent=None, sale=None):
    """거래 글 → 매매·전세·월세 하나('반전세'는 월세)."""
    s = re.sub(r"\s+", "", str(trade or ""))
    if "매매" in s:
        return "매매"
    if "반전세" in s:
        return "월세"
    if "전세" in s:
        return "전세"
    if "월세" in s or "임대" in s:
        return "월세"
    if sale:
        return "매매"
    if rent:
        return "월세"
    if dep:
        return "전세"
    return ""


def calc_floor_cat(fl):
    """층 글 → 지하·1층·2층·3층↑. 'B1'·'지하1층'·'1/4' 모두 읽는다."""
    s = str(fl or "").strip().upper()
    if not s:
        return ""
    top = s.split("/")[0].strip()
    if top.startswith("B") or "지하" in top or top.startswith("-"):
        return "지하"
    m = re.match(r"(\d+)", top)
    if not m:
        return ""
    n = int(m.group(1))
    if n <= 1:
        return "1층"
    if n == 2:
        return "2층"
    return "3층↑"


def calc_rows():
    """시세 집계용 호가 행 — 내 매물 + 경쟁 매물(최신 스냅샷) + 주택(매물번호 1건).

    경쟁 매물은 날짜별 스냅샷이 쌓이므로 가장 최근 날짜만 보고, 주택은 같은 매물번호가
    여러 날 들어 있으므로 최신 한 건만 센다. 같은 매물을 여러 번 세면 중위값이 쏠린다.
    노출이 끝난 매물(노출종료)은 지금 시세가 아니므로 뺀다.
    화면을 바꿀 때마다 만 건을 다시 훑지 않도록, 표의 건수·최신 날짜가 그대로면 2분 동안
    계산해 둔 결과를 다시 쓴다(받은 쪽은 고치지 말고 읽기만 한다).
    """
    fp = calc_data_fingerprint()
    now = time.time()
    if (_calc_cache["rows"] is not None and fp == _calc_cache["fp"]
            and now - _calc_cache["at"] < CALC_ROWS_TTL):
        return _calc_cache["rows"]
    rows = _calc_rows_uncached()
    if fp is not None:
        _calc_cache.update(fp=fp, at=now, rows=rows)
    return rows


CALC_ROWS_TTL = 120.0     # 초 — 매물 동기화가 돌면 지문이 바뀌어 바로 다시 센다
_calc_cache = {"fp": None, "at": 0.0, "rows": None}


def calc_data_fingerprint():
    """시세 자료가 바뀌었는지 가릅니다 — 건수와 최신 날짜만 본다(전수 비교 안 함)."""
    try:
        a = q("SELECT COUNT(*) AS n, MAX(updated_at) AS u FROM listings")[0]
        b = q("SELECT COUNT(*) AS n, MAX(snap_date) AS u FROM competitors")[0]
        c = q("SELECT COUNT(*) AS n, MAX(collect_date) AS u FROM housing")[0]
    except Exception:
        return None
    return (a.get("n"), a.get("u"), b.get("n"), b.get("u"), c.get("n"), c.get("u"))


def _calc_rows_uncached():
    rows = []
    try:
        mine = listing_rows(0)
    except Exception:
        mine = []
    for r in mine:
        if str(r.get("status") or "") == LISTING_STATUS_GONE:
            continue
        dep, rent, sale = _smart_price(r.get("price"), r.get("trade"))
        py = as_float(r.get("pyeong"))
        rows.append({
            "src": "내_매물", "mine": True,
            "type": calc_type_family(r.get("type")) or calc_type_family(r.get("name"), r.get("memo")),
            "trade": calc_trade_kind(r.get("trade"), dep, rent, sale),
            "dong": clean(r.get("dong"), 20), "py": py,
            "m2": round(py * PYEONG, 1) if py else None,
            "fl": clean(r.get("floor"), 12), "dir": "",
            "price": clean(r.get("price"), 40),
            "dep": dep, "rent": rent, "sale": sale,
            "addr": clean(r.get("addr"), 120),
            "desc": clean(r.get("memo"), 120) or clean(r.get("name"), 80),
            "url": clean(r.get("source_url"), 300), "agent": "",
            "article_no": article_no_text(r.get("source_url")),
        })

    try:
        latest = q("SELECT MAX(snap_date) AS d FROM competitors")
        day = (latest[0].get("d") if latest else "") or ""
        comps = q("SELECT * FROM competitors WHERE snap_date=?", (day,)) if day else []
    except Exception:
        comps = []
    for r in comps:
        if str(r.get("status") or COMP_STATUS_ON) == COMP_STATUS_GONE:
            continue
        dep, rent, sale = _smart_price(r.get("price"), r.get("trade"))
        py = as_float(r.get("pyeong"))
        rows.append({
            "src": "경쟁_매물", "mine": False,
            "type": calc_type_family(r.get("type"), r.get("btype"), r.get("memo")),
            "trade": calc_trade_kind(r.get("trade"), dep, rent, sale),
            "dong": clean(r.get("dong"), 20), "py": py,
            "m2": round(py * PYEONG, 1) if py else None,
            "fl": clean(r.get("floor"), 12), "dir": clean(r.get("dir"), 12),
            "price": clean(r.get("price"), 40),
            "dep": dep, "rent": rent, "sale": sale,
            "addr": clean(r.get("addr"), 120),
            "desc": clean(r.get("memo"), 120),
            "url": naver_article_url(r.get("article_no"), r.get("source_url")),
            "agent": clean(r.get("realtor"), 40),
            "article_no": clean(r.get("article_no"), 40),
        })

    try:
        houses = q("SELECT * FROM housing ORDER BY collect_date DESC, id DESC LIMIT 12000")
    except Exception:
        houses = []
    seen = set()
    for r in houses:
        no = clean(r.get("article_no"), 40)
        if no:
            if no in seen:
                continue
            seen.add(no)
        if str(r.get("status") or HOUSE_STATUS_ON) == HOUSE_STATUS_GONE:
            continue
        deal = calc_trade_kind(r.get("deal"), r.get("deposit"), r.get("rent"))
        dep = r.get("deposit") if isinstance(r.get("deposit"), (int, float)) else None
        rent = r.get("rent") if isinstance(r.get("rent"), (int, float)) else None
        sale = dep if deal == "매매" else None
        if deal == "매매":
            dep = None
        py = as_float(r.get("area_py"))
        rows.append({
            "src": "주택", "mine": False,
            "type": calc_type_family(r.get("house_type"), r.get("title")),
            "trade": deal,
            "dong": clean(r.get("dong"), 20), "py": py,
            "m2": as_float(r.get("area_m2")),
            "fl": clean(r.get("floor"), 12), "dir": clean(r.get("direction"), 12),
            "price": clean(r.get("price_txt"), 40),
            "dep": int(dep) if dep else None, "rent": int(rent) if rent else None, "sale": sale,
            "addr": clean(r.get("addr"), 120),
            "desc": clean(r.get("title"), 80) or clean(r.get("desc_txt"), 120),
            "url": clean(r.get("source_url"), 300),
            "agent": clean(r.get("realtor"), 40),
            "article_no": no,
        })
    return rows


def calc_per_py(row):
    """그 매물의 평당 값(만원/평) — 매매는 매매가, 전세·월세는 보증금·월세 기준."""
    py = row.get("py")
    if not py or py <= 0:
        return None
    kind = row.get("trade")
    v = row.get("sale") if kind == "매매" else (row.get("rent") if kind == "월세" else row.get("dep"))
    if not v:
        return None
    return v / py


def calc_retail_presets(rows):
    """상가·사무실·건물 '월세' 매물의 층별 평당 월세 중위값 — 빠른 계산 프리셋.

    표본이 3건 미만인 층은 None으로 두고 화면이 기본값을 쓴다(한두 건으로 단가를 만들지 않는다).
    """
    buckets = {c: [] for c in CALC_FLOOR_CATS}
    for x in rows:
        if x.get("trade") != "월세" or not x.get("rent") or not x.get("py"):
            continue
        if x.get("type") not in ("상가", "사무실", "건물"):
            continue
        cat = calc_floor_cat(x.get("fl"))
        if cat in buckets:
            buckets[cat].append(x["rent"] / x["py"])
    keys = {"지하": "b1", "1층": "1f", "2층": "2f", "3층↑": "3f"}
    out = {}
    for cat, vals in buckets.items():
        out[keys[cat]] = {"n": len(vals),
                          "per_py": calc_median(vals, 2) if len(vals) >= 3 else None}
    return out


def calc_sources(rows):
    counts = {}
    for r in rows:
        counts[r["src"]] = counts.get(r["src"], 0) + 1
    return counts


# ---------------------------------------------------------------- 국토부 실거래가 (RTMS)
#
# 2026-12-16 대표님 요청 — /calc 의 '📊 송파 시세'와 '🏗️ 신축 수지분석 0. 신축 실거래 기준값'에
# 국토부 실거래가를 연결한다. 인증키는 공적장부가 쓰는 것과 같은 current_datakey() 하나뿐이다
# (화면 '인증키 설정' → settings.datakey, 없으면 DATA_KEY 환경변수).
#   · 연립·다세대 매매  RTMSDataSvcRHTrade
#   · 단독·다가구 매매  RTMSDataSvcSHTrade
#   · 상업·업무용 매매  RTMSDataSvcNrgTrade   (상가·사무실·건물)
# 유형 하나가 403(활용신청 전)이나 인증 오류를 돌려줘도 나머지 유형은 그대로 쓴다 — 부분 성공 허용.
# 받아 둔 거래는 settings 표에 JSON으로 남겨 6시간 재사용한다. 재배포·절전으로 프로세스가 새로
# 떠도 다시 받지 않고, 첫 화면이 실거래 수집을 기다리느라 느려지지도 않는다(수집은 뒤에서 돈다).
# 없는 숫자는 만들지 않는다 — 표본이 없으면 화면이 그렇게 말한다.

CALC_MOLIT_TTL = 6 * 3600          # 초 — 6시간마다 새로 받는다
CALC_MOLIT_MONTHS = 6              # 최근 6개월(계약월 기준)
CALC_MOLIT_SETTING = "calc_molit_v2"   # 2026-12-30 매매 + 전·월세 6종으로 늘리며 캐시 키를 v2 로
CALC_MOLIT_LOCK_SETTING = "calc_molit_lock"
CALC_MOLIT_PAGE_ROWS = 500
CALC_MOLIT_MAX_PAGES = 6
CALC_MOLIT_DEADLINE = 50.0         # 초 — 이 시간을 넘기면 받은 것까지만 쓴다
# (코드, 이름, 서비스, 오퍼레이션, 종류) — 종류 sale=매매 · rent=전·월세
CALC_MOLIT_SERIES = (
    ("RH", "연립·다세대 매매", "RTMSDataSvcRHTrade", "getRTMSDataSvcRHTrade", "sale"),
    ("SH", "단독·다가구 매매", "RTMSDataSvcSHTrade", "getRTMSDataSvcSHTrade", "sale"),
    ("NRG", "상업·업무용 매매", "RTMSDataSvcNrgTrade", "getRTMSDataSvcNrgTrade", "sale"),
    # 2026-12-30 승인 — 아파트 매매·전월세. 유형마다 활용신청이 따로라 하나가 403 이어도 나머지는 쓴다.
    ("APT", "아파트 매매", "RTMSDataSvcAptTrade", "getRTMSDataSvcAptTrade", "sale"),
    ("RHR", "연립·다세대 전월세", "RTMSDataSvcRHRent", "getRTMSDataSvcRHRent", "rent"),
    ("SHR", "단독·다가구 전월세", "RTMSDataSvcSHRent", "getRTMSDataSvcSHRent", "rent"),
    ("APTR", "아파트 전월세", "RTMSDataSvcAptRent", "getRTMSDataSvcAptRent", "rent"),
)
CALC_MOLIT_LABEL = {c: l for c, l, _s, _o, _k in CALC_MOLIT_SERIES}
CALC_MOLIT_KIND = {c: k for c, _l, _s, _o, k in CALC_MOLIT_SERIES}
# 시세 탭 유형 → 매매 실거래 서비스. 오피스텔 매매는 이 API들에 없다(수집 대상 아님).
CALC_DEAL_TYPES = {
    "빌라·다세대": ("RH",),
    "다가구·단독": ("SH",),
    "아파트": ("APT",),
    "상가": ("NRG",),
    "사무실": ("NRG",),
    "건물": ("NRG",),
    "전체": ("RH", "SH", "NRG", "APT"),
    "오피스텔": (),
}
# 시세 탭 유형 → 전·월세 실거래 서비스. 주택만 있다(상가·사무실·건물·오피스텔 없음).
CALC_RENT_TYPES = {
    "빌라·다세대": ("RHR",),
    "다가구·단독": ("SHR",),
    "아파트": ("APTR",),
    "전체": ("RHR", "SHR", "APTR"),
    "상가": (),
    "사무실": (),
    "건물": (),
    "오피스텔": (),
}
# 전·월세 평형(방)별 구간 — 전용면적 평수 기준(5평 미만 ~ 30평 이상)
CALC_RENT_BUCKETS = (
    ("r5", "~5평(원룸)", None, 5),
    ("r10", "5~10평(1.5~투룸)", 5, 10),
    ("r15", "10~15평(투·쓰리룸)", 10, 15),
    ("r20", "15~20평", 15, 20),
    ("r30", "20~30평", 20, 30),
    ("r99", "30평↑", 30, None),
)
CALC_MOLIT_HOWTO = ("data.go.kr에서 이 API 활용신청을 하면 다음 수집 때 자동으로 채워집니다.")
_molit_mem = {"data": None}
_molit_lock = threading.Lock()
_molit_thread = {"t": None}


def molit_http_get(url, params, timeout=9.0):
    """data.go.kr 1회 호출 — HTTP 상태·resultCode·totalCount를 함께 돌려준다.

    주소에 인증키가 들어가므로 예외 문구(요청 주소가 들어 있다)는 절대 밖으로 내보내지 않고
    실패 종류만 남긴다.
    """
    try:
        r = requests.get(url, params=params, timeout=(3.5, timeout))
    except requests.Timeout:
        return {"status": 0, "code": None, "msg": "응답 지연", "items": [], "total": 0}
    except Exception as e:  # noqa: BLE001 — 화면·로그에는 실패 종류만 알린다
        return {"status": 0, "code": None, "msg": f"요청 실패({type(e).__name__})",
                "items": [], "total": 0}
    text = r.text or ""
    code, msg, items = parse_doc(text, r.status_code)
    total = 0
    m = (re.search(r'"totalCount"\s*:\s*"?(\d+)"?', text)
         or re.search(r"<totalCount>\s*(\d+)\s*</totalCount>", text))
    if m:
        total = int(m.group(1))
    return {"status": r.status_code, "code": code, "msg": msg, "items": items, "total": total}


def molit_state_of(res):
    """한 응답 → (상태, 사유). 상태: ok · empty · blocked · auth · error."""
    st = int(res.get("status") or 0)
    code = str(res.get("code") or "")
    if st in (401, 403):
        return "blocked", f"HTTP {st}"
    if st >= 400:
        return "error", f"HTTP {st}"
    if code in ("00", "000"):
        return "ok", ""
    if code in ("20", "21", "22"):
        return "auth", KEY_ERROR_TXT.get(code, "인증 오류")
    if code in KEY_ERROR_CODES:
        # 30 = 이 API에 등록되지 않은 키(활용신청 전) — 403과 같은 뜻으로 본다.
        state = "blocked" if code == "30" else "auth"
        return state, (res.get("msg") or KEY_ERROR_TXT.get(code) or "인증 오류")
    if not code:
        return "error", (res.get("msg") or "응답을 읽지 못했습니다.")
    return "error", f"{code} {res.get('msg') or ''}".strip()


def molit_deal(it, code):
    """실거래 1건 → 집계·화면용 짧은 dict. 해제(취소)된 거래나 금액이 없는 건은 None.

    면적·대지 이름이 API마다 달라서(상업·업무용 buildingAr·plottageAr, 연립·다세대
    excluUseAr·landAr, 단독·다가구 totalFloorAr·landAr) 여러 이름을 차례로 본다.
    """
    def g(*keys):
        for k in keys:
            v = it.get(k)
            if v not in (None, ""):
                return str(v).strip()
        return ""

    if g("cdealType", "해제여부").upper() in ("O", "Y"):
        return None
    amount = as_float(g("dealAmount", "거래금액"))
    if not amount:
        return None
    area = as_float(g("buildingAr", "excluUseAr", "totalFloorAr", "건물면적", "전용면적", "연면적"))
    land = as_float(g("landAr", "대지권면적")) or as_float(g("plottageAr", "대지면적"))
    y, m, d = g("dealYear", "년"), g("dealMonth", "월"), g("dealDay", "일")
    dt = ""
    if y:
        dt = "-".join([y, (m.zfill(2) if m else "00"), (d.zfill(2) if d else "00")])
    yr = g("buildYear", "건축년도")
    return {
        "t": code, "d": g("umdNm", "법정동"), "jn": g("jibun", "지번"),
        "nm": g("aptNm", "mhouseNm", "buildingName", "건물명"),
        "a": int(round(amount)),
        "m2": round(area, 1) if area else None,
        "py": round(area / PYEONG, 1) if area else None,
        "lpy": round(land / PYEONG, 1) if land else None,
        "fl": g("floor", "층"),
        "yr": int(yr) if yr.isdigit() else None,
        "gb": g("dealingGbn", "거래구분"),
        "dt": dt,
        "u": g("buildingUse", "건물주용도"),
        "bt": g("buildingType", "건물유형"),
    }


def molit_rent(it, code):
    """전월세 실거래 1건 → 집계·화면용 짧은 dict. 금액이 없는 건은 None.

    세 API 의 칸 이름이 달라서(연립·다세대 mhouseNm·excluUseAr·floor, 단독·다가구
    totalFloorAr·houseType, 아파트 aptNm·excluUseAr) 여러 이름을 차례로 본다.
    monthlyRent == 0 이면 전세, 0 보다 크면 월세(반전세 포함).
    contractType 은 신규/갱신(없는 경우도 있다), useRRRight 는 갱신요구권 사용 여부.
    """
    def g(*keys):
        for k in keys:
            v = it.get(k)
            if v not in (None, ""):
                return str(v).strip()
        return ""

    dep = as_float(g("deposit", "보증금"))
    rent = as_float(g("monthlyRent", "월세"))
    if dep is None and rent is None:
        return None
    dep = dep or 0.0
    rent = rent or 0.0
    if dep <= 0 and rent <= 0:
        return None
    area = as_float(g("excluUseAr", "totalFloorAr", "전용면적", "연면적"))
    y, m, d = g("dealYear", "년"), g("dealMonth", "월"), g("dealDay", "일")
    dt = ""
    if y:
        dt = "-".join([y, (m.zfill(2) if m else "00"), (d.zfill(2) if d else "00")])
    yr = g("buildYear", "건축년도")
    return {
        "t": code, "d": g("umdNm", "법정동"), "jn": g("jibun", "지번"),
        "nm": g("aptNm", "mhouseNm", "건물명"),
        "dep": int(round(dep)), "rent": int(round(rent)),
        "kind": "전세" if rent <= 0 else "월세",
        "m2": round(area, 1) if area else None,
        "py": round(area / PYEONG, 1) if area else None,
        "fl": g("floor", "층"),
        "yr": int(yr) if yr.isdigit() else None,
        "ct": g("contractType", "계약구분"),
        "rr": g("useRRRight", "갱신요구권사용"),
        "ht": g("houseType", "주택유형"),
        "term": g("contractTerm", "계약기간"),
        "dt": dt,
    }


def calc_contract_kind(ct):
    """계약구분 글 → new(신규) · renew(갱신) · ''(모름)."""
    s = str(ct or "").strip()
    if "신규" in s:
        return "new"
    if "갱신" in s:
        return "renew"
    return ""


def molit_merge_state(states):
    """계약월별 상태 → 유형 하나의 상태."""
    states = [s for s in states if s]
    if not states:
        return "error"
    if all(s == "ok" for s in states):
        return "ok"
    if any(s == "ok" for s in states):
        return "partial"
    for s in ("blocked", "auth", "error", "empty"):
        if s in states:
            return s
    return "error"


def molit_fetch_month(key, code, svc, op, ym, deadline, kind="sale"):
    """한 유형·한 계약월 → 정규화한 거래. 여러 장이면 totalCount를 보고 끝까지 넘긴다."""
    parse_one = molit_rent if kind == "rent" else molit_deal
    url = f"{RTMS_BASE}/{svc}/{op}"
    out = {"state": "ok", "note": "", "items": [], "total": 0}
    page = 1
    while page <= CALC_MOLIT_MAX_PAGES:
        if time.time() > deadline:
            out["state"] = "partial" if out["items"] else "error"
            out["note"] = "시간이 모자라 일부만 받았습니다."
            break
        res = molit_http_get(url, {"serviceKey": key, "LAWD_CD": SIGUNGU_CD,
                                   "DEAL_YMD": ym, "numOfRows": str(CALC_MOLIT_PAGE_ROWS),
                                   "pageNo": str(page), "_type": "json"})
        state, why = molit_state_of(res)
        if state != "ok":
            if page == 1:
                out["state"] = state
            else:
                out["state"] = "partial"
            out["note"] = why
            break
        rows = res.get("items") or []
        out["total"] = res.get("total") or len(rows)
        for it in rows:
            one = parse_one(it, code)
            if one:
                out["items"].append(one)
        if not rows or len(rows) < CALC_MOLIT_PAGE_ROWS:
            break
        if out["total"] and page * CALC_MOLIT_PAGE_ROWS >= out["total"]:
            break
        page += 1
    return out


def molit_fetch_all(key, months=None):
    """송파구 실거래 6종(매매 3 + 전·월세 3) × 최근 6개월 → 캐시 스냅샷(dict). 유형·달마다 따로 받는다."""
    months = months or recent_months(CALC_MOLIT_MONTHS)
    deadline = time.time() + CALC_MOLIT_DEADLINE
    got = {code: {"states": [], "notes": [], "items": [], "reason": ""}
           for code, _l, _s, _o, _k in CALC_MOLIT_SERIES}
    tasks = [(code, svc, op, ym, kind)
             for code, _l, svc, op, kind in CALC_MOLIT_SERIES for ym in months]
    if tasks:
        pool = ThreadPoolExecutor(max_workers=8)
        futs = {pool.submit(molit_fetch_month, key, code, svc, op, ym, deadline, kind): (code, ym)
                for code, svc, op, ym, kind in tasks}
        try:
            for fut in as_completed(futs, timeout=CALC_MOLIT_DEADLINE):
                code, ym = futs[fut]
                try:
                    res = fut.result()
                except Exception as e:  # noqa: BLE001 — 한 달 실패가 전체를 죽이지 않게
                    got[code]["states"].append("error")
                    got[code]["notes"].append(f"{ym} 조회 실패({type(e).__name__})")
                    continue
                got[code]["states"].append(res["state"])
                if res.get("note"):
                    got[code]["notes"].append(f"{ym} {res['note']}")
                    if res["state"] != "ok" and not got[code].get("reason"):
                        got[code]["reason"] = res["note"]
                got[code]["items"].extend(res["items"])
        except FuturesTimeout:
            for code, _ym in futs.values():
                if len(got[code]["states"]) < len(months):
                    got[code]["notes"].append("시간이 모자라 일부 달을 받지 못했습니다.")
        pool.shutdown(wait=False)

    series, deals, rents = {}, [], []
    for code, label, _svc, _op, kind in CALC_MOLIT_SERIES:
        info = got[code]
        state = molit_merge_state(info["states"])
        if state in ("ok", "empty") and not info["items"]:
            state = "empty"
        # 전·월세 API 가 403(또는 코드 30)이면 '활용신청 전(unapproved)'으로 따로 적는다.
        if kind == "rent" and state == "blocked":
            state = "unapproved"
        note = ""
        reason = got[code].get("reason") or ""
        tail = f" ({reason})" if reason else ""
        if state in ("blocked", "unapproved"):
            note = f"{label}는 활용신청이 되어 있지 않아 아직 받을 수 없습니다{tail}. " + CALC_MOLIT_HOWTO
        elif state == "auth":
            note = f"{label}를 인증키 문제로 받지 못했습니다{tail}. " + (info["notes"][0] if info["notes"] else "")
        elif state == "error":
            note = f"{label}를 받지 못했습니다{tail}. " + (info["notes"][0] if info["notes"] else "")
        elif state == "partial":
            note = f"{label}는 일부 달만 받았습니다{tail}. " + (info["notes"][0] if info["notes"] else "")
        elif state == "empty":
            note = f"{label} 최근 {len(months)}개월 신고분이 없습니다."
        series[code] = {"label": label, "state": state, "n": len(info["items"]),
                        "note": note, "reason": reason, "kind": kind}
        if kind == "rent":
            rents.extend(info["items"])
        else:
            deals.extend(info["items"])

    # 같은 거래가 두 달에 걸쳐 오는 경우가 있어 한 번만 센다(해제 거래는 위에서 이미 뺐다).
    seen, uniq = set(), []
    for d in deals:
        k = (d.get("t"), d.get("d"), d.get("jn"), d.get("dt"), d.get("a"),
             d.get("m2"), d.get("fl"))
        if k in seen:
            continue
        seen.add(k)
        uniq.append(d)
    uniq.sort(key=lambda d: (d.get("dt") or ""), reverse=True)
    # 전·월세는 해제 여부 칸이 없어 같은 조건의 거래를 한 번만 센다.
    seen, runiq = set(), []
    for d in rents:
        k = (d.get("t"), d.get("d"), d.get("jn"), d.get("nm"), d.get("dt"),
             d.get("dep"), d.get("rent"), d.get("m2"), d.get("fl"), d.get("ct"))
        if k in seen:
            continue
        seen.add(k)
        runiq.append(d)
    runiq.sort(key=lambda d: (d.get("dt") or ""), reverse=True)
    months_sorted = sorted(months)
    return {
        "at": time.time(),
        "as_of": now_iso(),
        "months": months,
        "from": f"{months_sorted[0][:4]}-{months_sorted[0][4:]}" if months_sorted else None,
        "to": f"{months_sorted[-1][:4]}-{months_sorted[-1][4:]}" if months_sorted else None,
        "series": series,
        "deals": uniq,
        "rents": runiq,
    }


def molit_load_saved():
    """settings 표에 남겨 둔 실거래 캐시를 읽는다(없거나 깨졌으면 None)."""
    try:
        raw = get_setting(CALC_MOLIT_SETTING)
    except Exception:
        return None
    if not raw:
        return None
    try:
        saved = json.loads(raw)
    except Exception:
        return None
    if not isinstance(saved, dict) or not isinstance(saved.get("deals"), list):
        return None
    try:
        saved["at"] = float(saved.get("at") or 0)
    except (TypeError, ValueError):
        saved["at"] = 0.0
    return saved


def molit_take_lock():
    """여러 워커가 동시에 받지 않게 2분짜리 표시를 남긴다(설정 표 공유)."""
    try:
        v = get_setting(CALC_MOLIT_LOCK_SETTING)
        if v and time.time() - float(v) < 120:
            return False
    except Exception:
        pass
    try:
        set_setting(CALC_MOLIT_LOCK_SETTING, str(time.time()))
    except Exception:
        pass
    return True


def molit_start_refresh(force=False):
    """실거래 수집을 뒤에서 시작한다(이미 돌고 있으면 그 스레드를 돌려준다)."""
    with _molit_lock:
        running = _molit_thread.get("t")
        if running is not None and running.is_alive():
            return running
        try:
            key = current_datakey()
        except Exception:
            key = ""
        if not key:
            return None
        if not force and not molit_take_lock():
            return None

        def work():
            try:
                snap = molit_fetch_all(key)
                _molit_mem["data"] = snap
                try:
                    set_setting(CALC_MOLIT_SETTING, json.dumps(snap, ensure_ascii=False))
                except Exception:
                    app.logger.warning("국토부 실거래 캐시를 저장하지 못했습니다")
            except Exception as e:  # noqa: BLE001 — 수집 실패가 화면을 막지 않는다
                app.logger.warning("국토부 실거래 수집 실패: %s", type(e).__name__)

        t = threading.Thread(target=work, name="molit-refresh", daemon=True)
        _molit_thread["t"] = t
        t.start()
        return t


def molit_snapshot(wait=0.0):
    """지금 있는 실거래 캐시(메모리 → settings). 오래됐으면 뒤에서 새로 받는다.

    wait 초까지만 수집을 기다린다 — 첫 화면이 실거래 수집 때문에 늦어지지 않게 짧게 둔다.
    """
    data = _molit_mem.get("data")
    if data is None:
        data = molit_load_saved()
        if data is not None:
            _molit_mem["data"] = data
    stale = data is None or (time.time() - float(data.get("at") or 0)) > CALC_MOLIT_TTL
    if stale:
        t = molit_start_refresh()
        if wait and t is not None and t.is_alive():
            t.join(max(0.1, wait))
            data = _molit_mem.get("data") or data
    return data


def calc_molit_meta(snap):
    """화면 머리말 — 실거래 자료 상태. available 은 인증키가 있는지만 본다."""
    try:
        has_key = bool(current_datakey())
    except Exception:
        has_key = False
    meta = {"available": has_key, "as_of": None, "count": 0, "rent_count": 0,
            "from": None, "to": None, "note": "", "blocked": [], "series": {}}
    if not has_key:
        meta["note"] = "국토부 실거래가 자료는 아직 연결되지 않았습니다(공공데이터포털 인증키 필요)."
        return meta
    if not snap:
        meta["note"] = "국토부 실거래가를 처음 받아 오는 중입니다. 잠시 뒤 새로고침하면 채워집니다."
        return meta
    meta.update(as_of=snap.get("as_of"), count=len(snap.get("deals") or []),
                rent_count=len(snap.get("rents") or []),
                **{"from": snap.get("from"), "to": snap.get("to")})
    meta["series"] = snap.get("series") or {}
    meta["blocked"] = [v.get("label") for v in meta["series"].values()
                       if v.get("state") in ("blocked", "unapproved")]
    notes = [v.get("note") for v in meta["series"].values()
             if v.get("state") in ("blocked", "unapproved", "auth", "error", "partial") and v.get("note")]
    if notes:
        meta["note"] = " / ".join(notes)
    return meta


def calc_age_span(year):
    """준공연도 → 지난 햇수(모르면 None)."""
    if not year:
        return None
    try:
        return max(0, datetime.now(KST).year - int(year))
    except (TypeError, ValueError):
        return None


def calc_age_key(year):
    """준공연도 → 신축(5년 이내)·준신축(5~15년)·구축(15년 이상)."""
    span = calc_age_span(year)
    if span is None:
        return ""
    if span <= 5:
        return "new"
    if span <= 15:
        return "mid"
    return "old"


def calc_band_range(bands, key):
    for k, _lbl, lo, hi in bands:
        if k == key:
            return lo, hi
    return None, None


def calc_nrg_bucket(deal):
    """상업·업무용 거래 → 상가·사무실·건물. 건물주용도 글을 보고 나눈다(모르면 건물).

    '건물'은 통건물 매매를 따로 표시하는 항목이 API에 없어, 상가·사무실로 나뉘지 않는
    거래를 모두 담는다(집계할 때 상가·사무실 거래도 함께 본다 — 화면에 그렇게 적는다).
    """
    s = re.sub(r"\s+", "", str(deal.get("u") or ""))
    if "업무" in s:
        return "사무실"
    if any(k in s for k in ("근린생활", "판매", "위락", "숙박", "문화", "관광",
                            "의료", "교육", "노유자", "운동", "자동차")):
        return "상가"
    return "건물"


def calc_jibun_text(jibun):
    """실거래 지번 글 — 단독·다가구처럼 개인정보로 가려진 번지(1**)는 '지번 비공개'로."""
    s = str(jibun or "").strip()
    if not s:
        return ""
    if "*" in s or "○" in s:
        return "지번 비공개"
    return s


def calc_rent_summary(rows, trade="전세"):
    """전·월세 표본 묶음 → 건수·중위 보증금·월세·평당 보증금·평당 월세·기간."""
    dts = sorted(d["dt"] for d in rows if d.get("dt"))
    return {
        "n": len(rows),
        "amount": calc_median([d.get("dep") for d in rows], 0),
        "rent": calc_median([d.get("rent") for d in rows], 0) if trade == "월세" else None,
        "per_py": calc_median([d["dep"] / d["py"] for d in rows if d.get("dep") and d.get("py")], 1),
        "rent_per_py": (calc_median([d["rent"] / d["py"] for d in rows
                                     if d.get("rent") and d.get("py")], 1)
                        if trade == "월세" else None),
        "from": dts[0] if dts else None,
        "to": dts[-1] if dts else None,
    }


def calc_rent_stats(snap, dong="송파 전체", tp="빌라·다세대", trade="전세",
                    py_key="all", fl_key="전체", age_key="all", ct_key="all", limit=30):
    """국토부 전·월세 실거래 → 조건별 중위 보증금·월세·평당가 + 신규/갱신 + 평형(방)별 요약.

    기본 머리값은 신규 계약 기준이다(없을 때만 전체). 갱신은 갱신요구권 5% 상한 등으로
    시장가와 달라지므로 contracts.new/renew 를 따로 남기고, 평형(방)별로도 같이 나눈다.
    """
    res = {"n": 0, "per_py": None, "per_land_py": None, "amount": None, "rent": None,
           "per_py_rent": None, "from": None, "to": None, "with_year": 0, "with_land": 0,
           "with_contract": 0, "items": [], "buckets": [], "contracts": {},
           "headline": "", "state": "", "note": "", "mode": "rent", "kind": trade}
    codes = CALC_RENT_TYPES.get(tp, ())
    if not codes:
        res["state"] = "no_type"
        res["note"] = (f"{tp} 전·월세 실거래는 수집 대상이 아닙니다"
                       "(국토부 전·월세 실거래는 빌라·다세대·단독·다가구·아파트만).")
        return res
    if not snap:
        res["state"] = "loading"
        res["note"] = "국토부 전·월세 실거래를 받아 오는 중입니다. 잠시 뒤 새로고침해 주세요."
        return res
    series = snap.get("series") or {}
    rents = snap.get("rents")
    if not isinstance(rents, list):
        # 2026-12-30 이전 캐시(매매만) — 다음 수집 때 전·월세가 채워진다.
        res["state"] = "no_data"
        res["note"] = "국토부 전·월세 실거래 자료가 아직 수집되지 않았습니다. 잠시 뒤 새로고침하면 채워집니다."
        return res

    py_lo, py_hi = calc_band_range(CALC_PY_BANDS, py_key)
    sel = []
    for d in rents:
        if d.get("t") not in codes:
            continue
        if d.get("kind") != trade:
            continue
        if dong != "송파 전체" and d.get("d") != dong:
            continue
        if not calc_in_band(d.get("py"), py_lo, py_hi):
            continue
        if fl_key != "전체" and calc_floor_cat(d.get("fl")) != fl_key:
            continue
        if age_key != "all" and calc_age_key(d.get("yr")) != age_key:
            continue
        ck = calc_contract_kind(d.get("ct"))
        if ct_key == "new" and ck != "new":
            continue
        if ct_key == "renew" and ck != "renew":
            continue
        if ct_key == "unknown" and ck != "":
            continue
        sel.append(d)

    new = [d for d in sel if calc_contract_kind(d.get("ct")) == "new"]
    renew = [d for d in sel if calc_contract_kind(d.get("ct")) == "renew"]
    unknown = [d for d in sel if not calc_contract_kind(d.get("ct"))]

    res["n"] = len(sel)
    dts = sorted(d["dt"] for d in sel if d.get("dt"))
    if dts:
        res["from"], res["to"] = dts[0], dts[-1]
    res["with_year"] = sum(1 for d in sel if d.get("yr"))
    res["with_contract"] = sum(1 for d in sel if d.get("ct"))
    res["contracts"] = {"all": calc_rent_summary(sel, trade),
                        "new": calc_rent_summary(new, trade),
                        "renew": calc_rent_summary(renew, trade),
                        "unknown": calc_rent_summary(unknown, trade)}

    if sel:
        if ct_key == "new":
            head, res["headline"] = sel, "신규"
        elif ct_key == "renew":
            head, res["headline"] = sel, "갱신"
        elif new:
            head, res["headline"] = new, "신규"
        else:
            head, res["headline"] = sel, "전체"
        hs = calc_rent_summary(head, trade)
        res["amount"] = hs["amount"]
        res["rent"] = hs["rent"]
        res["per_py"] = hs["per_py"]
        res["per_py_rent"] = hs["rent_per_py"]
        res["state"] = "ok"

    # 평형(방)별 요약 — 문의가 많은 원룸·1.5~투룸·투·쓰리룸 단위
    buckets = []
    for key, label, lo, hi in CALC_RENT_BUCKETS:
        rows = [d for d in sel if calc_in_band(d.get("py"), lo, hi)]
        if not rows:
            continue
        bnew = [d for d in rows if calc_contract_kind(d.get("ct")) == "new"]
        brenew = [d for d in rows if calc_contract_kind(d.get("ct")) == "renew"]
        if ct_key == "renew" or not bnew:
            bhead = rows
        else:
            bhead = bnew
        bs = calc_rent_summary(bhead, trade)
        alls = calc_rent_summary(rows, trade)
        rs = calc_rent_summary(brenew, trade) if brenew else {"n": 0, "amount": None, "rent": None}
        buckets.append({
            "key": key, "label": label, "n": len(rows),
            "new_n": len(bnew), "renew_n": len(brenew),
            "basis": "신규" if (bnew and ct_key != "renew") else "전체",
            "amount": bs["amount"], "rent": bs["rent"],
            "per_py": bs["per_py"], "rent_per_py": bs["rent_per_py"],
            "all_amount": alls["amount"], "all_rent": alls["rent"],
            "renew_amount": rs["amount"], "renew_rent": rs["rent"],
            "from": bs["from"], "to": bs["to"],
        })
    res["buckets"] = buckets

    ordered = sorted(sel, key=lambda d: (d.get("dt") or ""), reverse=True)
    res["items"] = [{
        "kind": d.get("kind"), "amount": d.get("dep"), "rent": d.get("rent"),
        "py": d.get("py"), "m2": d.get("m2"), "land_py": None,
        "fl": d.get("fl"), "year": d.get("yr"), "date": d.get("dt"), "dong": d.get("d"),
        "name": d.get("nm") or calc_jibun_text(d.get("jn")),
        "jibun": calc_jibun_text(d.get("jn")),
        "dealing": d.get("ct") or "", "type": CALC_MOLIT_LABEL.get(d.get("t"), d.get("t")),
        "use": d.get("ht") or "", "rr": d.get("rr") or "", "term": d.get("term") or "",
    } for d in ordered[:limit]]

    if not sel:
        blocked = [c for c in codes if (series.get(c) or {}).get("state") in ("unapproved", "blocked")]
        auth = [c for c in codes if (series.get(c) or {}).get("state") == "auth"]
        missing = [c for c in codes if c not in series]
        if blocked and len(blocked) == len(codes):
            res["state"] = "unapproved"
            res["note"] = ((series.get(blocked[0]) or {}).get("note") or
                           ("·".join(CALC_MOLIT_LABEL.get(c, c) for c in blocked) +
                            "는 활용신청이 되어 있지 않아 아직 못 받습니다. " + CALC_MOLIT_HOWTO))
        elif auth and len(auth) == len(codes):
            res["state"] = "auth"
            res["note"] = (series.get(auth[0]) or {}).get("note") or "인증키 문제로 받지 못했습니다."
        elif missing and len(missing) == len(codes):
            res["state"] = "no_data"
            res["note"] = "국토부 전·월세 실거래 자료가 아직 수집되지 않았습니다. 잠시 뒤 새로고침하면 채워집니다."
        else:
            res["state"] = "empty"
            extra = ""
            if blocked:
                extra = (" (" + "·".join(CALC_MOLIT_LABEL.get(c, c) for c in blocked) +
                         "는 활용신청 전이라 빠졌습니다)")
            res["note"] = "이 조건의 전·월세 실거래가 없습니다. 동·평수대·연식을 넓혀 보세요." + extra
        return res

    notes = []
    if res["headline"] == "신규":
        notes.append("중위값은 신규 계약 기준입니다. 갱신 계약은 따로 나눠 표시합니다(갱신요구권 5% 상한 등).")
    elif res["headline"] == "갱신":
        notes.append("갱신 계약만 골라 본 중위값입니다.")
    elif renew:
        notes.append("계약구분(신규·갱신)이 없는 거래라 전체 기준 중위값입니다.")
    if unknown and new and ct_key == "all":
        notes.append(f"계약구분이 없는 거래 {len(unknown)}건은 신규·갱신 중위값에서 뺐습니다.")
    if tp == "다가구·단독":
        notes.append("단독·다가구는 연면적 기준 평당가입니다.")
    blocked = [c for c in codes if (series.get(c) or {}).get("state") in ("unapproved", "blocked")]
    if blocked:
        notes.append("·".join(CALC_MOLIT_LABEL.get(c, c) for c in blocked) +
                     "는 활용신청 전(403)이라 빠졌습니다.")
    res["note"] = " ".join(notes)
    return res


def calc_deal_stats(snap, dong="송파 전체", tp="빌라·다세대", trade="매매",
                    py_key="all", fl_key="전체", age_key="all", land_key="all",
                    limit=30, ct_key="all"):
    """실거래 캐시 → 조건에 맞는 거래의 표본·중위 전용평당가·대지평당가·금액.

    화면이 기대하는 모양 그대로 {n, per_py, per_land_py, amount, from, to,
    with_year, with_land, items} 를 돌려주고, 왜 비었는지(note)·상태(state)를 덧붙인다.
    전세·월세는 calc_rent_stats 로 넘긴다(국토부 전·월세 실거래).
    """
    if trade in ("전세", "월세"):
        return calc_rent_stats(snap, dong=dong, tp=tp, trade=trade, py_key=py_key,
                               fl_key=fl_key, age_key=age_key, ct_key=ct_key, limit=limit)
    res = {"n": 0, "per_py": None, "per_land_py": None, "amount": None,
           "from": None, "to": None, "with_year": 0, "with_land": 0, "items": [],
           "state": "", "note": ""}
    codes = CALC_DEAL_TYPES.get(tp, ())
    if not codes:
        res["state"] = "no_type"
        res["note"] = f"{tp} 실거래는 수집 대상이 아닙니다(연립·다세대·단독·다가구·상업·업무용만)."
        return res
    if trade != "매매":
        res["state"] = "no_trade"
        res["note"] = "국토부 실거래 자료는 매매만 있습니다. 전세·월세는 매물 호가 탭에서 보세요."
        return res
    if not snap or not snap.get("deals"):
        res["state"] = "no_data" if snap else "loading"
        res["note"] = ("받아 둔 실거래 자료가 없습니다." if snap
                       else "국토부 실거래가를 받아 오는 중입니다. 잠시 뒤 새로고침해 주세요.")
        return res

    py_lo, py_hi = calc_band_range(CALC_PY_BANDS, py_key)
    land_lo, land_hi = calc_band_range(CALC_LAND_BANDS, land_key)
    sel = []
    for d in snap["deals"]:
        if d.get("t") not in codes:
            continue
        if tp in ("상가", "사무실") and calc_nrg_bucket(d) != tp:
            continue
        if dong != "송파 전체" and d.get("d") != dong:
            continue
        if not calc_in_band(d.get("py"), py_lo, py_hi):
            continue
        if land_key != "all" and not calc_in_band(d.get("lpy"), land_lo, land_hi):
            continue
        if fl_key != "전체" and calc_floor_cat(d.get("fl")) != fl_key:
            continue
        if age_key != "all" and calc_age_key(d.get("yr")) != age_key:
            continue
        sel.append(d)

    res["n"] = len(sel)
    res["per_py"] = calc_median([d["a"] / d["py"] for d in sel if d.get("a") and d.get("py")], 1)
    res["per_land_py"] = calc_median([d["a"] / d["lpy"] for d in sel if d.get("a") and d.get("lpy")], 1)
    res["amount"] = calc_median([d["a"] for d in sel if d.get("a")], 0)
    dates = sorted(d["dt"] for d in sel if d.get("dt"))
    if dates:
        res["from"], res["to"] = dates[0], dates[-1]
    res["with_year"] = sum(1 for d in sel if d.get("yr"))
    res["with_land"] = sum(1 for d in sel if d.get("lpy"))
    res["items"] = [{
        "kind": "매매", "amount": d.get("a"), "py": d.get("py"), "m2": d.get("m2"),
        "land_py": d.get("lpy"), "fl": d.get("fl"), "year": d.get("yr"),
        "date": d.get("dt"), "dong": d.get("d"),
        "name": d.get("nm") or calc_jibun_text(d.get("jn")),
        "jibun": calc_jibun_text(d.get("jn")), "dealing": d.get("gb"),
        "type": CALC_MOLIT_LABEL.get(d.get("t"), d.get("t")),
        "use": d.get("u"),
    } for d in sel[:limit]]
    if tp == "건물":
        res["note"] = "건물은 상업·업무용 매매 전체(상가·사무실 포함)를 함께 집계합니다."
    if not sel:
        series = (snap.get("series") or {})
        blocked = [v for c, v in series.items() if c in codes and v.get("state") == "blocked"]
        if blocked:
            res["state"] = "blocked"
            res["note"] = (blocked[0].get("note") or
                            ("·".join(v.get("label") or "" for v in blocked) +
                             "는 활용신청이 되어 있지 않아 아직 못 받습니다. " + CALC_MOLIT_HOWTO))
        else:
            res["state"] = "empty"
            res["note"] = "이 조건의 실거래가 없습니다. 동·평수대·연식을 넓혀 보세요."
    return res


def calc_newbuild_ref(snap):
    """신축(준공 5년 이내) 연립·다세대 매매 전용평당가 — 송파 전체 + 동별.

    0. 신축 실거래 기준값 카드와 4. 수지분석 결과의 '신축 시세 대비'가 이 값을 쓴다.
    표본이 3건 미만인 동은 화면이 '표본 부족·참고용'으로 알린다(값을 지우지는 않는다).
    """
    out = {"per_py": None, "n": 0, "dong": "송파 전체", "from": None, "to": None,
           "state": "", "by_dong": {}, "note": ""}
    if not snap:
        out["state"] = "loading"
        out["note"] = "국토부 실거래가를 받아 오는 중입니다."
        return out
    deals = snap.get("deals") or []
    rh = [d for d in deals if d.get("t") == "RH" and calc_age_key(d.get("yr")) == "new"]
    if not rh:
        series = snap.get("series") or {}
        st = (series.get("RH") or {}).get("state") or "empty"
        out["state"] = "blocked" if st == "blocked" else "empty"
        out["note"] = ((series.get("RH") or {}).get("note")
                       if st == "blocked" else
                       "최근 6개월 연립·다세대 매매 중 준공 5년 이내 거래가 없습니다.")
        if not out["note"]:
            out["note"] = "연립·다세대 매매 실거래가 아직 열리지 않았습니다. " + CALC_MOLIT_HOWTO
        return out
    out["from"], out["to"] = snap.get("from"), snap.get("to")
    out["per_py"] = calc_median([d["a"] / d["py"] for d in rh if d.get("a") and d.get("py")], 1)
    out["n"] = len(rh)
    out["state"] = "ok"
    groups = {}
    for d in rh:
        if d.get("d") and d.get("py") and d.get("a"):
            groups.setdefault(d["d"], []).append(d["a"] / d["py"])
    for dn, vals in groups.items():
        out["by_dong"][dn] = {"per_py": calc_median(vals, 1), "n": len(vals),
                              "from": out["from"], "to": out["to"]}
    return out


def calc_load_payload():
    """/calc 첫 화면과 /api/calc/load 가 함께 쓰는 머리말(자료 건수·기준일)."""
    rows = calc_rows()
    # 실거래 캐시는 settings 에 남아 있으면 곧바로 쓰고, 비었으면 뒤에서 받아 오게 두되
    # 첫 수집만 2초까지 기다린다(그래도 늦으면 화면이 '받는 중'이라고 말한다).
    snap = molit_snapshot(wait=2.0)
    return dict(
        as_of=datetime.now(KST).strftime("%Y-%m-%d"),
        total=len(rows),
        sources=calc_sources(rows),
        molit=calc_molit_meta(snap),
        newbuildRef=calc_newbuild_ref(snap),
        retail=calc_retail_presets(rows),
        dongs=CALC_DONGS,
    )


@app.get("/calc")
def calc_page():
    """🧮 리더스 상담·수지분석 계산기 — 로그인한 팀원만( _guard 가 막는다)."""
    init_db()
    try:
        initial = calc_load_payload()
    except Exception:
        app.logger.exception("수지분석 첫 자료를 만들지 못했습니다")
        initial = dict(as_of=datetime.now(KST).strftime("%Y-%m-%d"), total=0, sources={},
                       molit={"available": False}, newbuildRef=calc_newbuild_ref(None),
                       retail={}, dongs=CALC_DONGS)
    return render_template("calc.html", initial=initial, admin=is_admin())


@app.get("/api/calc/load")
def calc_load():
    init_db()
    try:
        return jsonify(ok=True, **calc_load_payload())
    except Exception:
        app.logger.exception("수지분석 자료 조회 실패")
        return jsonify(ok=False, error="시세 자료를 읽지 못했습니다."), 500


@app.get("/api/calc/sise")
def calc_sise():
    """송파 시세 — 리더스 홈 DB(내 매물·경쟁 매물·주택)의 호가와 국토부 실거래를 함께 집계한다.

    호가(listing)는 미니앱의 고정 스냅샷 대신 실제 표를 읽으므로 새로 넣은 매물이 바로 반영된다.
    실거래(deal)는 최근 6개월 국토부 실거래 캐시(6시간)에서 동·유형·평수·층·연식·대지권으로
    걸러 중위값을 낸다. 유형 하나가 403이면 그 유형만 비고 note 에 이유를 적는다.
    """
    init_db()
    dong = clean(request.args.get("dong"), 20) or "송파 전체"
    tp = clean(request.args.get("type"), 20) or "빌라·다세대"
    trade = clean(request.args.get("trade"), 10) or "매매"
    py_key = clean(request.args.get("py"), 10) or "all"
    dir_key = clean(request.args.get("dir"), 10) or "all"
    fl_key = clean(request.args.get("fl"), 10) or "전체"
    try:
        limit = max(1, min(int(request.args.get("limit") or 30), 60))
    except ValueError:
        limit = 30

    py_lo, py_hi = None, None
    for k, _lbl, lo, hi in CALC_PY_BANDS:
        if k == py_key:
            py_lo, py_hi = lo, hi
            break
    dir_set = None
    for k, _lbl, vals in CALC_DIR_BANDS:
        if k == dir_key:
            dir_set = vals
            break
    age_key = clean(request.args.get("age"), 10) or "all"
    land_key = clean(request.args.get("land"), 10) or "all"
    ct_key = clean(request.args.get("ct"), 10) or "all"

    try:
        rows = calc_rows()
    except Exception:
        app.logger.exception("시세 집계 실패")
        rows = []

    # 국토부 실거래 캐시(없으면 뒤에서 받아 오게 두고 1.5초만 기다린다).
    snap = molit_snapshot(wait=1.5)

    sel = []
    for x in rows:
        if dong != "송파 전체" and x.get("dong") != dong:
            continue
        if tp != "전체" and x.get("type") != tp:
            continue
        if trade != "전체" and x.get("trade") != trade:
            continue
        if not calc_in_band(x.get("py"), py_lo, py_hi):
            continue
        if dir_set is not None and str(x.get("dir") or "") not in dir_set:
            continue
        if fl_key != "전체" and calc_floor_cat(x.get("fl")) != fl_key:
            continue
        sel.append(x)

    amounts = []
    for x in sel:
        if x.get("trade") == "매매":
            amounts.append(x.get("sale"))
        elif x.get("trade") == "월세":
            amounts.append(x.get("dep"))
        else:
            amounts.append(x.get("dep"))
    ordered = sorted(sel, key=lambda x: (0 if x.get("mine") else 1, -(x.get("py") or 0)))
    listing = {
        "n": len(sel),
        "per_py": calc_median([calc_per_py(x) for x in sel], 1),
        "amount": calc_median(amounts, 0),
        "with_dir": sum(1 for x in sel if x.get("dir")),
        "items": [{
            "dong": x.get("dong"), "type": x.get("type"), "kind": x.get("trade"),
            "price": x.get("price"), "dep": x.get("dep"), "rent": x.get("rent"),
            "sale": x.get("sale"), "py": x.get("py"), "m2": x.get("m2"),
            "fl": x.get("fl"), "dir": x.get("dir"), "desc": x.get("desc"),
            "addr": x.get("addr"), "url": x.get("url"), "mine": bool(x.get("mine")),
            "agent": x.get("agent"), "src": x.get("src"),
        } for x in ordered[:limit]],
    }
    deal = calc_deal_stats(snap, dong=dong, tp=tp, trade=trade, py_key=py_key,
                           fl_key=fl_key, age_key=age_key, land_key=land_key,
                           limit=limit, ct_key=ct_key)
    return jsonify(
        ok=True,
        applied={"dong": dong, "type": tp, "trade": trade, "py": py_key,
                 "dir": dir_key, "fl": fl_key, "age": age_key, "land": land_key,
                 "ct": ct_key},
        basis="deal",
        deal=deal,
        listing=listing,
        molit=calc_molit_meta(snap),
        newbuildRef=calc_newbuild_ref(snap),
        retail=calc_retail_presets(rows),
        sources=calc_sources(rows),
        total=len(rows),
        as_of=datetime.now(KST).strftime("%Y-%m-%d"),
        bands={"py": [[k, lbl] for k, lbl, _a, _b in CALC_PY_BANDS],
               "dir": [[k, lbl] for k, lbl, _v in CALC_DIR_BANDS],
               "age": [[k, lbl] for k, lbl, _a, _b in CALC_AGE_BANDS],
               "land": [[k, lbl] for k, lbl, _a, _b in CALC_LAND_BANDS],
               "ct": [[k, lbl] for k, lbl in CALC_CONTRACT_BANDS],
               "fl": [[k, lbl] for k, lbl in CALC_FLOOR_BANDS]},
    )


@app.get("/api/calc/market")
def calc_market():
    """(구) 매물 목록 — 미니앱의 /api/market 하위 호환."""
    init_db()
    dong = clean(request.args.get("dong"), 20) or "송파 전체"
    tp = clean(request.args.get("type"), 20) or "전체"
    tr = clean(request.args.get("trade"), 10) or "전체"
    try:
        rows = calc_rows()
    except Exception:
        rows = []
    items = [x for x in rows
             if (dong == "송파 전체" or x.get("dong") == dong)
             and (tp == "전체" or x.get("type") == tp)
             and (tr == "전체" or x.get("trade") == tr)]
    return jsonify(
        ok=True, count=len(items),
        per_py_med=calc_median([calc_per_py(x) for x in items], 1),
        items=sorted(items, key=lambda x: (0 if x.get("mine") else 1, x.get("py") or 0))[:30],
    )


# ---------------------------------------------------------------- 지번 → 공개 대장
# 미니앱은 building0.com 공개 API(브이월드 토지특성·국토부 건축물대장)를 그대로 썼다.
# 같은 방식으로 부르되, 결과는 리더스 홈의 lookups 표에 90일 캐시로 남겨 두 번 부르지 않는다.

CALC_B0 = "https://www.building0.com"
CALC_B0_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")


def calc_parse_jibun(text):
    """'송파구 석촌동 157-4' / '석촌동 157-4' / '석촌동 산12-3' → (동, 번지, 산 여부)."""
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    s = re.sub(r"^(서울특별시|서울시|서울)\s*", "", s)
    s = re.sub(r"^송파구\s*", "", s)
    m = re.match(r"^([가-힣]+동)\s*(산\s*)?(\d+(?:-\d+)?)$", s)
    if not m:
        return "", "", False
    return m.group(1), m.group(3), bool(m.group(2))


def calc_split_lot(lot):
    """'157-4' → ('0157', '0004')"""
    main, _, sub = str(lot).partition("-")
    return main.zfill(4), (sub or "0").zfill(4)


def calc_b0_json(path, params=None, timeout=4.0):
    """building0.com 공개 API 1회 호출 → (data, err)."""
    try:
        r = requests.get(CALC_B0 + path, params=params, timeout=timeout,
                         headers={"User-Agent": CALC_B0_UA, "Referer": CALC_B0 + "/",
                                  "Accept": "application/json"})
        if r.status_code == 429:
            return None, "rate_limited"
        if r.status_code != 200:
            return None, "http_%s" % r.status_code
        d = r.json()
        if isinstance(d, dict) and d.get("temporaryError"):
            return None, "rate_limited"
        return d, None
    except Exception:
        return None, "timeout"


def calc_num(v):
    if v is None:
        return None
    s = str(v).replace(",", "").strip()
    if not s or s in ("-", "null", "None"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def calc_int(v):
    f = calc_num(v)
    return int(f) if f is not None else None


def calc_ymd(v):
    s = str(v or "").strip()
    if len(s) == 8 and s.isdigit():
        return "%s-%s-%s" % (s[:4], s[4:6], s[6:])
    if len(s) == 4 and s.isdigit():
        return s
    return ""


def calc_land_rows(rows):
    """토지특성/공시지가 응답을 연도 최신순으로."""
    items = [x for x in (rows or []) if isinstance(x, dict)]
    items.sort(key=lambda x: str(x.get("stdrYear") or ""), reverse=True)
    return items


def calc_parcel_payload(dong, lot, san, search, info, reg, landchar, landprice):
    """공개 대장 응답들 → 화면이 그리는 한 덩어리(대지·건축물·층별)."""
    year_now = datetime.now(KST).year
    land = {}
    lc = calc_land_rows(landchar)
    if lc:
        it = lc[0]
        land.update(
            jimok=it.get("lndcgrCodeNm") or "",
            use_situation=it.get("ladUseSittnNm") or "",
            zone=it.get("prposArea1Nm") or "",
            zone2=it.get("prposArea2Nm") or "",
            road_side=it.get("roadSideCodeNm") or "",
            terrain=it.get("tpgrphHgCodeNm") or "",
            shape=it.get("tpgrphFrmCodeNm") or "",
            land_m2_land=calc_num(it.get("lndpclAr")),
            land_stdr_year=it.get("stdrYear") or "",
        )
    lp = calc_land_rows(landprice)
    if lp:
        p = lp[0]
        land.update(price_per_m2=calc_num(p.get("pblntfPclnd")), price_year=p.get("stdrYear") or "")

    land_m2 = calc_num((info or {}).get("buildingLandArea")) or land.get("land_m2_land")
    if land_m2:
        land["land_m2"] = round(land_m2, 2)
        land["land_py"] = round(land_m2 / PYEONG, 1)
    if land.get("price_per_m2"):
        land["price_per_py"] = round(land["price_per_m2"] * PYEONG)
        if land_m2:
            land["price_total"] = round(land["price_per_m2"] * land_m2)

    items = [x for x in ((reg or {}).get("items") or []) if isinstance(x, dict)]
    items = [x for x in items if x.get("mainPurpsCdNm")] or items
    main = None
    for x in items:
        if x.get("mainAtchGbCdNm") == "주건축물":
            main = x
            break
    if main is None and items:
        main = items[0]

    bldg = {"found": bool(main)}
    if main:
        inf = info or {}
        gross = calc_num(main.get("totArea")) or calc_num(main.get("totDongTotArea"))
        arch = calc_num(main.get("archArea"))
        plat = calc_num(main.get("platArea")) or land_m2
        bcr = calc_num(main.get("bcRat"))
        far = calc_num(main.get("vlRat"))
        approval = calc_ymd(main.get("useAprDay"))
        yr = approval[:4] if len(approval) >= 4 else ""
        age = (year_now - int(yr)) if yr.isdigit() else None
        park = calc_int(main.get("pkngCnt"))
        if park is None:
            park = (calc_int(main.get("indrAutoUtcnt")) or 0) + (calc_int(main.get("oudrAutoUtcnt")) or 0)
            if not park:
                park = calc_int(inf.get("parkingCapacity"))
        bldg.update(
            main_purpose=main.get("mainPurpsCdNm") or "",
            etc_purpose=main.get("etcPurps") or "",
            register_kind=main.get("regstrKindCdNm") or "",
            permit=main.get("pmsnoGbCdNm") or "",
            structure=main.get("strctCdNm") or "",
            roof=main.get("roofCdNm") or "",
            land_m2=round(plat, 2) if plat else None,
            arch_m2=round(arch, 2) if arch else None,
            arch_py=round(arch / PYEONG, 1) if arch else None,
            gross_m2=round(gross, 2) if gross else None,
            gross_py=round(gross / PYEONG, 1) if gross else None,
            bcr=round(bcr, 2) if bcr is not None else calc_num(inf.get("buildingCoverage")),
            far=round(far, 2) if far is not None else calc_num(inf.get("floorAreaRatio")),
            floors_above=calc_int(main.get("grndFlrCnt")),
            floors_below=calc_int(main.get("ugrndFlrCnt")),
            height_m=calc_num(main.get("heit")),
            households=calc_int(main.get("hhldCnt")),
            families=calc_int(main.get("fmlyCnt")),
            elevator=(calc_int(main.get("rideUseElvtCnt"))
                      if main.get("rideUseElvtCnt") is not None else calc_int(inf.get("elevatorQuantity"))),
            parking=park,
            use_approval=approval,
            approval_year=yr,
            age=age,
            road_address=main.get("newPlatPlc") or "",
            source=(main.get("source") or (reg or {}).get("source") or ""),
        )
        road_w = max(calc_num(inf.get("frontRoadWidth")) or 0,
                     calc_num(inf.get("rearRoadWidth")) or 0,
                     calc_num(inf.get("leftRoadWidth")) or 0,
                     calc_num(inf.get("rightRoadWidth")) or 0)
        if road_w:
            bldg["road_width_m"] = road_w

    return {
        "address": (search or {}).get("address") or "서울특별시 송파구 %s %s" % (dong, lot),
        "road_address": bldg.get("road_address") or "",
        "label": (search or {}).get("label") or "%s %s" % (dong, lot),
        "pnu": (search or {}).get("pnu") or "",
        "san": san,
        "lat": calc_num((search or {}).get("lat")),
        "lng": calc_num((search or {}).get("lng")),
        "land": land,
        "bldg": bldg,
    }


def calc_make_pnu(dong, lot, san):
    """동 이름 + 번지 → PNU 19자리(시군구5 + 법정동5 + 대지구분1 + 본번4 + 부번4).

    building0.com 검색 색인에 빠진 필지(예: 석촌동 180-4)도 동 법정동코드와 번지만으로
    공개 대장을 바로 부를 수 있게 PNU 를 만든다. 모르는 동이면 빈 글.
    """
    bjd = DONG_CD.get(str(dong or "").strip()) or ""
    if not bjd or not str(lot or "").strip():
        return ""
    bun, ji = calc_split_lot(lot)
    return "%s%s%s%s%s" % (SIGUNGU_CD, bjd, "2" if san else "1", bun, ji)


def calc_pnu_hit(dong, lot, san):
    """검색 결과에서 못 찾았을 때 쓰는 지번 행 — 법정동코드 + 번지로 만든 PNU."""
    pnu = calc_make_pnu(dong, lot, san)
    if not pnu:
        return None
    lot_txt = "%s%s" % ("산" if san else "", lot)
    return {"pnu": pnu, "label": "%s %s" % (dong, lot_txt),
            "address": "서울특별시 송파구 %s %s" % (dong, lot_txt),
            "lat": None, "lng": None}


def calc_fetch_parcel(dong, lot, san):
    """building0.com 에서 이 지번 자료를 모은다 → (payload, err, 비슷한 지번 안내)."""
    s, err = calc_b0_json("/api/search.php", {"q": "%s %s" % (dong, lot)}, timeout=3.5)
    if err:
        return None, err, ""
    cand = ((s or {}).get("building") or []) + ((s or {}).get("trade") or [])
    cand = [x for x in cand if isinstance(x, dict) and x.get("pnu")]
    want_bun, want_ji = calc_split_lot(lot)
    hit = None
    for x in cand:
        p = str(x.get("pnu") or "")
        if p[-8:-4] == want_bun and p[-4:] == want_ji:
            hit = x
            break
    near = ", ".join(dict.fromkeys(
        str(x.get("address") or x.get("label") or "").replace("서울특별시 송파구 ", "")
        for x in cand[:3] if x.get("address") or x.get("label")))
    # 2026-12-30: building0.com 검색은 색인에 빠진 필지를 아예 못 찾는다(석촌동 180-4 → 결과 0건).
    # 검색이 비었다고 없는 땅으로 답하지 않고, 동 법정동코드·번지로 PNU 를 만들어 대장을 직접 부른다.
    direct = hit is None
    if direct:
        hit = calc_pnu_hit(dong, lot, san)
        if hit is None:
            return None, "not_found", near
    pnu = str(hit["pnu"])
    sig, bjd = pnu[:5], pnu[5:10]
    bun, ji = pnu[-8:-4], pnu[-4:]
    plat = "1" if san else "0"

    params_reg = {"sigunguCd": sig, "bjdongCd": bjd, "platGbCd": plat, "bun": bun, "ji": ji}
    info, e1 = calc_b0_json("/api/building-info.php", {"pnu": pnu}, timeout=3.0)
    reg, e2 = calc_b0_json("/api/buildings.php", params_reg, timeout=3.0)
    if not ((reg or {}).get("items")) and not direct:
        time.sleep(0.8)
        reg, e2 = calc_b0_json("/api/buildings.php", dict(params_reg, refresh="1"), timeout=3.5)
    lc, e3 = calc_b0_json("/api/landchar.php", {"pnu": pnu}, timeout=3.0)
    if (direct and not ((reg or {}).get("items")) and not ((lc or {}).get("items"))
            and not (e1 or e2 or e3)):
        # 검색에도 없고, 건축물대장·토지특성에도 없는 번지 → 정말 없는 지번이다
        return None, "not_found", near
    lp, e4 = calc_b0_json("/api/landprice.php", {"pnu": pnu}, timeout=3.0)
    if not direct and not ((lc or {}).get("items")) and not ((lp or {}).get("items")):
        time.sleep(0.8)
        lc, e3 = calc_b0_json("/api/landchar.php", {"pnu": pnu, "refresh": "1"}, timeout=3.0)
        lp, e4 = calc_b0_json("/api/landprice.php", {"pnu": pnu, "refresh": "1"}, timeout=3.0)
    info = (info or {}).get("data") if isinstance(info, dict) else None
    payload = calc_parcel_payload(dong, lot, san, hit, info, reg,
                                  (lc or {}).get("items"), (lp or {}).get("items"))

    floors, e5 = calc_b0_json(
        "/api/floors.php",
        {"sigunguCd": sig, "bjdongCd": bjd, "platGbCd": plat, "bun": bun, "ji": ji},
        timeout=3.0)
    agg = {}
    for x in [y for y in ((floors or {}).get("items") or []) if isinstance(y, dict)]:
        label = x.get("flrNoNm") or ""
        if not label:
            continue
        a = calc_num(x.get("area")) or 0
        gb = x.get("flrGbCdNm") or ""
        n = int(calc_num(x.get("flrNo")) or 0) if str(x.get("flrNo") or "").isdigit() else 0
        cur = agg.setdefault((gb, n), {"floor": label, "area_m2": 0.0, "purposes": []})
        cur["area_m2"] += a
        p = x.get("mainPurpsCdNm") or ""
        if p and p not in cur["purposes"]:
            cur["purposes"].append(p)
    flist = []
    for k in sorted(agg.keys(), key=lambda kk: ({"지하": 0, "지상": 1, "옥탑": 2}.get(kk[0], 1), kk[1])):
        v = agg[k]
        flist.append({"floor": v["floor"],
                      "area_m2": round(v["area_m2"], 2),
                      "area_py": round(v["area_m2"] / PYEONG, 1),
                      "purpose": ", ".join(v["purposes"])[:60]})
    payload["floors"] = flist
    payload["missing"] = [n for n, e in (("건축물대장", e2), ("토지특성", e3),
                                        ("공시지가", e4), ("층별정보", e5)) if e]
    if e2 and e3 and e4 and e1:
        return None, ("rate_limited" if "rate_limited" in (e1, e2, e3, e4) else e1), ""
    if payload["bldg"].get("found") is False and not payload["land"]:
        return None, "not_found", near
    return payload, None, ""


def calc_parcel_cache_get(key):
    try:
        rows = q("SELECT payload, fetched_at FROM lookups WHERE key=?", (key,))
    except Exception:
        return None, ""
    if not rows:
        return None, ""
    try:
        return json.loads(rows[0].get("payload") or "null"), (rows[0].get("fetched_at") or "")
    except Exception:
        return None, ""


def calc_parcel_cache_put(key, payload):
    try:
        x("INSERT INTO lookups(key,payload,fetched_at) VALUES(?,?,?) "
          "ON CONFLICT(key) DO UPDATE SET payload=excluded.payload, "
          "fetched_at=excluded.fetched_at",
          (key, json.dumps(payload, ensure_ascii=False), now_iso()))
    except Exception:
        app.logger.warning("지번 대장 캐시 저장 실패: %s", key)


@app.get("/api/calc/parcel")
def calc_parcel():
    """?q=석촌동 157-4 → 공개 건축물대장·토지특성·공시지가·층별(90일 캐시)."""
    init_db()
    raw = clean(request.args.get("q"), 60)
    fresh = (request.args.get("refresh") or "") == "1"
    dong, lot, san = calc_parse_jibun(raw)
    if not dong or not lot:
        return jsonify(ok=False, error="지번을 '석촌동 157-4'처럼 동+번지로 입력해 주세요."), 400

    key = "calc-parcel:%s %s%s" % (dong, lot, " 산" if san else "")
    cached, cached_at = calc_parcel_cache_get(key)
    want_bun, want_ji = calc_split_lot(lot)
    if cached:
        pnu = str(cached.get("pnu") or "")
        if not pnu or pnu[-8:-4] != want_bun or pnu[-4:] != want_ji:
            cached, cached_at = None, ""   # 다른 필지를 이 지번으로 저장해 둔 경우
    age_days = None
    if cached_at[:10]:
        try:
            age_days = (datetime.now(KST).date()
                        - datetime.strptime(cached_at[:10], "%Y-%m-%d").date()).days
        except ValueError:
            age_days = None
    if cached and not fresh and age_days is not None and age_days < CALC_PARCEL_TTL_DAYS:
        out = dict(cached)
        out.update(ok=True, cached=True, cached_at=cached_at[:10], dong=dong)
        return jsonify(out)

    payload, err, near = calc_fetch_parcel(dong, lot, san)
    if payload:
        today = datetime.now(KST).strftime("%Y-%m-%d")
        calc_parcel_cache_put(key, payload)
        out = dict(payload)
        out.update(ok=True, cached=False, cached_at=today, dong=dong)
        return jsonify(out)

    if cached:
        out = dict(cached)
        out.update(ok=True, cached=True, cached_at=cached_at[:10], stale=True,
                   error="공개 대장 서버가 잠시 응답을 제한했습니다. 저장해 둔 자료로 표시합니다.")
        return jsonify(out)
    if err == "not_found":
        msg = "'%s %s' 공개 대장 자료를 찾지 못했습니다. 번지를 확인해 주세요." % (dong, lot)
        if near:
            msg += " (비슷한 지번: %s)" % near
        return jsonify(ok=False, error=msg)
    if err == "rate_limited":
        return jsonify(ok=False,
                       error="공개 대장 서버(building0.com)가 잠시 조회를 제한하고 있습니다. 1분 뒤 다시 조회해 주세요.")
    return jsonify(ok=False, error="건축물대장 조회가 지연되었습니다. 잠시 후 다시 조회해 주세요.")


# ---------------------------------------------------------------- 📸 사진 GPS → 주소
# 사진에 찍힌 좌표를 주소로 바꾼다. 카카오(키 있을 때) → OpenStreetMap → 가까운 동 중심
# 순서로 찾고, 결과는 워커 메모리에만 잠깐 둔다(사진 자체는 서버에 남기지 않는다).

_rev_cache = {}
_rev_lock = threading.Lock()
REV_CACHE_MAX = 2000


def _kakao_reverse(lat, lng):
    if not KAKAO_REST_KEY:
        return None
    try:
        r = requests.get("https://dapi.kakao.com/v2/local/geo/coord2address.json",
                         params={"x": "%.7f" % lng, "y": "%.7f" % lat, "input_coord": "WGS84"},
                         headers={"Authorization": "KakaoAK " + KAKAO_REST_KEY}, timeout=4)
        if r.status_code != 200:
            return None
        docs = (r.json() or {}).get("documents") or []
        if not docs:
            return None
        d0 = docs[0] or {}
        jibun = ((d0.get("address") or {}).get("address_name")) or ""
        road = ((d0.get("road_address") or {}).get("address_name")) or ""
        name = jibun or road
        if not name:
            return None
        return {"address": name, "road": road, "approx": False}
    except Exception:
        return None


def _nominatim_reverse(lat, lng):
    """OpenStreetMap 역지오코딩 — display_name은 거꾸로 붙어 오므로 주소 조각으로 다시 짠다."""
    try:
        r = requests.get("https://nominatim.openstreetmap.org/reverse",
                         params={"lat": "%.7f" % lat, "lon": "%.7f" % lng,
                                 "format": "jsonv2", "accept-language": "ko", "zoom": 18},
                         headers={"User-Agent": NOMINATIM_UA}, timeout=6)
        if r.status_code != 200:
            return None
        d = r.json() or {}
        a = d.get("address") or {}
        dong = (a.get("suburb") or a.get("quarter") or a.get("neighbourhood")
                or a.get("village") or a.get("town") or "")
        gu = a.get("city_district") or a.get("borough") or a.get("city") or a.get("county") or ""
        road = a.get("road") or ""
        num = a.get("house_number") or ""
        road_full = ("%s %s" % (road, num)).strip() if road else ""
        name = " ".join(x for x in (gu, dong) if x)
        if road_full:
            name = (name + " " + road_full).strip()
        if not name:
            name = _short_address(d.get("display_name") or "")
        if not name:
            return None
        return {"address": name, "road": road_full, "dong": dong, "approx": False}
    except Exception:
        return None


def _short_address(name):
    """역지오코딩 주소를 폴더 이름으로 쓸 만큼만 줄인다('서울 송파구 삼전동 180-22')."""
    s = re.sub(r"\s+", " ", str(name or "")).strip()
    s = s.replace("대한민국", " ").strip()
    s = re.sub(r"^(서울특별시|서울시)\s*", "서울 ", s)
    parts = [p.strip(" ,") for p in s.split(",")]
    parts = [p for p in parts if p and p not in ("대한민국", "South Korea")]
    s = " ".join(parts) if parts else s
    s = re.sub(r"^서울\s+", "", s)
    return s.strip()


def reverse_geocode(lat, lng):
    """좌표 → {address, dong, road, approx}. 못 찾으면 가까운 동 중심으로 '○○동 부근'."""
    try:
        lat = float(lat)
        lng = float(lng)
    except (TypeError, ValueError):
        return None
    if not (-90 <= lat <= 90 and -180 <= lng <= 180) or (lat == 0 and lng == 0):
        return None
    key = "%.4f,%.4f" % (lat, lng)
    with _rev_lock:
        hit = _rev_cache.get(key)
    if hit:
        return dict(hit)

    found = _kakao_reverse(lat, lng) or _nominatim_reverse(lat, lng)
    out = None
    if found:
        addr = _short_address(found.get("address"))
        dong = (found.get("dong") or parse_bjdong(addr)[0]
                or parse_bjdong(found.get("road") or "")[0])
        if addr:
            out = {"address": addr, "dong": dong or "기타",
                   "road": _short_address(found.get("road") or ""),
                   "approx": bool(found.get("approx")), "lat": lat, "lng": lng}
    if out is None:
        best, best_d = "", 1e9
        for name, (dlat, dlng) in DONG_CENTER.items():
            d2 = (dlat - lat) ** 2 + (dlng - lng) ** 2
            if d2 < best_d:
                best, best_d = name, d2
        if best and best_d ** 0.5 < 0.045:   # 약 5km 안 — 송파 밖 좌표까지 동 이름을 붙이지 않는다
            out = {"address": "%s 부근(좌표 %.4f, %.4f)" % (best, lat, lng), "dong": best,
                   "road": "", "approx": True, "lat": lat, "lng": lng}
    if out is None:
        out = {"address": "위치 정보 없음(좌표 %.4f, %.4f)" % (lat, lng), "dong": "좌표",
               "road": "", "approx": True, "lat": lat, "lng": lng}
    with _rev_lock:
        if len(_rev_cache) > REV_CACHE_MAX:
            _rev_cache.clear()
        _rev_cache[key] = dict(out)
    return out


@app.post("/api/photo/geocode")
def api_photo_geocode():
    """사진 GPS 좌표들 → 주소. {points:[{lat,lon}…]} (한 번에 8곳까지)."""
    body = request.get_json(silent=True) or {}
    points = body.get("points") or []
    if not isinstance(points, list):
        return jsonify(ok=False, error="points 목록이 필요합니다."), 400
    out = {}
    for pt in points[:8]:
        if not isinstance(pt, dict):
            continue
        lat, lon = pt.get("lat"), pt.get("lon")
        try:
            k = "%.4f,%.4f" % (float(lat), float(lon))
        except (TypeError, ValueError):
            continue
        got = reverse_geocode(lat, lon)
        if got:
            out[k] = got
    return jsonify(ok=True, results=out, count=len(out))


# ---------------------------------------------------------------- 📸 매물 고르기
# 사진 정리함이 '어느 매물에 붙일까' 고를 때 쓰는 목록. 손님 브리핑과 같은 키
# (mine:{id} · article:{매물번호})를 써서, 여기서 붙인 사진이 브리핑에 그대로 뜬다.


def photo_listing_candidates():
    """사진을 붙일 수 있는 매물 — 내 매물(노출중) + 경쟁 매물(최신) + 주택(매물번호 1건)."""
    out = []
    try:
        mine = listing_rows(0)
    except Exception:
        mine = []
    for r in mine:
        if str(r.get("status") or "") == LISTING_STATUS_GONE:
            continue
        art = article_no_text(r.get("source_url"))
        out.append({
            "key": "mine:%s" % r.get("id"), "src": "내 매물", "mine": True,
            "name": clean(r.get("name"), 80), "addr": clean(r.get("addr"), 120),
            "dong": clean(r.get("dong"), 20), "type": clean(r.get("type"), 20),
            "trade": clean(r.get("trade"), 10), "price": clean(r.get("price"), 40),
            "py": as_float(r.get("pyeong")), "article_no": art,
        })
    try:
        latest = q("SELECT MAX(snap_date) AS d FROM competitors")
        day = (latest[0].get("d") if latest else "") or ""
        comps = q("SELECT * FROM competitors WHERE snap_date=? LIMIT 3000", (day,)) if day else []
    except Exception:
        comps = []
    for r in comps:
        if str(r.get("status") or COMP_STATUS_ON) == COMP_STATUS_GONE:
            continue
        no = clean(r.get("article_no"), 40)
        if not no:
            continue
        out.append({
            "key": "article:%s" % no, "src": clean(r.get("realtor"), 40) or "경쟁 매물",
            "mine": False, "name": "", "addr": clean(r.get("addr"), 120),
            "dong": clean(r.get("dong"), 20), "type": clean(r.get("type") or r.get("btype"), 20),
            "trade": clean(r.get("trade"), 10), "price": clean(r.get("price"), 40),
            "py": as_float(r.get("pyeong")), "article_no": no,
        })
    try:
        houses = q("SELECT * FROM housing ORDER BY collect_date DESC, id DESC LIMIT 4000")
    except Exception:
        houses = []
    seen = set()
    for r in houses:
        no = clean(r.get("article_no"), 40)
        if not no or no in seen:
            continue
        seen.add(no)
        if str(r.get("status") or HOUSE_STATUS_ON) == HOUSE_STATUS_GONE:
            continue
        out.append({
            "key": "article:%s" % no, "src": "주택", "mine": False,
            "name": clean(r.get("title"), 80), "addr": clean(r.get("addr"), 120),
            "dong": clean(r.get("dong"), 20),
            "type": clean(r.get("house_type"), 20), "trade": clean(r.get("deal"), 10),
            "price": clean(r.get("price_txt"), 40), "py": as_float(r.get("area_py")),
            "article_no": no,
        })
    return out


def photo_counts(keys):
    """키별로 사진첩에 붙어 있는 사진 수."""
    keys = [k for k in (clean_property_key(v) for v in keys or []) if k][:PROPERTY_PHOTO_MAX_KEYS]
    if not keys:
        return {}
    marks = ",".join("?" for _ in keys)
    try:
        rows = q("SELECT pkey, photos FROM property_photos WHERE pkey IN (%s)" % marks, tuple(keys))
    except Exception:
        return {}
    out = {}
    for r in rows:
        try:
            photos = json.loads(r.get("photos") or "[]")
        except Exception:
            photos = []
        out[str(r.get("pkey"))] = len(photos) if isinstance(photos, list) else 0
    return out


@app.get("/api/photo/listings")
def api_photo_listings():
    """?q=매물번호·주소·물건명 → 사진을 붙일 매물 후보(내 매물 먼저, 25건까지)."""
    init_db()
    needle = _smart_norm_text(request.args.get("q"))
    try:
        cands = photo_listing_candidates()
    except Exception:
        app.logger.exception("사진 정리함 매물 목록 실패")
        cands = []
    picked = []
    for it in cands:
        if needle:
            blob = _smart_norm_text(" ".join([
                it.get("name") or "", it.get("addr") or "", it.get("dong") or "",
                it.get("article_no") or "", it.get("price") or "", it.get("type") or "",
                it.get("src") or ""]))
            if needle not in blob:
                continue
        picked.append(it)
        if len(picked) >= 25:
            break
    counts = photo_counts([it["key"] for it in picked])
    for it in picked:
        it["photos"] = counts.get(it["key"], 0)
    return jsonify(ok=True, q=clean(request.args.get("q"), 60), total=len(picked), items=picked)


@app.get("/photo")
def photo_page():
    """📸 매물사진 주소정리함 — 사진은 이 기기에서만 다룬다(서버에 원본을 올리지 않는다)."""
    init_db()
    return render_template("photo.html", admin=is_admin(),
                           photos_max=SHARE_MAX_PHOTOS,
                           photo_max_kb=int(SHARE_PHOTO_MAX_BYTES / 1024))


# ---------------------------------------------------------------- 🗺️ 임장지도
#
# 경쟁 매물(최근 30일 병합·노출중·좌표 있음)과 내 매물(노출종료 제외·좌표 있음)을
# 한 화면 지도에 핀으로 올린다. 화면이 검색·필터를 바로 돌릴 수 있게 전체 목록을
# 한 번에 내려주고(`/api/map-listings`), 내 매물 좌표는 지번 주소로 지오코딩해
# `POST /api/map/coords` 로 채운다.

MAP_TYPE_MAP = {"상가점포": "상가", "빌딩": "건물", "빌라": "건물"}
MAP_TRADE_MAP = {"단기임대": "월세"}
MAP_COORD_BOX = (37.4, 37.6, 127.0, 127.2)   # 송파구 일대(위도·경도) — 밖의 좌표는 핀으로 쓰지 않는다
# 경쟁 매물 지도용 칸(배열로 내려 크기를 줄인다). 기존 comp_item 의 짧은 이름을 따른다.
MAP_COMP_COLS = ["n", "r", "d", "a", "la", "ln", "t", "tr", "p", "dp", "rt", "py",
                 "f", "el", "so", "sn", "s"]
MAP_MINE_COLS = ["id", "n", "name", "a", "d", "la", "ln", "t", "tr", "p", "dp", "rt", "py",
                 "f", "el", "r", "sn", "s"]
_MAP_EOK_RE = re.compile(r"(\d[\d,]*)\s*억")
_MAP_AMT_RE = re.compile(r"^(?:\d[\d,]*\s*억(?:\s*[\d,]+)?|\d[\d,]*)")


def _map_coord(v):
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    return n


def _map_valid_coord(lat, lng):
    """송파구 일대에서 지도에 찍을 수 있는 좌표인지(0·바깥 좌표는 뺀다)."""
    la, ln = _map_coord(lat), _map_coord(lng)
    if la is None or ln is None:
        return False
    return MAP_COORD_BOX[0] <= la <= MAP_COORD_BOX[1] and MAP_COORD_BOX[2] <= ln <= MAP_COORD_BOX[3]


def _map_manwon(text):
    """금액 글자 → 만원 숫자. '2억 5,000' → 25000 · '1,893억' → 18,930,000 · '3,000' → 3000."""
    s = str(text or "").strip()
    if not s.replace(",", "").strip():
        return None
    total, found, rest = 0.0, False, s
    m = _MAP_EOK_RE.search(s)
    if m:
        try:
            total += float(m.group(1).replace(",", "")) * 10000
            found = True
        except ValueError:
            pass
        rest = s[m.end():]
    m2 = re.search(r"(\d[\d,]*)", rest)
    if m2:
        try:
            total += float(m2.group(1).replace(",", ""))
            found = True
        except ValueError:
            pass
    return total if found else None


def _map_price(price):
    """가격 글자 → (보증금/매매가 만원, 월세 만원, 깔끔한 표시 글자).

    네이버 자료에는 가격 뒤에 건물설명이 붙어 있는 줄이 있다('3,000/230사무실2017.04…').
    금액처럼 생긴 앞부분만 남기고, 억 단위가 섞인 월세('13억 8,000/1억 690')도 숫자로 바꾼다.
    """
    p = str(price or "").strip()
    if not p:
        return None, 0, ""
    cut = p.find("/")
    if cut >= 0:
        left_raw, right_raw = p[:cut].strip(), p[cut + 1:].strip()
        ml = _MAP_AMT_RE.match(left_raw)
        left = ml.group(0).strip() if ml else left_raw
        mr = _MAP_AMT_RE.match(right_raw)
        right = mr.group(0).strip() if mr else ""
        text = (left + "/" + right) if right else left
    else:
        left_raw = p
        ml = _MAP_AMT_RE.match(left_raw)
        left = ml.group(0).strip() if ml else left_raw
        right = ""
        text = left
    dp = _map_manwon(left)
    rt = _map_manwon(right) if right else 0
    return dp, (rt or 0), clean(text, 60)


def _map_type(t):
    t = clean(t, 20)
    return MAP_TYPE_MAP.get(t, t)


def _map_trade(tr):
    tr = clean(tr, 10)
    return MAP_TRADE_MAP.get(tr, tr)


def map_listing_payload():
    """🗺️ 임장지도에 올릴 활성 매물 — 경쟁 매물(좌표 있음) + 내 매물(좌표 있음)."""
    out = {
        "comp_cols": MAP_COMP_COLS, "comp": [],
        "mine_cols": MAP_MINE_COLS, "mine": [],
        "comp_total": 0, "comp_geo": 0, "mine_total": 0, "mine_geo": 0,
    }
    scounts = solo_counts()
    comp_items, mine_items = [], []

    # ── 경쟁 매물: 최근 30일을 매물번호로 합친 것 중 노출중만
    cte, cparams, _cutoff = _comp_recent_cte()
    comp_rows = []
    if cte:
        try:
            comp_rows = q(
                cte + "SELECT * FROM dedup WHERE rn=1 "
                "ORDER BY snap_date DESC, LENGTH(article_no) DESC, article_no DESC, id DESC",
                cparams,
            )
        except Exception:
            app.logger.exception("임장지도 경쟁 매물 조회 실패")
            comp_rows = []
    for r in comp_rows:
        if str(r.get("status") or COMP_STATUS_ON) == COMP_STATUS_GONE:
            continue
        out["comp_total"] += 1
        la, ln = _map_coord(r.get("lat")), _map_coord(r.get("lng"))
        if not _map_valid_coord(la, ln):
            continue
        ad = clean(r.get("addr"), 160)
        dg = clean(r.get("dong"), 20)
        no = clean(r.get("article_no"), 40) or article_no_text(r.get("source_url"))
        so = comp_solo(ad, dg, r.get("status"), scounts, la, ln)
        dp, rt, ptxt = _map_price(r.get("price"))
        py = as_float(r.get("pyeong"))
        if py is None:
            area = as_float(r.get("area_excl"))
            py = round(area / PYEONG, 1) if area else None
        memo = clean(r.get("memo"), 160)
        item = {
            "n": no, "r": clean(r.get("realtor"), 80), "d": dg, "a": ad,
            "la": round(la, 7), "ln": round(ln, 7),
            "t": _map_type(r.get("type") or r.get("btype")),
            "tr": _map_trade(r.get("trade")),
            "p": ptxt, "dp": dp, "rt": rt, "py": py,
            "f": clean(r.get("floor"), 20),
            "el": norm_elevator(r.get("elevator")) or elevator_from_text(r.get("memo") or ""),
            "so": so, "sn": 1, "s": memo,
        }
        comp_items.append(item)
    out["comp_geo"] = len(comp_items)

    # ── 내 매물: 노출종료 빼고, 좌표가 있는 것만
    try:
        lrows = q("SELECT * FROM listings")
    except Exception:
        app.logger.exception("임장지도 내 매물 조회 실패")
        lrows = []
    for r in lrows:
        if str(r.get("status") or "") == LISTING_STATUS_GONE:
            continue
        out["mine_total"] += 1
        la, ln = _map_coord(r.get("lat")), _map_coord(r.get("lng"))
        if not _map_valid_coord(la, ln):
            continue
        dg = clean(r.get("dong"), 20)
        ad = clean(r.get("addr"), 120)
        no = article_no_text(r.get("source_url"))
        dp, rt, ptxt = _map_price(r.get("price"))
        item = {
            "id": r.get("id"), "n": no,
            "name": clean(r.get("name"), 80), "a": ad, "d": dg,
            "la": round(la, 7), "ln": round(ln, 7),
            "t": _map_type(r.get("type")), "tr": _map_trade(r.get("trade")),
            "p": ptxt, "dp": dp, "rt": rt, "py": as_float(r.get("pyeong")),
            "f": clean(r.get("floor"), 20), "el": norm_elevator(r.get("elevator")),
            "r": "리더스부동산", "sn": 1, "s": clean(r.get("memo"), 200),
        }
        mine_items.append(item)
    out["mine_geo"] = len(mine_items)

    # 같은 좌표(소수 5자리 ≈ 1m)에 올린 서로 다른 중개업소 수.
    # (기존 단독 판별의 주소 열쇠는 '문정동 일대 (37.…)` 같은 어림 주소를 한 묶음으로
    #  합쳐 버려 '같은 주소 263곳'처럼 부풀 수 있어, 지도 팝업에는 좌표 묶음으로 센다.)
    by_coord = {}
    for it in comp_items:
        ck = "%.5f,%.5f" % (it["la"], it["ln"])
        by_coord.setdefault(ck, set()).add(it["r"] or ("_anon_" + str(it["n"])))
    for it in mine_items:
        ck = "%.5f,%.5f" % (it["la"], it["ln"])
        by_coord.setdefault(ck, set()).add("리더스부동산")
    for it in comp_items:
        it["sn"] = max(len(by_coord.get("%.5f,%.5f" % (it["la"], it["ln"]), ())), 1)
    # 내 매물의 지오코딩 좌표는 경쟁 매물 좌표와 1~2m 달라 같은 좌표 묶음에 안 잡히므로,
    # 내 매물만 지번 주소(동+번지)가 같은 경쟁 매물 중개업소 수로 '같은 주소 N곳'을 센다.
    jibun = {}
    jibun_re = re.compile(r"([가-힣]{2,4}동)\s*(\d{1,4}(?:-\d{1,4})?)")
    for it in comp_items:
        m = jibun_re.search(it["a"] or "")
        if m:
            jibun.setdefault((m.group(1), m.group(2)), set()).add(it["r"] or ("_anon_" + str(it["n"])))
    for it in mine_items:
        m = jibun_re.search(it["a"] or "")
        names = jibun.get((m.group(1), m.group(2)), set()) if m else set()
        it["sn"] = max(1, 1 + len(names))
    out["comp"] = [[it[k] for k in MAP_COMP_COLS] for it in comp_items]
    out["mine"] = [[it[k] for k in MAP_MINE_COLS] for it in mine_items]
    return out


@app.get("/map")
def map_page():
    """🗺️ 임장지도 — 경쟁 매물·내 매물을 한 지도에서 검색·필터·팝업으로 본다(로그인 필요)."""
    init_db()
    return render_template("map.html", admin=is_admin())


@app.get("/api/map-listings")
def map_listings():
    init_db()
    return jsonify(ok=True, **map_listing_payload())


@app.post("/api/map/coords")
def map_coords_save():
    """내 매물 좌표(lat·lng) 저장 — 지번 주소로 지오코딩한 좌표를 한 번에 넣는다.

    본문: {"items": [{"id": 371, "lat": 37.5058, "lng": 127.0989}, ...]}
    송파구 일대 밖 좌표·없는 id 는 건너뛰고, 남은(좌표 없는 활성 매물) 건수를 함께 돌려준다.
    """
    init_db()
    d = request.get_json(silent=True) or {}
    items = d.get("items")
    if not isinstance(items, list) or not items:
        return jsonify(ok=False, error="items가 비어 있습니다."), 400
    if len(items) > 2000:
        return jsonify(ok=False, error="한 번에 2000건까지 저장합니다."), 400
    have = {r["id"] for r in q("SELECT id FROM listings")}
    upd, skipped = [], []
    for it in items:
        if not isinstance(it, dict):
            continue
        try:
            lid = int(it.get("id"))
        except (TypeError, ValueError):
            skipped.append(it.get("id"))
            continue
        la, ln = _map_coord(it.get("lat")), _map_coord(it.get("lng"))
        if lid not in have or not _map_valid_coord(la, ln):
            skipped.append(lid if lid in have else it.get("id"))
            continue
        upd.append((round(la, 7), round(ln, 7), lid))
    updated = 0
    with tx():
        for la, ln, lid in upd:
            updated += x("UPDATE listings SET lat=?, lng=? WHERE id=?", (la, ln, lid))
    rows = q("SELECT status, lat, lng FROM listings")
    remaining = sum(
        1 for r in rows
        if str(r.get("status") or "") != LISTING_STATUS_GONE and not _map_valid_coord(r.get("lat"), r.get("lng"))
    )
    return jsonify(ok=True, requested=len(items), updated=updated,
                   skipped=skipped[:50], remaining=remaining, synced_at=now_iso())


# ---------------------------------------------------------------- 임대인 DB (내부 전용)
#
# 2026-12-23 황이사 스프레드시트(사무실 441 · 상가 487 = 928행)를 정리한 표다.
# 전화번호와 현관/호실 비번이 들어 있어 **로그인 잠금 안쪽(_guard)** 에서만 쓴다.
# - PUBLIC_ENDPOINTS 에 절대 넣지 않는다.
# - 손님 공유(/s/, /b/, PDF)는 _share_view_items() 화이트리스트만 내보내므로
#   landlord·landlord_phone·tenant·tenant_phone·note·door_password 는 나가지 않는다.
# - 현관/호실 비번은 landlord_records.door_password 와 listings.note(내부 메모)에만 넣고
#   listings.memo(매물 설명)에는 절대 넣지 않는다. PNU 19자리 코드도 쓰지 않는다.
# - upsert 키(record_key) = 기록일|구분|동|지번(정규화)|호실/층|내매물ID|원본참조
#   같은 날 같은 키 → 그 날 행을 갱신. 날짜가 바뀌면 키가 달라져 새 행이 남는다(이력).

LL_KINDS = ("사무실", "상가")
LL_STATUSES = ("진행", "종료", "보류", "완료", "나감")
LL_PY_BUCKETS = (("~10평", 0.0, 10.0), ("10~20평", 10.0, 20.0), ("20~40평", 20.0, 40.0),
                 ("40~70평", 40.0, 70.0), ("70~100평", 70.0, 100.0), ("100평 이상", 100.0, None))

# 내 매물 주소가 도로명일 때 지번으로 바꾸는 표(2026-12-23 카카오맵 지번 확인, 15곳).
LL_ROAD_MAP = {
    "서울 송파구 백제고분로33길 34": "석촌동 23-1",
    "서울 송파구 가락로 155": "송파동 106-15",
    "서울 송파구 백제고분로 114": "잠실동 294",
    "서울 송파구 백제고분로 116": "잠실동 294-1",
    "서울 송파구 백제고분로 395": "송파동 20-2",
    "서울 송파구 백제고분로34길 3": "석촌동 235-17",
    "서울 송파구 백제고분로39길 14-17": "석촌동 177-3",
    "서울 송파구 백제고분로41길 21": "송파동 13-18",
    "서울 송파구 백제고분로41길 7-15": "송파동 18-11",
    "서울 송파구 백제고분로45길 30": "송파동 56-2",
    "서울 송파구 백제고분로45길 32": "송파동 56-7",
    "서울 송파구 백제고분로7길 16-9": "잠실동 192-2",
    "서울 송파구 백제고분로7길 8-16": "잠실동 195-9",
    "서울 송파구 송파대로 391": "석촌동 295-4",
    "서울 송파구 오금로16길 10-6": "송파동 57-3",
}

LL_TEXT_FIELDS = (
    "record_key", "record_id", "record_date", "kind", "dong", "jibun_raw", "jibun_norm",
    "addr_std", "floor_unit", "landlord_name", "phone1", "phone2", "tenant_name",
    "tenant_phone", "door_password", "key_money_raw", "deposit_raw", "rent_raw",
    "maint_raw", "checked_date", "status", "memo_raw", "needs_check",
    "needs_check_reason", "building_name", "business_type", "ev", "parking",
    "period", "staff", "route", "source", "orig_sheet",
)
LL_NUM_FIELDS = ("key_money", "deposit", "rent", "maint", "area_py", "area_m2",
                 "area_contract_m2", "orig_row")
LL_INT_FIELDS = ("listing_id",)
LL_ALL_FIELDS = LL_TEXT_FIELDS + LL_NUM_FIELDS + LL_INT_FIELDS
LL_LIMITS = {
    "record_key": 260, "record_id": 24, "record_date": 10, "kind": 10, "dong": 20,
    "jibun_raw": 40, "jibun_norm": 40, "addr_std": 60, "floor_unit": 40,
    "landlord_name": 120, "phone1": 80, "phone2": 80, "tenant_name": 120,
    "tenant_phone": 80, "door_password": 200, "key_money_raw": 120,
    "deposit_raw": 60, "rent_raw": 60, "maint_raw": 60, "checked_date": 20,
    "status": 20, "memo_raw": 400, "needs_check": 4, "needs_check_reason": 120,
    "building_name": 120, "business_type": 120, "ev": 40, "parking": 60,
    "period": 40, "staff": 40, "route": 40, "source": 40, "orig_sheet": 20,
}

# 정리본 CSV의 한국어 머리글 → 표 칸 이름
LL_CSV_MAP = {
    "기록일": "record_date", "기록ID": "record_id", "구분": "kind", "동": "dong",
    "지번(원본)": "jibun_raw", "지번(정규화)": "jibun_norm", "주소(표준)": "addr_std",
    "호실/층": "floor_unit", "임대인명": "landlord_name", "연락처1": "phone1",
    "연락처2": "phone2", "임차인명": "tenant_name", "임차인연락처": "tenant_phone",
    "현관/호실비번(내부전용)": "door_password", "권리금": "key_money_raw",
    "확인일": "checked_date", "상태": "status", "원본메모": "memo_raw",
    "확인필요": "needs_check", "확인필요사유": "needs_check_reason",
    "건물명": "building_name", "업종": "business_type", "전용(평)": "area_py",
    "전용(㎡)": "area_m2", "보증금(만원)": "deposit_raw", "월세(만원)": "rent_raw",
    "관리비(만원)": "maint_raw", "권리금(만원)": "key_money", "EV": "ev",
    "주차": "parking", "기간": "period", "담당": "staff", "경로": "route",
    "원본시트": "orig_sheet", "원본행": "orig_row", "내매물ID": "listing_id",
    "원본키": "record_key",
}

_LL_JIBUN_RE = re.compile(r"^\s*(산)?\s*0*(\d+)(?:\s*-\s*0*(\d+))?\s*$")
_LL_AUTO_NOTE_RE = re.compile(r"^\s*\[임대인DB\b")


def _ll_today():
    return datetime.now(KST).strftime("%Y-%m-%d")


def _ll_num(v):
    """숫자 칸 값 — 숫자/숫자 문자열이면 float, 아니면 None."""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).replace(",", "").replace("㎡", "").replace("평", "").strip()
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def ll_norm_jibun(raw):
    """'004-06' → '4-6', '001-00' → '1'. 숫자 지번이 아니면 ''."""
    s = str(raw if raw is not None else "").strip().replace("–", "-").replace("—", "-")
    m = _LL_JIBUN_RE.match(s)
    if not m:
        return ""
    san, bun, ji = m.group(1), m.group(2), m.group(3)
    if ji and ji != "0":
        return ("산" if san else "") + bun + "-" + ji
    return ("산" if san else "") + bun


def ll_parse_floor_text(hostu):
    """호실/층 문자열 → 층 숫자(지하=-1, 모르면 None). 매칭의 '층 일치' 판정에 쓴다."""
    s = str(hostu or "").strip()
    if not s:
        return None
    if re.search(r"지하|^B\d|^b\d|^B$|^b$", s):
        return -1
    m = re.search(r"(\d+)\s*층", s)
    if m:
        return int(m.group(1))
    if re.fullmatch(r"\d{1,4}\s*호", s):
        n = int(re.sub(r"\D", "", s))
        return n // 100 if n >= 100 else n
    if re.fullmatch(r"\d{1,4}", s):
        n = int(s)
        if n >= 100:
            return n // 100
        return n if n <= 30 else None
    if re.fullmatch(r"(\d+)일부", s):
        return int(re.fullmatch(r"(\d+)일부", s).group(1))
    if re.fullmatch(r"(\d+)층\s*\d+호", s):
        return int(re.match(r"(\d+)", s).group(1))
    if re.fullmatch(r"\d+\s*F", s, re.I):
        return int(re.match(r"(\d+)", s).group(1))
    return None


def ll_parse_listing_floor(floor_txt):
    """'2/5' → 2, 'B1/5' → -1, '4/B1' → 4, '1/4' → 1."""
    s = str(floor_txt or "").strip()
    if not s:
        return None
    head = s.split("/")[0].strip()
    if re.match(r"^B\s*(\d*)$", head, re.I):
        return -1
    m = re.match(r"^(-?\d+)", head)
    if m:
        return int(m.group(1))
    if "지하" in head:
        return -1
    return None


def ll_phone_short(p):
    return re.sub(r"\s+", " ", str(p or "").strip())[:40]


def ll_pw_text(pw):
    """'비번 1358'·'비번0601'·'0909 비번' → '1358'·'0601'·'0909' (내부 메모 표기용)."""
    s = re.sub(r"\s+", " ", str(pw or "").strip())
    t = re.sub(r"(비밀번호|비번)", " ", s)
    t = re.sub(r"\s+", " ", t).strip(" /·-")
    return t or s


def ll_record_key(rec, ref="app"):
    """upsert 키: 기록일|구분|동|지번(정규화)|호실/층|내매물ID|원본참조."""
    return "|".join([
        str(rec.get("record_date") or ""),
        str(rec.get("kind") or ""),
        str(rec.get("dong") or ""),
        str(rec.get("jibun_norm") or ""),
        str(rec.get("floor_unit") or ""),
        str(int(rec.get("listing_id") or 0)),
        str(ref or "app"),
    ])


def _ll_clean(rec):
    out = {}
    for k in LL_TEXT_FIELDS:
        out[k] = clean(rec.get(k), LL_LIMITS.get(k, 120))
    for k in LL_NUM_FIELDS:
        out[k] = _ll_num(rec.get(k))
    for k in LL_INT_FIELDS:
        v = rec.get(k)
        try:
            out[k] = int(float(v)) if str(v if v is not None else "").strip() not in ("", "None") else 0
        except (TypeError, ValueError):
            out[k] = 0
    out["needs_check"] = "Y" if str(out.get("needs_check") or "").strip().upper() == "Y" else "N"
    if not out["jibun_norm"] and out["jibun_raw"]:
        out["jibun_norm"] = ll_norm_jibun(out["jibun_raw"])
    if not out["dong"] and out["addr_std"]:
        m = re.search(r"([가-힣]{1,5}동)\s*0*(\d+)", out["addr_std"])
        if m:
            out["dong"] = m.group(1)
            if not out["jibun_norm"]:
                out["jibun_norm"] = ll_norm_jibun(out["addr_std"][m.start(2):])
    if not out["addr_std"] and out["dong"] and out["jibun_norm"]:
        out["addr_std"] = (out["dong"] + " " + out["jibun_norm"]).strip()
    return out


def _ll_prepare(rec, today=None):
    r = _ll_clean(rec)
    if not r["record_date"]:
        r["record_date"] = today or _ll_today()
    if not r["record_key"]:
        if r["orig_sheet"] and r["orig_row"] is not None:
            ref = "src:%s:%s" % (r["orig_sheet"], int(r["orig_row"]))
        else:
            ref = "app"
        r["record_key"] = ll_record_key(r, ref)
    return r


def ll_row(r):
    d = {"id": r.get("id")}
    for k in LL_ALL_FIELDS:
        d[k] = r.get(k)
    for k in LL_NUM_FIELDS:
        d[k] = as_float(r.get(k)) if r.get(k) is not None else None
    d["orig_row"] = int(r["orig_row"]) if r.get("orig_row") is not None else None
    d["listing_id"] = int(r.get("listing_id") or 0)
    d["created_at"] = r.get("created_at") or ""
    d["updated_at"] = r.get("updated_at") or ""
    return d


def _ll_select_by_key(key):
    rows = q("SELECT * FROM landlord_records WHERE record_key=?", (key,))
    return rows[0] if rows else None


def ll_upsert_many(records, today=None):
    """record_key 기준 upsert — 같은 날 같은 키는 그 행을 갱신, 날짜가 바뀌면 새 행."""
    now = now_iso()
    dedup = {}
    for rec in records:
        if isinstance(rec, dict):
            p = _ll_prepare(rec, today)
            dedup[p["record_key"]] = p
    prepared = list(dedup.values())
    existing = {r["record_key"]: r["id"] for r in q("SELECT id, record_key FROM landlord_records")}
    cols = LL_ALL_FIELDS
    insert_sql = ("INSERT INTO landlord_records (%s, created_at, updated_at) VALUES (%s)"
                  % (",".join(cols), ",".join(["?"] * (len(cols) + 2))))
    update_sql = ("UPDATE landlord_records SET %s, updated_at=? WHERE id=?"
                  % ",".join(c + "=?" for c in cols))
    new_rows, upd_rows = [], []
    inserted = updated = 0
    with tx():
        for r in prepared:
            if r["record_key"] in existing:
                upd_rows.append(tuple([r[c] for c in cols] + [now, existing[r["record_key"]]]))
                updated += 1
            else:
                new_rows.append(tuple([r[c] for c in cols] + [now, now]))
                inserted += 1
        if new_rows:
            for i in range(0, len(new_rows), 200):
                x(insert_sql, many=new_rows[i:i + 200])
        if upd_rows:
            for i in range(0, len(upd_rows), 200):
                x(update_sql, many=upd_rows[i:i + 200])
    return inserted, updated


def ll_upsert_one(payload, today=None):
    r = _ll_prepare(payload, today)
    now = now_iso()
    cols = LL_ALL_FIELDS
    row = _ll_select_by_key(r["record_key"])
    if row:
        x("UPDATE landlord_records SET %s, updated_at=? WHERE id=?"
          % ",".join(c + "=?" for c in cols),
          tuple([r[c] for c in cols] + [now, row["id"]]))
        return row["id"], False
    rid = insert_id(
        "INSERT INTO landlord_records (%s, created_at, updated_at) VALUES (%s)"
        % (",".join(cols), ",".join(["?"] * (len(cols) + 2))),
        tuple([r[c] for c in cols] + [now, now]),
    )
    return rid, True


def _ll_parse_csv(text):
    """정리본 CSV(한국어 머리글 37열) → 레코드 목록."""
    import csv as _csv
    text = (text or "").lstrip("\ufeff")
    reader = _csv.DictReader(io.StringIO(text))
    out = []
    for row in reader:
        rec = {}
        for k, v in row.items():
            if k is None:
                continue
            rec[LL_CSV_MAP.get(k.strip(), k.strip())] = v
        if any(str(v or "").strip() for v in rec.values()):
            out.append(rec)
    return out


# ---- 내 매물 ↔ 임대인 DB 대조 (prepare_landlord_db.py 의 같은 규칙을 서버에 옮김) ----

def ll_resolve_addr(listing):
    """매물 주소 → (동, 지번정규화, 경로). 도로명이면 LL_ROAD_MAP 으로 바꾼다."""
    a = str(listing.get("addr") or "").strip()
    m = re.search(r"([가-힣]{1,5}동)\s*0*(\d+)(?:\s*-\s*0*(\d+))?", a)
    if m:
        dong, bun, ji = m.group(1), m.group(2), m.group(3)
        return dong, (bun + "-" + ji if ji and ji != "0" else bun), "지번직접"
    if a in LL_ROAD_MAP:
        m2 = re.search(r"([가-힣]{1,5}동)\s*0*(\d+)(?:\s*-\s*0*(\d+))?", LL_ROAD_MAP[a])
        if m2:
            dong, bun, ji = m2.group(1), m2.group(2), m2.group(3)
            return dong, (bun + "-" + ji if ji and ji != "0" else bun), "도로명→지번"
    return str(listing.get("dong") or "").strip(), "", "변환실패"


def ll_match_records(records, listings):
    """임대인 DB 행 ↔ 내 매물 대조(개인정보 없이 분류와 후보만)."""
    by_key = {}
    for r in records:
        if r.get("dong") and r.get("jibun_norm"):
            by_key.setdefault((r["dong"], r["jibun_norm"]), []).append(r)

    def has_contact(r):
        return any(str(r.get(k) or "").strip()
                   for k in ("phone1", "phone2", "tenant_phone", "landlord_name"))

    out = []
    for x in listings:
        dong, jibun, via = ll_resolve_addr(x)
        recs = by_key.get((dong, jibun), []) if jibun else []
        recs_contact = [r for r in recs if has_contact(r)]
        lf = ll_parse_listing_floor(x.get("floor"))
        floor_exact, floor_unknown, floor_other = [], [], []
        for r in recs_contact:
            rf = ll_parse_floor_text(r.get("floor_unit"))
            if rf is None:
                floor_unknown.append(r)
            elif lf is not None and rf == lf:
                floor_exact.append(r)
            else:
                floor_other.append(r)
        if not recs_contact:
            floor_match = ""
        elif floor_exact:
            floor_match = "일치"
        elif floor_unknown:
            floor_match = "불명"
        else:
            floor_match = "다른층"
        if not jibun:
            mstatus = "미매칭-도로명 변환 실패"
        elif not recs:
            mstatus = "미매칭-지번 없음"
        elif not recs_contact:
            mstatus = "주소일치-연락처 없음"
        elif len(recs_contact) == 1:
            mstatus = "단일 행 일치"
        else:
            mstatus = "2행 이상 일치"
        pool = floor_exact or floor_unknown or floor_other
        cands = (pool or recs_contact or recs)[:4]
        out.append({
            "listing_id": x.get("id"),
            "addr": x.get("addr") or "",
            "addr_key": (dong + " " + jibun).strip(),
            "dong": dong, "jibun_norm": jibun, "via": via,
            "type": x.get("type"), "trade": x.get("trade"), "price": x.get("price"),
            "floor": x.get("floor") or "", "pyeong": x.get("pyeong"),
            "match_status": mstatus, "floor_match": floor_match,
            "other_floor_candidate": bool(recs_contact and floor_match == "다른층"),
            "contact_record_count": len(recs_contact),
            "already_filled": bool(
                str(x.get("landlord") or "").strip() or str(x.get("landlord_phone") or "").strip()
                or str(x.get("tenant") or "").strip() or str(x.get("tenant_phone") or "").strip()),
            "cands": cands,
        })
    return out


def ll_note_line(rec):
    """`[임대인DB LD-0388·2026-12-23] 2023-01-31 확인 / 비번 1230` (내부 note 전용)."""
    rid = str(rec.get("record_id") or "").strip() or ("LD-%04d" % int(rec.get("id") or 0))
    chk = str(rec.get("checked_date") or "").strip()
    s = "[임대인DB %s·%s] %s" % (rid, rec.get("record_date") or "",
                                (chk + " 확인") if chk else "확인일 미기재")
    pw = ll_pw_text(rec.get("door_password"))
    if pw:
        s += " / 비번 " + pw
    return s[:500]


def ll_merge_note(note, auto_line):
    """기존 사람 메모는 그대로 두고 `[임대인DB …]` 자동 줄만 갈아 끼운다(최대 500자)."""
    auto_line = re.sub(r"\s+", " ", str(auto_line or "")).strip()[:500]
    kept = [ln for ln in str(note or "").split("\n") if not _LL_AUTO_NOTE_RE.match(ln)]
    human = "\n".join(kept).strip()
    room = 500 - len(auto_line) - (1 if human else 0)
    if room < 0:
        human = human[:max(0, room)].rstrip()
    return (human + "\n" + auto_line) if human else auto_line


def ll_build_plans(matches):
    """대조 결과 → 채우기 제안. auto=True 인 것만 실제 반영 대상(층 일치 41 + 단일·층 불명 21)."""
    plans = []
    for m in matches:
        if m["contact_record_count"] <= 0 or not m["cands"]:
            continue
        cands = m["cands"]
        if m["other_floor_candidate"]:
            action, target, auto = "후보만 메모 표시(다른 층)", cands[:2], False
        elif m["floor_match"] == "일치":
            lf = ll_parse_listing_floor(m["floor"])
            hit = [r for r in cands if ll_parse_floor_text(r.get("floor_unit")) == lf] or cands
            if len(hit) == 1:
                action, target, auto = "자동채움 후보(층 일치)", hit, True
            else:
                action, target, auto = "확인 후 반영(층 일치 다수)", hit[:3], False
        elif m["match_status"] == "단일 행 일치":
            action, target, auto = "자동채움 후보(단일·층 불명)", cands, True
        else:
            action, target, auto = "확인 후 반영(2행 이상·층 불명)", cands[:2], False
        if m["already_filled"]:
            action, auto = "기존 입력값 보호(덮어쓰지 않음)", False
        t0 = target[0]
        suggest = {
            "landlord": (t0.get("landlord_name") or "") if auto else "",
            "landlord_phone": ll_phone_short(t0.get("phone1") or t0.get("phone2") or "") if auto else "",
            "tenant": (t0.get("tenant_name") or "") if auto else "",
            "tenant_phone": ll_phone_short(t0.get("tenant_phone") or "") if auto else "",
            "key_money": str(t0.get("key_money_raw") or "")[:40] if auto else "",
            "note_line": ll_note_line(t0) if auto else "",
            "record_id": str(t0.get("record_id") or "") or ("LD-%04d" % int(t0.get("id") or 0)),
            "record_db_id": t0.get("id"),
            "record_date": t0.get("record_date") or "",
            "checked_date": t0.get("checked_date") or "",
            "has_password": bool(str(t0.get("door_password") or "").strip()),
        }
        plans.append({
            "listing_id": m["listing_id"], "addr": m["addr"], "addr_key": m["addr_key"],
            "match_status": m["match_status"], "floor_match": m["floor_match"],
            "action": action, "auto": auto,
            "candidate_ids": [str(r.get("record_id") or "") for r in target],
            "candidate_floor": [r.get("floor_unit") or "" for r in target],
            "suggest": suggest,
        })
    return plans


def _ll_latest_date():
    rows = q("SELECT MAX(record_date) AS d FROM landlord_records")
    return (rows[0].get("d") if rows else "") or ""


def _ll_latest_records():
    latest = _ll_latest_date()
    if not latest:
        return []
    return [ll_row(r) for r in q("SELECT * FROM landlord_records WHERE record_date=? ORDER BY id", (latest,))]


def _ll_active_listings():
    return [row_dict(r) for r in listing_rows(0) if str(r.get("status") or "") == "계약가능"]


def _ll_matched_count(records=None, active=None):
    """계약가능 내 매물 가운데 임대인 DB 와 주소가 맞고 연락처가 있는 레코드가 있는 건수."""
    records = records if records is not None else _ll_latest_records()
    active = active if active is not None else _ll_active_listings()
    if not records or not active:
        return 0
    res = ll_match_records(records, active)
    return sum(1 for m in res if m["contact_record_count"] > 0)


def _ll_search_hay(r):
    return " ".join(str(r.get(k) or "") for k in (
        "record_id", "kind", "dong", "jibun_raw", "jibun_norm", "addr_std", "floor_unit",
        "building_name", "business_type", "landlord_name", "phone1", "phone2",
        "tenant_name", "tenant_phone", "memo_raw", "status", "key_money_raw",
        "deposit_raw", "rent_raw", "maint_raw", "staff", "route", "source",
    )).lower()


def _ll_amount_match(r, qprice):
    toks = [t for t in re.split(r"\s+", str(qprice or "").strip()) if t]
    if not toks:
        return True
    hay = " ".join(str(r.get(k) or "") for k in
                   ("deposit_raw", "rent_raw", "maint_raw", "key_money_raw")).lower()
    nums = [r.get("deposit"), r.get("rent"), r.get("maint"), r.get("key_money")]
    for tok in toks:
        s = tok.lower().replace(",", "")
        ok = False
        try:
            if "억" in s:
                v = float(s.replace("억", "")) * 10000
            elif "천" in s:
                v = float(s.replace("천", "")) * 1000
            else:
                v = float(s)
            ok = any(n is not None and abs(n - v) <= max(5.0, v * 0.15) for n in nums)
        except ValueError:
            v = None
        if not ok:
            ok = s in hay
        if not ok:
            return False
    return True


def _ll_py_bucket(name):
    for label, lo, hi in LL_PY_BUCKETS:
        if label == name:
            return lo, hi
    return None


@app.get("/api/landlords")
def landlords_list():
    init_db()
    args = request.args
    latest = _ll_latest_date()
    # 기본은 전체 보기(all). date=latest 를 명시하면 최신 기록일만, YYYY-MM-DD 를 주면 그날 기록만.
    date = (args.get("date") or "").strip()
    if date in ("", "all"):
        where, params, shown_date = "", (), "all"
    elif date == "latest":
        where, params, shown_date = "WHERE record_date=?", (latest,), latest
    else:
        where, params, shown_date = "WHERE record_date=?", (date,), date
    # 최신 등록건이 맨 위(오늘 신규 LD-A… 가 1페이지 첫 카드).
    rows = [ll_row(r) for r in q(
        "SELECT * FROM landlord_records " + where +
        " ORDER BY record_date DESC, id DESC", params)]

    qtext = (args.get("q") or "").strip().lower()
    qprice = (args.get("qprice") or args.get("qPrice") or "").strip()
    kind = (args.get("kind") or "").strip()
    status = (args.get("status") or "").strip()
    pw_only = (args.get("pw") or "").strip().lower() in ("1", "true", "y", "yes")
    dong = (args.get("dong") or "").strip()
    py = (args.get("py") or "").strip()
    check = (args.get("check") or "").strip().upper()
    tokens = [t for t in re.split(r"\s+", qtext) if t]

    out = []
    for r in rows:
        if kind and r.get("kind") != kind:
            continue
        if status:
            if status == "__none__":
                if str(r.get("status") or "").strip():
                    continue
            elif r.get("status") != status:
                continue
        if pw_only and not str(r.get("door_password") or "").strip():
            continue
        if dong and r.get("dong") != dong:
            continue
        if check == "Y" and r.get("needs_check") != "Y":
            continue
        if check == "N" and r.get("needs_check") == "Y":
            continue
        if py:
            ap = r.get("area_py")
            if py == "미기재":
                if ap is not None:
                    continue
            else:
                b = _ll_py_bucket(py)
                if not b or ap is None or not (ap >= b[0] and (b[1] is None or ap < b[1])):
                    continue
        if tokens:
            hay = _ll_search_hay(r)
            if not all(t in hay for t in tokens):
                continue
        if qprice and not _ll_amount_match(r, qprice):
            continue
        out.append(r)

    try:
        page = max(1, int(args.get("page") or 1))
    except ValueError:
        page = 1
    try:
        per = min(200, max(10, int(args.get("per") or 60)))
    except ValueError:
        per = 60
    total = len(out)
    start = (page - 1) * per
    items = out[start:start + per]

    # 이 페이지 카드에 '내 매물 #id (층 일치)' 링크를 붙인다(계약가능 매물 기준).
    links = {}
    try:
        if items:
            active = _ll_active_listings()
            recs = rows
            idx = {}
            for m in ll_match_records(recs, active):
                for c in m["cands"]:
                    idx.setdefault(c.get("id"), []).append({
                        "id": m["listing_id"], "addr_key": m["addr_key"],
                        "floor_match": m["floor_match"], "match_status": m["match_status"],
                    })
            links = idx
    except Exception:
        app.logger.exception("임대인 DB – 내 매물 링크 계산 건너뜀")

    for it in items:
        it["links"] = links.get(it.get("id"), [])

    return jsonify(ok=True, items=items, total=total, count=len(items),
                   page=page, per=per, has_more=(start + per) < total,
                   date=shown_date, latest_date=latest)


@app.get("/api/landlords/summary")
def landlords_summary():
    init_db()
    latest = _ll_latest_date()
    # 기본은 전체 행 기준 집계. date=latest / YYYY-MM-DD 를 명시하면 그 날짜 기준.
    date = (request.args.get("date") or "").strip()
    if date in ("", "all"):
        shown_date = "all"
        rows = [ll_row(r) for r in q(
            "SELECT * FROM landlord_records ORDER BY record_date DESC, id DESC")]
    elif date == "latest":
        shown_date = latest
        rows = _ll_latest_records()
    else:
        shown_date = date
        rows = [ll_row(r) for r in q(
            "SELECT * FROM landlord_records WHERE record_date=? ORDER BY record_date DESC, id DESC",
            (date,))]
    by_status = {}
    by_kind = {}
    dongs = {}
    py_counts = {label: 0 for label, _, _ in LL_PY_BUCKETS}
    py_none = 0
    with_pw = 0
    needs_check = 0
    for r in rows:
        st = r.get("status") or ""
        by_status[st] = by_status.get(st, 0) + 1
        k = r.get("kind") or ""
        by_kind[k] = by_kind.get(k, 0) + 1
        if r.get("dong"):
            dongs[r["dong"]] = dongs.get(r["dong"], 0) + 1
        if str(r.get("door_password") or "").strip():
            with_pw += 1
        if r.get("needs_check") == "Y":
            needs_check += 1
        ap = r.get("area_py")
        if ap is None:
            py_none += 1
        else:
            for label, lo, hi in LL_PY_BUCKETS:
                if ap >= lo and (hi is None or ap < hi):
                    py_counts[label] += 1
                    break
    dates = [r["record_date"] for r in q(
        "SELECT DISTINCT record_date FROM landlord_records ORDER BY record_date DESC")]
    all_rows = q("SELECT COUNT(*) AS n FROM landlord_records")[0]["n"]
    try:
        matched = _ll_matched_count(rows, _ll_active_listings())
    except Exception:
        app.logger.exception("임대인 DB – 내 매물 매칭 수 계산 건너뜀")
        matched = 0
    return jsonify(
        ok=True,
        total=len(rows), office=by_kind.get("사무실", 0), retail=by_kind.get("상가", 0),
        with_password=with_pw, needs_check=needs_check,
        active=by_status.get("진행", 0), ended=by_status.get("종료", 0),
        by_status=by_status,
        dongs=[{"dong": k, "n": v} for k, v in sorted(dongs.items(), key=lambda kv: (-kv[1], kv[0]))],
        py_buckets=[{"label": label, "n": py_counts.get(label, 0)}
                    for label, _, _ in LL_PY_BUCKETS] + [{"label": "미기재", "n": py_none}],
        matched=matched,
        date=shown_date, latest_date=latest, dates=dates, all_rows=all_rows,
        sheet_dirty_at=get_setting("landlord_sheet_dirty_at") or "",
        sheet_sync_mode="pending",
    )


@app.get("/api/landlords/history")
def landlords_history():
    init_db()
    a = request.args
    dong = clean(a.get("dong"), 20)
    jibun = clean(a.get("jibun_norm"), 40)
    floor_unit = clean(a.get("floor_unit"), 40)
    kind = clean(a.get("kind"), 10)
    try:
        lid = int(a.get("listing_id") or 0)
    except ValueError:
        lid = 0
    if not (dong and jibun) and not lid:
        return jsonify(ok=False, error="동·지번 또는 내매물ID가 필요합니다."), 400
    conds, params = [], []
    if dong and jibun:
        conds.append("(dong=? AND jibun_norm=? AND floor_unit=?%s)"
                     % (" AND kind=?" if kind else ""))
        params += [dong, jibun, floor_unit] + ([kind] if kind else [])
    if lid:
        conds.append("listing_id=?")
        params.append(lid)
    rows = q("SELECT * FROM landlord_records WHERE " + " OR ".join(conds) +
             " ORDER BY record_date, id", tuple(params))
    return jsonify(ok=True, items=[ll_row(r) for r in rows], count=len(rows))


@app.post("/api/landlords")
def landlords_create():
    init_db()
    if not is_admin():
        return jsonify(ok=False, error="관리자만 등록할 수 있습니다."), 403
    d = request.get_json(silent=True) or {}
    kind = clean(d.get("kind"), 10)
    if kind not in LL_KINDS:
        return jsonify(ok=False, error="구분은 사무실 또는 상가로 정해 주세요."), 400
    rec = {k: d.get(k) for k in LL_ALL_FIELDS if k in d}
    rec["kind"] = kind
    rec.pop("record_key", None)  # 앱에서 등록하면 날짜별 키를 서버가 만든다
    if not str(rec.get("record_id") or "").strip():
        rec["record_id"] = ""
    if not rec.get("source"):
        rec["source"] = "app"
    if "record_date" not in d:
        rec["record_date"] = ""
    chk = _ll_clean(rec)
    if not chk.get("dong") and not chk.get("jibun_norm") and not chk.get("addr_std"):
        return jsonify(ok=False, error="동·지번을 적어 주세요."), 400
    if not rec.get("record_date"):
        rec["record_date"] = _ll_today()
    rid, created = ll_upsert_one(rec)
    row = q("SELECT * FROM landlord_records WHERE id=?", (rid,))[0]
    if not str(row.get("record_id") or "").strip():
        auto_id = "LD-A%04d" % int(rid)
        x("UPDATE landlord_records SET record_id=? WHERE id=?", (auto_id, rid))
        row = q("SELECT * FROM landlord_records WHERE id=?", (rid,))[0]
    set_setting("landlord_sheet_dirty_at", now_iso())
    return jsonify(ok=True, created=created, id=rid, item=ll_row(row))


@app.put("/api/landlords/<int:rid>")
def landlords_update(rid):
    init_db()
    if not is_admin():
        return jsonify(ok=False, error="관리자만 수정할 수 있습니다."), 403
    rows = q("SELECT * FROM landlord_records WHERE id=?", (rid,))
    if not rows:
        return jsonify(ok=False, error="기록을 찾을 수 없습니다."), 404
    cur = ll_row(rows[0])
    d = request.get_json(silent=True) or {}
    merged = dict(cur)
    for k in LL_ALL_FIELDS:
        if k in d and k not in ("record_date", "record_key"):
            merged[k] = d[k]
    if "kind" in d:
        if clean(d.get("kind"), 10) not in LL_KINDS:
            return jsonify(ok=False, error="구분은 사무실 또는 상가로 정해 주세요."), 400
        merged["kind"] = clean(d.get("kind"), 10)
    merged["record_date"] = cur["record_date"]  # 수정해도 기록일은 그대로(날짜별 이력)
    # 지번 원문이 바뀌면 정규화·주소(표준)도 새 원문에서 다시 만든다(화면 폼에는 원문만 있다).
    if "jibun_raw" in d and "jibun_norm" not in d:
        merged["jibun_norm"] = ll_norm_jibun(merged.get("jibun_raw"))
    if any(k in d for k in ("dong", "jibun_raw", "jibun_norm")) and "addr_std" not in d:
        merged["addr_std"] = ""
    clean_rec = _ll_clean(merged)
    # 기존 키의 원본참조(…|src:시트:행 또는 …|app)는 그대로 두고 나머지로 키를 다시 만든다.
    parts = str(cur.get("record_key") or "").split("|")
    ref = parts[6] if len(parts) >= 7 else "app"
    new_key = ll_record_key(clean_rec, ref)
    others = q("SELECT id FROM landlord_records WHERE record_key=? AND id<>?", (new_key, rid))
    if others:
        return jsonify(ok=False, error="같은 날짜·주소·층의 기록이 이미 있습니다."), 409
    clean_rec["record_key"] = new_key
    now = now_iso()
    cols = LL_ALL_FIELDS
    x("UPDATE landlord_records SET %s, updated_at=? WHERE id=?"
      % ",".join(c + "=?" for c in cols),
      tuple([clean_rec[c] for c in cols] + [now, rid]))
    row = q("SELECT * FROM landlord_records WHERE id=?", (rid,))[0]
    set_setting("landlord_sheet_dirty_at", now)
    return jsonify(ok=True, id=rid, item=ll_row(row))


@app.delete("/api/landlords/<int:rid>")
def landlords_delete(rid):
    init_db()
    if not is_admin():
        return jsonify(ok=False, error="관리자만 삭제할 수 있습니다."), 403
    rows = q("SELECT id FROM landlord_records WHERE id=?", (rid,))
    if not rows:
        return jsonify(ok=False, error="기록을 찾을 수 없습니다."), 404
    x("DELETE FROM landlord_records WHERE id=?", (rid,))
    set_setting("landlord_sheet_dirty_at", now_iso())
    return jsonify(ok=True, deleted=rid)


@app.post("/api/landlords/import")
def landlords_import():
    """정리본 CSV(한국어 머리글 37열) 또는 JSON records 를 record_key 기준 upsert(최대 1000행)."""
    init_db()
    if not is_admin():
        return jsonify(ok=False, error="관리자만 가져올 수 있습니다."), 403
    records = None
    ct = (request.content_type or "").lower()
    if "csv" in ct or "text/plain" in ct:
        records = _ll_parse_csv(request.get_data(as_text=True))
    else:
        d = request.get_json(silent=True) or {}
        if isinstance(d.get("records"), list):
            records = d.get("records")
        elif isinstance(d.get("csv"), str):
            records = _ll_parse_csv(d.get("csv"))
    if not records:
        return jsonify(ok=False, error="가져올 records 가 비어 있습니다."), 400
    if len(records) > 1000:
        return jsonify(ok=False, error="한 번에 1000행까지 가져올 수 있습니다."), 400
    for r in records:
        if not isinstance(r, dict):
            continue
        if not r.get("source"):
            r["source"] = "hwang_excel_20261222" if r.get("orig_sheet") else "import"
    inserted, updated = ll_upsert_many(records)
    total = q("SELECT COUNT(*) AS n FROM landlord_records")[0]["n"]
    set_setting("landlord_sheet_dirty_at", now_iso())
    return jsonify(ok=True, received=len(records), inserted=inserted, updated=updated,
                   total=total, latest_date=_ll_latest_date())


@app.post("/api/landlords/sync-listings")
def landlords_sync_listings():
    """내 매물 자동 채우기 — 자동 후보(층 일치·단일·층 불명)만 실제 반영, 기본은 드라이런.

    - 기존에 사람이 넣은 landlord·landlord_phone·tenant·tenant_phone·key_money 는 절대 덮어쓰지 않는다.
    - 비번은 listings.note(내부 메모)에만 넣는다. listings.memo 는 건드리지 않는다.
    - 다른 층 후보·확인 후 반영 건은 전화를 비우고 아무것도 바꾸지 않는다(plans 에만 표시).
    """
    init_db()
    if not is_admin():
        return jsonify(ok=False, error="관리자만 실행할 수 있습니다."), 403
    d = request.get_json(silent=True) or {}
    dry = bool(d.get("dry_run", True))
    want = d.get("listing_ids")
    want_ids = set()
    if isinstance(want, list):
        for v in want:
            try:
                want_ids.add(int(v))
            except (TypeError, ValueError):
                pass

    latest = _ll_latest_date()
    records = _ll_latest_records()
    listings = [row_dict(r) for r in listing_rows(0)]
    if want_ids:
        listings = [l for l in listings if int(l["id"]) in want_ids]
    active = [l for l in listings if str(l.get("status") or "") == "계약가능"]
    matches = ll_match_records(records, active)
    plans = ll_build_plans(matches)
    by_id = {int(l["id"]): l for l in active}

    auto_plans = [p for p in plans if p["auto"]]
    counts = {}
    for p in plans:
        counts[p["action"]] = counts.get(p["action"], 0) + 1
    out_counts = {
        "matched": len(plans),
        "auto_floor": counts.get("자동채움 후보(층 일치)", 0),
        "auto_unknown": counts.get("자동채움 후보(단일·층 불명)", 0),
        "auto_total": len(auto_plans),
        "other_floor": counts.get("후보만 메모 표시(다른 층)", 0),
        "needs_review": counts.get("확인 후 반영(층 일치 다수)", 0) + counts.get("확인 후 반영(2행 이상·층 불명)", 0),
        "protected": counts.get("기존 입력값 보호(덮어쓰지 않음)", 0),
    }
    result = {"ok": True, "dry_run": dry, "latest_date": latest,
              "total_active": len(active), "counts": out_counts,
              "auto_total": len(auto_plans), "plans": plans}

    if dry:
        applied_samples = []
        for p in auto_plans[:5]:
            l = by_id.get(int(p["listing_id"])) or {}
            applied_samples.append({
                "listing_id": p["listing_id"], "addr": l.get("addr") or "",
                "floor": l.get("floor") or "", "action": p["action"],
                "suggest": p["suggest"],
            })
        result["samples"] = applied_samples
        return jsonify(**result)

    applied_ids = []
    pw_note = 0
    now = now_iso()
    with tx():
        for p in auto_plans:
            lid = int(p["listing_id"])
            l = by_id.get(lid)
            if not l:
                continue
            if (str(l.get("landlord") or "").strip() or str(l.get("landlord_phone") or "").strip()
                    or str(l.get("tenant") or "").strip() or str(l.get("tenant_phone") or "").strip()):
                p["auto"] = False
                p["action"] = "기존 입력값 보호(덮어쓰지 않음)"
                continue
            sets, params = [], []
            for fld, limit in (("landlord", 100), ("landlord_phone", 40), ("tenant", 100),
                               ("tenant_phone", 40), ("key_money", 40)):
                val = clean(p["suggest"].get(fld), limit)
                if val and not str(l.get(fld) or "").strip():
                    sets.append(fld + "=?")
                    params.append(val)
            note = ll_merge_note(l.get("note") or "", p["suggest"].get("note_line") or "")
            if note and note != (l.get("note") or ""):
                sets.append("note=?")
                params.append(note)
            if sets:
                sets.append("updated_at=?")
                params.append(now)
                params.append(lid)
                x("UPDATE listings SET %s WHERE id=?" % ", ".join(sets), params)
                applied_ids.append(lid)
                if p["suggest"].get("has_password"):
                    pw_note += 1
    if applied_ids:
        set_setting("landlord_sheet_dirty_at", now)
    result["applied"] = len(applied_ids)
    result["applied_ids"] = applied_ids
    result["password_in_note"] = pw_note
    result["applied_at"] = now
    return jsonify(**result)


@app.post("/api/landlords/sheet-sync")
def landlords_sheet_sync():
    """Google 시트 동기화 요청 표시(1단계 C안 — 정기 gog 배치가 이 표시를 보고 밀어 올린다)."""
    init_db()
    if not is_admin():
        return jsonify(ok=False, error="관리자만 요청할 수 있습니다."), 403
    now = now_iso()
    set_setting("landlord_sheet_dirty_at", now)
    return jsonify(
        ok=True, mode="pending", requested_at=now,
        message="시트 동기화 요청을 표시했습니다. 1단계(C안)는 정기 동기화(1시간 점검 뒤 gog 배치)에서 "
                "Google 시트 리더스부동산 임대인 DB 로 반영됩니다. 서버 실시간 반영(A안)은 다음 단계입니다.",
    )


# ---------------------------------------------------------------- 실행

init_db()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "8000")), debug=False)
