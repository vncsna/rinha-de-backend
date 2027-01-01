"""Thin client SDK and FastAPI middleware helper for the rate limiter service."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Sequence

import httpx
from starlette.requests import Request
from starlette.responses import JSONResponse

CheckBuilder = Callable[[Request], Sequence["CheckSpec"]]
NextHandler = Callable[[Request], Awaitable[Any]]


@dataclass(frozen=True)
class CheckSpec:
    policy: str
    key: str
    cost: int | None = None


@dataclass(frozen=True)
class ClientResult:
    policy: str
    allowed: bool
    limit: int
    remaining: int
    reset_ms: int
    retry_after_ms: int


@dataclass(frozen=True)
class Decision:
    allowed: bool
    results: tuple[ClientResult, ...]


class RateLimiterClient:
    def __init__(
        self,
        base_url: str,
        *,
        timeout: float = 0.1,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._client = httpx.AsyncClient(
            base_url=base_url, timeout=timeout, transport=transport
        )

    async def check(self, checks: Sequence[CheckSpec]) -> Decision:
        payload_checks: list[dict[str, Any]] = []
        for spec in checks:
            item: dict[str, Any] = {"policy": spec.policy, "key": spec.key}
            if spec.cost is not None:
                item["cost"] = spec.cost
            payload_checks.append(item)
        response = await self._client.post("/v1/check", json={"checks": payload_checks})
        response.raise_for_status()
        data = response.json()
        results = tuple(ClientResult(**row) for row in data["results"])
        return Decision(allowed=bool(data["allowed"]), results=results)

    async def close(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> "RateLimiterClient":
        return self

    async def __aexit__(self, *_exc_info: object) -> None:
        await self.close()


def _limiting_result(decision: Decision) -> ClientResult | None:
    for result in decision.results:
        if not result.allowed:
            return result
    if not decision.results:
        return None
    return min(decision.results, key=lambda result: result.remaining)


def rate_limit_headers(decision: Decision) -> dict[str, str]:
    chosen = _limiting_result(decision)
    if chosen is None:
        return {}
    reset_seconds = max(0, math.ceil(chosen.reset_ms / 1000))
    return {
        "RateLimit-Limit": str(chosen.limit),
        "RateLimit-Remaining": str(max(0, chosen.remaining)),
        "RateLimit-Reset": str(reset_seconds),
        "RateLimit-Policy": f'"{chosen.policy}";q={chosen.limit}',
    }


def default_client_ip(request: Request) -> str | None:
    """Return the direct connection IP.

    This is only trustworthy when the app is behind a known proxy layer; do not
    read arbitrary X-Forwarded-For headers here. Deployments behind a trusted
    proxy should pass their own ``client_ip`` resolver to ``request_checks``.
    """

    if request.client is None:
        return None
    return request.client.host


def request_checks(
    *,
    api_key_policy: str | None = None,
    ip_policy: str | None = None,
    api_key_header: str = "x-api-key",
    client_ip: Callable[[Request], str | None] = default_client_ip,
    cost: int | None = None,
) -> CheckBuilder:
    """Build the common API-key + IP check list for a request."""

    def build(request: Request) -> list[CheckSpec]:
        specs: list[CheckSpec] = []
        if api_key_policy is not None:
            api_key = request.headers.get(api_key_header)
            if api_key:
                specs.append(CheckSpec(api_key_policy, api_key, cost))
        if ip_policy is not None:
            ip = client_ip(request)
            if ip:
                specs.append(CheckSpec(ip_policy, ip, cost))
        return specs

    return build


def rate_limit_middleware(
    client: RateLimiterClient,
    build_checks: CheckBuilder,
    *,
    fail_mode: str = "open",
) -> Callable[[Request, NextHandler], Awaitable[Any]]:
    if fail_mode not in {"open", "closed"}:
        raise ValueError("fail_mode must be 'open' or 'closed'")

    async def middleware(request: Request, call_next: NextHandler) -> Any:
        specs = build_checks(request)
        if not specs:
            return await call_next(request)

        try:
            decision = await client.check(specs)
        except (httpx.HTTPError, ValueError):
            if fail_mode == "closed":
                return JSONResponse(
                    {"detail": "rate limiter unavailable"},
                    status_code=429,
                    headers={"Retry-After": "1"},
                )
            return await call_next(request)

        headers = rate_limit_headers(decision)
        if not decision.allowed:
            limiting = _limiting_result(decision)
            retry_after_ms = limiting.retry_after_ms if limiting else 1000
            headers["Retry-After"] = str(max(1, math.ceil(retry_after_ms / 1000)))
            return JSONResponse(
                {"detail": "rate limit exceeded"},
                status_code=429,
                headers=headers,
            )

        response = await call_next(request)
        for name, value in headers.items():
            response.headers[name] = value
        return response

    return middleware
