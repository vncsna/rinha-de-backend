from __future__ import annotations

import grpc
import pytest

from app.adapters.http import create_app
from app.adapters.proto import envoy_rls_pb2, envoy_rls_pb2_grpc
from app.settings import Settings
from tests.conftest import REDIS_URL, write_policy_file

pytestmark = pytest.mark.integration


async def test_in_process_grpc_server_serves_rls_and_health(tmp_path, redis_client):
    policy_path = write_policy_file(
        tmp_path / "policies.json",
        [
            {
                "id": "apikey.read",
                "identity": "api_key",
                "match": {"domain": "api", "descriptor": {"generic_key": "api.read"}},
                "limit": 2,
                "window_seconds": 60,
            }
        ],
    )
    settings = Settings(
        redis_url=REDIS_URL,
        policy_file=str(policy_path),
        grpc_host="127.0.0.1",
        grpc_port=0,  # ephemeral port
        redis_timeout_ms=200,
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        port = app.state.grpc_port
        assert port and port > 0
        async with grpc.aio.insecure_channel(f"127.0.0.1:{port}") as channel:
            stub = envoy_rls_pb2_grpc.RateLimitServiceStub(channel)
            request = envoy_rls_pb2.RateLimitRequest(
                domain="api",
                descriptors=[
                    envoy_rls_pb2.RateLimitDescriptor(
                        entries=[
                            envoy_rls_pb2.RateLimitDescriptor.Entry(
                                key="generic_key", value="api.read"
                            ),
                            envoy_rls_pb2.RateLimitDescriptor.Entry(
                                key="x-api-key", value="sk_grpc_key"
                            ),
                        ]
                    )
                ],
            )
            first = await stub.ShouldRateLimit(request)
            assert first.overall_code == envoy_rls_pb2.RateLimitResponse.OK
            assert first.statuses[0].limit_remaining == 1

            second = await stub.ShouldRateLimit(request)
            assert second.overall_code == envoy_rls_pb2.RateLimitResponse.OK
            assert second.statuses[0].limit_remaining == 0

            third = await stub.ShouldRateLimit(request)
            assert third.overall_code == envoy_rls_pb2.RateLimitResponse.OVER_LIMIT
            headers = {h.key: h.value for h in third.response_headers_to_add}
            assert int(headers["retry-after"]) >= 1

            try:
                from grpc_health.v1 import health_pb2, health_pb2_grpc

                health_stub = health_pb2_grpc.HealthStub(channel)
                health = await health_stub.Check(health_pb2.HealthCheckRequest(service=""))
                assert health.status == health_pb2.HealthCheckResponse.SERVING
            except ImportError:  # pragma: no cover
                pass
