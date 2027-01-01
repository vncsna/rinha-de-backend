from __future__ import annotations

import os

from fastapi import FastAPI, Request

app = FastAPI(title="echo backend")

INSTANCE_NAME = os.environ.get("INSTANCE_NAME", "api")


@app.get("/{path:path}")
@app.post("/{path:path}")
async def echo(path: str, request: Request) -> dict[str, object]:
    return {
        "path": "/" + path,
        "method": request.method,
        "api_key_present": "x-api-key" in request.headers,
        "instance": INSTANCE_NAME,
    }
