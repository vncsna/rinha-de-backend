from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_POLICY_FILE = PROJECT_ROOT / "policies" / "dev.json"


def _optional_int(value: str | None) -> int | None:
    if value is None or value.strip() == "" or value.lower() in {"none", "disabled"}:
        return None
    return int(value)


@dataclass(frozen=True)
class Settings:
    redis_url: str = "redis://127.0.0.1:6379/0"
    redis_timeout_ms: int = 100
    redis_max_connections: int = 256
    policy_file: str | None = None
    database_url: str | None = None
    policy_refresh_seconds: float = 10.0
    grpc_host: str = "0.0.0.0"
    grpc_port: int | None = 50051

    @classmethod
    def from_env(cls) -> "Settings":
        database_url = os.environ.get("DATABASE_URL") or None
        policy_file = os.environ.get("POLICY_FILE")
        if policy_file is None and database_url is None:
            policy_file = str(DEFAULT_POLICY_FILE)
        grpc_port = _optional_int(os.environ.get("GRPC_PORT", "50051"))
        return cls(
            redis_url=os.environ.get("REDIS_URL", "redis://127.0.0.1:6379/0"),
            redis_timeout_ms=int(os.environ.get("REDIS_TIMEOUT_MS", "100")),
            redis_max_connections=int(os.environ.get("REDIS_MAX_CONNECTIONS", "256")),
            policy_file=policy_file,
            database_url=database_url,
            policy_refresh_seconds=float(os.environ.get("POLICY_REFRESH_SECONDS", "10")),
            grpc_host=os.environ.get("GRPC_HOST", "0.0.0.0"),
            grpc_port=grpc_port,
        )
