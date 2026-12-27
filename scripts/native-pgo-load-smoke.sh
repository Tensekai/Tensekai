#!/usr/bin/env bash
# Validate the actual pinned load binary and its response-check Lua script
# inside the disposable native image, before PHP compilation.
set -euo pipefail
[[ $# == 2 && -x "$1" && -f "$2" ]]
wrk="$1"; lua="$2"
output="$(ldd "$wrk")"; printf '%s\n' "$output"
! grep -q 'not found' <<< "$output"
command -v taskset
command -v python3
command -v pg_isready
root="$(mktemp -d)"
pid=""
trap 'if [[ -n "$pid" ]]; then kill "$pid" 2>/dev/null || true; wait "$pid" 2>/dev/null || true; fi; rm -rf -- "$root"' EXIT
printf 'ok' > "$root/index.html"
python3 -m http.server 18289 --bind 127.0.0.1 --directory "$root" > "$root/server.log" 2>&1 &
pid=$!
for i in {1..50}; do
  if python3 -c 'import urllib.request;assert urllib.request.urlopen("http://127.0.0.1:18289/",timeout=.2).read()==b"ok"' 2>/dev/null; then break; fi
  sleep .05
done
"$wrk" -t1 -c1 -d1s --timeout 3s --latency -s "$lua" http://127.0.0.1:18289/ -- GET ok | tee "$root/load.log"
python3 - "$root/load.log" <<'PY'
import pathlib,re,sys
line=next(l for l in pathlib.Path(sys.argv[1]).read_text().splitlines() if l.startswith('BENCH_METRIC '))
metrics={k:int(v) for k,v in re.findall(r'(\w+)=(\d+)',line)}
assert metrics['requests']==metrics['checked']>0 and metrics['bad']==0,metrics
print('TENSEKAI_WRK_NATIVE_PREFLIGHT_OK',metrics['checked'])
PY
