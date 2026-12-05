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

# После захвата lock — безопасный stale lock от упавшего git
rm -f "$REPO/.git/index.lock"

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
git reset --hard "origin/$REF"

chmod +x "$APP/deploy/deploy.sh" "$APP/deploy/cron-deploy.sh" 2>/dev/null || true

cd "$APP"
docker compose -f docker-compose.prod.yml up -d --build --remove-orphans

curl -fsS --retry 12 --retry-delay 2 --retry-all-errors \
  http://127.0.0.1:3011/api/health | grep -q '"stand":"official_read_only"'
echo "Official API ready on port 3011"
