"""Local, bounded benchmark. Run against a fresh isolated Compose stack."""
import argparse
import concurrent.futures
import http.client
import json
import math
from pathlib import Path
import random
import threading
import time
from uuid import uuid4

parser = argparse.ArgumentParser()
parser.add_argument("edition", choices=["2024", "2025", "2026"])
parser.add_argument("--port", type=int, default=19999)
parser.add_argument("--seconds", type=float, default=12)
parser.add_argument("--workers", type=int, default=4)
parser.add_argument("--rate", type=float, default=0, help="Maximum requests/s per worker, 0 is unlimited")
parser.add_argument("--output", type=Path, required=True)
args = parser.parse_args()
local = threading.local()
lock = threading.Lock()
records = []
start = 0
entries = []
if args.edition == "2026":
    dataset = Path(__file__).resolve().parents[1] / "2026/evaluation/test/test-data.json"
    entries = json.loads(dataset.read_text())["entries"]
    random.Random(42).shuffle(entries)


def request(method, path, body=None):
    if not hasattr(local, "conn"):
        local.conn = http.client.HTTPConnection("127.0.0.1", args.port, timeout=15)
    try:
        local.conn.request(method, path, json.dumps(body) if body is not None else None,
                           {"Content-Type": "application/json"})
        response = local.conn.getresponse()
        data = response.read()
        return response.status, data
    except (OSError, http.client.HTTPException):
        local.conn.close()
        del local.conn
        raise


def summary_count():
    status, data = request("GET", "/payments-summary")
    assert status == 200
    return sum(item["totalRequests"] for item in json.loads(data).values())


def worker(worker_id):
    i = 0
    deadline = start + args.seconds
    next_request = start
    while time.monotonic() < deadline:
        if args.rate:
            delay = next_request - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            if time.monotonic() >= deadline:
                break
            next_request = max(next_request + 1 / args.rate, time.monotonic())
        expected = None
        kind = ""
        if args.edition == "2024":
            if i % 4 == 0:
                method, path, body, kind = "GET", "/clientes/1/extrato", None, "statement"
            else:
                tipo = "c" if (i + worker_id) % 3 == 0 else "d"
                method, path, body, kind = "POST", "/clientes/1/transacoes", {
                    "valor": 1, "tipo": tipo, "descricao": "bench"}, tipo
        elif args.edition == "2025":
            if i % 5 == 0:
                method, path, body, kind = "GET", "/payments-summary", None, "summary"
            else:
                method, path, body, kind = "POST", "/payments", {
                    "correlationId": str(uuid4()), "amount": 19.90}, "payment"
        else:
            entry = entries[(worker_id + i * args.workers) % len(entries)]
            method, path, body, kind = "POST", "/fraud-score", entry["request"], "score"
            expected = entry
        before = time.perf_counter()
        status, good, detail = 0, False, None
        try:
            status, data = request(method, path, body)
            good = status in ((202,) if kind == "payment" else (200, 422) if kind in ("c", "d") else (200,))
            if good and kind == "score":
                result = json.loads(data)
                detail = {
                    "correct": result["approved"] == expected["expected_approved"],
                    "false_positive": expected["expected_approved"] and not result["approved"],
                    "false_negative": not expected["expected_approved"] and result["approved"],
                    "score_correct": result["fraud_score"] == expected["expected_fraud_score"],
                }
            if good and kind in ("c", "d") and status == 200:
                detail = 1 if kind == "c" else -1
        except (OSError, ValueError, KeyError, http.client.HTTPException):
            good = False
        ms = (time.perf_counter() - before) * 1000
        with lock:
            records.append((kind, status, good, ms, detail))
        i += 1


def percentile(values, p):
    return sorted(values)[max(0, math.ceil(len(values) * p / 100) - 1)] if values else None


initial = None
if args.edition == "2024":
    status, data = request("GET", "/clientes/1/extrato")
    assert status == 200
    initial = json.loads(data)["saldo"]["total"]
elif args.edition == "2025":
    initial = summary_count()
else:
    assert request("GET", "/ready")[0] == 200
start = time.monotonic()
with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
    list(pool.map(worker, range(args.workers)))
elapsed = time.monotonic() - start
latencies = [r[3] for r in records]
result = {
    "edition": args.edition, "workers": args.workers, "target_seconds": args.seconds,
    "per_worker_rate_cap": args.rate, "elapsed_seconds": round(elapsed, 3),
    "requests": len(records), "requests_per_second": round(len(records) / elapsed, 2),
    "unexpected_responses": sum(not r[2] for r in records),
    "latency_ms": {"mean": round(sum(latencies) / len(latencies), 2) if latencies else None,
                   **{f"p{p}": round(percentile(latencies, p), 2) if latencies else None for p in (50, 95, 99)}},
    "by_operation": {kind: {"count": sum(r[0] == kind for r in records),
                            "statuses": {str(s): sum(r[0] == kind and r[1] == s for r in records)
                                         for s in sorted({r[1] for r in records if r[0] == kind})}}
                     for kind in sorted({r[0] for r in records})},
}
if args.edition == "2024":
    status, data = request("GET", "/clientes/1/extrato")
    final = json.loads(data)["saldo"]["total"]
    expected = initial + sum(r[4] for r in records if r[0] in ("c", "d") and r[1] == 200 and r[4] is not None)
    result["balance_consistent"] = final == expected
elif args.edition == "2025":
    accepted = sum(r[0] == "payment" and r[1] == 202 for r in records)
    drain_start = time.monotonic()
    count = summary_count()
    while count - initial < accepted and time.monotonic() - drain_start < 60:
        time.sleep(0.5)
        count = summary_count()
    result.update(accepted=accepted, processed=count - initial,
                  drain_seconds=round(time.monotonic() - drain_start, 3))
else:
    scored = [r[4] for r in records if r[4] is not None]
    result.update(labeled_predictions=len(scored),
                  correct_predictions=sum(r["correct"] for r in scored),
                  false_positives=sum(r["false_positive"] for r in scored),
                  false_negatives=sum(r["false_negative"] for r in scored),
                  exact_score_matches=sum(r["score_correct"] for r in scored))
args.output.parent.mkdir(parents=True, exist_ok=True)
args.output.write_text(json.dumps(result, indent=2) + "\n")
print(json.dumps(result, indent=2))
