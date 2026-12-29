import os
from contextlib import asynccontextmanager
from datetime import timezone

import asyncpg
from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, StrictInt, StrictStr

@asynccontextmanager
async def lifespan(app):
    app.state.pool = await asyncpg.create_pool(os.environ["DATABASE_URL"], min_size=1, max_size=6)
    yield
    await app.state.pool.close()

app = FastAPI(lifespan=lifespan)

class Transaction(BaseModel):
    valor: StrictInt
    tipo: StrictStr
    descricao: StrictStr

@app.post("/clientes/{id}/transacoes")
async def transact(id: int, body: Transaction, request: Request):
    if body.valor <= 0 or body.valor > 9223372036854775807 or body.tipo not in ("c", "d") or not 1 <= len(body.descricao) <= 10:
        raise HTTPException(422)
    if id not in range(1, 6):
        raise HTTPException(404)
    delta = body.valor if body.tipo == "c" else -body.valor
    async with request.app.state.pool.acquire() as con:
        async with con.transaction():
            row = await con.fetchrow(
                """UPDATE clientes SET saldo = saldo + $2
                   WHERE id = $1 AND saldo::numeric + $2 >= -limite
                   AND saldo::numeric + $2 <= 9223372036854775807
                   RETURNING limite, saldo""", id, delta)
            if row is None:
                raise HTTPException(422)
            await con.execute(
                "INSERT INTO transacoes (cliente_id,valor,tipo,descricao) VALUES ($1,$2,$3,$4)",
                id, body.valor, body.tipo, body.descricao)
    return dict(row)

@app.get("/clientes/{id}/extrato")
async def statement(id: int, request: Request):
    async with request.app.state.pool.acquire() as con:
        async with con.transaction(isolation="repeatable_read", readonly=True):
            row = await con.fetchrow("SELECT limite,saldo FROM clientes WHERE id=$1", id)
            if row is None:
                raise HTTPException(404)
            tx = await con.fetch(
                """SELECT valor,tipo,descricao,realizada_em FROM transacoes
                   WHERE cliente_id=$1 ORDER BY id DESC LIMIT 10""", id)
            now = await con.fetchval("SELECT clock_timestamp()")
    return {"saldo":{"total":row["saldo"], "limite":row["limite"], "data_extrato":now},
            "ultimas_transacoes":[dict(item) for item in tx]}
