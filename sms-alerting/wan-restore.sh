#!/usr/bin/env bash
# Restore the site's WAN.
set -euo pipefail
for c in sms-lab-am sms-lab-prom; do docker network connect sms-lab-wan "$c" 2>/dev/null || true; done
echo "WAN restored at $(date -u +%H:%M:%S) UTC"
