#!/usr/bin/env bash
# Cut the site's WAN: Alertmanager and Prometheus lose their only route out. The site LAN stays up.
set -euo pipefail
for c in sms-lab-am sms-lab-prom; do docker network disconnect sms-lab-wan "$c"; done
echo "WAN cut at $(date -u +%H:%M:%S) UTC"
