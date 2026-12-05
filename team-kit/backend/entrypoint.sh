#!/usr/bin/env bash
set -euo pipefail
cd /app
if [[ -z "${MOTIV_DATABASE_URL:-}" ]]; then
  if [[ "${MOTIV_OFFICIAL_READ:-}" == "1" ]]; then
    echo "MOTIV_DATABASE_URL обязателен в official_read (история обращений)." >&2
    exit 1
  fi
  echo "MOTIV_DATABASE_URL не задан — миграции пропущены" >&2
else
  echo "Alembic: upgrade head → $MOTIV_DATABASE_URL"
  alembic -c backend/alembic.ini upgrade head
fi
exec uvicorn backend.main:from_env --factory --host 0.0.0.0 --port 8000 --no-access-log
