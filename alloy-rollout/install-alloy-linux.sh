#!/bin/sh
# Alloy on one Debian/Ubuntu server, registered with Fleet Management. Run as root.
#   ALLOY_SITE=site-a GCLOUD_RW_API_KEY=<token> sh install-alloy-linux.sh
# Needs config.alloy (the bootstrap) beside this script.
set -eu
: "${ALLOY_SITE:?set ALLOY_SITE}" "${GCLOUD_RW_API_KEY:?set GCLOUD_RW_API_KEY}"
mkdir -p /etc/apt/keyrings
wget -q -O - https://apt.grafana.com/gpg.key | gpg --dearmor --yes -o /etc/apt/keyrings/grafana.gpg
echo "deb [signed-by=/etc/apt/keyrings/grafana.gpg] https://apt.grafana.com stable main" > /etc/apt/sources.list.d/grafana.list
apt-get update -q && apt-get install -y -q alloy
install -m 0644 "$(dirname "$0")/config.alloy" /etc/alloy/config.alloy
# The token and site live in the service environment file, readable by root and alloy only.
grep -vE '^(GCLOUD_RW_API_KEY|ALLOY_SITE)=' /etc/default/alloy > /etc/default/alloy.new || true
printf 'GCLOUD_RW_API_KEY=%s\nALLOY_SITE=%s\n' "$GCLOUD_RW_API_KEY" "$ALLOY_SITE" >> /etc/default/alloy.new
install -m 0640 -o root -g alloy /etc/default/alloy.new /etc/default/alloy && rm /etc/default/alloy.new
usermod -aG systemd-journal alloy   # lets the Linux pipeline read the journal
systemctl enable alloy && systemctl restart alloy
systemctl is-active alloy
