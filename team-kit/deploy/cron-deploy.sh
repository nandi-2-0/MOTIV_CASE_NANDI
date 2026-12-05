#!/usr/bin/env bash
# На сервере: /etc/cron.d/motiv-deploy дергает этот скрипт каждые 2 минуты.
set -euo pipefail
cd /opt/motiv
git fetch --prune origin
LOCAL=$(git rev-parse HEAD)
REMOTE=$(git rev-parse origin/main)
if [[ "$LOCAL" == "$REMOTE" ]]; then
  exit 0
fi
if ! git cat-file -e "origin/main:team-kit/deploy/deploy.sh" 2>/dev/null; then
  echo "skip: deploy.sh ещё нет на origin/main"
  exit 0
fi
export DEPLOY_REF=main
cp -a team-kit/.env /tmp/motiv.env.bak
git reset --hard origin/main
cp -a /tmp/motiv.env.bak team-kit/.env
chmod +x team-kit/deploy/deploy.sh team-kit/deploy/cron-deploy.sh || true
bash team-kit/deploy/deploy.sh
