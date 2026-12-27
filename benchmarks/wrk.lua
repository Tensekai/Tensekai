-- Validate every timed response; wrk callbacks execute inside each load thread.
local workers = {}
local expected
local method
function setup(thread)
  table.insert(workers, thread)
end
function init(args)
  method = args[1]
  expected = args[2]
  bad = 0
  checked = 0
  wrk.method = method
end
function response(status, headers, body)
  checked = checked + 1
  if status ~= 200 or body ~= expected then bad = bad + 1 end
end
function done(summary, latency, requests)
  local errors, validated = 0, 0
  for _, t in ipairs(workers) do
    errors = errors + (t:get("bad") or 0)
    validated = validated + (t:get("checked") or 0)
  end
  io.write(string.format("BENCH_METRIC requests=%d checked=%d bad=%d duration_us=%d p50_us=%.0f p95_us=%.0f p99_us=%.0f\n",summary.requests,validated,errors,summary.duration,latency:percentile(50),latency:percentile(95),latency:percentile(99)))
end
