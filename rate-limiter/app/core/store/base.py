from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, Sequence


@dataclass(frozen=True)
class ActiveCheck:
    """A check that is ready to be sent to the Redis script."""

    key: str
    limit: int
    window_ms: int
    cost: int
    record_denied: bool


@dataclass(frozen=True)
class StoreOutcome:
    allowed: bool
    limit: int
    remaining: int
    reset_ms: int
    retry_after_ms: int


class StoreError(Exception):
    """Base class for rate-limit store failures."""


class StoreUnavailable(StoreError):
    """Redis cannot be reached."""


class StoreTimeout(StoreError):
    """Redis did not answer in time."""


class RateStore(Protocol):
    async def evaluate_batch(
        self, checks: Sequence[ActiveCheck]
    ) -> list[StoreOutcome]: ...

    async def ping(self) -> bool: ...

    async def close(self) -> None: ...
