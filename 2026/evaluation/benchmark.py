"""Run a bounded local benchmark against this edition's Compose stack."""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
import http.client
import json
import math
from pathlib import Path
import threading
import time

parser = argparse.ArgumentParser()
parser.add_argument("--port", type=int, default=9999)
parser.add_argument("--seconds", type=float, default=12)
parser.add_argument("--workers", type=int, default=4)
parser.add_argument("--rate", type=float, default=0, help="Requests/s per worker, 0 for unlimited")
parser.add_argument("--output", type=Path, required=True)
args = parser.parse_args()
if args.workers < 1 or args.seconds <= 0 or args.rate < 0:
    parser.error("workers and seconds must be positive; rate must be nonnegative")

local = threading.local()
lock = threading.Lock()
records = []


def request(method, path, body=None):
    if not hasattr(local, "conn"):
        local.conn = http.client.HTTPConnection("127.0.0.1", args.port, timeout=15)
    try:
        local.conn.request(method, path, json.dumps(body) if body is not None else None,
                           {"Content-Type": "application/json"})
        response = local.conn.getresponse()
        return response.status, response.read()
    except (OSError, http.client.HTTPException):
        local.conn.close()
        del local.conn
        raise

import random

EDITION = "2026"
dataset = Path(__file__).resolve().parent / "test/test-data.json"
entries = json.loads(dataset.read_text())["entries"]
random.Random(42).shuffle(entries)


def workload(worker_id, i):
    entry = entries[(worker_id + i * args.workers) % len(entries)]
    return "POST", "/fraud-score", entry["request"], "score", entry


def check(kind, status, data, expected):
    if status != 200:
        return False, None
    response = json.loads(data)
    approved = response["approved"]
    return True, {
        "correct": approved == expected["expected_approved"],
        "false_positive": expected["expected_approved"] and not approved,
        "false_negative": not expected["expected_approved"] and approved,
        "score_correct": response["fraud_score"] == expected["expected_fraud_score"],
    }


def setup():
    assert request("GET", "/ready")[0] == 200


def finish():
    scored = [r[4] for r in records if r[4] is not None]
    result.update(labeled_predictions=len(scored),
                  correct_predictions=sum(r["correct"] for r in scored),
                  false_positives=sum(r["false_positive"] for r in scored),
                  false_negatives=sum(r["false_negative"] for r in scored),
                  exact_score_matches=sum(r["score_correct"] for r in scored))


def worker(worker_id):
    i = 0
    next_request = start
    while time.monotonic() < start + args.seconds:
        if args.rate:
            delay = next_request - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            if time.monotonic() >= start + args.seconds:
                break
            next_request = max(next_request + 1 / args.rate, time.monotonic())
        method, path, body, kind, expected = workload(worker_id, i)
        before = time.perf_counter()
        status, good, detail = 0, False, None
        try:
            status, data = request(method, path, body)
            good, detail = check(kind, status, data, expected)
        except (OSError, ValueError, KeyError, http.client.HTTPException):
            good = False
        ms = (time.perf_counter() - before) * 1000
        with lock:
            records.append((kind, status, good, ms, detail))
        i += 1


def percentile(values, p):
    return sorted(values)[max(0, math.ceil(len(values) * p / 100) - 1)] if values else None


initial = setup()
start = time.monotonic()
with ThreadPoolExecutor(max_workers=args.workers) as pool:
    list(pool.map(worker, range(args.workers)))
elapsed = time.monotonic() - start
latencies = [r[3] for r in records]
counts = defaultdict(Counter)
for kind, status, *_ in records:
    counts[kind][status] += 1
result = {
    "edition": EDITION,
    "workers": args.workers,
    "target_seconds": args.seconds,
    "per_worker_rate_cap": args.rate,
    "elapsed_seconds": round(elapsed, 3),
    "requests": len(records),
    "requests_per_second": round(len(records) / elapsed, 2),
    "unexpected_responses": sum(not r[2] for r in records),
    "latency_ms": {
        "mean": round(sum(latencies) / len(latencies), 2) if latencies else None,
        **{f"p{p}": round(percentile(latencies, p), 2) if latencies else None for p in (50, 95, 99)},
    },
    "by_operation": {
        kind: {"count": sum(statuses.values()), "statuses": dict(statuses)}
        for kind, statuses in sorted(counts.items())
    },
}
finish()
args.output.parent.mkdir(parents=True, exist_ok=True)
args.output.write_text(json.dumps(result, indent=2) + "\n")
print(json.dumps(result, indent=2))
