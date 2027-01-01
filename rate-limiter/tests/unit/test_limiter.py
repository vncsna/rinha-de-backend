from __future__ import annotations

import pytest

from app.core.identity import hash_api_key
from app.core.limiter import InvalidCheckError, RateLimiter, UnknownPolicyError
from app.core.models import CheckInput
from app.core.store.base import StoreOutcome, StoreUnavailable
from tests.support import FakeStore, StaticProvider

pytestmark = pytest.mark.unit

POLICIES = [
    {
        "id": "apikey.requests",
        "identity": "api_key",
        "match": {"domain": "api", "route": "POST /v1/*"},
        "limit": 10,
        "window_seconds": 60,
    },
    {
        "id": "ip.requests",
        "identity": "ip",
        "match": {"domain": "api", "route": "POST /v1/*"},
        "limit": 5,
        "window_seconds": 60,
        "mask": {"v4": 24, "v6": 64},
    },
    {
        "id": "ip.strict",
        "identity": "ip",
        "match": {"domain": "api"},
        "limit": 3,
        "window_seconds": 30,
        "cost_default": 2,
        "count_denied": True,
        "fail_mode": "closed",
    },
    {
        "id": "disabled.policy",
        "enabled": False,
        "identity": "api_key",
        "match": {"domain": "api"},
        "limit": 100,
        "window_seconds": 60,
    },
]


def make_limiter(store=None):
    store = store or FakeStore()
    provider = StaticProvider.from_policies(POLICIES)
    return RateLimiter(provider, store), store


async def test_allow_single_check_passes_resolved_fields_to_store():
    limiter, store = make_limiter()
    result = await limiter.evaluate(
        [CheckInput(policy="ip.requests", key="203.0.113.7")]
    )
    assert result.allowed is True
    assert len(result.results) == 1
    check = store.calls[0][0]
    assert check.key == "rl:ip.requests:sliding_window_counter:ip:203.0.113.0/24"
    assert check.limit == 5
    assert check.window_ms == 60_000
    assert check.cost == 1
    assert check.record_denied is False


async def test_api_key_is_hashed_before_store():
    limiter, store = make_limiter()
    raw_key = "sk_live_secret_value"
    await limiter.evaluate([CheckInput(policy="apikey.requests", key=raw_key)])
    key = store.calls[0][0].key
    assert raw_key not in key
    assert key.endswith(hash_api_key(raw_key))
    assert ":apikey:" in key


async def test_cost_default_count_denied_and_override():
    limiter, store = make_limiter()
    await limiter.evaluate(
        [
            CheckInput(policy="ip.strict", key="198.51.100.9"),
            CheckInput(policy="apikey.requests", key="k", cost=4),
        ]
    )
    ip_check, api_check = store.calls[0]
    assert ip_check.cost == 2
    assert ip_check.record_denied is True
    assert api_check.cost == 4


async def test_unknown_policy_raises_unless_skipping():
    limiter, store = make_limiter()
    with pytest.raises(UnknownPolicyError):
        await limiter.evaluate([CheckInput(policy="nope", key="x")])

    result = await limiter.evaluate(
        [CheckInput(policy="nope", key="x")], skip_unresolved=True
    )
    assert result.allowed is True
    assert result.results[0].limit == 0
    assert store.calls == []


async def test_disabled_policy_allows_without_store_call():
    limiter, store = make_limiter()
    result = await limiter.evaluate(
        [CheckInput(policy="disabled.policy", key="some-key")]
    )
    assert result.allowed is True
    assert result.results[0].allowed is True
    assert result.results[0].limit == 100
    assert result.results[0].remaining == 100
    assert store.calls == []


async def test_invalid_inputs_raise():
    limiter, _ = make_limiter()
    with pytest.raises(InvalidCheckError):
        await limiter.evaluate(
            [CheckInput(policy="apikey.requests", key="x", cost=0)]
        )
    with pytest.raises(InvalidCheckError):
        await limiter.evaluate([CheckInput(policy="ip.requests", key="not-an-ip")])
    with pytest.raises(InvalidCheckError):
        await limiter.evaluate(
            [
                CheckInput(policy="ip.requests", key="203.0.113.7"),
                CheckInput(policy="ip.requests", key="203.0.113.99"),
            ]
        )


async def test_batch_is_denied_if_any_outcome_denied():
    store = FakeStore(
        outcomes=[
            StoreOutcome(True, 10, 5, 30_000, 0),
            StoreOutcome(False, 5, 0, 30_000, 1_200),
        ]
    )
    limiter, _ = make_limiter(store)
    result = await limiter.evaluate(
        [
            CheckInput(policy="apikey.requests", key="a"),
            CheckInput(policy="ip.requests", key="203.0.113.7"),
        ]
    )
    assert result.allowed is False
    assert [r.allowed for r in result.results] == [True, False]
    assert result.results[1].retry_after_ms == 1200


async def test_store_failure_applies_per_policy_fail_mode():
    # ip.requests defaults to fail_mode open; ip.strict is fail_mode closed.
    store = FakeStore(error=StoreUnavailable("down"))
    limiter, _ = make_limiter(store)
    open_result = await limiter.evaluate([CheckInput(policy="ip.requests", key="203.0.113.7")])
    assert open_result.allowed is True
    assert open_result.results[0].remaining == 5

    closed_result = await limiter.evaluate(
        [CheckInput(policy="ip.strict", key="203.0.113.7")]
    )
    assert closed_result.allowed is False
    assert closed_result.results[0].retry_after_ms == 30_000
    assert closed_result.results[0].remaining == 0
