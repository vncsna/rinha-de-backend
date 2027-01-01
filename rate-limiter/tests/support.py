from __future__ import annotations

import asyncio
import inspect
from typing import Sequence

from app.core.models import PolicySnapshot
from app.core.policies import build_snapshot
from app.core.store.base import ActiveCheck, StoreError, StoreOutcome


async def wait_until(predicate, *, timeout: float = 5.0, interval: float = 0.05) -> bool:
    """Poll ``predicate`` (sync or async) until truthy or timeout. Returns success."""

    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        result = predicate()
        if inspect.isawaitable(result):
            result = await result
        if result:
            return True
        await asyncio.sleep(interval)
    return False


class StaticProvider:
    def __init__(self, snapshot: PolicySnapshot) -> None:
        self._snapshot = snapshot

    @classmethod
    def from_policies(cls, raw_policies: Sequence[dict], *, revision: int = 1):
        return cls(build_snapshot(raw_policies, revision=revision, is_default=False))

    def snapshot(self) -> PolicySnapshot:
        return self._snapshot

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None


class FakeStore:
    def __init__(
        self,
        outcomes: Sequence[StoreOutcome] | None = None,
        error: StoreError | None = None,
    ) -> None:
        self._outcomes = list(outcomes) if outcomes is not None else None
        self._error = error
        self.calls: list[list[ActiveCheck]] = []
        self.ping_ok = True
        self.closed = False

    async def evaluate_batch(self, checks: Sequence[ActiveCheck]) -> list[StoreOutcome]:
        self.calls.append(list(checks))
        if self._error is not None:
            raise self._error
        if self._outcomes is not None:
            return list(self._outcomes)
        return [
            StoreOutcome(
                allowed=True,
                limit=check.limit,
                remaining=max(0, check.limit - check.cost),
                reset_ms=30_000,
                retry_after_ms=0,
            )
            for check in checks
        ]

    async def ping(self) -> bool:
        return self.ping_ok

    async def close(self) -> None:
        self.closed = True
