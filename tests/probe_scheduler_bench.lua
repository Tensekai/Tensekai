-- Verify every response; unique 128-bit token per CRUD request across threads and samples.
local workers = {}
local method, expected, nonce, seq
function setup(thread)
  thread:set("thread_id", #workers + 1)
  table.insert(workers, thread)
end
function init(args)
  method, expected, nonce, seq = args[1], args[2], args[3], 0
  checked, bad = 0, 0
end
function request()
  if method == "POST" then
    seq = seq + 1
    local token = nonce .. string.format("%04x%012x", thread_id, seq)
    return wrk.format(method, nil, {["Content-Type"]="application/json"}, '{"token":"' .. token .. '","rollback":false}')
  end
  return wrk.format(method)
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
