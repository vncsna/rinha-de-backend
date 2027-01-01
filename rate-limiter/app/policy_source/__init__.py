from __future__ import annotations

from ..settings import Settings
from .base import SnapshotProvider
from .file import FileSnapshotProvider
from .postgres import PostgresSnapshotProvider


def build_provider(settings: Settings) -> SnapshotProvider:
    if settings.database_url:
        return PostgresSnapshotProvider(
            settings.database_url,
            poll_interval=settings.policy_refresh_seconds,
        )
    if not settings.policy_file:
        raise ValueError("either DATABASE_URL or POLICY_FILE must be configured")
    return FileSnapshotProvider(settings.policy_file)


__all__ = [
    "FileSnapshotProvider",
    "PostgresSnapshotProvider",
    "SnapshotProvider",
    "build_provider",
]
