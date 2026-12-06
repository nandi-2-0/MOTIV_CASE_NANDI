#!/usr/bin/env bash
# Деплой на сервере: репозиторий в /opt/motiv, compose в team-kit/
set -euo pipefail

SCRIPT_DIR="$(dirname "${BASH_SOURCE[0]:-./deploy.sh}")"
REPO="$(cd "$SCRIPT_DIR/../.." && pwd)"
APP="$REPO/team-kit"
REF="${DEPLOY_REF:-main}"
LOCK=/var/lock/motiv-deploy.lock

mkdir -p "$(dirname "$LOCK")"
exec 9>"$LOCK"
if ! flock -w 600 9; then
  echo "timeout: другой деплой держит $LOCK" >&2
  exit 1
fi

if [[ ! -s "$APP/.secrets/motiv_stand.env" ]]; then
  echo "На сервере отсутствует секрет API Мотива." >&2
  exit 1
fi

cd "$REPO"
git fetch --prune origin

if [[ "${SKIP_IF_CURRENT:-0}" == "1" ]]; then
  if [[ "$(git rev-parse HEAD)" == "$(git rev-parse "origin/$REF")" ]]; then
    echo "skip: уже на origin/$REF"
    exit 0
  fi
fi

git checkout "$REF"
git merge --ff-only "origin/$REF"
revision="$(git rev-parse HEAD)"
if [[ "$revision" != "$(git rev-parse "origin/$REF")" ]] || ! git -c core.fileMode=false diff --quiet HEAD --; then
  echo "Рабочая копия развёртывания отличается от origin/$REF." >&2
  exit 1
fi

cd "$APP"
export MOTIV_BUILD_REVISION="$revision"
docker compose -f docker-compose.prod.yml up -d --build --remove-orphans

# Postgres + миграции + агент (healthcheck ждёт uvicorn после alembic).
docker compose -f docker-compose.prod.yml exec -T db \
  pg_isready -U motiv -d motiv >/dev/null

health=$(curl -fsS --retry 24 --retry-delay 2 --retry-all-errors \
  http://127.0.0.1:3011/api/health)
echo "$health" | grep -Eq '"stand"[[:space:]]*:[[:space:]]*"official"'
echo "$health" | grep -Eq '"appeals"[[:space:]]*:[[:space:]]*true'
echo "$health" | grep -Eq "\"build_sha\"[[:space:]]*:[[:space:]]*\"$revision\""
# Маршрут истории есть (без сессии → 401, не 404).
appeals_code=$(curl -sS -o /dev/null -w '%{http_code}' http://127.0.0.1:3011/api/appeals || true)
if [[ "$appeals_code" != "401" ]]; then
  echo "Ожидали /api/appeals → 401, получили $appeals_code" >&2
  exit 1
fi
echo "Official API ready on port 3011 (db + appeals ok)"

if [[ "${PROBE_GIGACHAT:-0}" == 1 ]]; then
  docker compose -f docker-compose.prod.yml exec -T agent python - <<'PY'
import asyncio
from pathlib import Path

import httpx

from backend.gigachat import GigaChatTrial


async def probe():
    import os
    secret_dir = Path(os.getenv("MOTIV_SECRETS_DIR", "/run/secrets"))
    key = (secret_dir / "gigachat_api_key").read_text().strip()
    model = GigaChatTrial(key, secret_dir / "gigachat_ca")
    async with httpx.AsyncClient(verify=model.ssl_context, timeout=8, trust_env=False, proxy=model.proxy) as client:
        try:
            await model.authorize(client)
        except httpx.HTTPStatusError as exc:
            print(f"GigaChat OAuth: HTTP {exc.response.status_code}")
        except httpx.RequestError as exc:
            print(f"GigaChat OAuth: {type(exc).__name__}")
        else:
            print("GigaChat OAuth: success")


asyncio.run(probe())
PY
fi
