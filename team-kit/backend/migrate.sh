#!/usr/bin/env bash
# Накат миграций Alembic. Нужен MOTIV_DATABASE_URL.
set -euo pipefail
cd "$(dirname "$0")/.."
export MOTIV_DATABASE_URL="${MOTIV_DATABASE_URL:?Задайте MOTIV_DATABASE_URL=postgresql://user:pass@host:5432/db}"
exec alembic -c backend/alembic.ini upgrade head
