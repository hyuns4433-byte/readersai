#!/usr/bin/env bash
# 매일 모은 경쟁 매물 JSON을 웹 매물판에 밀어 넣는 예시.
#
#   LEADERS_URL=https://leaders-web-xxxx.onrender.com \
#   LEADERS_PIN=4821 \
#   ./daily_sync.sh 2026-12-11 competitors_2026-12-11.json
#
# 파일은 {"date":"...","items":[...]} 또는 [...] 둘 다 됩니다.
# (items 항목: n 매물번호, r 부동산, d 동, a 주소, la/lng 좌표, t 유형, tr 거래,
#  p 가격, e 전용㎡, py 전용평, f 층, cd 확인일, s 설명, u 원본링크)
set -euo pipefail

: "${LEADERS_URL:?LEADERS_URL 을 넣어 주세요 (예: https://leaders-web-xxxx.onrender.com)}"
: "${LEADERS_PIN:?LEADERS_PIN(관리자 비밀번호) 을 넣어 주세요}"
DAY="${1:?날짜를 넣어 주세요 (예: 2026-12-11)}"
FILE="${2:?매물 JSON 파일 경로를 넣어 주세요}"

BODY=$(python3 - "$DAY" "$FILE" <<'PY'
import json, sys
day, path = sys.argv[1], sys.argv[2]
data = json.load(open(path, encoding="utf-8"))
items = data.get("items") if isinstance(data, dict) else data
payload = {"date": data.get("date", day) if isinstance(data, dict) else day,
           "mode": "replace", "items": items or []}
print(json.dumps(payload, ensure_ascii=False))
PY
)

TMP=$(mktemp)
trap 'rm -f "$TMP"' EXIT
printf '%s' "$BODY" > "$TMP"

echo "→ ${LEADERS_URL%/}/api/competitors/sync (${DAY})"
curl -sS -X POST "${LEADERS_URL%/}/api/competitors/sync" \
  -H "Content-Type: application/json" \
  -H "X-Admin-Pin: ${LEADERS_PIN}" \
  --data-binary "@$TMP"
echo
