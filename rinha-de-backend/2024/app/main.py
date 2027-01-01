import os
from contextlib import asynccontextmanager

import asyncpg
from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, StrictInt, StrictStr

@asynccontextmanager
async def lifespan(app):
    pool_size = int(os.getenv("DB_POOL_SIZE", "6"))
    app.state.pool = await asyncpg.create_pool(os.environ["DATABASE_URL"], min_size=1, max_size=pool_size)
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
        row = await con.fetchrow(
            """WITH updated AS (
                 UPDATE clientes SET saldo = saldo + $2
                 WHERE id = $1 AND saldo::numeric + $2 >= -limite
                   AND saldo::numeric + $2 <= 9223372036854775807
                 RETURNING id, limite, saldo
               ), inserted AS (
                 INSERT INTO transacoes (cliente_id,valor,tipo,descricao)
                 SELECT id,$3,$4,$5 FROM updated RETURNING cliente_id
               )
               SELECT limite,saldo FROM updated JOIN inserted ON inserted.cliente_id=updated.id""",
            id, delta, body.valor, body.tipo, body.descricao)
        if row is None:
            raise HTTPException(422)
    return dict(row)

@app.get("/clientes/{id}/extrato")
async def statement(id: int, request: Request):
    if id not in range(1, 6):
        raise HTTPException(404)
    async with request.app.state.pool.acquire() as con:
        rows = await con.fetch(
            """SELECT c.limite,c.saldo,statement_timestamp() AS data_extrato,
                      t.valor,t.tipo,t.descricao,t.realizada_em
               FROM clientes c LEFT JOIN LATERAL (
                 SELECT id,valor,tipo,descricao,realizada_em FROM transacoes
                 WHERE cliente_id=c.id ORDER BY id DESC LIMIT 10
               ) t ON true WHERE c.id=$1 ORDER BY t.id DESC""", id)
    if not rows:
        raise HTTPException(404)
    row = rows[0]
    return {"saldo":{"total":row["saldo"], "limite":row["limite"], "data_extrato":row["data_extrato"]},
            "ultimas_transacoes":[{key: item[key] for key in ("valor", "tipo", "descricao", "realizada_em")}
                                  for item in rows if item["valor"] is not None]}
