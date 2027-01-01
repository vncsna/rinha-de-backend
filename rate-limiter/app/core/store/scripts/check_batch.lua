-- check_batch.lua
--
-- Atomically evaluates a batch of sliding-window counter checks.
-- All checks are evaluated first; quota is consumed only when every check
-- passes. A failing check with record_denied = true records that denied hit
-- even though the batch as a whole was denied.
--
-- Inputs
--   KEYS[i]  Redis hash holding the window state for check i:
--              ws   window start, epoch ms
--              prev count in the previous window
--              curr count in the current window
--   ARGV[1]  number of checks (must equal #KEYS)
--   For check i (1-based), four arguments starting at ARGV[2 + (i-1)*4]:
--              limit          maximum count per window (>= 1)
--              window_ms      window length in milliseconds (>= 1)
--              cost           units this request consumes (>= 1)
--              record_denied  "1" to count denied attempts, otherwise "0"
--
-- Output
--   One entry per check, in input order:
--              { allowed, limit, remaining, reset_ms, retry_after_ms }
--   allowed is 1 or 0 for that individual check. The caller combines all
--   checks with AND to get the request-level decision.
--
-- Caller responsibilities
--   * KEYS must not contain duplicates (one check per policy + identity).
--   * The identity part of each key is already normalized/hashed.

local FIELD_WINDOW_START = "ws"
local FIELD_PREVIOUS     = "prev"
local FIELD_CURRENT      = "curr"

local ARGS_PER_CHECK  = 4
local FIRST_CHECK_ARG = 2

-- Redis command arguments are strings. Lua 5.1 formats numbers with limited
-- precision, so format integer-valued numbers explicitly.
local function integer_string(value)
  return string.format("%.0f", value)
end

-- Estimated request count in the trailing window of length window_ms,
-- observed elapsed_ms into the current window.
local function estimate_count(previous_count, current_count, window_ms, elapsed_ms)
  local previous_weight = (window_ms - elapsed_ms) / window_ms
  return previous_count * previous_weight + current_count
end

-- Milliseconds until estimate_count(...) + cost <= limit, assuming no
-- further traffic. Returns 0 if the request already fits.
local function milliseconds_until_allowed(
  previous_count, current_count, window_ms, elapsed_ms, limit, cost
)
  local excess = estimate_count(
    previous_count, current_count, window_ms, elapsed_ms) + cost - limit
  if excess <= 0 then
    return 0
  end

  -- During the current window the previous window's contribution decays
  -- linearly, losing previous_count / window_ms per millisecond.
  if previous_count > 0 then
    local wait_within_window_ms = math.ceil(excess * window_ms / previous_count)
    if wait_within_window_ms <= window_ms - elapsed_ms then
      return wait_within_window_ms
    end
  end

  -- Not enough time left in this window. After the boundary the current
  -- count becomes the previous count and starts decaying the same way.
  local wait_to_boundary_ms = window_ms - elapsed_ms
  local excess_at_boundary = current_count + cost - limit
  if excess_at_boundary <= 0 or current_count <= 0 then
    return wait_to_boundary_ms
  end

  local wait_after_boundary_ms =
    math.ceil(excess_at_boundary * window_ms / current_count)
  return wait_to_boundary_ms + wait_after_boundary_ms
end

local check_count = tonumber(ARGV[1])
if not check_count or check_count < 1 or check_count ~= #KEYS then
  return redis.error_reply("ERR check count does not match KEYS")
end

-- One clock for the whole batch, read from Redis itself.
local time_reply = redis.call("TIME")
local now_ms = tonumber(time_reply[1]) * 1000
  + math.floor(tonumber(time_reply[2]) / 1000)

local checks = {}
local all_allowed = true

-- First pass: normalize window state and evaluate every check without
-- writing anything. Any validation or type error aborts here, cleanly.
for index = 1, check_count do
  local arg = FIRST_CHECK_ARG + (index - 1) * ARGS_PER_CHECK
  local limit         = tonumber(ARGV[arg])
  local window_ms     = tonumber(ARGV[arg + 1])
  local cost          = tonumber(ARGV[arg + 2])
  local record_denied = ARGV[arg + 3] == "1"

  if not limit or not window_ms or not cost
      or limit < 1 or window_ms < 1 or cost < 1 then
    return redis.error_reply("ERR invalid check parameters")
  end

  local hash_key        = KEYS[index]
  local window_start_ms = math.floor(now_ms / window_ms) * window_ms
  local elapsed_ms      = now_ms - window_start_ms

  local stored = redis.call("HMGET", hash_key,
    FIELD_WINDOW_START, FIELD_PREVIOUS, FIELD_CURRENT)

  local stored_window_start_ms = stored[1] and tonumber(stored[1]) or nil
  local previous_count = stored[2] and tonumber(stored[2]) or 0
  local current_count  = stored[3] and tonumber(stored[3]) or 0

  if stored_window_start_ms == nil then
    previous_count, current_count = 0, 0
  elseif stored_window_start_ms ~= window_start_ms then
    if stored_window_start_ms + window_ms == window_start_ms then
      previous_count = current_count      -- advance exactly one window
    else
      previous_count = 0                  -- gap of >= 2 windows: start fresh
    end
    current_count = 0
  end

  local estimated = estimate_count(previous_count, current_count, window_ms, elapsed_ms)
  local allowed = estimated + cost <= limit
  if not allowed then
    all_allowed = false
  end

  checks[index] = {
    hash_key        = hash_key,
    window_start_ms = window_start_ms,
    elapsed_ms      = elapsed_ms,
    window_ms       = window_ms,
    limit           = limit,
    cost            = cost,
    record_denied   = record_denied,
    previous_count  = previous_count,
    current_count   = current_count,
    allowed         = allowed,
  }
end

-- Second pass: update counters and build the reply.
--   all checks passed -> every check consumes its cost
--   batch denied      -> passing checks consume nothing; a failing check
--                        with record_denied = true records its denied hit
local results = {}
for index = 1, check_count do
  local check = checks[index]
  local updated_current_count = check.current_count

  if all_allowed then
    updated_current_count = updated_current_count + check.cost
  elseif (not check.allowed) and check.record_denied then
    updated_current_count = updated_current_count + check.cost
  end

  redis.call("HSET", check.hash_key,
    FIELD_WINDOW_START, integer_string(check.window_start_ms),
    FIELD_PREVIOUS,     integer_string(check.previous_count),
    FIELD_CURRENT,      integer_string(updated_current_count))
  redis.call("PEXPIRE", check.hash_key,
    integer_string(2 * check.window_ms + 1000))

  local used = estimate_count(
    check.previous_count, updated_current_count, check.window_ms, check.elapsed_ms)
  local remaining = math.floor(check.limit - used)
  if remaining < 0 then
    remaining = 0
  end

  local retry_after_ms = 0
  if not check.allowed then
    retry_after_ms = milliseconds_until_allowed(
      check.previous_count, updated_current_count,
      check.window_ms, check.elapsed_ms, check.limit, check.cost)
  end

  results[index] = {
    check.allowed and 1 or 0,
    check.limit,
    remaining,
    check.window_ms - check.elapsed_ms,   -- reset_ms
    retry_after_ms,
  }
end

return results
