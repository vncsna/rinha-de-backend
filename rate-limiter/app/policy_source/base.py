from __future__ import annotations

from typing import Protocol

from ..core.models import PolicySnapshot


class SnapshotProvider(Protocol):
    def snapshot(self) -> PolicySnapshot: ...

    async def start(self) -> None: ...

    async def stop(self) -> None: ...
