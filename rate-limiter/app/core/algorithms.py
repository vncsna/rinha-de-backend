"""Pure-Python reference implementation of the sliding-window counter.

This mirrors ``app/core/store/scripts/check_batch.lua`` and is used for
deterministic unit tests and property tests. Keep the two in sync.
"""

from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass(frozen=True)
class WindowState:
    window_start_ms: int
    previous_count: int
    current_count: int


@dataclass(frozen=True)
class ReferenceDecision:
    allowed: bool
    new_state: WindowState
    limit: int
    remaining: int
    reset_ms: int
    retry_after_ms: int


def estimate_count(
    previous_count: int,
    current_count: int,
    window_ms: int,
    elapsed_ms: int,
) -> float:
    previous_weight = (window_ms - elapsed_ms) / window_ms
    return previous_count * previous_weight + current_count


def normalize_state(
    stored: WindowState | None,
    now_ms: int,
    window_ms: int,
) -> WindowState:
    window_start_ms = (now_ms // window_ms) * window_ms
    if stored is None:
        return WindowState(window_start_ms, 0, 0)
    if stored.window_start_ms == window_start_ms:
        return WindowState(window_start_ms, stored.previous_count, stored.current_count)
    if stored.window_start_ms + window_ms == window_start_ms:
        return WindowState(window_start_ms, stored.current_count, 0)
    return WindowState(window_start_ms, 0, 0)


def milliseconds_until_allowed(
    previous_count: int,
    current_count: int,
    window_ms: int,
    elapsed_ms: int,
    limit: int,
    cost: int,
) -> int:
    excess = (
        estimate_count(previous_count, current_count, window_ms, elapsed_ms)
        + cost
        - limit
    )
    if excess <= 0:
        return 0

    if previous_count > 0:
        wait_within_window_ms = math.ceil(excess * window_ms / previous_count)
        if wait_within_window_ms <= window_ms - elapsed_ms:
            return wait_within_window_ms

    wait_to_boundary_ms = window_ms - elapsed_ms
    excess_at_boundary = current_count + cost - limit
    if excess_at_boundary <= 0 or current_count <= 0:
        return wait_to_boundary_ms

    wait_after_boundary_ms = math.ceil(
        excess_at_boundary * window_ms / current_count
    )
    return wait_to_boundary_ms + wait_after_boundary_ms


def evaluate_reference(
    now_ms: int,
    stored: WindowState | None,
    *,
    limit: int,
    window_ms: int,
    cost: int,
    record_denied: bool,
) -> ReferenceDecision:
    """Evaluate one check, mirroring the single-check semantics of the Lua script.

    In a batch, the caller applies the all-or-nothing rule: only consume when
    every check allowed. ``record_denied`` records a denied hit for this check.
    """

    state = normalize_state(stored, now_ms, window_ms)
    elapsed_ms = now_ms - state.window_start_ms
    estimate = estimate_count(
        state.previous_count, state.current_count, window_ms, elapsed_ms
    )
    allowed = estimate + cost <= limit

    new_current = state.current_count
    if allowed or record_denied:
        new_current += cost

    new_state = WindowState(state.window_start_ms, state.previous_count, new_current)
    used = estimate_count(
        new_state.previous_count, new_state.current_count, window_ms, elapsed_ms
    )
    remaining = max(0, math.floor(limit - used))
    retry_after_ms = 0
    if not allowed:
        retry_after_ms = milliseconds_until_allowed(
            new_state.previous_count,
            new_state.current_count,
            window_ms,
            elapsed_ms,
            limit,
            cost,
        )

    return ReferenceDecision(
        allowed=allowed,
        new_state=new_state,
        limit=limit,
        remaining=remaining,
        reset_ms=window_ms - elapsed_ms,
        retry_after_ms=retry_after_ms,
    )
