from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import time

import httpx
import pytest

from app.core.identity import hash_api_key

pytestmark = pytest.mark.envoy

ENVOY_URL = os.environ.get("ENVOY_URL", "http://127.0.0.1:10000")
ENVOY_FAIL_CLOSED_URL = os.environ.get("ENVOY_FAIL_CLOSED_URL", "http://127.0.0.1:10001")
LIMITER_URL = os.environ.get("LIMITER_URL", "http://127.0.0.1:8000")
COMPOSE_PROJECT = os.environ.get("COMPOSE_PROJECT", "ratelimiter-envoy")


async def _wait_http(url: str, accepted: tuple[int, ...], timeout: float = 20.0) -> bool:
    deadline = asyncio.get_running_loop().time() + timeout
    async with httpx.AsyncClient(timeout=1.0) as client:
        while asyncio.get_running_loop().time() < deadline:
            try:
                response = await client.get(url)
                if response.status_code in accepted:
                    return True
            except httpx.HTTPError:
                pass
            await asyncio.sleep(0.2)
    return False


@pytest.fixture(scope="module", autouse=True)
def envoy_stack_ready():
    deadline = time.monotonic() + 30.0
    with httpx.Client(timeout=1.0) as client:
        while time.monotonic() < deadline:
            try:
                if client.get(ENVOY_URL + "/hello").status_code in (200, 429):
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.2)
    pytest.fail(f"Envoy stack is not reachable at {ENVOY_URL} (run scripts/verify.sh envoy)")


async def test_api_key_descriptor_limit_headers_and_keys(redis_client):
    instances: set[str] = set()
    async with httpx.AsyncClient(base_url=ENVOY_URL, timeout=5.0) as client:
        raw_key = "envoy-key-alpha"
        first = await client.get("/hello", headers={"x-api-key": raw_key})
        assert first.status_code == 200
        assert first.json()["api_key_present"] is True
        instances.add(first.json()["instance"])
        assert "5" in first.headers["x-ratelimit-limit"]
        assert "apikey.read" in first.headers["x-ratelimit-limit"]
        assert first.headers["x-ratelimit-remaining"] == "4"
        # Reset is whole seconds remaining in the 60 s window; it can
        # legitimately be 0 when the window rolls over within the second.
        assert 0 <= int(first.headers["x-ratelimit-reset"]) <= 60

        for _ in range(4):
            allowed = await client.get("/hello", headers={"x-api-key": raw_key})
            assert allowed.status_code == 200, allowed.text
            instances.add(allowed.json()["instance"])

        denied = await client.get("/hello", headers={"x-api-key": raw_key})
        assert denied.status_code == 429
        assert denied.headers["x-envoy-ratelimited"] == "true"
        assert denied.headers["x-ratelimit-remaining"] == "0"
        assert int(denied.headers["retry-after"]) >= 1

    # Envoy edge round-robins across both sidecar/api instances, and both
    # sidecars share the same Redis counter for this API key.
    assert instances == {"api1", "api2"}

    expected_api_key = (
        "rl:apikey.read:sliding_window_counter:" + hash_api_key(raw_key)
    )
    assert await redis_client.hget(expected_api_key, "curr") == "5"
    ip_keys = [
        key
        for key in await redis_client.keys("rl:ip.read:sliding_window_counter:ip:*")
    ]
    assert len(ip_keys) == 1
    assert ip_keys[0].endswith("/24")

    # HTTP route-only policies (apikey.requests/ip.requests) must not be
    # evaluated by the Envoy adapter.
    assert await redis_client.keys("rl:apikey.requests:*") == []
    assert await redis_client.keys("rl:ip.requests:*") == []


async def test_keyless_request_is_ip_limited(redis_client):
    instances: set[str] = set()
    async with httpx.AsyncClient(base_url=ENVOY_URL, timeout=5.0) as client:
        for _ in range(10):
            allowed = await client.get("/hello")
            assert allowed.status_code == 200
            instances.add(allowed.json()["instance"])

        denied = await client.get("/hello")
        assert denied.status_code == 429
        assert "ip.read" in denied.headers["x-ratelimit-limit"]
        assert int(denied.headers["retry-after"]) >= 1

    assert instances == {"api1", "api2"}

    assert await redis_client.keys("rl:apikey.read:*") == []
    ip_keys = await redis_client.keys("rl:ip.read:sliding_window_counter:ip:*")
    assert len(ip_keys) == 1


async def test_counters_are_shared_between_http_and_envoy(redis_client):
    raw_key = "envoy-key-shared"
    async with httpx.AsyncClient(base_url=LIMITER_URL, timeout=5.0) as limiter:
        for expected_remaining in (4, 3, 2):
            response = await limiter.post(
                "/v1/check",
                json={"checks": [{"policy": "apikey.read", "key": raw_key}]},
            )
            assert response.status_code == 200
            body = response.json()
            assert body["allowed"] is True
            assert body["results"][0]["remaining"] == expected_remaining

    async with httpx.AsyncClient(base_url=ENVOY_URL, timeout=5.0) as envoy:
        assert (await envoy.get("/hello", headers={"x-api-key": raw_key})).status_code == 200
        assert (await envoy.get("/hello", headers={"x-api-key": raw_key})).status_code == 200
        assert (await envoy.get("/hello", headers={"x-api-key": raw_key})).status_code == 429


async def test_failure_modes_when_rls_service_is_stopped(redis_client):
    if shutil.which("docker") is None:
        pytest.skip("docker CLI not available for failure-mode test")

    def compose(*args: str) -> None:
        subprocess.run(
            ["docker", "compose", "-p", COMPOSE_PROJECT, *args],
            check=True,
            capture_output=True,
            text=True,
            timeout=60,
        )

    try:
        compose("stop", "service")

        async with httpx.AsyncClient(timeout=2.0) as client:
            # Port 10000 has failure_mode_deny=false -> request is allowed.
            deadline = asyncio.get_running_loop().time() + 10.0
            fail_open_status = None
            while asyncio.get_running_loop().time() < deadline:
                try:
                    response = await client.get(
                        ENVOY_URL + "/hello", headers={"x-api-key": "fail-open-key"}
                    )
                    if response.status_code == 200:
                        fail_open_status = response.status_code
                        break
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(0.2)
            assert fail_open_status == 200

            # Port 10001 has failure_mode_deny=true -> 500.
            deadline = asyncio.get_running_loop().time() + 10.0
            fail_closed_status = None
            while asyncio.get_running_loop().time() < deadline:
                try:
                    response = await client.get(
                        ENVOY_FAIL_CLOSED_URL + "/hello",
                        headers={"x-api-key": "fail-closed-key"},
                    )
                    if response.status_code == 500:
                        fail_closed_status = response.status_code
                        break
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(0.2)
            assert fail_closed_status == 500
    finally:
        compose("start", "service")
        assert await _wait_http(LIMITER_URL + "/healthz", accepted=(200,), timeout=30.0)
        # Give the Envoy gRPC channel a moment to reconnect.
        assert await _wait_http(ENVOY_URL + "/hello", accepted=(200, 429), timeout=10.0)
