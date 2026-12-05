#!/usr/bin/env bash
set -euo pipefail
cd /app
# Compose монтирует файловые secrets с правами хоста (включая 0600).
# Только инициализация читает их от root, сервер и миграции идут от motiv.
if [[ "$(id -u)" == "0" ]]; then
  umask 077
  install -d -o motiv -g motiv -m 700 /run/motiv-secrets
  for name in motiv_stand deepseek_api_key gigachat_api_key gigachat_ca gigachat_https_proxy; do
    if [[ -f "/run/secrets/$name" ]]; then
      install -o motiv -g motiv -m 600 "/run/secrets/$name" "/run/motiv-secrets/$name"
    fi
  done
  export MOTIV_SECRETS_DIR=/run/motiv-secrets
  exec python -B - "$0" "$@" <<'PY'
import os
import pwd
import sys

user = pwd.getpwnam("motiv")
os.initgroups(user.pw_name, user.pw_gid)
os.setgid(user.pw_gid)
os.setuid(user.pw_uid)
os.execv("/bin/bash", ["bash", *sys.argv[1:]])
PY
fi
if [[ -z "${MOTIV_DATABASE_URL:-}" ]]; then
  if [[ "${MOTIV_OFFICIAL_READ:-}" == "1" ]]; then
    echo "MOTIV_DATABASE_URL обязателен в official_read (история обращений)." >&2
    exit 1
  fi
  echo "MOTIV_DATABASE_URL не задан — миграции пропущены" >&2
else
  echo "Alembic: upgrade head"
  alembic -c backend/alembic.ini upgrade head
fi
exec uvicorn backend.main:from_env --factory --host 0.0.0.0 --port 8000 --no-access-log --no-proxy-headers
