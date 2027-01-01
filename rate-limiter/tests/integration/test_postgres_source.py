from __future__ import annotations

import json

import pytest

from app.adapters.http import create_app
from app.core.identity import hash_api_key
from app.policy_source.postgres import PostgresSnapshotProvider
from app.settings import Settings
from tests.conftest import DATABASE_URL, REDIS_URL, http_client_for_app
from tests.support import wait_until

pytestmark = pytest.mark.integration

POLICY_ID = "pg.requests"


def spec(limit: int = 10, **overrides) -> dict:
    policy = {
        "identity": "api_key",
        "match": {"domain": "api", "route": "POST /v1/*"},
        "limit": limit,
        "window_seconds": 60,
    }
    policy.update(overrides)
    return policy


async def insert_policy(
    conn, policy_id: str = POLICY_ID, policy_spec: dict | None = None,
    *, revision: int = 1, enabled: bool = True
) -> None:
    await conn.execute(
        "INSERT INTO rate_limit_policies (id, revision, spec, enabled) "
        "VALUES ($1, $2, $3::jsonb, $4)",
        policy_id,
        revision,
        json.dumps(policy_spec if policy_spec is not None else spec()),
        enabled,
    )


async def test_loads_and_hot_reloads_via_notify(pg_conn):
    await insert_policy(pg_conn, revision=1)
    provider = PostgresSnapshotProvider(DATABASE_URL, poll_interval=60)
    await provider.start()
    try:
        snapshot = provider.snapshot()
        assert snapshot.is_default is False
        assert snapshot.revision == 1
        assert snapshot.get(POLICY_ID).limit == 10

        await pg_conn.execute(
            "UPDATE rate_limit_policies SET spec = $1::jsonb, revision = 2 WHERE id = $2",
            json.dumps(spec(limit=200)),
            POLICY_ID,
        )
        assert await wait_until(
            lambda: provider.snapshot().get(POLICY_ID).limit == 200
        ), "NOTIFY reload did not update the snapshot"
        assert provider.snapshot().revision == 2
        assert provider.last_error is None

        await pg_conn.execute(
            "UPDATE rate_limit_policies SET enabled = false, revision = 3 WHERE id = $1",
            POLICY_ID,
        )
        assert await wait_until(
            lambda: provider.snapshot().get(POLICY_ID).enabled is False
        )
        assert provider.snapshot().revision == 3
    finally:
        await provider.stop()


async def test_poll_fallback_without_listen(pg_conn):
    provider = PostgresSnapshotProvider(DATABASE_URL, poll_interval=0.1, listen=False)
    await provider.start()
    try:
        assert provider.snapshot().get(POLICY_ID) is None
        await insert_policy(pg_conn, policy_spec=spec(limit=42), revision=1)
        assert await wait_until(
            lambda: provider.snapshot().get(POLICY_ID) is not None
            and provider.snapshot().get(POLICY_ID).limit == 42
        ), "poll fallback did not pick up the new policy"
    finally:
        await provider.stop()


async def test_invalid_update_is_rejected_and_last_snapshot_kept(pg_conn):
    await insert_policy(pg_conn, policy_spec=spec(limit=10), revision=1)
    provider = PostgresSnapshotProvider(DATABASE_URL, poll_interval=60)
    await provider.start()
    try:
        await pg_conn.execute(
            "UPDATE rate_limit_policies SET spec = $1::jsonb, revision = 2 WHERE id = $2",
            json.dumps(spec(limit=0)),  # invalid: limit must be >= 1
            POLICY_ID,
        )
        assert await wait_until(lambda: provider.last_error is not None)
        assert "invalid policy" in provider.last_error
        snapshot = provider.snapshot()
        assert snapshot.revision == 1
        assert snapshot.get(POLICY_ID).limit == 10
    finally:
        await provider.stop()


async def test_audit_rows_are_recorded(pg_conn):
    await insert_policy(pg_conn, revision=1)
    await pg_conn.execute(
        "UPDATE rate_limit_policies SET spec = $1::jsonb, revision = 2 WHERE id = $2",
        json.dumps(spec(limit=20)),
        POLICY_ID,
    )
    await pg_conn.execute(
        "DELETE FROM rate_limit_policies WHERE id = $1", POLICY_ID
    )
    rows = await pg_conn.fetch(
        "SELECT policy_id, revision, enabled FROM policy_audit ORDER BY audit_id"
    )
    assert [row["revision"] for row in rows] == [1, 2, 2]
    assert all(row["policy_id"] == POLICY_ID for row in rows)


async def test_database_error_keeps_last_known_good_snapshot(pg_conn):
    await insert_policy(pg_conn, policy_spec=spec(limit=10), revision=1)
    provider = PostgresSnapshotProvider(DATABASE_URL, poll_interval=60)
    await provider.start()
    try:
        await pg_conn.execute(
            "ALTER TABLE rate_limit_policies RENAME TO rate_limit_policies_tmp"
        )
        try:
            assert await provider.refresh() is False
            assert provider.last_error is not None
            snapshot = provider.snapshot()
            assert snapshot.get(POLICY_ID).limit == 10
            assert snapshot.is_default is False
        finally:
            await pg_conn.execute(
                "ALTER TABLE rate_limit_policies_tmp RENAME TO rate_limit_policies"
            )
        assert await provider.refresh() is True
        assert provider.last_error is None
    finally:
        await provider.stop()


async def test_cold_start_with_unavailable_database_uses_default_snapshot():
    provider = PostgresSnapshotProvider(
        "postgresql://ratelimiter:ratelimiter@127.0.0.1:1/ratelimiter",
        poll_interval=60,
    )
    await provider.start()  # must not raise
    try:
        snapshot = provider.snapshot()
        assert snapshot.is_default is True
        assert snapshot.policies == {}
        assert provider.last_error is not None
    finally:
        await provider.stop()


async def test_http_with_postgres_provider_reloads_and_keeps_counters(
    pg_conn, redis_client
):
    await insert_policy(pg_conn, policy_spec=spec(limit=2), revision=1)
    settings = Settings(
        redis_url=REDIS_URL,
        database_url=DATABASE_URL,
        grpc_port=None,
        redis_timeout_ms=200,
        policy_refresh_seconds=60,
    )
    app = create_app(settings)
    raw_key = "sk_pg_test_key"
    payload = {"checks": [{"policy": POLICY_ID, "key": raw_key}]}
    async with http_client_for_app(app) as client:
        first = await client.post("/v1/check", json=payload)
        assert first.json()["allowed"] is True
        second = await client.post("/v1/check", json=payload)
        assert second.json()["allowed"] is True
        third = await client.post("/v1/check", json=payload)
        assert third.json()["allowed"] is False

        await pg_conn.execute(
            "UPDATE rate_limit_policies SET spec = $1::jsonb, revision = 2 WHERE id = $2",
            json.dumps(spec(limit=3)),
            POLICY_ID,
        )
        provider = app.state.provider
        assert await wait_until(
            lambda: provider.snapshot().get(POLICY_ID).limit == 3
        )

        # Limit changed, counters did not reset: curr was 2, now the third
        # request fits under the new limit of 3.
        fourth = await client.post("/v1/check", json=payload)
        assert fourth.json()["allowed"] is True
        assert fourth.json()["results"][0]["remaining"] == 0

        key_name = (
            "rl:pg.requests:sliding_window_counter:" + hash_api_key(raw_key)
        )
        assert await redis_client.hget(key_name, "curr") == "3"

        ready = await client.get("/readyz")
        assert ready.status_code == 200
        assert ready.json()["default_snapshot"] is False
