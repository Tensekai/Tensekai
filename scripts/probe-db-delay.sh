#!/usr/bin/env bash
# Disposable GitHub runners only. Shape server->client DB packets on loopback,
# not HTTP or runtime scheduler traffic. Restore the qdisc even when a job fails.
set -euo pipefail
test "${GITHUB_ACTIONS:-}" = true
mode="$1"
if [[ "$mode" == cleanup ]]; then
  sudo tc -s qdisc show dev lo
  sudo tc -s filter show dev lo parent 1: || true
  sudo tc qdisc del dev lo root 2>/dev/null || true
  exit
fi
driver="$2"; delay="$3"
case "$driver" in mysql) port=13306;; postgres) port=15432;; *) exit 2;; esac
case "$delay" in 0) exit 0;; 100|500|1000|2000|5000|10000) ;; *) exit 2;; esac
sudo tc qdisc replace dev lo root handle 1: prio bands 3 priomap 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0
sudo tc qdisc add dev lo parent 1:3 handle 30: netem delay "${delay}us"
sudo tc filter add dev lo parent 1: protocol ip prio 1 flower ip_proto tcp src_port "$port" classid 1:3
sudo tc -s qdisc show dev lo
sudo tc -s filter show dev lo parent 1:
