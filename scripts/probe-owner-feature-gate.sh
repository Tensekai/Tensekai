#!/usr/bin/env bash
set -euo pipefail
bin="$1"; php="$2"; results="$3"
case "$FEATURE_GATE" in
  generic)
    "$php" adapters/runtime/tests/smoke.php
    python3 -u tests/probe_owner_generic.py "$bin" "$results/generic"
    ;;
  generic-benchmark)
    python3 -u tests/probe_owner_generic_bench.py "$bin" "$results/generic-bench"
    ;;
  hosting|hosting-generic)
    bash scripts/build-master.sh
    extra=()
    if [[ "$FEATURE_GATE" == hosting-generic ]]; then extra=(--generic); fi
    python3 -u tests/probe_owner_hosting.py "$bin" "$PWD/target/master/release/phrunner-master" "$results/hosting" "${extra[@]}"
    ;;
  deploy)
    bash scripts/build-master.sh
    sudo timeout 480s python3 -u tests/probe_owner_hot_deploy.py "$bin" "$PWD/target/master/release/phrunner-master" | tee "$results/hot-deploy.log"
    ;;
  scheduler)
    python3 experiments/isekai-memory/plain-php-db.py pgsql "$results"
    python3 -u tests/probe_scheduler.py "$bin" "$results/scheduler"
    ;;
  pool-mysql|pool-pgsql)
    driver="${FEATURE_GATE#pool-}"
    python3 experiments/isekai-memory/plain-php-db.py "$driver" "$results"
    python3 -u tests/probe_owner_db.py "$bin" "$driver" "$results/pool"
    ;;
  *) exit 2 ;;
esac
