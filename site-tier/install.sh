#!/usr/bin/env bash
# Step 2: install the site tier on this VM (Debian 12, amd64). Run as root: sudo ./install.sh
# Reads site.env and site.secrets from this folder (written by setup-cloud.sh); asks nothing.
# Offline: installs from bundle/ (make-bundle.sh) with no internet. No bundle/: downloads instead.
# SMS:  SMS=mock (default) runs a stand-in SMSEagle with an inbox page on http://<this VM>:18000/inbox
#       sudo SMS=smseagle SMSEAGLE_URL=https://<device> ./install.sh   uses your SMSEagle (asks for its API token)
# Installs: Mimir (metrics, rules, Alertmanager), Loki (logs, rules), Tempo (traces), Grafana (anonymous view,
# one local admin from site.secrets who can edit; a "Local" folder site-sync never touches),
# Alloy (Fleet Management, writes to this VM and to Grafana Cloud), site-sync (pulls rules, SMS routing
# and dashboards from Grafana Cloud every 30 s), the SMS adapter. Safe to rerun. ./uninstall.sh removes it.
set -euo pipefail
T0=$(date +%s)
HERE=$(cd "$(dirname "$0")" && pwd)
[ "$(id -u)" = 0 ] || { echo "Run as root: sudo ./install.sh" >&2; exit 1; }
grep -qs '^12' /etc/debian_version || echo "Warning: tested on Debian 12 only" >&2
[ "$(uname -m)" = x86_64 ] || { echo "amd64 (x86_64) only" >&2; exit 1; }
# shellcheck source=/dev/null
. "$HERE/lib/versions.sh"
[ -s "$HERE/site.env" ] || { echo "site.env missing: run setup-cloud.sh first and copy the whole folder here" >&2; exit 1; }
set -a
# shellcheck source=/dev/null
. "$HERE/site.env"
set +a
if [ -s "$HERE/site.secrets" ]; then
  set -a
  # shellcheck source=/dev/null
  . "$HERE/site.secrets"
  set +a
elif [ -s /etc/site-sync/token ] && [ -s /etc/default/alloy ]; then
  echo "site.secrets already used: keeping the tokens installed on this VM"
  SYNC_TOKEN=$(cat /etc/site-sync/token); ALLOY_TOKEN=$(sed -n 's/^GCLOUD_RW_API_KEY=//p' /etc/default/alloy)
else
  echo "site.secrets missing: rerun setup-cloud.sh (it mints new tokens when site.secrets is absent)" >&2; exit 1
fi
SMS=${SMS:-$(sed -n 's/^SMS=//p' /etc/smsadapter/env 2>/dev/null || true)}
SMS=${SMS:-mock}
case "$SMS" in
  mock) SMSEAGLE_URL=http://127.0.0.1:18000
        SMSEAGLE_TOKEN=$(sed -n 's/^MOCK_TOKEN=//p' /etc/site-sms-mock/env 2>/dev/null || true)
        [ -n "$SMSEAGLE_TOKEN" ] || SMSEAGLE_TOKEN=$(head -c 18 /dev/urandom | base64 | tr -d '/+=') ;;
  smseagle) SMSEAGLE_URL=${SMSEAGLE_URL:-$(sed -n 's/^SMSEAGLE_URL=//p' /etc/smsadapter/env 2>/dev/null || true)}
        : "${SMSEAGLE_URL:?SMS=smseagle needs SMSEAGLE_URL=https://<device>}"
        [ -n "${SMSEAGLE_TOKEN:-}" ] || SMSEAGLE_TOKEN=$(sed -n 's/^SMSEAGLE_TOKEN=//p' /etc/smsadapter/env 2>/dev/null | grep -v '^$' || true)
        [ "$SMSEAGLE_URL" != http://127.0.0.1:18000 ] || SMSEAGLE_TOKEN=
        if [ -z "${SMSEAGLE_TOKEN:-}" ]; then read -r -s -p "SMSEagle API v2 access token (hidden): " SMSEAGLE_TOKEN; echo; fi ;;
  *) echo "SMS must be mock or smseagle" >&2; exit 1 ;;
esac
step() { printf '[%3ds] %s\n' $(( $(date +%s) - T0 )) "$*"; }

# 1. binaries and packages: from bundle/, or download them into bundle/ first
if [ ! -d "$HERE/bundle" ]; then
  step "no bundle/: downloading (needs internet to github.com, dl.grafana.com, deb.debian.org)"
  bash "$HERE/make-bundle.sh"
fi
step "checking bundle/ ($(sed -n 1,5p "$HERE/bundle/VERSIONS" | tr '\n' ' '))"
(cd "$HERE/bundle" && sha256sum -c --quiet SHA256SUMS) || { echo "bundle/ is damaged: copy it again" >&2; exit 1; }
need=()
for d in "$HERE"/bundle/debs/*.deb; do
  p=$(dpkg-deb -f "$d" Package)
  dpkg-query -W -f='${Status}' "$p" 2>/dev/null | grep -q 'install ok installed' || need+=("$d")
done
install -d -m 755 /var/lib/site-tier
if [ ${#need[@]} -gt 0 ]; then
  step "installing ${#need[@]} Debian packages from bundle/ (no network)"
  for d in "${need[@]}"; do dpkg-deb -f "$d" Package; done >> /var/lib/site-tier/installed-debs
  DEBIAN_FRONTEND=noninteractive dpkg -i "${need[@]}" >/dev/null
else
  step "Debian packages: all present"
fi
for b in mimir loki tempo alloy; do install -m 755 "$HERE/bundle/bin/$b" /usr/local/bin/$b; done

# 2. users, folders, configs
step "writing configs"
for u in mimir loki tempo alloy smsadapter; do id -u $u >/dev/null 2>&1 || useradd -r -s /usr/sbin/nologin $u; done
usermod -a -G systemd-journal alloy
install -d -o mimir -g mimir /etc/mimir /var/lib/mimir
install -d -o loki -g loki /etc/loki /var/lib/loki
install -d -o tempo -g tempo /etc/tempo /var/lib/tempo
install -d -o alloy -g alloy /etc/alloy /var/lib/alloy
install -d -o grafana -g grafana /var/lib/grafana/dashboards /var/lib/grafana/dashboards/cloud
install -d -m 750 /etc/site-sync /etc/smsadapter
install -d -m 755 /var/lib/site-sync /opt/site-tier /etc/site-tier
install -m 644 "$HERE/config/mimir.yaml" /etc/mimir/mimir.yaml
sed "s/@SITE@/$SITE/g" "$HERE/config/loki.yml" > /etc/loki/loki.yml
install -m 644 "$HERE/config/tempo.yaml" /etc/tempo/tempo.yaml
install -m 644 "$HERE/config/config.alloy" /etc/alloy/config.alloy
install -m 755 "$HERE/lib/site-sync.py" "$HERE/lib/sms-adapter.py" "$HERE/lib/sms-mock.py" "$HERE/lib/alloy-start.sh" \
  "$HERE/lib/site_test.py" /opt/site-tier/
install -m 644 "$HERE/site.env" /etc/site-tier/site.env
# The one local admin: username from site.secrets, or the one already installed (rerun without secrets)
ADMIN_USER=${GRAFANA_ADMIN_USER:-$(sed -n 's/^admin_user = //p' /etc/grafana/grafana.ini 2>/dev/null || true)}
ADMIN_USER=${ADMIN_USER:-admin}
case "$ADMIN_USER" in *[!A-Za-z0-9._-]*) echo "admin username: letters, digits, . _ - only" >&2; exit 1 ;; esac
sed "s/^admin_user = .*/admin_user = $ADMIN_USER/" "$HERE/config/grafana/grafana.ini" > /etc/grafana/grafana.ini
chown root:grafana /etc/grafana/grafana.ini; chmod 640 /etc/grafana/grafana.ini
rm -f /etc/grafana/provisioning/datasources/*.yaml /etc/grafana/provisioning/dashboards/*.yaml
install -o root -g grafana -m 640 "$HERE/config/grafana/provisioning/datasources/site.yaml" /etc/grafana/provisioning/datasources/site.yaml
install -o root -g grafana -m 640 "$HERE/config/grafana/provisioning/dashboards/cloud.yaml" /etc/grafana/provisioning/dashboards/cloud.yaml

umask 077
printf 'GCLOUD_RW_API_KEY=%s\nALLOY_SITE=%s\nFM_URL=%s\nFM_USER=%s\nPROM_URL=%s\nPROM_USER=%s\nLOKI_URL=%s\nLOKI_USER=%s\nOTLP_URL=%s\nOTLP_USER=%s\n' \
  "$ALLOY_TOKEN" "$SITE" "$FM_URL" "$FM_USER" "$PROM_URL" "$PROM_USER" "$LOKI_URL" "$LOKI_USER" "$OTLP_URL" "$OTLP_USER" > /etc/default/alloy
chgrp alloy /etc/default/alloy; chmod 640 /etc/default/alloy
printf '%s\n' "$SYNC_TOKEN" > /etc/site-sync/token
# Two Cloud folders: All sites (rules by label, dashboards by tag) and this site's own (everything in it).
printf 'GRAFANA_URL=%s\nSITE=%s\nSOURCE=grafana\nALL_FOLDER=%s\nSITE_FOLDER=%s\n' "$GRAFANA_URL" "$SITE" "${ALL_FOLDER:-}" "${SITE_FOLDER:-}" > /etc/site-sync/env
printf 'SMSEAGLE_URL=%s\nSMSEAGLE_TOKEN=%s\nSMS=%s\n' "$SMSEAGLE_URL" "$SMSEAGLE_TOKEN" "$SMS" > /etc/smsadapter/env
chgrp smsadapter /etc/smsadapter /etc/smsadapter/env; chmod 750 /etc/smsadapter; chmod 640 /etc/smsadapter/env
rm -f /etc/grafana/admin.pass   # older kits kept a generated password here; the admin's password is never stored
umask 022

# 3. services
step "writing services"
unit() { cat > "/etc/systemd/system/$1.service"; }
unit mimir <<EOF
[Unit]
Description=Mimir monolithic, filesystem storage (site tier metrics, ruler, Alertmanager)
[Service]
User=mimir
# Alertmanager keeps a log of what it already sent, but not the alerts themselves. After a restart that
# clears a firing alert, the same alert firing again is not re-sent for repeat_interval. Clearing the
# log at start trades that miss for one repeat SMS.
ExecStartPre=+/bin/sh -c 'rm -f /var/lib/mimir/alertmanager/*/notifications /var/lib/mimir/data/alertmanager/alertmanager/*/fullstate'
ExecStart=/usr/local/bin/mimir -config.file=/etc/mimir/mimir.yaml
Restart=always
[Install]
WantedBy=multi-user.target
EOF
unit loki <<EOF
[Unit]
Description=Loki monolithic, filesystem storage (site tier logs, ruler)
[Service]
User=loki
ExecStart=/usr/local/bin/loki -config.file=/etc/loki/loki.yml
Restart=always
[Install]
WantedBy=multi-user.target
EOF
unit tempo <<EOF
[Unit]
Description=Tempo monolithic, local disk (site tier traces)
[Service]
User=tempo
ExecStart=/usr/local/bin/tempo -config.file=/etc/tempo/tempo.yaml
Restart=always
[Install]
WantedBy=multi-user.target
EOF
unit alloy <<EOF
[Unit]
Description=Grafana Alloy (Fleet Management)
[Service]
User=alloy
EnvironmentFile=/etc/default/alloy
ExecStart=/opt/site-tier/alloy-start.sh
RuntimeDirectory=alloy-offline
Restart=always
RestartSec=5
[Install]
WantedBy=multi-user.target
EOF
unit smsadapter <<EOF
[Unit]
Description=Alertmanager to SMSEagle adapter
[Service]
User=smsadapter
EnvironmentFile=/etc/smsadapter/env
ExecStart=/usr/bin/python3 /opt/site-tier/sms-adapter.py
Restart=always
[Install]
WantedBy=multi-user.target
EOF
unit site-sync <<EOF
[Unit]
Description=Pull alert rules, SMS routing and dashboards from Grafana Cloud
After=network-online.target mimir.service loki.service grafana-server.service
[Service]
Type=oneshot
EnvironmentFile=/etc/site-sync/env
ExecStart=/usr/bin/python3 /opt/site-tier/site-sync.py
EOF
cat > /etc/systemd/system/site-sync.timer <<EOF
[Unit]
Description=site-sync every 30 s and at boot
[Timer]
OnBootSec=30s
OnUnitActiveSec=30s
AccuracySec=1s
[Install]
WantedBy=timers.target
EOF
if [ "$SMS" = mock ]; then
  install -d -o smsadapter -g smsadapter /var/lib/site-sms-mock
  install -d -m 750 /etc/site-sms-mock
  umask 077; printf 'MOCK_TOKEN=%s\nPYTHONUNBUFFERED=1\n' "$SMSEAGLE_TOKEN" > /etc/site-sms-mock/env; umask 022
  chgrp smsadapter /etc/site-sms-mock /etc/site-sms-mock/env; chmod 640 /etc/site-sms-mock/env
  unit site-sms-mock <<EOF
[Unit]
Description=Stand-in SMSEagle with an inbox page on port 18000 (SMS=mock)
[Service]
User=smsadapter
EnvironmentFile=/etc/site-sms-mock/env
ExecStart=/usr/bin/python3 /opt/site-tier/sms-mock.py 18000
Restart=always
[Install]
WantedBy=multi-user.target
EOF
  MOCK=site-sms-mock
else
  systemctl disable -q --now site-sms-mock 2>/dev/null || true
  rm -f /etc/systemd/system/site-sms-mock.service
  MOCK=
fi
install -m 755 "$HERE/test.sh" /usr/local/sbin/site-tier-test
systemctl daemon-reload
step "starting Mimir, Loki, Tempo, Grafana, SMS adapter"
systemctl enable -q mimir loki tempo smsadapter grafana-server $MOCK
systemctl restart mimir loki tempo smsadapter grafana-server $MOCK   # a rerun applies changed configs
up=
for _ in $(seq 1 90); do
  python3 -c 'import urllib.request as u; u.urlopen("http://127.0.0.1:3000/api/health", timeout=2)' 2>/dev/null && { up=1; break; }; sleep 1
done
[ -n "$up" ] || { echo "site Grafana did not start: journalctl -u grafana-server -n 30" >&2; exit 1; }
if [ -n "${GRAFANA_ADMIN_PASSWORD:-}" ]; then
  # printf is a shell builtin: the password goes through a pipe, never on a command line
  printf '%s' "$GRAFANA_ADMIN_PASSWORD" | runuser -u grafana -- grafana cli --homepath /usr/share/grafana \
    --config /etc/grafana/grafana.ini admin reset-admin-password --password-from-stdin >/dev/null
  GF_ADMIN_USER=$ADMIN_USER GF_ADMIN_PASSWORD=$GRAFANA_ADMIN_PASSWORD python3 "$HERE/lib/grafana_local.py"
else
  step "site Grafana admin $ADMIN_USER: kept as installed (no site.secrets)"
fi
step "starting Alloy and site-sync"
systemctl enable -q alloy site-sync.timer
systemctl restart alloy site-sync.timer

# 4. secrets: the tokens now live only in root-only files on this VM
if [ -f "$HERE/site.secrets" ]; then
  shred -u "$HERE/site.secrets"
  step "site.secrets shredded"
fi
ip=$(hostname -I | awk '{print $1}')
step "site tier installed for site $SITE"
echo "  Site Grafana:  http://$ip:3000  (no login: view only; sign in as $ADMIN_USER to edit)"
[ "$SMS" = mock ] && echo "  SMS inbox:     http://$ip:18000/inbox  (mock SMSEagle)"
echo "  Next: sudo ./test.sh   (first config pull from Cloud within about 60 s)"
