import asyncio
import os
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from decimal import Decimal
from uuid import UUID

import asyncpg
import httpx
from fastapi import FastAPI, Request
from pydantic import BaseModel, Field

PROCESSORS = (
    ("default", "http://payment-processor-default:8080"),
    ("fallback", "http://payment-processor-fallback:8080"),
)

async def worker(app):
    while True:
        try:
            async with app.state.pool.acquire() as con:
                async with con.transaction():
                    row = await con.fetchrow("""
                        SELECT correlation_id, amount, requested_at, pending_processor FROM payments
                        WHERE processor IS NULL AND next_attempt <= now()
                        ORDER BY next_attempt FOR UPDATE SKIP LOCKED LIMIT 1
                    """)
                    if row is not None:
                        payload = {
                            "correlationId": str(row["correlation_id"]),
                            "amount": float(row["amount"]),
                            "requestedAt": row["requested_at"].isoformat().replace("+00:00", "Z"),
                        }
                        chosen = None
                        pending = row["pending_processor"]
                        candidates = [(name, url) for name, url in PROCESSORS if pending is None or name == pending]
                        for name, url in candidates:
                            if pending:
                                try:
                                    existing = await app.state.http.get(url + "/payments/" + str(row["correlation_id"]))
                                except httpx.RequestError:
                                    break
                                if existing.is_success:
                                    chosen = name
                                    break
                                if existing.status_code != 404:
                                    break
                            try:
                                response = await app.state.http.post(url + "/payments", json=payload)
                            except httpx.RequestError:
                                # Keep retries on this processor until its outcome is known.
                                await con.execute("UPDATE payments SET pending_processor=$2 WHERE correlation_id=$1",
                                                  row["correlation_id"], name)
                                break
                            if response.is_success:
                                chosen = name
                                break
                            if response.status_code < 500:
                                break
                        if chosen:
                            await con.execute("UPDATE payments SET processor=$2 WHERE correlation_id=$1",
                                              row["correlation_id"], chosen)
                        else:
                            await con.execute("""UPDATE payments SET next_attempt=now()+interval '1 second'
                                                 WHERE correlation_id=$1""", row["correlation_id"])
            if row is None:
                await asyncio.sleep(0.025)
        except asyncio.CancelledError:
            raise
        except Exception:
            import logging
            logging.exception("Payment worker failed")
            await asyncio.sleep(1)

@asynccontextmanager
async def lifespan(app):
    pool_size = int(os.getenv("DB_POOL_SIZE", "6"))
    app.state.pool = await asyncpg.create_pool(os.environ["DATABASE_URL"], min_size=1, max_size=pool_size)
    app.state.http = httpx.AsyncClient(timeout=3, limits=httpx.Limits(max_connections=8))
    tasks = [asyncio.create_task(worker(app)) for _ in range(4)]
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await app.state.http.aclose()
        await app.state.pool.close()

app = FastAPI(lifespan=lifespan)

class Payment(BaseModel):
    correlationId: UUID
    amount: Decimal = Field(gt=0, max_digits=18, decimal_places=2)

@app.post("/payments", status_code=202)
async def payment(body: Payment, request: Request):
    async with request.app.state.pool.acquire() as con:
        await con.execute("""INSERT INTO payments (correlation_id,amount) VALUES ($1,$2)
                             ON CONFLICT (correlation_id) DO NOTHING""", body.correlationId, body.amount)
    return {"accepted": True}

@app.get("/payments-summary")
async def summary(request: Request, from_: datetime | None = None, to: datetime | None = None):
    # The public query parameter is named 'from'.
    start = request.query_params.get("from")
    if start is not None:
        from fastapi import HTTPException
        try:
            from_ = datetime.fromisoformat(start.replace("Z", "+00:00"))
        except ValueError:
            raise HTTPException(400, "Invalid from timestamp") from None
    if from_ is not None and from_.tzinfo is None or to is not None and to.tzinfo is None:
        from fastapi import HTTPException
        raise HTTPException(400, "UTC offset required")
    async with request.app.state.pool.acquire() as con:
        rows = await con.fetch("""SELECT processor,count(*) AS n,sum(amount) AS amount
            FROM payments WHERE processor IS NOT NULL
            AND ($1::timestamptz IS NULL OR requested_at >= $1)
            AND ($2::timestamptz IS NULL OR requested_at <= $2)
            GROUP BY processor""", from_, to)
    result = {name: {"totalRequests":0, "totalAmount":0} for name, _ in PROCESSORS}
    for row in rows:
        result[row["processor"]] = {"totalRequests":row["n"], "totalAmount":float(row["amount"])}
    return result
