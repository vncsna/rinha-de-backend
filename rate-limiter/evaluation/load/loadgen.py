#!/usr/bin/env python3
"""Small async load generator for POST /v1/check.

Measurement tool, not a pass/fail gate. By default every request uses a fresh
API key so the dev policy limit does not reject requests during the run.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import time
import uuid
from pathlib import Path

import httpx


def percentile(values: list[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, math.ceil(len(ordered) * fraction) - 1)
    return ordered[max(0, index)]


async def run(args: argparse.Namespace) -> dict:
    run_id = uuid.uuid4().hex[:8]
    latencies: list[float] = []
    counts = {"allowed": 0, "denied": 0, "errors": 0}
    semaphore = asyncio.Semaphore(args.concurrency)
    limits = httpx.Limits(
        max_connections=args.concurrency * 2,
        max_keepalive_connections=args.concurrency,
    )

    async with httpx.AsyncClient(
        base_url=args.url, timeout=args.timeout, limits=limits
    ) as client:

        async def one(index: int) -> None:
            key = f"load-{run_id}-{index}" if args.unique_keys else args.key
            payload = {"checks": [{"policy": args.policy, "key": key}]}
            async with semaphore:
                start = time.perf_counter()
                try:
                    response = await client.post("/v1/check", json=payload)
                    elapsed = time.perf_counter() - start
                    latencies.append(elapsed)
                    if response.status_code != 200:
                        counts["errors"] += 1
                    elif response.json()["allowed"]:
                        counts["allowed"] += 1
                    else:
                        counts["denied"] += 1
                except httpx.HTTPError:
                    counts["errors"] += 1

        start_all = time.perf_counter()
        await asyncio.gather(*(one(i) for i in range(args.requests)))
        wall_s = time.perf_counter() - start_all

    return {
        "requests": args.requests,
        "concurrency": args.concurrency,
        "wall_seconds": round(wall_s, 4),
        "throughput_rps": round(args.requests / wall_s, 1) if wall_s else 0.0,
        "allowed": counts["allowed"],
        "denied": counts["denied"],
        "errors": counts["errors"],
        "latency_ms": {
            "p50": round(percentile(latencies, 0.50) * 1000, 2),
            "p95": round(percentile(latencies, 0.95) * 1000, 2),
            "p99": round(percentile(latencies, 0.99) * 1000, 2),
        },
        "unique_keys": args.unique_keys,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--policy", default="apikey.requests")
    parser.add_argument("--key", default="load-key")
    parser.add_argument("--unique-keys", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--requests", type=int, default=2000)
    parser.add_argument("--concurrency", type=int, default=50)
    parser.add_argument("--timeout", type=float, default=5.0)
    parser.add_argument("--json-out", default=None)
    args = parser.parse_args()

    result = asyncio.run(run(args))
    encoded = json.dumps(result, indent=2)
    print(encoded)
    if args.json_out:
        Path(args.json_out).write_text(encoded + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
