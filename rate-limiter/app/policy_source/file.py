from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..core.models import EMPTY_SNAPSHOT, PolicySnapshot
from ..core.policies import build_snapshot


class FileSnapshotProvider:
    """Loads policies from a JSON file once at startup (for dev and tests)."""

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)
        self._snapshot: PolicySnapshot = EMPTY_SNAPSHOT

    async def start(self) -> None:
        self._snapshot = self._load()

    async def stop(self) -> None:
        return None

    def snapshot(self) -> PolicySnapshot:
        return self._snapshot

    def _load(self) -> PolicySnapshot:
        data: Any = json.loads(self._path.read_text())
        if isinstance(data, dict):
            raw_policies = data.get("policies", [])
        else:
            raw_policies = data
        return build_snapshot(raw_policies, revision=1, is_default=False)
