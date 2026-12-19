#!/usr/bin/env bash
set -euo pipefail
test "${GITHUB_ACTIONS:-}" = true
phase=${1:?}
case "$phase" in training|measured) ;; *) exit 2;; esac
test "$(basename "$PROBE_BIN")" = tensei-http-probe
common=("$PROBE_BIN" "$PROBE_PHP" "$RUNNER_TEMP/laravel-app" "$RUNNER_TEMP/suite.json")
driver=experiments/isekai-memory/laravel-client.py
mkdir -p "probe-results/$phase"

classic() {
    TENSEI_RESET_MODE=disposable SAKER_COMPARE_OCTANE=0 TENSEI_LARAVEL_OCTANE_PROBE=0 \
      timeout 210s python3 -u "$driver" "${common[@]}" "probe-results/$phase/classic-$1"
}
octane() {
    TENSEI_RESET_MODE=tracked-verified TENSEI_TRACKED_EPOCH=128 TENSEI_NATIVE_PREFIX=all \
      TENSEI_SCAN_VEC=128 TENSEI_NEUTRAL_BOOT=1 TENSEI_MAP_COPY=block256 \
      SAKER_COMPARE_OCTANE=1 OCTANE_SERVER=tensei TENSEI_LARAVEL_OCTANE_PROBE=1 \
      timeout 210s python3 -u "$driver" "${common[@]}" "probe-results/$phase/octane-$1"
}

# AB and BA order; reverify responses and drain on every fresh server.
if [[ "$phase" = training ]]; then
    LLVM_PROFILE_FILE="$RUNNER_TEMP/rust-prof/classic-%m-%p.profraw" classic a
    if LLVM_PROFILE_FILE="$RUNNER_TEMP/rust-prof/octane-%m-%p.profraw" octane a; then
        touch probe-results/training/octane-verified
    else
        rm -f "$RUNNER_TEMP"/rust-prof/octane-*.profraw
        echo 'TENSEI_PROBE_OCTANE_GATE_FAILED; retain independent Classic arm only' >&2
    fi
else
    classic a
    octane_ok=0
    if [[ -f probe-results/training/octane-verified ]] && octane a && octane b; then
        octane_ok=1
    fi
    classic b
    OCTANE_OK="$octane_ok" python3 - <<'PY'
import json, os, pathlib, statistics
root = pathlib.Path("probe-results/measured")
report = {}
octane_ok = os.environ["OCTANE_OK"] == "1"
for arm in (("classic", "octane") if octane_ok else ("classic",)):
    samples = [
        s for order in ("a", "b")
        for s in json.loads((root/f"{arm}-{order}"/"samples.json").read_text())
    ]
    report[arm] = {}
    for c in (1,64):
        rows = [x for x in samples if x["concurrency"]==c]
        assert len(rows)==4 and all(x["requests"]>0 for x in rows)
        report[arm][c] = {
            k: statistics.median(x[k] for x in rows)
            for k in ("rps","p50_ms","p95_ms","p99_ms")
        }
(root/"summary.json").write_text(json.dumps(report, indent=2)+"\n")
print("TENSEI_PROBE_SUMMARY", json.dumps(report))
PY
    test "$octane_ok" = 1
fi
