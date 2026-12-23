#!/usr/bin/env bash
# Disposable GitHub runner only. Profile real framework handlers and native
# drivers with the same fixtures and isolation checks as the paired holdout.
set -euo pipefail
test "${GITHUB_ACTIONS:-}" = true
runtime="$1"; results="$2"; adapters="$3"
test -x "$runtime/phrunner" && test -x "$runtime/php"
test -x "${DRAINED_HTTP:?}"
for framework in laravel symfony; do
  for driver in mysql postgres; do (
    export RUNNER_TEMP
    RUNNER_TEMP=$(mktemp -d "$RUNNER_TEMP/pgo-$framework-$driver.XXXXXX")
    fixture="$results/$framework-$driver"
    shaped=0
    cleanup() {
      if (( shaped )); then bash scripts/probe-db-delay.sh cleanup > "$fixture/netem-after.txt"; fi
      docker rm -f saker-fixture-db >/dev/null 2>&1 || true
    }
    trap cleanup EXIT
    export SQL_ADAPTER_SOURCE="$adapters/$framework" SQL_PG_MAX_CONNECTIONS=300
    bash scripts/probe-framework-sql-fixture.sh "$framework" "$driver" "$runtime" "$fixture"
    for delay in 0 5000; do
      pool=64; resets=4
      if [[ "$driver/$delay" == postgres/5000 ]]; then pool=256; resets=16; fi
      if (( delay )); then
        shaped=1
        bash scripts/probe-db-delay.sh apply "$driver" "$delay" > "$fixture/netem-before.txt"
      fi
      SQL_PGO_STAGE=training SQL_DELAY_US="$delay" SQL_POOL_LIMIT="$pool" SQL_PG_RESET_WORKERS="$resets" \
        SQL_DEDICATED_CPUS=1 SQL_WIDE_SWEEP=1 SQL_WORKER_SWEEP=1 \
        python3 -u benchmarks/probe-framework-sql.py "$framework" "$driver" "$runtime" \
          "$RUNNER_TEMP/framework-app" "$RUNNER_TEMP/framework-sql-bootstrap.php" /dev/null "$fixture/$delay"
    done
  ); done
done
