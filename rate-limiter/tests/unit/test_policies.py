from __future__ import annotations

import pytest

from app.core.policies import (
    PolicyValidationError,
    build_snapshot,
    compile_policy,
    envoy_matches,
    http_matches,
)

pytestmark = pytest.mark.unit


def raw_policy(**overrides):
    policy = {
        "id": "apikey.requests",
        "identity": "api_key",
        "match": {"domain": "api", "route": "POST /v1/*"},
        "limit": 100,
        "window_seconds": 60,
    }
    policy.update(overrides)
    return policy


def test_compile_defaults():
    policy = compile_policy(raw_policy())
    assert policy.id == "apikey.requests"
    assert policy.enabled is True
    assert policy.algorithm == "sliding_window_counter"
    assert policy.window_ms == 60_000
    assert policy.window_seconds == 60
    assert policy.cost_default == 1
    assert policy.fail_mode == "open"
    assert policy.count_denied is False


@pytest.mark.parametrize(
    "overrides",
    [
        {"id": ""},
        {"id": "bad id with spaces"},
        {"identity": "user"},
        {"algorithm": "token_bucket"},
        {"limit": 0},
        {"limit": True},
        {"window_seconds": 0},
        {"window_seconds": 86401},
        {"cost_default": 0},
        {"cost_default": 101},
        {"subwindows": 2},
        {"fail_mode": "maybe"},
        {"count_denied": "yes"},
        {"enabled": 1},
        {"mask": {"v4": 24}},  # mask only valid for identity ip
        {"unknown_field": True},
        {"match": {"route": "POST"}},
        {"match": {"domain": ""}},
        {"match": {"tier": []}},
        {"match": {"descriptor": {}}},
        {"match": {"unknown": "x"}},
    ],
)
def test_compile_rejects_invalid_policies(overrides):
    with pytest.raises(PolicyValidationError):
        compile_policy(raw_policy(**overrides))


def test_mask_validation():
    policy = compile_policy(raw_policy(identity="ip", mask={"v4": 24, "v6": 64}))
    assert policy.mask.v4 == 24 and policy.mask.v6 == 64
    for bad_mask in ({"v4": 33}, {"v6": 129}, {"v4": -1}, {"v4": "24"}, {}, {"other": 1}):
        with pytest.raises(PolicyValidationError):
            compile_policy(raw_policy(identity="ip", mask=bad_mask))


def test_build_snapshot_rejects_duplicate_ids():
    with pytest.raises(PolicyValidationError):
        build_snapshot([raw_policy(), raw_policy()])


def test_http_matching():
    snapshot = build_snapshot(
        [
            raw_policy(id="all", match={}),
            raw_policy(id="writes", match={"domain": "api", "route": "POST /v1/*"}),
            raw_policy(
                id="search",
                match={"domain": "api", "route": "POST /v1/search", "tier": ["pro"]},
            ),
            raw_policy(id="disabled", enabled=False, match={}),
        ]
    )
    matched = {p.id for p in snapshot.match_http("api", "POST /v1/search", tier="pro")}
    assert matched == {"all", "writes", "search"}
    assert {p.id for p in snapshot.match_http("api", "GET /v1/search")} == {"all"}
    assert {p.id for p in snapshot.match_http("api", "POST /v1/search", tier="free")} == {
        "all",
        "writes",
    }


def test_envoy_matching_by_domain_and_descriptor():
    policy = compile_policy(
        raw_policy(
            id="apikey.read",
            match={"domain": "api", "descriptor": {"generic_key": "api.read"}},
        )
    )
    assert envoy_matches(
        policy, "api", {"generic_key": "api.read", "x-api-key": "k"}
    )
    assert not envoy_matches(policy, "other", {"generic_key": "api.read"})
    assert not envoy_matches(policy, "api", {"generic_key": "other"})


def test_snapshot_match_envoy_returns_enabled_policies_only():
    snapshot = build_snapshot(
        [
            raw_policy(
                id="a",
                match={"domain": "api", "descriptor": {"generic_key": "api.read"}},
            ),
            raw_policy(
                id="b",
                enabled=False,
                match={"domain": "api", "descriptor": {"generic_key": "api.read"}},
            ),
            raw_policy(
                id="c",
                identity="ip",
                match={"domain": "api", "descriptor": {"generic_key": "api.read"}},
            ),
        ]
    )
    matched = snapshot.match_envoy("api", {"generic_key": "api.read"})
    assert {p.id for p in matched} == {"a", "c"}


def test_http_matches_does_not_match_descriptor_only_policy():
    policy = compile_policy(
        raw_policy(match={"domain": "api", "descriptor": {"generic_key": "api.read"}})
    )
    assert not http_matches(policy, "api", "POST /v1/search")


def test_envoy_does_not_match_http_route_only_policy():
    policy = compile_policy(raw_policy(match={"domain": "api", "route": "POST /v1/*"}))
    assert not envoy_matches(policy, "api", {"generic_key": "api.read"})
