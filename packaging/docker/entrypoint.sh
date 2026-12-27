#!/usr/bin/env bash
# One local development application; the relay forwards bytes, not HTTP.
# No root, host networking, privileged Docker, PHP-FPM or HTTP proxy.
set -euo pipefail
[[ $# -eq 1 && "$(id -u)" != 0 ]]
runtime= relay=
cleanup(){
    trap - TERM INT EXIT
    for pid in "$relay" "$runtime"; do if [[ -n "$pid" ]]; then kill -TERM "$pid" 2>/dev/null || true; fi; done
    for pid in "$relay" "$runtime"; do if [[ -n "$pid" ]]; then wait "$pid" 2>/dev/null || true; fi; done
}
trap 'cleanup; exit 0' TERM INT
trap cleanup EXIT
/opt/tensekai/tensekai-runtime --config "$1" &
runtime=$!
socat TCP-LISTEN:8080,bind=0.0.0.0,reuseaddr,fork TCP:127.0.0.1:6100 &
relay=$!
set +e
wait -n "$runtime" "$relay"
status=$?
set -e
exit "$status"
