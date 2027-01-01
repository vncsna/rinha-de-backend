from __future__ import annotations

from typing import Sequence

from .identity import IdentityError, hash_api_key, normalize_ip
from .models import BatchEvaluation, CheckInput, CheckResult, Policy, PolicySnapshot
from .store.base import ActiveCheck, RateStore, StoreError, StoreOutcome

MAX_COST = 10_000


class UnknownPolicyError(LookupError):
    """The requested policy id is not in the current snapshot."""


class InvalidCheckError(ValueError):
    """A check carries an invalid cost, identity, or duplicates another check."""


class RateLimiter:
    """Resolves checks against the policy snapshot and evaluates them atomically."""

    def __init__(self, snapshot_provider, store: RateStore) -> None:
        self._snapshot_provider = snapshot_provider
        self._store = store

    @staticmethod
    def redis_key(policy: Policy, identity: str) -> str:
        return f"rl:{policy.id}:{policy.algorithm}:{identity}"

    @staticmethod
    def _resolve_identity(policy: Policy, raw_key: str) -> str:
        if policy.identity == "api_key":
            return hash_api_key(raw_key)
        return normalize_ip(raw_key, policy.mask)

    async def evaluate(
        self,
        checks: Sequence[CheckInput],
        *,
        skip_unresolved: bool = False,
    ) -> BatchEvaluation:
        snapshot: PolicySnapshot = self._snapshot_provider.snapshot()
        results: list[CheckResult | None] = [None] * len(checks)
        active: list[tuple[int, Policy, ActiveCheck]] = []
        seen_keys: set[str] = set()

        for index, item in enumerate(checks):
            policy = snapshot.get(item.policy)
            if policy is None:
                if skip_unresolved:
                    results[index] = CheckResult(item.policy, True, 0, 0, 0, 0)
                    continue
                raise UnknownPolicyError(item.policy)

            if not policy.enabled:
                results[index] = CheckResult(
                    policy.id, True, policy.limit, policy.limit, policy.window_ms, 0
                )
                continue

            cost = policy.cost_default if item.cost is None else item.cost
            if isinstance(cost, bool) or not isinstance(cost, int) or not 1 <= cost <= MAX_COST:
                if skip_unresolved:
                    results[index] = CheckResult(policy.id, True, 0, 0, 0, 0)
                    continue
                raise InvalidCheckError(f"invalid cost for policy {policy.id!r}")

            try:
                identity = self._resolve_identity(policy, item.key)
            except IdentityError as exc:
                if skip_unresolved:
                    results[index] = CheckResult(policy.id, True, 0, 0, 0, 0)
                    continue
                raise InvalidCheckError(str(exc)) from exc

            key = self.redis_key(policy, identity)
            if key in seen_keys:
                raise InvalidCheckError("duplicate policy/identity check in batch")
            seen_keys.add(key)

            active.append(
                (
                    index,
                    policy,
                    ActiveCheck(
                        key=key,
                        limit=policy.limit,
                        window_ms=policy.window_ms,
                        cost=cost,
                        record_denied=policy.count_denied,
                    ),
                )
            )

        if active:
            outcomes: list[StoreOutcome] | None
            try:
                outcomes = await self._store.evaluate_batch([ac for _, _, ac in active])
            except StoreError:
                outcomes = None

            for position, (index, policy, _ac) in enumerate(active):
                if outcomes is None:
                    results[index] = self._fail_mode_result(policy)
                else:
                    outcome = outcomes[position]
                    results[index] = CheckResult(
                        policy=policy.id,
                        allowed=outcome.allowed,
                        limit=outcome.limit,
                        remaining=outcome.remaining,
                        reset_ms=outcome.reset_ms,
                        retry_after_ms=outcome.retry_after_ms,
                    )

        final_results = tuple(result for result in results if result is not None)
        return BatchEvaluation(
            allowed=all(result.allowed for result in final_results),
            results=final_results,
        )

    @staticmethod
    def _fail_mode_result(policy: Policy) -> CheckResult:
        if policy.fail_mode == "closed":
            return CheckResult(
                policy=policy.id,
                allowed=False,
                limit=policy.limit,
                remaining=0,
                reset_ms=policy.window_ms,
                retry_after_ms=policy.window_ms,
            )
        return CheckResult(
            policy=policy.id,
            allowed=True,
            limit=policy.limit,
            remaining=policy.limit,
            reset_ms=policy.window_ms,
            retry_after_ms=0,
        )
