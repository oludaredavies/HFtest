#!/bin/bash
# Start Alloy for the site tier. Alloy with Fleet Management (remotecfg) exits at boot when
# Fleet Management cannot be reached. So: WAN up, start normally; WAN down, start from the last
# config Fleet Management sent (Alloy keeps it in its storage directory) and mark offline mode.
# site-sync restarts Alloy into normal mode on its first successful pull after the WAN returns.
STORE=/var/lib/alloy
host=${FM_URL#https://}; host=${host%%/*}
if timeout 5 bash -c ": >/dev/tcp/$host/443" 2>/dev/null; then
  rm -f /run/alloy-offline/active
  exec /usr/local/bin/alloy run /etc/alloy/config.alloy --storage.path=$STORE --server.http.listen-addr=127.0.0.1:12345
fi
last=$(find $STORE/remotecfg -maxdepth 1 -type f -printf '%T@ %p\n' 2>/dev/null | sort -n | tail -1 | cut -d' ' -f2)
[ -n "$last" ] || { echo "Fleet Management unreachable and no cached config yet: waiting for the first connection" >&2; exit 1; }
echo "Fleet Management unreachable: starting from last received config $last" >&2
cp "$last" $STORE/offline.alloy
date -u +%FT%TZ > /run/alloy-offline/active
exec /usr/local/bin/alloy run $STORE/offline.alloy --storage.path=$STORE/offline --server.http.listen-addr=127.0.0.1:12345
