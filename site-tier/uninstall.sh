#!/usr/bin/env bash
# Remove the site tier from this VM: services, binaries, configs, stored data, tokens, service users,
# and the Debian packages install.sh added. Run as root: sudo ./uninstall.sh
# The Grafana Cloud side stays: remove it with ./setup-cloud.sh --remove.
set -uo pipefail
[ "$(id -u)" = 0 ] || { echo "Run as root: sudo ./uninstall.sh" >&2; exit 1; }
for v in iptables ip6tables; do
  $v -D OUTPUT -j SITEKIT_WANCUT 2>/dev/null; $v -F SITEKIT_WANCUT 2>/dev/null; $v -X SITEKIT_WANCUT 2>/dev/null
done
units="site-sync.timer site-sync alloy smsadapter site-sms-mock grafana-server tempo loki mimir"
# shellcheck disable=SC2086  # a word list
systemctl disable -q --now $units 2>/dev/null
for u in site-sync.timer site-sync.service alloy.service smsadapter.service site-sms-mock.service tempo.service loki.service mimir.service; do
  rm -f /etc/systemd/system/$u
done
systemctl daemon-reload
rm -f /usr/local/bin/{mimir,loki,tempo,alloy} /usr/local/sbin/site-tier-test /etc/default/alloy
rm -rf /etc/{mimir,loki,tempo,alloy,site-sync,smsadapter,site-sms-mock,site-tier} /opt/site-tier \
  /var/lib/{mimir,loki,tempo,alloy,site-sync,site-sms-mock} /var/lib/grafana/dashboards
if [ -s /var/lib/site-tier/installed-debs ]; then
  pkgs=$(sort -u /var/lib/site-tier/installed-debs | tr '\n' ' ')
  # shellcheck disable=SC2086
  DEBIAN_FRONTEND=noninteractive dpkg --purge $pkgs >/dev/null 2>&1 || \
    for p in $pkgs; do DEBIAN_FRONTEND=noninteractive dpkg --purge "$p" >/dev/null 2>&1 || echo "kept $p (another package needs it)"; done
fi
rm -rf /etc/grafana /var/lib/grafana /var/log/grafana /var/lib/site-tier
for u in mimir loki tempo alloy smsadapter grafana; do id -u $u >/dev/null 2>&1 && userdel $u 2>/dev/null; done
left=$(systemctl list-unit-files 'mimir*' 'loki*' 'tempo*' 'alloy*' 'site-*' 'smsadapter*' 'grafana*' --no-legend 2>/dev/null | wc -l)
echo "site tier removed from this VM ($left units left). Cloud side: ./setup-cloud.sh --remove"
