#!/usr/bin/env bash
# /etc/cron.d/motiv-deploy — каждые 2 минуты.
# Git и docker только внутри deploy.sh под flock (не пересекается с Actions).
set -euo pipefail
export DEPLOY_REF=main
export SKIP_IF_CURRENT=1
exec bash /opt/motiv/team-kit/deploy/deploy.sh
