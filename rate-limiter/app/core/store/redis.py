from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Sequence

import redis.asyncio as aioredis
from redis import exceptions as redis_exceptions

from .base import (
    ActiveCheck,
    RateStore,
    StoreError,
    StoreOutcome,
    StoreTimeout,
    StoreUnavailable,
)

LUA_SCRIPT_PATH = Path(__file__).parent / "scripts" / "check_batch.lua"


class RedisRateStore(RateStore):
    def __init__(
        self,
        redis_url: str,
        *,
        timeout_ms: int = 100,
        max_connections: int = 256,
        script_source: str | None = None,
    ) -> None:
        timeout_s = timeout_ms / 1000
        self._pool = aioredis.ConnectionPool.from_url(
            redis_url,
            max_connections=max_connections,
            decode_responses=False,
            socket_timeout=timeout_s,
            socket_connect_timeout=timeout_s,
            retry_on_timeout=False,
        )
        self._client = aioredis.Redis(connection_pool=self._pool)
        source = script_source if script_source is not None else LUA_SCRIPT_PATH.read_text()
        self._script = self._client.register_script(source)

    async def evaluate_batch(
        self, checks: Sequence[ActiveCheck]
    ) -> list[StoreOutcome]:
        if not checks:
            return []

        keys = [check.key for check in checks]
        args: list[int] = [len(checks)]
        for check in checks:
            args.extend(
                [
                    check.limit,
                    check.window_ms,
                    check.cost,
                    1 if check.record_denied else 0,
                ]
            )

        try:
            raw = await self._script(keys=keys, args=args)
        except (redis_exceptions.TimeoutError, TimeoutError, asyncio.TimeoutError) as exc:
            raise StoreTimeout("redis timed out") from exc
        except (redis_exceptions.ConnectionError, OSError) as exc:
            raise StoreUnavailable("redis is unavailable") from exc
        except redis_exceptions.ResponseError as exc:
            raise StoreError(f"redis script error: {exc}") from exc

        if not isinstance(raw, list) or len(raw) != len(checks):
            raise StoreError("malformed response from redis script")

        outcomes: list[StoreOutcome] = []
        for row in raw:
            if not isinstance(row, list) or len(row) != 5:
                raise StoreError("malformed check result from redis script")
            try:
                allowed, limit, remaining, reset_ms, retry_after_ms = (
                    int(value) for value in row
                )
            except (TypeError, ValueError) as exc:
                raise StoreError("non-integer check result from redis script") from exc
            outcomes.append(
                StoreOutcome(
                    allowed=bool(allowed),
                    limit=limit,
                    remaining=remaining,
                    reset_ms=reset_ms,
                    retry_after_ms=retry_after_ms,
                )
            )
        return outcomes

    async def ping(self) -> bool:
        try:
            return bool(await self._client.ping())
        except (redis_exceptions.RedisError, OSError, TimeoutError):
            return False

    async def close(self) -> None:
        await self._client.aclose()
        await self._pool.disconnect()
