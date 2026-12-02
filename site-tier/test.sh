#!/usr/bin/env bash
# Step 3, on the site VM after install.sh: sudo ./test.sh
# Folders and labels (which Cloud rules and dashboards this site takes), (a) threshold edit in Cloud -> SMS,
# (d) the site admin, (b) WAN cut -> site still alerts by SMS, site Grafana live, (c) restore -> Cloud
# catches up. PASS/FAIL with timings.
#   sudo ./test.sh --folders     folders and labels only: every Cloud rule and dashboard, and what this site runs
#   sudo ./test.sh --wan-cut     cut the WAN by hand        sudo ./test.sh --restore   restore it
#   sudo ./test.sh --skip-threshold   everything but (a)
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "Run as root: sudo ./test.sh" >&2; exit 1; }
[ -s /etc/site-tier/site.env ] || { echo "Site tier not installed: sudo ./install.sh first" >&2; exit 1; }
exec python3 /opt/site-tier/site_test.py "$@"
