#!/usr/bin/env bash
# Build bundle/: every binary and Debian package the site tier needs, pinned, so install.sh runs with
# no internet. Run once on any machine with internet: a Debian 12 box, or any Mac or Linux with Docker.
# Then copy this whole folder, bundle/ included, to each site VM.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=/dev/null
. "$HERE/lib/versions.sh"

if [ "${IN_BUNDLE_CONTAINER:-}" != 1 ] && ! grep -qs '^12' /etc/debian_version; then
  command -v docker >/dev/null || { echo "make-bundle.sh needs Debian 12 or Docker." >&2; exit 1; }
  echo "Not Debian 12: building the bundle in a Debian 12 container (amd64)"
  exec docker run --rm --platform linux/amd64 -e IN_BUNDLE_CONTAINER=1 -v "$HERE:/kit" debian:12 bash /kit/make-bundle.sh
fi

export DEBIAN_FRONTEND=noninteractive
if [ "$(id -u)" = 0 ]; then
  apt-get -qq update
  [ "${IN_BUNDLE_CONTAINER:-}" = 1 ] && apt-get -qq install -y curl ca-certificates python3 >/dev/null
fi
fetch() { curl -fsSL --retry 3 -o "$2" "$1"; }
unzip1() { python3 -c 'import sys, zipfile; zipfile.ZipFile(sys.argv[1]).extract(sys.argv[2], sys.argv[3])' "$@"; }

OUT=$HERE/bundle
rm -rf "$OUT.tmp" && mkdir -p "$OUT.tmp/bin" "$OUT.tmp/debs" "$OUT.tmp/dl"
cd "$OUT.tmp/dl"
echo "Downloading Mimir $MIMIR_V, Loki $LOKI_V, Tempo $TEMPO_V, Alloy $ALLOY_V, Grafana $GRAFANA_V"
fetch "https://github.com/grafana/mimir/releases/download/mimir-$MIMIR_V/mimir-linux-amd64" ../bin/mimir
fetch "https://github.com/grafana/loki/releases/download/v$LOKI_V/loki-linux-amd64.zip" loki.zip
fetch "https://github.com/grafana/tempo/releases/download/v$TEMPO_V/tempo_${TEMPO_V}_linux_amd64.tar.gz" tempo.tgz
fetch "https://github.com/grafana/alloy/releases/download/v$ALLOY_V/alloy-linux-amd64.zip" alloy.zip
fetch "https://dl.grafana.com/oss/release/grafana_${GRAFANA_V}_amd64.deb" "../debs/grafana_${GRAFANA_V}_amd64.deb"
unzip1 loki.zip loki-linux-amd64 . && mv loki-linux-amd64 ../bin/loki
unzip1 alloy.zip alloy-linux-amd64 . && mv alloy-linux-amd64 ../bin/alloy
tar xzf tempo.tgz tempo && mv tempo ../bin/tempo
chmod 755 ../bin/*

echo "Downloading Debian 12 packages with their dependencies: $DEBS"
cd ../debs
# shellcheck disable=SC2086  # $DEBS and $pkgs are word lists
pkgs=$(apt-cache depends --recurse --no-recommends --no-suggests --no-conflicts --no-breaks --no-replaces --no-enhances $DEBS \
  | grep -v '^ ' | grep -v '^<' | sort -u)
# shellcheck disable=SC2086
apt-get download $pkgs >/dev/null 2>&1 || apt-get download $pkgs
cd .. && rm -rf dl
find bin debs -type f | sort | xargs sha256sum > SHA256SUMS
printf 'mimir %s\nloki %s\ntempo %s\ngrafana %s\nalloy %s\nbuilt %s\n' "$MIMIR_V" "$LOKI_V" "$TEMPO_V" "$GRAFANA_V" "$ALLOY_V" \
  "$(date -u +%FT%TZ)" > VERSIONS
cd "$HERE" && rm -rf "$OUT" && mv "$OUT.tmp" "$OUT"
echo "bundle/ ready: $(du -sh "$OUT" | cut -f1), $(find "$OUT/debs" -name "*.deb" | wc -l | tr -d ' ') packages"
