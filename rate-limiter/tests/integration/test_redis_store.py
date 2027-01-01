from __future__ import annotations

import asyncio

import pytest

from app.core.store.base import ActiveCheck, StoreError, StoreTimeout, StoreUnavailable
from app.core.store.redis import RedisRateStore
from tests.conftest import REDIS_URL

pytestmark = pytest.mark.integration

WINDOW_MS = 60_000
KEY = "rl:ip.requests:sliding_window_counter:ip:203.0.113.7"


def active(key=KEY, limit=60, window_ms=WINDOW_MS, cost=1, record_denied=False):
    return ActiveCheck(key, limit, window_ms, cost, record_denied)


@pytest.fixture
async def store():
    store = RedisRateStore(REDIS_URL, timeout_ms=500)
    yield store
    await store.close()


async def test_single_check_writes_hash_and_ttl(store, redis_client):
    outcomes = await store.evaluate_batch([active(limit=60)])
    assert len(outcomes) == 1
    outcome = outcomes[0]
    assert outcome.allowed is True
    assert outcome.limit == 60
    assert outcome.remaining == 59
    assert 0 < outcome.reset_ms <= WINDOW_MS
    assert outcome.retry_after_ms == 0

    hash_state = await redis_client.hgetall(KEY)
    assert hash_state["prev"] == "0"
    assert hash_state["curr"] == "1"
    assert hash_state["ws"].isdigit()
    ttl = await redis_client.pttl(KEY)
    assert 0 < ttl <= 2 * WINDOW_MS + 1000


async def test_concurrent_burst_never_over_admits(store, redis_client):
    limit = 50
    results = await asyncio.gather(
        *[store.evaluate_batch([active(limit=limit)]) for _ in range(200)]
    )
    allowed = sum(1 for batch in results for outcome in batch if outcome.allowed)
    assert allowed == limit
    assert await redis_client.hget(KEY, "curr") == str(limit)


async def test_batch_all_or_nothing(store, redis_client):
    failing_key = "rl:ip.requests:sliding_window_counter:ip:198.51.100.0/24"
    passing_key = "rl:apikey.requests:sliding_window_counter:apikey:abc"

    # Read the current window start from Redis so the seeded state is current.
    seconds, micros = await redis_client.time()
    now_ms = int(seconds) * 1000 + int(micros) // 1000
    ws = (now_ms // WINDOW_MS) * WINDOW_MS
    await redis_client.hset(
        failing_key, mapping={"ws": str(ws), "prev": "0", "curr": "10"}
    )

    outcomes = await store.evaluate_batch(
        [
            active(key=failing_key, limit=10),
            active(key=passing_key, limit=10),
        ]
    )
    assert [outcome.allowed for outcome in outcomes] == [False, True]
    assert await redis_client.hget(failing_key, "curr") == "10"
    assert await redis_client.hget(passing_key, "curr") == "0"

    # When all pass, all counters are consumed.
    await redis_client.delete(failing_key, passing_key)
    outcomes = await store.evaluate_batch(
        [
            active(key=failing_key, limit=10),
            active(key=passing_key, limit=10),
        ]
    )
    assert [outcome.allowed for outcome in outcomes] == [True, True]
    assert await redis_client.hget(failing_key, "curr") == "1"
    assert await redis_client.hget(passing_key, "curr") == "1"


async def test_record_denied_counts_failed_attempt(store, redis_client):
    key = "rl:ip.requests:sliding_window_counter:ip:192.0.2.0/24"
    seconds, micros = await redis_client.time()
    now_ms = int(seconds) * 1000 + int(micros) // 1000
    ws = (now_ms // WINDOW_MS) * WINDOW_MS
    await redis_client.hset(key, mapping={"ws": str(ws), "prev": "0", "curr": "10"})

    outcome = (
        await store.evaluate_batch(
            [active(key=key, limit=10, record_denied=False)]
        )
    )[0]
    assert outcome.allowed is False
    assert await redis_client.hget(key, "curr") == "10"
    assert outcome.retry_after_ms > 0

    outcome = (
        await store.evaluate_batch([active(key=key, limit=10, record_denied=True)])
    )[0]
    assert outcome.allowed is False
    assert await redis_client.hget(key, "curr") == "11"


async def test_window_rollover_shifts_current_to_previous(store, redis_client):
    key = "rl:ip.requests:sliding_window_counter:ip:10.0.0.0/24"
    window_ms = 200
    for _ in range(3):
        await store.evaluate_batch([active(key=key, limit=2, window_ms=window_ms)])

    seconds, micros = await redis_client.time()
    now_ms = int(seconds) * 1000 + int(micros) // 1000
    ms_to_next_window = window_ms - (now_ms % window_ms)
    await asyncio.sleep((ms_to_next_window + 15) / 1000)
    await store.evaluate_batch([active(key=key, limit=2, window_ms=window_ms)])

    state = await redis_client.hgetall(key)
    assert state["prev"] == "2"
    assert state["curr"] in {"0", "1"}


async def test_key_expires_by_ttl(store, redis_client):
    key = "rl:ip.requests:sliding_window_counter:ip:10.1.0.0/24"
    window_ms = 200
    await store.evaluate_batch([active(key=key, limit=2, window_ms=window_ms)])
    assert await redis_client.exists(key) == 1
    await asyncio.sleep(1.7)  # TTL is 2 * 200ms + 1000ms = 1400ms
    assert await redis_client.exists(key) == 0
    outcome = (
        await store.evaluate_batch([active(key=key, limit=2, window_ms=window_ms)])
    )[0]
    assert outcome.allowed is True
    assert outcome.remaining == 1


async def test_noscript_fallback(store, redis_client):
    await redis_client.execute_command("SCRIPT", "FLUSH")
    outcome = (await store.evaluate_batch([active(limit=10)]))[0]
    assert outcome.allowed is True


async def test_wrong_type_key_raises_store_error(store, redis_client):
    await redis_client.set(KEY, "not-a-hash")
    with pytest.raises(StoreError):
        await store.evaluate_batch([active()])


async def test_unreachable_redis_raises_store_unavailable():
    bad_store = RedisRateStore("redis://127.0.0.1:1/0", timeout_ms=50)
    try:
        with pytest.raises((StoreUnavailable, StoreTimeout)):
            await bad_store.evaluate_batch([active()])
    finally:
        await bad_store.close()
