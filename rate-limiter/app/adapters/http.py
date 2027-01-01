from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from ..core.limiter import InvalidCheckError, RateLimiter, UnknownPolicyError
from ..core.models import CheckInput
from ..core.store.base import RateStore
from ..core.store.redis import RedisRateStore
from ..policy_source import build_provider
from ..policy_source.base import SnapshotProvider
from ..settings import Settings

logger = logging.getLogger(__name__)

MAX_CHECKS_PER_REQUEST = 16


class CheckRequestItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    policy: str = Field(min_length=1, max_length=128)
    key: str = Field(min_length=1, max_length=256)
    cost: int | None = Field(default=None, ge=1, le=10_000)


class CheckRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    checks: list[CheckRequestItem] = Field(min_length=1, max_length=MAX_CHECKS_PER_REQUEST)


class CheckResultModel(BaseModel):
    policy: str
    allowed: bool
    limit: int
    remaining: int
    reset_ms: int
    retry_after_ms: int


class CheckResponse(BaseModel):
    allowed: bool
    results: list[CheckResultModel]


def _sanitize_validation_errors(exc: RequestValidationError) -> list[dict[str, Any]]:
    """Strip raw inputs from pydantic errors so keys never echo back."""

    cleaned: list[dict[str, Any]] = []
    for error in exc.errors():
        cleaned.append(
            {
                "loc": list(error.get("loc", [])),
                "msg": error.get("msg", "invalid value"),
                "type": error.get("type", "value_error"),
            }
        )
    return cleaned


def create_app(
    settings: Settings | None = None,
    *,
    store: RateStore | None = None,
    provider: SnapshotProvider | None = None,
) -> FastAPI:
    resolved_settings = settings or Settings.from_env()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        active_provider = provider or build_provider(resolved_settings)
        owns_store = store is None
        active_store: RateStore = store or RedisRateStore(
            resolved_settings.redis_url,
            timeout_ms=resolved_settings.redis_timeout_ms,
            max_connections=resolved_settings.redis_max_connections,
        )
        limiter = RateLimiter(active_provider, active_store)

        app.state.settings = resolved_settings
        app.state.provider = active_provider
        app.state.store = active_store
        app.state.limiter = limiter
        app.state.grpc_server = None
        app.state.grpc_port = None

        await active_provider.start()
        grpc_server = None
        try:
            if resolved_settings.grpc_port is not None:
                from .envoy_rls import start_grpc_server

                grpc_server, bound_port = await start_grpc_server(
                    limiter,
                    active_provider,
                    host=resolved_settings.grpc_host,
                    port=resolved_settings.grpc_port,
                )
                app.state.grpc_server = grpc_server
                app.state.grpc_port = bound_port
            yield
        finally:
            if grpc_server is not None:
                await grpc_server.stop(grace=1.0)
            await active_provider.stop()
            if owns_store:
                await active_store.close()

    app = FastAPI(title="Rate Limiter", version="0.1.0", lifespan=lifespan)

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(
        _request, exc: RequestValidationError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=400,
            content={"detail": _sanitize_validation_errors(exc)},
        )

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz")
    async def readyz() -> JSONResponse:
        snapshot = app.state.provider.snapshot()
        redis_ok = await app.state.store.ping()
        ready = snapshot is not None and not snapshot.is_default
        payload = {
            "ready": ready,
            "revision": snapshot.revision if snapshot is not None else None,
            "default_snapshot": snapshot.is_default if snapshot is not None else True,
            "redis": "ok" if redis_ok else "unavailable",
            "grpc_port": app.state.grpc_port,
        }
        return JSONResponse(status_code=200 if ready else 503, content=payload)

    @app.post("/v1/check", response_model=CheckResponse)
    async def check_rate_limit(body: CheckRequest) -> CheckResponse:
        inputs = [CheckInput(policy=c.policy, key=c.key, cost=c.cost) for c in body.checks]
        try:
            evaluation = await app.state.limiter.evaluate(inputs)
        except UnknownPolicyError as exc:
            raise HTTPException(status_code=404, detail=f"unknown policy: {exc}") from exc
        except InvalidCheckError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        return CheckResponse(
            allowed=evaluation.allowed,
            results=[CheckResultModel(**result.__dict__) for result in evaluation.results],
        )

    return app
