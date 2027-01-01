from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import asyncpg

from ..core.models import EMPTY_SNAPSHOT, PolicySnapshot
from ..core.policies import PolicyValidationError, build_snapshot

logger = logging.getLogger(__name__)


class PostgresSnapshotProvider:
    """Policy snapshot backed by PostgreSQL.

    * PostgreSQL is the system of record.
    * Refreshes on NOTIFY policies_changed (trigger-maintained) plus a poll
      fallback.
    * Keeps the last known good snapshot when the database is unavailable and
      starts with an empty default snapshot (fail-open) when it cannot load.
    """

    def __init__(
        self,
        database_url: str,
        *,
        poll_interval: float = 10.0,
        listen: bool = True,
    ) -> None:
        self._database_url = database_url
        self._poll_interval = poll_interval
        self._listen = listen
        self._snapshot: PolicySnapshot = EMPTY_SNAPSHOT
        self._pool: asyncpg.Pool | None = None
        self._tasks: list[asyncio.Task] = []
        self._stopping = False
        self._reload_lock = asyncio.Lock()
        self._notify_event = asyncio.Event()
        self._listener_ready = asyncio.Event()
        self.last_error: str | None = None

    def snapshot(self) -> PolicySnapshot:
        return self._snapshot

    async def start(self) -> None:
        self._stopping = False
        self._listener_ready.clear()
        await self.refresh()
        self._tasks = [asyncio.create_task(self._poll_loop(), name="policy-poll")]
        if self._listen:
            self._tasks.append(asyncio.create_task(self._listen_loop(), name="policy-listen"))
            try:
                await asyncio.wait_for(self._listener_ready.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                logger.warning("policy listener not ready after startup timeout")

    async def stop(self) -> None:
        self._stopping = True
        self._notify_event.set()
        for task in self._tasks:
            task.cancel()
        for task in self._tasks:
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:  # pragma: no cover - defensive cleanup
                logger.debug("policy task failed during shutdown", exc_info=True)
        self._tasks.clear()
        if self._pool is not None:
            try:
                await self._pool.close()
            finally:
                self._pool = None

    async def refresh(self) -> bool:
        """Reload the snapshot from PostgreSQL. Returns True on success."""

        async with self._reload_lock:
            try:
                if self._pool is None:
                    self._pool = await asyncpg.create_pool(
                        self._database_url, min_size=1, max_size=3
                    )
                async with self._pool.acquire() as connection:
                    rows = await connection.fetch(
                        "SELECT id, enabled, spec, revision "
                        "FROM rate_limit_policies ORDER BY id"
                    )
                raw_policies: list[dict[str, Any]] = []
                max_revision = 0
                for row in rows:
                    spec = row["spec"]
                    if isinstance(spec, str):
                        spec = json.loads(spec)
                    policy = dict(spec)
                    policy["id"] = row["id"]
                    policy["enabled"] = row["enabled"]
                    raw_policies.append(policy)
                    max_revision = max(max_revision, int(row["revision"]))

                new_snapshot = build_snapshot(
                    raw_policies, revision=max_revision, is_default=False
                )
                self._snapshot = new_snapshot
                self.last_error = None
                logger.info(
                    "loaded policy snapshot revision=%s policies=%s",
                    new_snapshot.revision,
                    len(new_snapshot.policies),
                )
                return True
            except PolicyValidationError as exc:
                self.last_error = f"invalid policy: {exc}"
                logger.error("policy reload rejected: %s", self.last_error)
                return False
            except Exception as exc:  # connection errors, timeout, etc.
                self.last_error = str(exc)
                logger.warning("policy reload failed: %s", exc)
                if self._pool is not None and self._pool.is_closing():
                    self._pool = None
                return False

    async def _poll_loop(self) -> None:
        while not self._stopping:
            await asyncio.sleep(self._poll_interval)
            if self._stopping:
                return
            await self.refresh()

    async def _listen_loop(self) -> None:
        backoff = 0.5
        while not self._stopping:
            connection: asyncpg.Connection | None = None
            try:
                connection = await asyncpg.connect(self._database_url)

                def on_notify(*_args: Any) -> None:
                    self._notify_event.set()

                await connection.add_listener("policies_changed", on_notify)
                self._listener_ready.set()
                backoff = 0.5
                while not self._stopping and not connection.is_closed():
                    try:
                        await asyncio.wait_for(self._notify_event.wait(), timeout=1.0)
                    except asyncio.TimeoutError:
                        continue
                    self._notify_event.clear()
                    await self.refresh()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.last_error = str(exc)
                logger.warning("policy listener error: %s", exc)
            finally:
                if connection is not None:
                    try:
                        await connection.close()
                    except Exception:  # pragma: no cover - defensive cleanup
                        pass
            if self._stopping:
                return
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 5.0)
