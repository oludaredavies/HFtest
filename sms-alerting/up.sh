#!/usr/bin/env bash
# Start the lab. Creates random lab tokens in .env (mode 600, never committed) on first run.
# Optional: put IRM_URL=<Grafana Cloud IRM Alertmanager integration URL> in .env to send to IRM too.
set -euo pipefail
cd "$(dirname "$0")"
if [ ! -f .env ]; then
  umask 077
  printf 'MOCK_TOKEN=%s\nADAPTER_WEBHOOK_TOKEN=%s\n' "$(openssl rand -hex 24)" "$(openssl rand -hex 24)" > .env
fi
mkdir -p state
[ -f state/ups ] || echo 0 > state/ups
docker compose up -d --build "$@"
