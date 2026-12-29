import os
import re
from contextlib import asynccontextmanager
from datetime import date
from uuid import UUID, uuid4

import asyncpg
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import PlainTextResponse


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.pool = await asyncpg.create_pool(
        os.environ["DATABASE_URL"],
        min_size=1,
        max_size=int(os.getenv("DB_POOL_SIZE", "8")),
    )
    try:
        yield
    finally:
        await app.state.pool.close()


app = FastAPI(lifespan=lifespan)


def validate_person(data: object) -> tuple[str, str, date, list[str] | None]:
    if not isinstance(data, dict):
        raise HTTPException(400, "Expected a JSON object")
    nickname, name, birth, stack = (
        data.get("apelido"), data.get("nome"), data.get("nascimento"), data.get("stack")
    )
    if any(value is None for value in (nickname, name, birth)):
        raise HTTPException(422, "Required field missing or null")
    if not all(isinstance(value, str) for value in (nickname, name, birth)):
        raise HTTPException(400, "Expected string fields")
    if stack is not None and (
        not isinstance(stack, list) or not all(isinstance(item, str) for item in stack)
    ):
        raise HTTPException(400, "Expected a list of strings for stack")
    if len(nickname) > 32 or len(name) > 100 or (
        stack is not None and any(len(item) > 32 for item in stack)
    ):
        raise HTTPException(422, "Field too long")
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", birth):
        raise HTTPException(400, "Expected date in YYYY-MM-DD format")
    try:
        birth_date = date.fromisoformat(birth)
    except ValueError:
        raise HTTPException(400, "Invalid date") from None
    return nickname, name, birth_date, stack


def person_json(row):
    return {
        "id": str(row["id"]),
        "apelido": row["apelido"],
        "nome": row["nome"],
        "nascimento": row["nascimento"].isoformat(),
        "stack": row["stack"],
    }


@app.post("/pessoas", status_code=201)
async def create_person(request: Request):
    try:
        data = await request.json()
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(400, "Invalid JSON") from None
    nickname, name, birth, stack = validate_person(data)
    person_id = uuid4()
    search = [value.casefold() for value in [nickname, name, *(stack or [])]]
    async with request.app.state.pool.acquire() as connection:
        inserted = await connection.fetchval(
                """INSERT INTO pessoas (id, apelido, nome, nascimento, stack, busca)
                   VALUES ($1, $2, $3, $4, $5, $6)
                   ON CONFLICT (apelido) DO NOTHING RETURNING id""",
                person_id, nickname, name, birth, stack, search,
            )
    if inserted is None:
        raise HTTPException(422, "Duplicate apelido")
    return Response(status_code=201, headers={"Location": f"/pessoas/{person_id}"})


@app.get("/pessoas")
async def search_people(request: Request):
    term = request.query_params.get("t")
    if term is None:
        raise HTTPException(400, "Query parameter t is required")
    folded = term.casefold()
    exact = """EXISTS (SELECT 1 FROM unnest(busca) AS field(value)
                        WHERE strpos(field.value, $1) > 0)"""
    async with request.app.state.pool.acquire() as connection:
        if os.getenv("SEARCH_INDEX_ENABLED", "1") == "1" and len(folded) >= 3:
            escape = chr(92)
            escaped = folded.replace(escape, escape * 2).replace("%", escape + "%").replace("_", escape + "_")
            rows = await connection.fetch(
                f"""SELECT id, apelido, nome, nascimento, stack FROM pessoas
                    WHERE rinha_search(busca) LIKE $2 AND {exact} LIMIT 50""",
                folded, f"%{escaped}%",
            )
        else:
            rows = await connection.fetch(
                f"""SELECT id, apelido, nome, nascimento, stack FROM pessoas
                    WHERE {exact} LIMIT 50""", folded,
            )
    return [person_json(row) for row in rows]


@app.get("/pessoas/{person_id}")
async def get_person(person_id: UUID, request: Request):
    async with request.app.state.pool.acquire() as connection:
        row = await connection.fetchrow(
            "SELECT id, apelido, nome, nascimento, stack FROM pessoas WHERE id = $1",
            person_id,
        )
    if row is None:
        raise HTTPException(404, "Person not found")
    return person_json(row)


@app.get("/contagem-pessoas", response_class=PlainTextResponse)
async def count_people(request: Request):
    async with request.app.state.pool.acquire() as connection:
        count = await connection.fetchval("SELECT count(*) FROM pessoas")
    return str(count)
