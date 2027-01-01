#!/usr/bin/env python3
"""Upsert policies from a JSON file into PostgreSQL.

Usage:
    DATABASE_URL=postgresql://... python scripts/seed_policies.py policies/dev.json

Requires migrations/001_rate_limit_policies.sql to be applied first. Re-running
increments each policy's revision and writes audit rows via triggers.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

import asyncpg


async def main() -> int:
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        print("DATABASE_URL is required", file=sys.stderr)
        return 2
    policy_path = Path(sys.argv[1] if len(sys.argv) > 1 else "policies/dev.json")
    data = json.loads(policy_path.read_text())
    policies = data["policies"] if isinstance(data, dict) else data

    connection = await asyncpg.connect(database_url)
    try:
        async with connection.transaction():
            for policy in policies:
                policy_id = str(policy["id"])
                enabled = bool(policy.get("enabled", True))
                await connection.execute(
                    """
                    INSERT INTO rate_limit_policies (id, revision, spec, enabled)
                    VALUES ($1, 1, $2::jsonb, $3)
                    ON CONFLICT (id) DO UPDATE
                    SET spec = EXCLUDED.spec,
                        enabled = EXCLUDED.enabled,
                        revision = rate_limit_policies.revision + 1,
                        updated_at = now()
                    """,
                    policy_id,
                    json.dumps(policy),
                    enabled,
                )
    finally:
        await connection.close()
    print(f"seeded {len(policies)} policies from {policy_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
