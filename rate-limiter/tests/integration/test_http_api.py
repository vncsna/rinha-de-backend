from __future__ import annotations

from pathlib import Path

import pytest

from app.adapters.http import create_app
from app.core.identity import hash_api_key
from app.settings import Settings
from tests.conftest import REDIS_URL, http_client_for_app, write_policy_file

pytestmark = pytest.mark.integration


def make_settings(policy_path: Path, **overrides) -> Settings:
    values = {
        "redis_url": REDIS_URL,
        "policy_file": str(policy_path),
        "grpc_port": None,
        "redis_timeout_ms": 200,
    }
    values.update(overrides)
    return Settings(**values)


async def test_allow_then_deny_and_never_echo_keys(tmp_path, redis_client):
    policy_path = write_policy_file(
        tmp_path / "policies.json",
        [
            {
                "id": "apikey.requests",
                "identity": "api_key",
                "match": {"domain": "api", "route": "POST /v1/*"},
                "limit": 2,
                "window_seconds": 60,
            }
        ],
    )
    app = create_app(make_settings(policy_path))
    async with http_client_for_app(app) as client:
        raw_key = "sk_live_super_secret"
        first = await client.post(
            "/v1/check", json={"checks": [{"policy": "apikey.requests", "key": raw_key}]}
        )
        assert first.status_code == 200
        body = first.json()
        assert body["allowed"] is True
        result = body["results"][0]
        assert result["policy"] == "apikey.requests"
        assert result["limit"] == 2
        assert result["remaining"] == 1
        assert 0 < result["reset_ms"] <= 60_000
        assert result["retry_after_ms"] == 0
        assert raw_key not in first.text

        second = await client.post(
            "/v1/check", json={"checks": [{"policy": "apikey.requests", "key": raw_key}]}
        )
        assert second.json()["allowed"] is True
        assert second.json()["results"][0]["remaining"] == 0

        third = await client.post(
            "/v1/check", json={"checks": [{"policy": "apikey.requests", "key": raw_key}]}
        )
        assert third.status_code == 200  # evaluation succeeded, check denied
        assert third.json()["allowed"] is False
        denied = third.json()["results"][0]
        assert denied["allowed"] is False
        assert denied["remaining"] == 0
        assert denied["retry_after_ms"] > 0
        assert raw_key not in third.text


async def test_batch_all_or_nothing_and_counter_inspection(tmp_path, redis_client):
    policy_path = write_policy_file(
        tmp_path / "policies.json",
        [
            {
                "id": "apikey.requests",
                "identity": "api_key",
                "match": {"domain": "api", "route": "POST /v1/*"},
                "limit": 100,
                "window_seconds": 60,
            },
            {
                "id": "ip.requests",
                "identity": "ip",
                "match": {"domain": "api", "route": "POST /v1/*"},
                "limit": 1,
                "window_seconds": 60,
                "mask": {"v4": 24},
            },
        ],
    )
    app = create_app(make_settings(policy_path))
    raw_key = "sk_live_batch_key"
    api_check = {"policy": "apikey.requests", "key": raw_key}
    ip_check = {"policy": "ip.requests", "key": "203.0.113.9"}

    async with http_client_for_app(app) as client:
        first = await client.post("/v1/check", json={"checks": [api_check, ip_check]})
        assert first.json()["allowed"] is True
        assert [r["allowed"] for r in first.json()["results"]] == [True, True]

        second = await client.post("/v1/check", json={"checks": [api_check, ip_check]})
        body = second.json()
        assert body["allowed"] is False
        assert [r["allowed"] for r in body["results"]] == [True, False]
        assert body["results"][1]["retry_after_ms"] > 0

        api_key_name = (
            "rl:apikey.requests:sliding_window_counter:" + hash_api_key(raw_key)
        )
        assert await redis_client.hget(api_key_name, "curr") == "1"
        ip_key_name = "rl:ip.requests:sliding_window_counter:ip:203.0.113.0/24"
        assert await redis_client.hget(ip_key_name, "curr") == "1"

        third = await client.post("/v1/check", json={"checks": [api_check]})
        assert third.json()["allowed"] is True
        assert third.json()["results"][0]["remaining"] == 98


async def test_validation_and_error_responses(tmp_path, redis_client):
    policy_path = write_policy_file(
        tmp_path / "policies.json",
        [
            {
                "id": "apikey.requests",
                "identity": "api_key",
                "match": {},
                "limit": 10,
                "window_seconds": 60,
            },
            {
                "id": "ip.requests",
                "identity": "ip",
                "match": {},
                "limit": 10,
                "window_seconds": 60,
            },
            {
                "id": "disabled.policy",
                "enabled": False,
                "identity": "api_key",
                "match": {},
                "limit": 10,
                "window_seconds": 60,
            },
        ],
    )
    app = create_app(make_settings(policy_path))
    async with http_client_for_app(app) as client:
        empty = await client.post("/v1/check", json={"checks": []})
        assert empty.status_code == 400

        unknown = await client.post(
            "/v1/check", json={"checks": [{"policy": "nope", "key": "k"}]}
        )
        assert unknown.status_code == 404

        bad_ip = await client.post(
            "/v1/check", json={"checks": [{"policy": "ip.requests", "key": "not-an-ip"}]}
        )
        assert bad_ip.status_code == 400

        duplicate = await client.post(
            "/v1/check",
            json={
                "checks": [
                    {"policy": "apikey.requests", "key": "k"},
                    {"policy": "apikey.requests", "key": "k"},
                ]
            },
        )
        assert duplicate.status_code == 400

        extra_field = await client.post(
            "/v1/check",
            json={"checks": [{"policy": "apikey.requests", "key": "k", "other": 1}]},
        )
        assert extra_field.status_code == 400

        too_many = await client.post(
            "/v1/check",
            json={
                "checks": [
                    {"policy": "apikey.requests", "key": f"secret-key-{i}"}
                    for i in range(17)
                ]
            },
        )
        assert too_many.status_code == 400
        assert "secret-key-0" not in too_many.text

        disabled = await client.post(
            "/v1/check",
            json={"checks": [{"policy": "disabled.policy", "key": "some-key"}]},
        )
        assert disabled.status_code == 200
        assert disabled.json()["allowed"] is True
        assert disabled.json()["results"][0]["limit"] == 10
        assert await redis_client.keys("rl:*") == []


async def test_fail_modes_when_redis_is_down(tmp_path):
    policy_path = write_policy_file(
        tmp_path / "policies.json",
        [
            {
                "id": "open.policy",
                "identity": "api_key",
                "match": {},
                "limit": 10,
                "window_seconds": 30,
                "fail_mode": "open",
            },
            {
                "id": "closed.policy",
                "identity": "api_key",
                "match": {},
                "limit": 10,
                "window_seconds": 30,
                "fail_mode": "closed",
            },
        ],
    )
    settings = make_settings(
        policy_path, redis_url="redis://127.0.0.1:1/0", redis_timeout_ms=50
    )
    app = create_app(settings)
    async with http_client_for_app(app) as client:
        open_response = await client.post(
            "/v1/check",
            json={"checks": [{"policy": "open.policy", "key": "key"}]},
        )
        assert open_response.status_code == 200
        open_result = open_response.json()["results"][0]
        assert open_result["allowed"] is True
        assert open_result["remaining"] == 10
        assert open_result["retry_after_ms"] == 0

        closed_response = await client.post(
            "/v1/check",
            json={"checks": [{"policy": "closed.policy", "key": "key"}]},
        )
        assert closed_response.status_code == 200
        assert closed_response.json()["allowed"] is False
        closed_result = closed_response.json()["results"][0]
        assert closed_result["allowed"] is False
        assert closed_result["reset_ms"] == 30_000
        assert closed_result["retry_after_ms"] == 30_000

        ready = await client.get("/readyz")
        assert ready.status_code == 200
        assert ready.json()["ready"] is True
        assert ready.json()["redis"] == "unavailable"

        health = await client.get("/healthz")
        assert health.status_code == 200
        assert health.json() == {"status": "ok"}
