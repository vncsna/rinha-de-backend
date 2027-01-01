"""Envoy external rate limit service (RLS) gRPC adapter."""

from __future__ import annotations

import math
from typing import Mapping

import grpc
from google.protobuf import duration_pb2, wrappers_pb2

from ..core.limiter import InvalidCheckError, RateLimiter
from ..core.models import BatchEvaluation, CheckInput, CheckResult, Policy
from ..core.models import PolicySnapshot
from .proto import envoy_rls_pb2, envoy_rls_pb2_grpc

API_KEY_ENTRY_KEYS = ("x-api-key",)
IP_ENTRY_KEYS = ("remote_address", "masked_remote_address")

_UNSUPPORTED_QUOTA_MODES = {
    envoy_rls_pb2.CHECK: "CHECK",
    envoy_rls_pb2.CONSUME: "CONSUME",
}


def _identity_value(policy: Policy, entries: Mapping[str, str]) -> str | None:
    keys = API_KEY_ENTRY_KEYS if policy.identity == "api_key" else IP_ENTRY_KEYS
    for key in keys:
        value = entries.get(key)
        if value:
            return value
    return None


def _duration_from_ms(milliseconds: int) -> duration_pb2.Duration:
    milliseconds = max(0, int(milliseconds))
    return duration_pb2.Duration(
        seconds=milliseconds // 1000,
        nanos=(milliseconds % 1000) * 1_000_000,
    )


def _current_limit(policy: Policy) -> envoy_rls_pb2.RateLimitResponse.RateLimit:
    return envoy_rls_pb2.RateLimitResponse.RateLimit(
        name=policy.id,
        requests_per_unit=policy.limit,
        unit=envoy_rls_pb2.RateLimitResponse.RateLimit.SECOND,
        unit_multiplier=wrappers_pb2.UInt32Value(value=policy.window_seconds),
    )


class EnvoyRlsServicer(envoy_rls_pb2_grpc.RateLimitServiceServicer):
    def __init__(self, limiter: RateLimiter, snapshot_provider) -> None:
        self._limiter = limiter
        self._snapshot_provider = snapshot_provider

    async def ShouldRateLimit(self, request, context):  # noqa: N802 (gRPC name)
        if request.quota_mode in _UNSUPPORTED_QUOTA_MODES:
            await context.abort(
                grpc.StatusCode.INVALID_ARGUMENT,
                f"quota_mode {_UNSUPPORTED_QUOTA_MODES[request.quota_mode]} is not supported; "
                "use DEFAULT / CHECK_AND_CONSUME",
            )

        snapshot: PolicySnapshot = self._snapshot_provider.snapshot()
        request_hits = request.hits_addend if request.hits_addend > 0 else 1
        check_inputs: list[CheckInput] = []
        descriptor_indexes: list[list[int]] = []
        descriptor_policies: list[list[Policy]] = []

        for descriptor in request.descriptors:
            entries = {entry.key: entry.value for entry in descriptor.entries}
            cost = request_hits
            if descriptor.HasField("hits_addend") and descriptor.hits_addend.value > 0:
                cost = int(descriptor.hits_addend.value)

            indexes: list[int] = []
            policies: list[Policy] = []
            for policy in snapshot.match_envoy(request.domain, entries):
                raw_identity = _identity_value(policy, entries)
                if raw_identity is None:
                    continue
                indexes.append(len(check_inputs))
                policies.append(policy)
                check_inputs.append(
                    CheckInput(policy=policy.id, key=raw_identity, cost=cost)
                )
            descriptor_indexes.append(indexes)
            descriptor_policies.append(policies)

        try:
            if check_inputs:
                evaluation = await self._limiter.evaluate(check_inputs, skip_unresolved=True)
            else:
                evaluation = BatchEvaluation(allowed=True, results=())
        except InvalidCheckError as exc:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(exc))
            raise  # unreachable, keeps type checkers happy

        statuses: list[envoy_rls_pb2.RateLimitResponse.DescriptorStatus] = []
        all_ok = True
        max_retry_after_ms = 0
        for indexes, policies in zip(descriptor_indexes, descriptor_policies):
            status = envoy_rls_pb2.RateLimitResponse.DescriptorStatus()
            policy_by_id = {policy.id: policy for policy in policies}
            entries_results: list[CheckResult] = [
                evaluation.results[index] for index in indexes
            ]
            failing = [result for result in entries_results if not result.allowed]
            usable = [result for result in entries_results if result.limit > 0]

            if failing:
                all_ok = False
                chosen = max(failing, key=lambda result: result.retry_after_ms)
                max_retry_after_ms = max(max_retry_after_ms, chosen.retry_after_ms)
                status.code = envoy_rls_pb2.RateLimitResponse.OVER_LIMIT
                status.limit_remaining = 0
                status.duration_until_reset.CopyFrom(_duration_from_ms(chosen.retry_after_ms))
                policy = policy_by_id.get(chosen.policy)
                if policy is not None:
                    status.current_limit.CopyFrom(_current_limit(policy))
            else:
                status.code = envoy_rls_pb2.RateLimitResponse.OK
                if usable:
                    chosen = min(usable, key=lambda result: result.remaining)
                    status.limit_remaining = max(0, chosen.remaining)
                    status.duration_until_reset.CopyFrom(_duration_from_ms(chosen.reset_ms))
                    policy = policy_by_id.get(chosen.policy)
                    if policy is not None:
                        status.current_limit.CopyFrom(_current_limit(policy))
            statuses.append(status)

        response_headers: list[envoy_rls_pb2.HeaderValue] = []
        if not all_ok:
            # Older Envoy releases lack enable_retry_after_header, so return
            # Retry-After through the standard response_headers_to_add field.
            retry_after_seconds = max(1, math.ceil(max_retry_after_ms / 1000))
            response_headers.append(
                envoy_rls_pb2.HeaderValue(
                    key="retry-after", value=str(retry_after_seconds)
                )
            )

        return envoy_rls_pb2.RateLimitResponse(
            overall_code=(
                envoy_rls_pb2.RateLimitResponse.OK
                if all_ok
                else envoy_rls_pb2.RateLimitResponse.OVER_LIMIT
            ),
            statuses=statuses,
            response_headers_to_add=response_headers,
            quota_mode=request.quota_mode,
        )


async def start_grpc_server(
    limiter: RateLimiter,
    snapshot_provider,
    *,
    host: str = "0.0.0.0",
    port: int = 50051,
) -> tuple[grpc.aio.Server, int]:
    server = grpc.aio.server()
    servicer = EnvoyRlsServicer(limiter, snapshot_provider)
    envoy_rls_pb2_grpc.add_RateLimitServiceServicer_to_server(servicer, server)

    try:
        from grpc_health.v1 import health, health_pb2_grpc
        from grpc_health.v1.health import aio as health_aio

        health_servicer = health_aio.HealthServicer()
        health_pb2_grpc.add_HealthServicer_to_server(health_servicer, server)
        await health_servicer.set("", health.HealthCheckResponse.SERVING)
    except Exception:  # health is best-effort
        health_servicer = None
        health = None

    address = f"{host}:{port}"
    bound_port = server.add_insecure_port(address)
    if bound_port == 0:
        raise RuntimeError(f"could not bind gRPC server on {address}")
    await server.start()
    return server, bound_port
