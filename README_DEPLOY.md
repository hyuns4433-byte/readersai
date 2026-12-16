# 리더스 매물판 — 독립 웹 배포 패키지

`리더스부동산(대표 주현지)` 매물판을 **Render에 그대로 올릴 수 있는 Flask 웹사이트**로 묶은 것입니다.
앱(피클) 안에서만 열리던 미니앱과 화면은 같지만, 이제 **주소를 아는 팀원이 로그인해 폰·PC 브라우저에서** 엽니다.

- **접속 잠금(기본)** — 로그인하지 않으면 매물판이 열리지 않습니다(`/` → `/login`). 손님에게 보내는 추천 링크 `/s/<id>`·`.pdf`와 `/healthz`만 로그인 없이 열립니다.
- **팀원 로그인** — `ADMIN_PIN` 비밀번호를 넣으면 매물 조회·등록·수정·삭제·상태 변경·인증키 설정이 모두 열립니다.
- 내 매물 21건 · 2026-12-11 경쟁 매물 357건이 **처음 뜰 때 자동으로** 들어갑니다(`seed_data.json`).
- 목록에는 **층 구분**(전체 / 1층 / 2층 이상 / 지하 / 건물전체)과 **전용평수 구간**(전체 / ~10평 / 10~20평 / 20~40평 / 40~70평 / 70평 이상) 필터가 있습니다. 내 매물·경쟁 매물 양쪽 모두.
- 면적은 어디서나 **평과 ㎡를 함께** 보여 줍니다(예: `전용 13.6평 (45.0㎡)`). 매물 카드, 표제부, 층별개요, 실거래가 모두 동일.
- 지도는 **OpenStreetMap** 임베드로 실제 위치에 핀이 찍힙니다(피클 전용 지도 대체).
- 저장소는 **Postgres(DATABASE_URL)** 또는 **로컬 SQLite** 자동 선택.

---

## 1. 폴더 구성

```
leaders-web/
├─ app.py                 # Flask 백엔드 (화면·API·DB·지오코딩·공공데이터·권한)
├─ templates/
│   ├─ index.html         # 매물판 화면 (내 매물 / 경쟁 매물 / 공적장부)
│   ├─ calc.html          # 🧮 수지분석 계산기 (/calc)
│   ├─ photo.html         # 📸 매물사진 주소정리함 (/photo)
│   └─ login.html         # 관리자 로그인
├─ static/                # (지금은 비어 있음. 이미지 등을 넣으면 여기)
├─ seed_data.json         # 첫 실행 때 넣는 초기 자료(내 매물 21 + 경쟁 357)
├─ requirements.txt       # Flask, gunicorn, requests, psycopg2-binary
├─ render.yaml            # Render Blueprint (서비스 자동 생성)
├─ Procfile               # gunicorn 실행 명령
├─ daily_sync.sh          # 매일 모은 경쟁 매물을 웹으로 밀어 넣는 예시 스크립트
├─ .env.example           # 환경변수 견본(값 없음 — 실제 키는 Render에)
├─ .gitignore
└─ README_DEPLOY.md       # 이 문서
```

---

## 2. 가장 빠른 배포 (Render Blueprint)

1. 이 폴더를 GitHub 저장소로 올립니다(**비공개 권장**).
2. <https://dashboard.render.com> → **New +** → **Blueprint** → 저장소 선택.
3. `render.yaml`을 읽어 서비스가 만들어집니다. 물어보는 값은 아래 4개입니다.
   - **ADMIN_PIN** — 관리자 비밀번호(예: `4821`). 나중에 바꿀 수 있습니다. **비워 두면 등록·수정이 잠깁니다.**
   - **DATA_KEY** — 공공데이터포털 인증키(없으면 비워 두고 나중에 관리자 모드에서 넣어도 됨).
   - **KAKAO_REST_KEY** — 선택(비워도 됨).
   - **DATABASE_URL** — 3번 항목 참고. **비워 두면 재시작 때 자료가 지워집니다.**
4. 배포가 끝나면 `https://leaders-web-xxxx.onrender.com` 주소가 나옵니다. 이 주소를 손님·팀에 공유하세요.

> 무료 플랜은 **15분 미사용 시 잠들고**, 다시 열 때 30~60초 걸립니다. 화면이 늦게 뜨면 새로 고침 한 번만.

### 수동으로 만들기 (Blueprint 없이)

Render → **New +** → **Web Service** → 저장소 선택 후:

| 항목 | 값 |
|---|---|
| Runtime | Python 3 |
| Build Command | `pip install -r requirements.txt` |
| Start Command | `gunicorn app:app --bind 0.0.0.0:$PORT --workers 2 --threads 4 --timeout 60` |
| Health Check Path | `/healthz` |
| Plan | Free |

그리고 **Environment**에 3~7번 항목의 값을 넣습니다.

---

## 3. Postgres 연결 (권장 — 자료가 남습니다)

Render 무료 웹서비스는 **다시 뜰 때 로컬 파일이 초기화**됩니다. 그래서 `leaders.db`(SQLite)에만 저장하면
관리자가 바꾼 매물 상태·새 매물이 재시작 후 사라집니다. **무료 Postgres를 붙이면 그대로 남습니다.**

1. Render → **New +** → **Postgres** → Free → 만들기.
2. 만들어진 DB의 **Internal Database URL**(같은 Render 안에서 연결할 때) 또는 **External Database URL**을 복사.
3. 웹서비스 → **Environment** → `DATABASE_URL` 에 붙여 넣기 → 저장(자동 재배포).
4. `/healthz` 가 `{"ok": true, "db": "postgres"}` 를 돌려주면 연결된 것입니다.

**다른 무료 Postgres도 됩니다** (Render 무료 DB는 기간 제한이 있으니 장기적으로는 아래가 편합니다):

- **Neon** — <https://neon.tech> 무료 티어. 연결 문자열 예:
  `postgresql://user:password@ep-xxx.ap-southeast-1.aws.neon.tech/neondb?sslmode=require`
- **Supabase** — Project Settings → Database → Connection string(URI) 복사.

`postgres://` 로 시작해도 됩니다. `?sslmode=require` 는 그대로 두세요.
처음 연결하면 표를 자동으로 만들고, 비어 있으면 `seed_data.json`을 넣습니다.

---

## 4. 권한 — 로그인한 팀원만 접속

| 기능 | 비로그인(손님·방문자) | 팀원 로그인 |
|---|---|---|
| 사이트 첫 화면(`/`), 내 매물 목록 | 302 → `/login` | ✅ |
| 경쟁 매물 목록·지도·집계, 공적장부·실거래가 조회 | 401(API) / 로그인 화면 | ✅ |
| 매물 등록 / 수정 / 삭제 / 상태 변경 | 401 | ✅ |
| 공공데이터 인증키 설정 | 401 | ✅ |
| 경쟁 매물 동기화 API | 401 | ✅ (세션 또는 `X-Admin-Pin` 헤더) |
| 네이버 매물번호 조회 API (`GET /api/article-lookup`) | 401 | ✅ |
| 손님 추천 링크 `/s/<id>`, `/s/<id>.pdf` | ✅ | ✅ |
| 상태확인 `/healthz` | ✅ | ✅ |

### 팀원 로그인 (`ADMIN_PIN`)

- 사이트 첫 접속 시 로그인 화면으로 이동 → 비밀번호 입력 → **30일** 유지되는 세션 쿠키.
- 로그인하면 헤더에 **`인증키 설정` · `로그아웃`**, 매물 카드에 상태 스탬프와 `수정` 버튼, 목록 위에 `＋ 매물 등록`이 보입니다.
- 10분에 10번 틀리면 잠시 막습니다.
- **`ADMIN_PIN` 을 비워 두면** 로그인 자체가 막혀 **아무도 매물판에 들어올 수 없습니다**(로그인 화면에 경고).

> 팀원에게도 매물을 고치게 하려면 같은 `ADMIN_PIN` 을 알려 주면 됩니다. 사람별 계정은 없습니다(간단한 팀 도구).

---

## 5. 공공데이터포털 인증키 (`DATA_KEY`)

`공적장부` 탭의 **건축물대장(표제부·층별개요·전유부)**·**공동주택가격**과 **실거래가**는 data.go.kr 인증키가 있어야 나옵니다.
키가 없어도 앱은 뜨고, 주소의 **좌표와 지도**까지만 보여 줍니다.

건축물대장 전유부는 집합건물(상가·오피스텔·아파트)의 **동·호별 전유/공용면적**을 보여 주고, 동·호수로
검색해 한 호만 골라 PDF·손님 공유 링크에 담을 수 있습니다. 일반건축물에는 전유부가 없으므로
`일반건축물이거나 전유부 자료가 없습니다.` 로 표시됩니다. 공동주택가격은 공동주택(아파트·연립·다세대)
호실별 공시가격이며, 상가·업무용 건물에는 자료가 없습니다.

1. <https://www.data.go.kr> 로그인 → 아래 4개 **활용신청**(모두 무료, 보통 즉시 승인):
   - 국토교통부_건축HUB_건축물대장정보 서비스
   - 국토교통부_상업업무용 부동산 매매/전월세 실거래가
   - 국토교통부_연립다세대 매매 실거래가
   - 국토교통부_단독/다가구 매매 실거래가 *(이건 신청 안 하면 그 항목만 안내 문구로 대체됩니다)*
2. 마이페이지 → 인증키(일반 인증키) 복사.
3. **Render → Environment → `DATA_KEY`** 에 붙여 넣기. **또는** 관리자 로그인 후 오른쪽 위 **`인증키 설정`** 에서 붙여 넣기(DB에 저장).

> 키는 코드에 넣지 않았습니다. 저장소에는 값이 없고 Render 환경변수로만 들어갑니다.

---

## 6. 카카오 주소검색 키 (`KAKAO_REST_KEY`, 선택)

주소 → 좌표를 더 정확히 잡고 싶을 때만 넣으면 됩니다.

1. <https://developers.kakao.com> → 내 애플리케이션 → 앱 만들기.
2. **앱 키 → REST API 키** 복사. (플랫폼 등록 없이 주소검색 API 사용 가능)
3. Render → Environment → `KAKAO_REST_KEY`.

키가 없으면 **OpenStreetMap Nominatim**(무료, 사용 제한 있음) → 그래도 안 되면 **동 중심 좌표(근사)** 순서로 찾습니다.
어느 경로로 찾았는지는 `공적장부` 결과의 `출처`에 그대로 적힙니다.

---

## 7. 지도

- 매물을 누르면 **OpenStreetMap 임베드**가 그 자리에 핀을 찍습니다(`openstreetmap.org/export/embed.html`).
- 함께 뜨는 링크: **카카오맵 · 네이버지도 · OSM 지도 · 원본 매물**.
- 공적장부 조회 결과에도 좌표가 있으면 지도가 함께 나옵니다.
- 좌표가 없는 매물은 지도를 숨기고 "좌표 없음"만 표시합니다.

---

## 8. 매일 12시 경쟁 매물 밀어 넣기 (관리자 전용)

매일 낮 12시 모니터링이 끝나면, 그날 신규 매물 JSON을 아래 API로 넣으면 웹 화면이 최신이 됩니다.

```
POST https://<내-주소>/api/competitors/sync
Content-Type: application/json
X-Admin-Pin: <ADMIN_PIN>

{"date": "2026-12-11", "items": [ {"n":"매물번호","r":"부동산명","d":"잠실동","a":"주소",
  "la":37.5,"ln":127.0,"t":"사무실","tr":"월세","p":"6,000/400","e":149,"py":45.1,
  "f":"5/6","cd":"20261211","s":"설명","u":"https://..."}, ... ]}
```

- `mode` 를 생략하면 그 날짜를 **통째로 교체**, `"mode":"append"` 면 **같은 매물번호만 갱신**합니다.
- 한 번에 3,000건까지.
- 아래처럼 스크립트로 부르면 됩니다:

```bash
LEADERS_URL=https://leaders-web-xxxx.onrender.com \
LEADERS_PIN=4821 \
./daily_sync.sh 2026-12-11 competitors_2026-12-11.json
```

`competitors_2026-12-11.json` 은 `{"date": "...", "items": [...]}` 또는 `[...]` 둘 다 됩니다.
(`X-Admin-Pin` 헤더는 관리자 세션 쿠키를 대신하는 자동화용 통로입니다. 이 값도 비밀번호이므로 스크립트·로그에 노출되지 않게 하세요.)

---

## 8-1. 네이버 매물번호로 한 번에 찾기

화면 위 **네이버 매물번호 조회** 줄에 매물번호(`2664323309`)나 네이버부동산 링크
(`https://fin.land.naver.com/articles/2664323309`, `?articleNo=…`, `m.land…/article/info/…`)를
넣고 **조회**를 누르면 `내 매물`·`경쟁 매물`·`주택`에서 한 번에 찾아 줍니다.

```
GET https://<내-주소>/api/article-lookup?q=2664323309
```

- 응답: `{ok, article_no, naver_url, found, total, counts:{listings,competitors,housing},
  listings:[…], competitors:[…], housing:[…], external:{ok,url,title,description}}`
- 매물번호(숫자 6자리 이상)를 못 찾으면 `400` + `{"ok":false,"error":"…"}`.
- DB에 없으면 `found:false` 로 답하고, 그때만 네이버 매물 페이지의 제목·설명을 4초 안에
  읽어 봅니다(`external.ok`). 네이버가 막거나 느려도 조회는 실패하지 않습니다.
- 경쟁 매물·주택은 같은 매물번호의 여러 날 자료 중 **가장 최근 한 건**만 보여 줍니다.

---

## 8-2. 계산기·사진정리함 (`/calc` · `/photo`)

2026-12-16 에 앱(피클) 미니앱 두 개를 이 사이트 안으로 옮겼습니다. 매물판 탭 줄 아래
작은 줄에서 오가고, 둘 다 로그인한 팀원만 열립니다(손님은 401·로그인 화면).

| 화면 | 하는 일 |
|---|---|
| `/calc` 🧮 수지분석 | ① 송파 시세 — 내 매물·경쟁 매물·주택 호가를 **지금 DB에서** 집계(고정 스냅샷 없음). 동·유형·거래·평수·층·방향 필터, 전용평당가·금액 중위값 ② 지번 신축 수지분석 — building0.com 공개 대장에서 대지면적·용도지역·공시지가·층별개요를 받아 건폐율·용적률 상한으로 층수·연면적·세대수·임대수익·Cap Rate 계산 ③ 평당·관리비 빠른계산 |
| `/photo` 📸 사진정리함 | 현장 사진의 EXIF GPS를 **브라우저에서** 읽어 주소별 폴더로 묶고, 고른 **최대 4컷만** 400px JPEG로 줄여 `property_photos` 사진첩에 붙임 |

- **용량·속도 보호** — 사진 원본은 서버로 올리지 않습니다. 화면(브라우저)이 400px JPEG로
  줄인 사본만 다루고, 그중 대표님이 고른 4컷만 매물사진첩(`property_photos`)에 남습니다.
  서버는 형식(JPEG·PNG·WebP data URL)과 장당 크기(220KB)를 다시 확인합니다.
- 사진 정리함의 폴더는 **그 폰(브라우저 IndexedDB)에만** 남습니다. 붙여 둔 4컷은 서버에
  남아 손님 브리핑 공유 모달에 자동으로 채워집니다.
- 지번 대장 조회 결과는 `lookups` 표에 **90일** 캐시로 남겨 공개 서버를 반복 호출하지 않습니다.
- 국토부 실거래가는 공공데이터포털 인증키(`DATA_KEY`)가 연결되면 채울 자리만 잡아 두었고,
  지금은 화면이 **'자료 미연결'**로 표시합니다(숫자를 만들어 넣지 않습니다).
- 사진 GPS 주소는 `KAKAO_REST_KEY`가 있으면 지번까지, 없으면 OpenStreetMap 기준(동·도로명)으로
  잡히고, 틀리면 화면에서 주소를 직접 고칠 수 있습니다.

---

## 9. 처음 자료(`seed_data.json`)와 다시 넣기

- 첫 실행 때 `listings` 가 비어 있으면 `seed_data.json` 을 넣습니다(내 매물 21건 + 경쟁 357건).
- 이미 들어간 뒤에는 다시 넣지 않습니다(중복 방지용 `seeded_v1` 표시).
- 처음 상태로 되돌리고 싶으면:
  - Postgres: SQL 편집기에서 `DELETE FROM settings WHERE k='seeded_v1';` 후 재시작, 또는
  - SQLite: `leaders.db` 파일을 지우고 재시작.

---

## 10. 확인·문제 해결

| 증상 | 확인 |
|---|---|
| 화면이 안 뜬다 | `/healthz` 열어 보기. `{"ok":true}` 면 서버는 살아 있음 |
| `＋ 매물 등록`·`수정`이 안 보인다 | 정상입니다. `관리자 로그인` 후 보입니다 |
| 관리자 로그인이 잠겨 있다 | `ADMIN_PIN` 환경변수가 비어 있음 → Render Environment에서 설정 |
| 자료가 재시작 후 사라짐 | `DATABASE_URL` 미설정 → Postgres 연결 |
| 첫 화면이 60초쯤 걸림 | 무료 플랜이 잠들었다 깨는 중. 정상 |
| 공적장부에 "인증키" 안내만 | `DATA_KEY` 미설정 또는 활용신청 안 됨 |
| 좌표가 이상하다 | `KAKAO_REST_KEY` 추가(가장 정확). 없으면 Nominatim 품질에 좌우됨 |
| 한글이 깨진다 | 이 패키지는 UTF-8 고정이라 발생하지 않아야 함. 브라우저 인코딩 자동 확인 |
| 관리자 비밀번호를 잊었다 | Render → Environment 에서 `ADMIN_PIN` 새 값으로 교체 |

### 보안 체크리스트

- [ ] `ADMIN_PIN` 설정함(비워 두면 아무도 들어올 수 없음)
- [ ] `SECRET_KEY` 는 Render가 생성(`generateValue`) — 저장소에 없음
- [ ] `DATA_KEY` / `KAKAO_REST_KEY` 는 환경변수로만, `.env` 는 커밋 금지
- [ ] 저장소는 **비공개(Private)**
- [ ] `leaders.db`(SQLite 파일)도 커밋 금지 (`.gitignore` 처리됨)
- [ ] 손님에게 번지는 정보가 걱정되면 `ADMIN_PIN` 을 팀에만 공유하고 주소를 아무 데나 올리지 않기(추천 링크 `/s/...`는 로그인 없이 열림)

---

## 11. 로컬에서 먼저 보기

```bash
cd leaders-web
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
COOKIE_SECURE=0 ADMIN_PIN=1234 DATA_KEY=... python3 app.py
# http://127.0.0.1:8000
```

SQLite(`leaders.db`)로 뜨고, 첫 실행에 `seed_data.json` 이 자동으로 들어갑니다.
