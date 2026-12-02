#!/usr/bin/env bash
# End-to-end lab test: alert to the mock SMS gateway on all three routes, WAN cut, restore, UPS event.
# Starts the lab if it is not running. Prints PASS/FAIL per step with timings; exit 1 on any FAIL.
set -uo pipefail
cd "$(dirname "$0")" || exit 1
FAILS=0
ok()  { printf '  PASS  %s\n' "$*"; }
bad() { printf '  FAIL  %s\n' "$*"; FAILS=$((FAILS + 1)); }

# SMS the mock gateway accepted whose text matches $1 (and $2 if given), across both adapters.
sms_count() {
  docker logs sms-lab-gateway 2>&1 | python3 -c '
import json, sys
want = sys.argv[1:]
n = 0
for line in sys.stdin:
    if not line.startswith("SMSEAGLE-MOCK "):
        continue
    r = json.loads(line[len("SMSEAGLE-MOCK "):])
    text = (r.get("body") or {}).get("text", "")
    if r.get("result") == 200 and all(w in text for w in want):
        n += 1
print(n)' "$@"
}
# Emails in the email-to-SMS sink whose subject matches $1, read from inside the site LAN.
mail_count() {
  docker exec sms-lab-gateway python -c '
import json, sys, urllib.request
d = json.load(urllib.request.urlopen("http://mailpit:8025/api/v1/messages"))
print(sum(1 for m in d.get("messages", []) if sys.argv[1] in m.get("Subject", "")))' "$1"
}
# wait_for <seconds> <command...>: polls every 2 s until the command prints a number above the baseline in $BASE.
wait_for() {
  local limit=$1; shift
  local t0=$SECONDS
  while [ $((SECONDS - t0)) -lt "$limit" ]; do
    [ "$("$@" 2>/dev/null || echo 0)" -gt "$BASE" ] && { WAITED=$((SECONDS - t0)); return 0; }
    sleep 2
  done
  WAITED=$limit; return 1
}

echo "1. Lab up"
./up.sh >/dev/null 2>&1 || { bad "up.sh failed: run ./up.sh to see why"; exit 1; }
./wan-restore.sh >/dev/null
echo 0 > state/ups
BASE=0
if wait_for 60 sh -c 'docker exec sms-lab-am wget -qO- http://localhost:9093/-/ready >/dev/null 2>&1 && echo 1 || echo 0'; then
  ok "Alertmanager ready (${WAITED} s)"
else
  bad "Alertmanager not ready after 60 s"; exit 1
fi

echo "2. Alert to the SMS gateway, all three routes (LAN only)"
BASE=1   # two SMS: SMSEagle's adapter and adapter.py
if wait_for 120 sms_count SiteSMSPathTest; then ok "2 SMS at the gateway, one per adapter (${WAITED} s)"; else bad "SMS from both adapters not seen in 120 s (got $(sms_count SiteSMSPathTest))"; fi
BASE=0
if wait_for 60 mail_count SiteSMSPathTest; then ok "email-to-SMS message in the mail sink (${WAITED} s)"; else bad "no email-to-SMS message in 60 s"; fi

echo "3. WAN cut: the site still sends SMS"
BASE=$(( $(sms_count SiteWANDown FIRING) + 1 ))   # both adapters
./wan-cut.sh
if wait_for 180 sms_count SiteWANDown FIRING; then ok "WAN-down SMS from both adapters over the LAN, ${WAITED} s after the cut"; else bad "no WAN-down SMS in 180 s"; fi

echo "4. WAN restore: resolved SMS"
BASE=$(( $(sms_count SiteWANDown RESOLVED) + 1 ))   # both adapters
./wan-restore.sh
if wait_for 180 sms_count SiteWANDown RESOLVED; then ok "resolved SMS from both adapters, ${WAITED} s after the restore"; else bad "no resolved SMS in 180 s"; fi

echo "5. UPS on battery (a local metric) raises an SMS"
BASE=$(( $(sms_count SiteUPSOnBattery FIRING) + 1 ))   # both adapters
echo 1 > state/ups
if wait_for 120 sms_count SiteUPSOnBattery FIRING; then ok "UPS SMS from both adapters ${WAITED} s after the event"; else bad "no UPS SMS in 120 s"; fi
echo 0 > state/ups

echo
if [ "$FAILS" -eq 0 ]; then echo "ALL PASS"; else echo "$FAILS FAILED"; exit 1; fi
