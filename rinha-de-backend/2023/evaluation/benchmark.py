"""Local closed-loop HTTP benchmark. Run against localhost:9999."""
import argparse
import hashlib
import http.client
import json
import math
import random
import statistics
import threading
import time
import uuid
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--seconds", type=float, default=12)
    parser.add_argument("--workers", type=int, default=24)
    parser.add_argument("--mode", choices=["search", "mixed"], default="mixed")
    parser.add_argument("--port", type=int, default=9999)
    args = parser.parse_args()
    if args.seconds <= 0 or args.workers < 1:
        parser.error("seconds and workers must be positive")
    run = uuid.uuid4().hex[:12]
    deadline = time.monotonic() + args.seconds
    barrier = threading.Barrier(args.workers)

    def worker(index):
        rng = random.Random(index)
        conn = http.client.HTTPConnection("127.0.0.1", args.port, timeout=10)
        times, statuses = defaultdict(list), Counter()
        n = 0
        barrier.wait()
        while time.monotonic() < deadline:
            n += 1
            choice = rng.random()
            if args.mode == "search" or choice < 0.50:
                term = "missing-" + str(rng.randrange(100000)) if rng.random() < .8 else "python"
                kind, method, path, body = "search", "GET", "/pessoas?t=" + quote(term), None
            elif choice < .75:
                kind, method, path, body = "create", "POST", "/pessoas", json.dumps({
                    "apelido": f"{run}-{index}-{n}", "nome": "Test Person",
                    "nascimento": "1990-01-01", "stack": ["Python", "Postgres"],
                })
            else:
                ident = uuid.UUID(hashlib.md5(f"seed{rng.randrange(1, 20001)}".encode()).hexdigest())
                kind, method, path, body = "lookup", "GET", f"/pessoas/{ident}", None
            start = time.perf_counter()
            try:
                conn.request(method, path, body, {"Content-Type": "application/json"})
                response = conn.getresponse()
                response.read()
                statuses[f"{kind}:{response.status}"] += 1
            except (OSError, http.client.HTTPException) as exc:
                statuses[f"{kind}:{type(exc).__name__}"] += 1
                conn.close()
            times[kind].append((time.perf_counter() - start) * 1000)
        conn.close()
        return times, statuses

    start = time.monotonic()
    all_times, statuses = defaultdict(list), Counter()
    with ThreadPoolExecutor(max_workers=args.workers) as executor:
        for times, counts in executor.map(worker, range(args.workers)):
            statuses.update(counts)
            for kind, values in times.items():
                all_times[kind].extend(values)
    elapsed = time.monotonic() - start

    def summarize(values):
        values.sort()
        def percentile(p):
            return round(values[max(0, math.ceil(p * len(values)) - 1)], 2)
        return {"count": len(values), "mean_ms": round(statistics.mean(values), 2),
                "p50_ms": percentile(.5), "p95_ms": percentile(.95), "p99_ms": percentile(.99)}

    total = sum(len(values) for values in all_times.values())
    print(json.dumps({"seconds": round(elapsed, 2), "workers": args.workers,
                      "mode": args.mode, "requests": total,
                      "requests_per_second": round(total / elapsed, 2),
                      "statuses": statuses, "latency": {k: summarize(v) for k, v in all_times.items()}},
                     indent=2))


if __name__ == "__main__":
    main()
