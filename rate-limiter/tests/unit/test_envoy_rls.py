from __future__ import annotations

import grpc
import pytest

from app.adapters.envoy_rls import EnvoyRlsServicer
from app.adapters.proto import envoy_rls_pb2
from app.core.limiter import RateLimiter
from app.core.store.base import StoreOutcome
from tests.support import FakeStore, StaticProvider

pytestmark = pytest.mark.unit


class AbortError(Exception):
    def __init__(self, code, details):
        super().__init__(details)
        self.code = code
        self.details = details


class FakeContext:
    async def abort(self, code, details):
        raise AbortError(code, details)


def make_servicer(outcomes=None, policies=None):
    policies = policies or [
        {
            "id": "apikey.read",
            "identity": "api_key",
            "match": {"domain": "api", "descriptor": {"generic_key": "api.read"}},
            "limit": 5,
            "window_seconds": 60,
        },
        {
            "id": "ip.read",
            "identity": "ip",
            "match": {"domain": "api", "descriptor": {"generic_key": "api.read"}},
            "limit": 10,
            "window_seconds": 60,
            "mask": {"v4": 24, "v6": 64},
        },
    ]
    store = FakeStore(outcomes=outcomes)
    provider = StaticProvider.from_policies(policies)
    limiter = RateLimiter(provider, store)
    return EnvoyRlsServicer(limiter, provider), store


def descriptor(entries: dict[str, str], hits_addend: int | None = None):
    message = envoy_rls_pb2.RateLimitDescriptor(
        entries=[
            envoy_rls_pb2.RateLimitDescriptor.Entry(key=key, value=value)
            for key, value in entries.items()
        ]
    )
    if hits_addend is not None:
        message.hits_addend.value = hits_addend
    return message


def request(domain="api", *descriptors, hits_addend=0, quota_mode=0):
    return envoy_rls_pb2.RateLimitRequest(
        domain=domain,
        descriptors=list(descriptors),
        hits_addend=hits_addend,
        quota_mode=quota_mode,
    )


async def test_maps_descriptors_to_checks_and_ok_response():
    servicer, store = make_servicer(
        outcomes=[
            StoreOutcome(True, 5, 4, 30_000, 0),
            StoreOutcome(True, 10, 9, 30_000, 0),
        ]
    )
    response = await servicer.ShouldRateLimit(
        request(
            "api",
            descriptor({"generic_key": "api.read", "x-api-key": "sk_live_abc"}),
            descriptor({"generic_key": "api.read", "masked_remote_address": "203.0.113.0/24"}),
        ),
        FakeContext(),
    )

    assert response.overall_code == envoy_rls_pb2.RateLimitResponse.OK
    assert len(response.statuses) == 2
    assert [s.code for s in response.statuses] == [
        envoy_rls_pb2.RateLimitResponse.OK,
        envoy_rls_pb2.RateLimitResponse.OK,
    ]
    assert response.statuses[0].limit_remaining == 4
    assert response.statuses[0].current_limit.requests_per_unit == 5
    assert response.statuses[0].current_limit.name == "apikey.read"
    assert response.statuses[0].current_limit.unit_multiplier.value == 60
    assert response.statuses[0].duration_until_reset.seconds == 30
    assert response.quota_mode == envoy_rls_pb2.DEFAULT

    checks = store.calls[0]
    assert len(checks) == 2
    assert ":apikey:" in checks[0].key and "sk_live_abc" not in checks[0].key
    assert checks[1].key == "rl:ip.read:sliding_window_counter:ip:203.0.113.0/24"
    assert checks[0].limit == 5
    assert checks[1].limit == 10


async def test_over_limit_maps_to_overall_over_limit_and_retry_after():
    servicer, _ = make_servicer(
        outcomes=[
            StoreOutcome(True, 5, 2, 30_000, 0),
            StoreOutcome(False, 10, 0, 30_000, 1_200),
        ]
    )
    response = await servicer.ShouldRateLimit(
        request(
            "api",
            descriptor({"generic_key": "api.read", "x-api-key": "key"}),
            descriptor({"generic_key": "api.read", "remote_address": "203.0.113.9"}),
        ),
        FakeContext(),
    )
    assert response.overall_code == envoy_rls_pb2.RateLimitResponse.OVER_LIMIT
    assert response.statuses[1].code == envoy_rls_pb2.RateLimitResponse.OVER_LIMIT
    assert response.statuses[1].duration_until_reset.seconds == 1
    assert response.statuses[1].duration_until_reset.nanos == 200_000_000
    assert response.statuses[1].limit_remaining == 0
    headers = {h.key: h.value for h in response.response_headers_to_add}
    assert headers == {"retry-after": "2"}


async def test_missing_identity_entry_skips_that_policy_only():
    servicer, store = make_servicer(
        outcomes=[StoreOutcome(True, 10, 9, 30_000, 0)]
    )
    response = await servicer.ShouldRateLimit(
        request("api", descriptor({"generic_key": "api.read", "remote_address": "198.51.100.7"})),
        FakeContext(),
    )
    assert response.overall_code == envoy_rls_pb2.RateLimitResponse.OK
    checks = store.calls[0]
    assert len(checks) == 1
    assert checks[0].limit == 10
    # ip.read masks IPv4 to /24, so 198.51.100.7 becomes 198.51.100.0/24.
    assert checks[0].key.endswith("ip:198.51.100.0/24")


async def test_unknown_domain_returns_ok_without_store_call():
    servicer, store = make_servicer()
    response = await servicer.ShouldRateLimit(
        request("other", descriptor({"generic_key": "api.read", "x-api-key": "k"})),
        FakeContext(),
    )
    assert response.overall_code == envoy_rls_pb2.RateLimitResponse.OK
    assert len(response.statuses) == 1
    assert response.statuses[0].code == envoy_rls_pb2.RateLimitResponse.OK
    assert store.calls == []


async def test_hits_addend_maps_to_cost_and_descriptor_override():
    servicer, store = make_servicer()
    await servicer.ShouldRateLimit(
        request(
            "api",
            descriptor({"generic_key": "api.read", "x-api-key": "key"}),
            descriptor({"generic_key": "api.read", "x-api-key": "key2"}, hits_addend=3),
            hits_addend=2,
        ),
        FakeContext(),
    )
    checks = store.calls[0]
    assert [c.cost for c in checks] == [2, 3]


async def test_quota_mode_is_echoed_and_unsupported_modes_rejected():
    servicer, _ = make_servicer()
    response = await servicer.ShouldRateLimit(
        request(
            "api",
            descriptor({"generic_key": "api.read", "x-api-key": "k"}),
            quota_mode=envoy_rls_pb2.CHECK_AND_CONSUME,
        ),
        FakeContext(),
    )
    assert response.quota_mode == envoy_rls_pb2.CHECK_AND_CONSUME

    with pytest.raises(AbortError) as excinfo:
        await servicer.ShouldRateLimit(
            request(
                "api",
                descriptor({"generic_key": "api.read", "x-api-key": "k"}),
                quota_mode=envoy_rls_pb2.CHECK,
            ),
            FakeContext(),
        )
    assert excinfo.value.code == grpc.StatusCode.INVALID_ARGUMENT


async def test_invalid_identity_is_skipped_as_unlimited():
    servicer, store = make_servicer(
        outcomes=[StoreOutcome(True, 5, 4, 30_000, 0)]
    )
    response = await servicer.ShouldRateLimit(
        request("api", descriptor({"generic_key": "api.read", "x-api-key": "ok"})),
        FakeContext(),
    )
    assert response.overall_code == envoy_rls_pb2.RateLimitResponse.OK
    assert len(store.calls[0]) == 1
