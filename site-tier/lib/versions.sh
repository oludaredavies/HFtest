# shellcheck shell=bash disable=SC2034  # sourced by make-bundle.sh and install.sh
# Pinned versions for the site tier. make-bundle.sh downloads exactly these; install.sh installs them.
MIMIR_V=3.2.6
LOKI_V=3.7.11
TEMPO_V=3.1.1
GRAFANA_V=13.3.2
ALLOY_V=1.22.0
# Debian 12 packages the site tier needs. make-bundle.sh fetches each with its full dependency chain;
# install.sh installs only the ones the VM does not already have.
DEBS="python3 python3-yaml ca-certificates iptables adduser libfontconfig1 musl"
