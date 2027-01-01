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
parser.add_argument("--accounts", type=int, choices=(1, 5), default=1)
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

EDITION = "2024"


def workload(worker_id, i):
    account = 1 if args.accounts == 1 else (worker_id + i) % 5 + 1
    if i % 4 == 0:
        return "GET", f"/clientes/{account}/extrato", None, "statement", account
    kind = "c" if (i + worker_id) % 3 == 0 else "d"
    return "POST", f"/clientes/{account}/transacoes", {
        "valor": 1, "tipo": kind, "descricao": "bench"
    }, kind, account


def check(kind, status, data, expected):
    good = status in ((200, 422) if kind == "d" else (200,))
    delta = (1 if kind == "c" else -1) if status == 200 and kind in ("c", "d") else None
    return good, delta


def setup():
    balances = {}
    for account in range(1, args.accounts + 1):
        status, data = request("GET", f"/clientes/{account}/extrato")
        assert status == 200
        balances[account] = json.loads(data)["saldo"]["total"]
    return balances


def finish():
    expected = initial.copy()
    for _, _, _, _, delta, account in records:
        if delta is not None:
            expected[account] += delta
    consistent = True
    for account, balance in expected.items():
        status, data = request("GET", f"/clientes/{account}/extrato")
        assert status == 200
        consistent &= json.loads(data)["saldo"]["total"] == balance
    result["balance_consistent"] = consistent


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
        method, path, body, kind, account = workload(worker_id, i)
        before = time.perf_counter()
        status, good, detail = 0, False, None
        try:
            status, data = request(method, path, body)
            good, detail = check(kind, status, data, None)
        except (OSError, ValueError, KeyError, http.client.HTTPException):
            good = False
        ms = (time.perf_counter() - before) * 1000
        with lock:
            records.append((kind, status, good, ms, detail, account))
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
    "accounts": args.accounts,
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
