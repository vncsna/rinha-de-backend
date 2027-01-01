from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from app.adapters.http import create_app
from app.settings import Settings
from sdk import RateLimiterClient, rate_limit_middleware, request_checks
from tests.conftest import REDIS_URL, http_client_for_app, write_policy_file

pytestmark = pytest.mark.integration


def make_settings(policy_path: Path) -> Settings:
    return Settings(
        redis_url=REDIS_URL,
        policy_file=str(policy_path),
        grpc_port=None,
        redis_timeout_ms=200,
    )


async def test_middleware_enforces_api_key_and_ip_policies(tmp_path, redis_client):
    policy_path = write_policy_file(
        tmp_path / "policies.json",
        [
            {
                "id": "apikey.requests",
                "identity": "api_key",
                "match": {"domain": "api", "route": "POST /v1/*"},
                "limit": 2,
                "window_seconds": 60,
            },
            {
                "id": "ip.requests",
                "identity": "ip",
                "match": {"domain": "api", "route": "POST /v1/*"},
                "limit": 3,
                "window_seconds": 60,
                "mask": {"v4": 24},
            },
        ],
    )
    limiter_app = create_app(make_settings(policy_path))

    async with limiter_app.router.lifespan_context(limiter_app):
        limiter_transport = httpx.ASGITransport(app=limiter_app)
        sdk_client = RateLimiterClient("http://limiter", transport=limiter_transport)

        demo = FastAPI()

        @demo.get("/hello")
        async def hello():
            return {"hello": "world"}

        demo.middleware("http")(
            rate_limit_middleware(
                sdk_client,
                request_checks(
                    api_key_policy="apikey.requests", ip_policy="ip.requests"
                ),
            )
        )

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=demo), base_url="http://demo"
        ) as demo_client:
            first = await demo_client.get("/hello", headers={"x-api-key": "key-a"})
            assert first.status_code == 200
            assert first.headers["ratelimit-limit"] == "2"
            assert first.headers["ratelimit-remaining"] == "1"
            assert int(first.headers["ratelimit-reset"]) > 0
            assert "apikey.requests" in first.headers["ratelimit-policy"]

            second = await demo_client.get("/hello", headers={"x-api-key": "key-a"})
            assert second.status_code == 200
            assert second.headers["ratelimit-remaining"] == "0"

            third = await demo_client.get("/hello", headers={"x-api-key": "key-a"})
            assert third.status_code == 429
            assert int(third.headers["retry-after"]) >= 1
            assert third.headers["ratelimit-remaining"] == "0"
            assert "key-a" not in third.text

            # A different API key still fits the IP budget (2 of 3 used).
            other = await demo_client.get("/hello", headers={"x-api-key": "key-b"})
            assert other.status_code == 200

            # Keyless request only runs the IP policy, which is now exhausted.
            keyless = await demo_client.get("/hello")
            assert keyless.status_code == 429
            assert "ip.requests" in keyless.headers["ratelimit-policy"]

        await sdk_client.close()


async def test_middleware_fail_modes_when_limiter_is_unreachable():
    demo = FastAPI()

    @demo.get("/ping")
    async def ping():
        return {"ok": True}

    unreachable = RateLimiterClient("http://127.0.0.1:1", timeout=0.05)
    demo.middleware("http")(
        rate_limit_middleware(
            unreachable,
            request_checks(api_key_policy="apikey.requests"),
            fail_mode="open",
        )
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=demo), base_url="http://demo"
    ) as client:
        response = await client.get("/ping", headers={"x-api-key": "k"})
        assert response.status_code == 200
    await unreachable.close()

    demo_closed = FastAPI()

    @demo_closed.get("/ping")
    async def ping_closed():
        return {"ok": True}

    unreachable_closed = RateLimiterClient("http://127.0.0.1:1", timeout=0.05)
    demo_closed.middleware("http")(
        rate_limit_middleware(
            unreachable_closed,
            request_checks(api_key_policy="apikey.requests"),
            fail_mode="closed",
        )
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=demo_closed), base_url="http://demo"
    ) as client:
        response = await client.get("/ping", headers={"x-api-key": "k"})
        assert response.status_code == 429
        assert response.headers["retry-after"] == "1"
    await unreachable_closed.close()
