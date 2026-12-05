#!/usr/bin/env bash
# Деплой на сервере: репозиторий в /opt/motiv, compose в team-kit/
set -euo pipefail

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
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

if [[ ! -f "$APP/.env" ]]; then
  echo "Нет $APP/.env — скопируйте .env.example и заполните." >&2
  exit 1
fi

if ! grep -q '^AGENT_PUBLIC_URL=' "$APP/.env"; then
  echo 'AGENT_PUBLIC_URL=/chat' >> "$APP/.env"
else
  sed -i 's|^AGENT_PUBLIC_URL=.*|AGENT_PUBLIC_URL=/chat|' "$APP/.env"
fi

cp -a "$APP/.env" /tmp/motiv.env.bak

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

cp -a /tmp/motiv.env.bak "$APP/.env"
chmod +x "$APP/deploy/deploy.sh" "$APP/deploy/cron-deploy.sh" 2>/dev/null || true

cd "$APP"
docker compose -f docker-compose.prod.yml --env-file .env up -d --build --remove-orphans

echo "OK: app http://127.0.0.1:3011  agent http://127.0.0.1:8011"
curl -fsS -o /dev/null -w "app:%{http_code}\n" http://127.0.0.1:3011/ || true
curl -fsS -o /dev/null -w "agent:%{http_code}\n" http://127.0.0.1:8011/health || true
