#!/usr/bin/env bash
# Step 1, run once from any Mac or Linux machine with internet (or the test VM itself).
# Creates the site's folders, sample alert rules, SMS routing, dashboard, tokens and Fleet pipeline in
# your Grafana Cloud stack, then writes site.env and site.secrets here for install.sh.
#   ./setup-cloud.sh            ask, create (safe to rerun)
#   ./setup-cloud.sh --remove   delete what it created for the site in site.env
set -euo pipefail
command -v python3 >/dev/null || { echo "setup-cloud.sh needs python3" >&2; exit 1; }
exec python3 "$(cd "$(dirname "$0")" && pwd)/lib/setup_cloud.py" "$@"
