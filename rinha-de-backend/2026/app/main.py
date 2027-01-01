import json
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from fastapi import FastAPI
from pydantic import BaseModel

DATA = Path(__file__).resolve().parent.parent / "data"
VECTORS = np.load(DATA / "vectors.npy", mmap_mode="r")
LABELS = np.load(DATA / "labels.npy", mmap_mode="r")
RISK = json.loads((DATA / "mcc_risk.json").read_text())
CONSTANTS = json.loads((DATA / "normalization.json").read_text())

class Transaction(BaseModel):
    amount: float
    installments: int
    requested_at: datetime

class Customer(BaseModel):
    avg_amount: float
    tx_count_24h: int
    known_merchants: list[str]

class Merchant(BaseModel):
    id: str
    mcc: str
    avg_amount: float

class Terminal(BaseModel):
    is_online: bool
    card_present: bool
    km_from_home: float

class LastTransaction(BaseModel):
    timestamp: datetime
    km_from_current: float

class Payload(BaseModel):
    id: str
    transaction: Transaction
    customer: Customer
    merchant: Merchant
    terminal: Terminal
    last_transaction: LastTransaction | None

def clamp(value):
    return min(1.0, max(0.0, value))

def vectorize(p):
    t, c, m, term = p.transaction, p.customer, p.merchant, p.terminal
    when = t.requested_at.astimezone(timezone.utc)
    last = p.last_transaction
    minutes = clamp((when - last.timestamp).total_seconds() / 60 / CONSTANTS["max_minutes"]) if last else -1
    km = clamp(last.km_from_current / CONSTANTS["max_km"]) if last else -1
    ratio = t.amount / c.avg_amount if c.avg_amount else (float("inf") if t.amount else 0)
    return np.asarray([
        clamp(t.amount / CONSTANTS["max_amount"]),
        clamp(t.installments / CONSTANTS["max_installments"]),
        clamp(ratio / CONSTANTS["amount_vs_avg_ratio"]),
        when.hour / 23, when.weekday() / 6, minutes, km,
        clamp(term.km_from_home / CONSTANTS["max_km"]),
        clamp(c.tx_count_24h / CONSTANTS["max_tx_count_24h"]),
        int(term.is_online), int(term.card_present), int(m.id not in c.known_merchants),
        RISK.get(m.mcc, 0.5), clamp(m.avg_amount / CONSTANTS["max_merchant_avg_amount"]),
    ], dtype=np.float64) * 10000

def score(query):
    best_dist = np.full(5, np.inf, dtype=np.float64)
    best_ids = np.zeros(5, dtype=np.int64)
    for start in range(0, len(VECTORS), 65536):
        delta = VECTORS[start:start + 65536].astype(np.float64)
        delta -= query
        distances = np.einsum("ij,ij->i", delta, delta)
        ids = np.argpartition(distances, 4)[:5]
        merged_dist = np.concatenate((best_dist, distances[ids]))
        merged_ids = np.concatenate((best_ids, start + ids))
        keep = np.argpartition(merged_dist, 4)[:5]
        best_dist, best_ids = merged_dist[keep], merged_ids[keep]
    return float(LABELS[best_ids].sum()) / 5

app = FastAPI()

@app.get("/ready")
def ready():
    return {"ready": True}

@app.post("/fraud-score")
async def fraud_score(payload: Payload):
    value = score(vectorize(payload))
    return {"approved": value < 0.6, "fraud_score": value}
