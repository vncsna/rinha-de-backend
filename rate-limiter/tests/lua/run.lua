-- Deterministic mock-redis harness for check_batch.lua.
-- Usage: lua5.1 tests/lua/run.lua app/core/store/scripts/check_batch.lua

local script_path = arg[1] or "app/core/store/scripts/check_batch.lua"
local script_file = assert(io.open(script_path, "r"), "cannot open " .. script_path)
local script_source = script_file:read("*a")
script_file:close()
local run_script = assert(loadstring(script_source, script_path))

-- Mock redis: keys are hashes; TIME returns a fixed deterministic clock.
local state = {}
local ttls = {}
local now_ms = 1767000030000
redis = {}
function redis.error_reply(message)
  return { err = message }
end
function redis.call(cmd, ...)
  local a = {...}
  if cmd == "TIME" then
    return { tostring(math.floor(now_ms / 1000)), tostring((now_ms % 1000) * 1000) }
  elseif cmd == "HMGET" then
    local hash = state[a[1]] or {}
    local out = {}
    for i = 2, #a do
      out[#out + 1] = hash[a[i]] or false
    end
    return out
  elseif cmd == "HSET" then
    local hash = state[a[1]] or {}
    state[a[1]] = hash
    for i = 2, #a, 2 do
      hash[a[i]] = a[i + 1]
    end
    return 1
  elseif cmd == "PEXPIRE" then
    ttls[a[1]] = tonumber(a[2])
    return 1
  end
  error("unexpected redis command: " .. tostring(cmd))
end

local passed = 0
local function serialize(value)
  if type(value) ~= "table" then
    return tostring(value)
  end
  local keys = {}
  for key in pairs(value) do
    keys[#keys + 1] = key
  end
  table.sort(keys)
  local is_array = #keys == #value
  local parts = {}
  for _, key in ipairs(keys) do
    if is_array then
      parts[#parts + 1] = serialize(value[key])
    else
      parts[#parts + 1] = tostring(key) .. "=" .. tostring(value[key])
    end
  end
  return "{" .. table.concat(parts, ",") .. "}"
end

local function expect_equal(actual, expected, label)
  local a, e = serialize(actual), serialize(expected)
  if a ~= e then
    error(label .. " FAILED\n  got:  " .. a .. "\n  want: " .. e, 2)
  end
  passed = passed + 1
end

local function call(keys, argv)
  KEYS, ARGV = keys, argv
  return run_script()
end

local function reset(initial_state)
  state = initial_state or {}
  ttls = {}
end

-- A: first request on an empty key
reset()
expect_equal(
  call({ "k1" }, { "1", "60", "60000", "1", "0" }),
  { { 1, 60, 59, 30000, 0 } },
  "A empty key decision"
)
expect_equal(state.k1, { ws = "1767000000000", prev = "0", curr = "1" }, "A empty key state")
expect_equal(ttls.k1, 121000, "A ttl")

-- B: allow with previous-window weight
reset({ k1 = { ws = "1767000000000", prev = "40", curr = "19" } })
expect_equal(
  call({ "k1" }, { "1", "60", "60000", "1", "0" }),
  { { 1, 60, 20, 30000, 0 } },
  "B allow with weighted prev"
)
expect_equal(state.k1, { ws = "1767000000000", prev = "40", curr = "20" }, "B state")

-- C: deny, nothing written
reset({ k1 = { ws = "1767000000000", prev = "40", curr = "20" } })
expect_equal(
  call({ "k1" }, { "1", "40", "60000", "1", "0" }),
  { { 0, 40, 0, 30000, 1500 } },
  "C deny decision"
)
expect_equal(state.k1, { ws = "1767000000000", prev = "40", curr = "20" }, "C deny state")

-- D: batch all-or-nothing (API key passes, IP fails)
reset({
  k1 = { ws = "1767000000000", prev = "100", curr = "10" },
  k2 = { ws = "1767000000000", prev = "50", curr = "35" },
})
expect_equal(
  call({ "k1", "k2" }, { "2", "1000", "60000", "1", "0", "60", "60000", "1", "0" }),
  { { 1, 1000, 940, 30000, 0 }, { 0, 60, 0, 30000, 1200 } },
  "D batch deny"
)
expect_equal(state.k1.curr, "10", "D passing check not charged")
expect_equal(state.k2.curr, "35", "D failing check not recorded")

-- E: record_denied records the failing hit and recomputes retry-after
reset({ k2 = { ws = "1767000000000", prev = "50", curr = "35" } })
expect_equal(
  call({ "k2" }, { "1", "60", "60000", "1", "1" }),
  { { 0, 60, 0, 30000, 2400 } },
  "E record_denied"
)
expect_equal(state.k2.curr, "36", "E state")

-- F: rollover shifts current into previous
reset({ k1 = { ws = "1766999940000", prev = "30", curr = "12" } })
expect_equal(
  call({ "k1" }, { "1", "100", "60000", "1", "0" }),
  { { 1, 100, 93, 30000, 0 } },
  "F rollover"
)
expect_equal(state.k1, { ws = "1767000000000", prev = "12", curr = "1" }, "F state")

-- G: batch where both pass charges both
reset({
  k1 = { ws = "1767000000000", prev = "100", curr = "10" },
  k2 = { ws = "1767000000000", prev = "10", curr = "5" },
})
expect_equal(
  call({ "k1", "k2" }, { "2", "1000", "60000", "1", "0", "60", "60000", "1", "0" }),
  { { 1, 1000, 939, 30000, 0 }, { 1, 60, 49, 30000, 0 } },
  "G batch allow"
)
expect_equal(state.k1.curr, "11", "G k1 incremented")
expect_equal(state.k2.curr, "6", "G k2 incremented")

-- H: gap of two or more windows starts fresh
reset({ k1 = { ws = "1766879940000", prev = "50", curr = "50" } })
expect_equal(
  call({ "k1" }, { "1", "5", "60000", "1", "0" }),
  { { 1, 5, 4, 30000, 0 } },
  "H multi-window gap resets state"
)
expect_equal(state.k1, { ws = "1767000000000", prev = "0", curr = "1" }, "H state")

-- I: validation errors return an error reply and write nothing
reset()
local bad_count = call({ "k1" }, { "2", "60", "60000", "1", "0" })
expect_equal(type(bad_count), "table", "I bad count returns error reply")
expect_equal(bad_count.err ~= nil, true, "I bad count has err field")
expect_equal(state.k1, nil, "I bad count writes nothing")

local bad_params = call({ "k1" }, { "1", "0", "60000", "1", "0" })
expect_equal(bad_params.err ~= nil, true, "I invalid limit has err field")
expect_equal(state.k1, nil, "I invalid limit writes nothing")

-- J: cost > 1 and cost > limit
reset()
expect_equal(
  call({ "k1" }, { "1", "10", "60000", "3", "0" }),
  { { 1, 10, 7, 30000, 0 } },
  "J cost 3 consumed"
)
expect_equal(state.k1.curr, "3", "J state")

reset()
expect_equal(
  call({ "k1" }, { "1", "2", "60000", "5", "0" }),
  { { 0, 2, 2, 30000, 30000 } },
  "J cost greater than limit always denied"
)

print(string.format("lua harness: %d checks passed", passed))
