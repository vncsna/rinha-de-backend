from __future__ import annotations

import json
import os
from contextlib import asynccontextmanager
from pathlib import Path

import asyncpg
import httpx
import pytest
import pytest_asyncio
import redis.asyncio as aioredis

from app.settings import PROJECT_ROOT

REDIS_URL = os.environ.get("REDIS_URL", "redis://127.0.0.1:6390/0")
DATABASE_URL = os.environ.get(
    "DATABASE_URL", "postgresql://ratelimiter:ratelimiter@127.0.0.1:5433/ratelimiter"
)
MIGRATION_PATH = PROJECT_ROOT / "migrations" / "001_rate_limit_policies.sql"
REQUIRE_SERVICES = os.environ.get("REQUIRE_SERVICES") == "1"


def _service_unavailable(message: str):
    if REQUIRE_SERVICES:
        pytest.fail(message)
    pytest.skip(message)


@pytest_asyncio.fixture
async def redis_client():
    client = aioredis.from_url(REDIS_URL, decode_responses=True)
    try:
        await client.ping()
    except Exception as exc:  # pragma: no cover - depends on environment
        await client.aclose()
        _service_unavailable(f"Redis unavailable at {REDIS_URL}: {exc}")
    await client.flushdb()
    try:
        yield client
    finally:
        await client.flushdb()
        await client.aclose()


@pytest_asyncio.fixture
async def pg_conn():
    try:
        connection = await asyncpg.connect(DATABASE_URL)
    except Exception as exc:  # pragma: no cover - depends on environment
        _service_unavailable(f"Postgres unavailable at {DATABASE_URL}: {exc}")
    migration_sql = MIGRATION_PATH.read_text()
    await connection.execute(migration_sql)
    await connection.execute(
        "TRUNCATE rate_limit_policies, policy_audit RESTART IDENTITY"
    )
    try:
        yield connection
    finally:
        await connection.execute(
            "TRUNCATE rate_limit_policies, policy_audit RESTART IDENTITY"
        )
        await connection.close()


@asynccontextmanager
async def http_client_for_app(app):
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://limiter.test"
        ) as client:
            yield client


def pytest_collection_modifyitems(config, items):
    # Every test without an explicit marker defaults to unit if it lives in tests/unit.
    for item in items:
        if "unit" not in item.keywords and "/tests/unit/" in str(item.fspath):
            item.add_marker(pytest.mark.unit)


def write_policy_file(path: Path, policies: list[dict]) -> Path:
    path.write_text(json.dumps({"policies": policies}))
    return path


def api_key_policy(
    policy_id: str = "apikey.requests", *, limit: int = 1000, window_seconds: int = 60, **extra
) -> dict:
    policy = {
        "id": policy_id,
        "enabled": True,
        "identity": "api_key",
        "match": {"domain": "api", "route": "POST /v1/*"},
        "algorithm": "sliding_window_counter",
        "limit": limit,
        "window_seconds": window_seconds,
        "fail_mode": "open",
    }
    policy.update(extra)
    return policy


def ip_policy(
    policy_id: str = "ip.requests", *, limit: int = 60, window_seconds: int = 60, **extra
) -> dict:
    policy = {
        "id": policy_id,
        "enabled": True,
        "identity": "ip",
        "match": {"domain": "api", "route": "POST /v1/*"},
        "algorithm": "sliding_window_counter",
        "limit": limit,
        "window_seconds": window_seconds,
        "mask": {"v4": 24, "v6": 64},
        "fail_mode": "open",
    }
    policy.update(extra)
    return policy


@pytest.fixture
def policies_file(tmp_path: Path) -> Path:
    return write_policy_file(tmp_path / "policies.json", [api_key_policy(), ip_policy()])


@pytest.fixture
def project_root() -> Path:
    return PROJECT_ROOT
