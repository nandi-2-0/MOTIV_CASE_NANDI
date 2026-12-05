#!/usr/bin/env bash
# Деплой на сервере: /opt/motiv
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

if [[ ! -f .env ]]; then
  echo "Нет $ROOT/.env — скопируйте .env.example и заполните." >&2
  exit 1
fi

# Публичный URL агента для CRA (тот же origin через nginx)
if ! grep -q '^AGENT_PUBLIC_URL=' .env; then
  echo 'AGENT_PUBLIC_URL=/chat' >> .env
else
  sed -i 's|^AGENT_PUBLIC_URL=.*|AGENT_PUBLIC_URL=/chat|' .env
fi

git fetch --prune origin
git checkout "${DEPLOY_REF:-main}"
git pull --ff-only origin "${DEPLOY_REF:-main}"

docker compose -f docker-compose.prod.yml --env-file .env up -d --build --remove-orphans

echo "OK: app http://127.0.0.1:3011  agent http://127.0.0.1:8011"
curl -fsS -o /dev/null -w "app:%{http_code}\n" http://127.0.0.1:3011/ || true
curl -fsS -o /dev/null -w "agent:%{http_code}\n" http://127.0.0.1:8011/health || true
