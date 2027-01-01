from __future__ import annotations

from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Literal, Mapping

IdentityKind = Literal["api_key", "ip"]
FailMode = Literal["open", "closed"]
AlgorithmName = Literal["sliding_window_counter"]

IDENTITY_KINDS: tuple[str, ...] = ("api_key", "ip")
FAIL_MODES: tuple[str, ...] = ("open", "closed")


@dataclass(frozen=True)
class MaskSpec:
    v4: int | None = None
    v6: int | None = None


@dataclass(frozen=True)
class MatchSpec:
    domain: str | None = None
    route: str | None = None
    tier: tuple[str, ...] | None = None
    descriptor: Mapping[str, str] | None = None


@dataclass(frozen=True)
class Policy:
    id: str
    enabled: bool
    identity: IdentityKind
    match: MatchSpec
    algorithm: str
    limit: int
    window_ms: int
    cost_default: int = 1
    subwindows: int = 1
    count_denied: bool = False
    fail_mode: FailMode = "open"
    mask: MaskSpec | None = None

    @property
    def window_seconds(self) -> int:
        return self.window_ms // 1000


@dataclass(frozen=True)
class CheckInput:
    """A raw check requested by a caller (HTTP /v1/check or Envoy adapter)."""

    policy: str
    key: str
    cost: int | None = None


@dataclass(frozen=True)
class CheckResult:
    policy: str
    allowed: bool
    limit: int
    remaining: int
    reset_ms: int
    retry_after_ms: int


@dataclass(frozen=True)
class BatchEvaluation:
    allowed: bool
    results: tuple[CheckResult, ...]


@dataclass(frozen=True)
class PolicySnapshot:
    policies: Mapping[str, Policy] = field(
        default_factory=lambda: MappingProxyType({})
    )
    revision: int = 0
    is_default: bool = True

    def get(self, policy_id: str) -> Policy | None:
        return self.policies.get(policy_id)

    def match_http(
        self, domain: str, route: str, tier: str | None = None
    ) -> tuple[Policy, ...]:
        from .policies import http_matches

        return tuple(
            policy
            for policy in self.policies.values()
            if policy.enabled and http_matches(policy, domain, route, tier)
        )

    def match_envoy(
        self, domain: str, entries: Mapping[str, str]
    ) -> tuple[Policy, ...]:
        from .policies import envoy_matches

        return tuple(
            policy
            for policy in self.policies.values()
            if policy.enabled and envoy_matches(policy, domain, entries)
        )


EMPTY_SNAPSHOT = PolicySnapshot()
