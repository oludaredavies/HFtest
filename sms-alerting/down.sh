#!/usr/bin/env bash
# Stop the lab and remove its containers, networks and volumes. Keeps .env.
set -euo pipefail
cd "$(dirname "$0")"
docker compose down -v --remove-orphans
