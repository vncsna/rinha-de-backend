from __future__ import annotations

import fnmatch
import re
from types import MappingProxyType
from typing import Any, Iterable, Mapping, Sequence

from .models import (
    FAIL_MODES,
    IDENTITY_KINDS,
    MatchSpec,
    MaskSpec,
    Policy,
    PolicySnapshot,
)

ID_PATTERN = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
ROUTE_PATTERN = re.compile(
    r"^(\*|GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS) /\S*$"
)

_POLICY_FIELDS = {
    "id",
    "enabled",
    "identity",
    "match",
    "algorithm",
    "limit",
    "window_seconds",
    "cost_default",
    "subwindows",
    "count_denied",
    "fail_mode",
    "mask",
}
_MATCH_FIELDS = {"domain", "route", "tier", "descriptor"}
_MASK_FIELDS = {"v4", "v6"}
SUPPORTED_ALGORITHMS = {"sliding_window_counter"}


class PolicyValidationError(ValueError):
    """Raised when a raw policy definition is invalid."""


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _require_str(value: Any, field: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str) or (not allow_empty and not value.strip()):
        raise PolicyValidationError(f"{field} must be a non-empty string")
    return value


def _parse_match(raw: Any) -> MatchSpec:
    if raw is None:
        return MatchSpec()
    if not isinstance(raw, Mapping):
        raise PolicyValidationError("match must be an object")
    unknown = set(raw) - _MATCH_FIELDS
    if unknown:
        raise PolicyValidationError(f"unknown match fields: {sorted(unknown)}")

    domain = raw.get("domain")
    if domain is not None:
        _require_str(domain, "match.domain")

    route = raw.get("route")
    if route is not None:
        _require_str(route, "match.route")
        if not ROUTE_PATTERN.match(route):
            raise PolicyValidationError(
                "match.route must look like 'METHOD /path' (wildcards allowed in the path)"
            )

    tier = raw.get("tier")
    tier_tuple: tuple[str, ...] | None = None
    if tier is not None:
        if not isinstance(tier, list) or not tier:
            raise PolicyValidationError("match.tier must be a non-empty list of strings")
        for item in tier:
            _require_str(item, "match.tier[]")
        tier_tuple = tuple(tier)

    descriptor = raw.get("descriptor")
    descriptor_map: Mapping[str, str] | None = None
    if descriptor is not None:
        if not isinstance(descriptor, Mapping) or not descriptor:
            raise PolicyValidationError(
                "match.descriptor must be a non-empty object of string values"
            )
        clean: dict[str, str] = {}
        for key, value in descriptor.items():
            _require_str(key, "match.descriptor key")
            _require_str(value, "match.descriptor value")
            clean[key] = value
        descriptor_map = MappingProxyType(clean)

    return MatchSpec(
        domain=domain,
        route=route,
        tier=tier_tuple,
        descriptor=descriptor_map,
    )


def _parse_mask(raw: Any) -> MaskSpec | None:
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise PolicyValidationError("mask must be an object with v4 and/or v6")
    unknown = set(raw) - _MASK_FIELDS
    if unknown:
        raise PolicyValidationError(f"unknown mask fields: {sorted(unknown)}")
    v4 = raw.get("v4")
    v6 = raw.get("v6")
    if v4 is None and v6 is None:
        raise PolicyValidationError("mask must define at least one of v4/v6")
    if v4 is not None and (not _is_int(v4) or not 0 <= v4 <= 32):
        raise PolicyValidationError("mask.v4 must be an integer between 0 and 32")
    if v6 is not None and (not _is_int(v6) or not 0 <= v6 <= 128):
        raise PolicyValidationError("mask.v6 must be an integer between 0 and 128")
    return MaskSpec(v4=v4, v6=v6)


def compile_policy(raw: Mapping[str, Any]) -> Policy:
    if not isinstance(raw, Mapping):
        raise PolicyValidationError("policy must be an object")
    unknown = set(raw) - _POLICY_FIELDS
    if unknown:
        raise PolicyValidationError(f"unknown policy fields: {sorted(unknown)}")

    missing = [name for name in ("id", "identity", "limit", "window_seconds") if name not in raw]
    if missing:
        raise PolicyValidationError(f"missing required fields: {missing}")

    policy_id = _require_str(raw["id"], "id")
    if not ID_PATTERN.match(policy_id):
        raise PolicyValidationError(
            "id must match ^[A-Za-z0-9_.:-]{1,64}$"
        )

    identity = raw["identity"]
    if identity not in IDENTITY_KINDS:
        raise PolicyValidationError(
            f"identity must be one of {sorted(IDENTITY_KINDS)}, got {identity!r}"
        )

    algorithm = raw.get("algorithm", "sliding_window_counter")
    if algorithm not in SUPPORTED_ALGORITHMS:
        raise PolicyValidationError(
            f"algorithm {algorithm!r} is not supported (supported: {sorted(SUPPORTED_ALGORITHMS)})"
        )

    limit = raw["limit"]
    if not _is_int(limit) or limit < 1:
        raise PolicyValidationError("limit must be an integer >= 1")

    window_seconds = raw["window_seconds"]
    if not _is_int(window_seconds) or not 1 <= window_seconds <= 86400:
        raise PolicyValidationError("window_seconds must be an integer between 1 and 86400")

    cost_default = raw.get("cost_default", 1)
    if not _is_int(cost_default) or not 1 <= cost_default <= limit:
        raise PolicyValidationError("cost_default must be an integer between 1 and limit")

    subwindows = raw.get("subwindows", 1)
    if not _is_int(subwindows) or subwindows < 1:
        raise PolicyValidationError("subwindows must be an integer >= 1")
    if subwindows != 1:
        raise PolicyValidationError("subwindows > 1 is not implemented yet")

    count_denied = raw.get("count_denied", False)
    if not isinstance(count_denied, bool):
        raise PolicyValidationError("count_denied must be a boolean")

    fail_mode = raw.get("fail_mode", "open")
    if fail_mode not in FAIL_MODES:
        raise PolicyValidationError("fail_mode must be 'open' or 'closed'")

    enabled = raw.get("enabled", True)
    if not isinstance(enabled, bool):
        raise PolicyValidationError("enabled must be a boolean")

    match = _parse_match(raw.get("match"))
    mask = _parse_mask(raw.get("mask"))
    if mask is not None and identity != "ip":
        raise PolicyValidationError("mask is only valid for identity 'ip'")

    return Policy(
        id=policy_id,
        enabled=enabled,
        identity=identity,
        match=match,
        algorithm=algorithm,
        limit=limit,
        window_ms=window_seconds * 1000,
        cost_default=cost_default,
        subwindows=subwindows,
        count_denied=count_denied,
        fail_mode=fail_mode,
        mask=mask,
    )


def build_snapshot(
    raw_policies: Iterable[Mapping[str, Any]],
    *,
    revision: int = 0,
    is_default: bool = False,
) -> PolicySnapshot:
    compiled: dict[str, Policy] = {}
    for raw in raw_policies:
        policy = compile_policy(raw)
        if policy.id in compiled:
            raise PolicyValidationError(f"duplicate policy id: {policy.id}")
        compiled[policy.id] = policy
    return PolicySnapshot(
        policies=MappingProxyType(compiled),
        revision=revision,
        is_default=is_default,
    )


def http_matches(
    policy: Policy, domain: str, route: str, tier: str | None = None
) -> bool:
    match = policy.match
    if match.descriptor is not None:
        # Descriptor selectors only apply to the Envoy adapter.
        return False
    if match.domain is not None and match.domain != domain:
        return False
    if match.route is not None and not fnmatch.fnmatchcase(route, match.route):
        return False
    if match.tier is not None and (tier is None or tier not in match.tier):
        return False
    return True


def envoy_matches(
    policy: Policy, domain: str, entries: Mapping[str, str]
) -> bool:
    match = policy.match
    if match.domain is not None and match.domain != domain:
        return False
    if match.route is not None:
        # HTTP route selectors are evaluated by the HTTP adapter/SDK, not Envoy.
        return False
    if match.descriptor is not None:
        for key, value in match.descriptor.items():
            if entries.get(key) != value:
                return False
    if match.tier is not None:
        entry_tier = entries.get("tier")
        if entry_tier is None or entry_tier not in match.tier:
            return False
    return True
