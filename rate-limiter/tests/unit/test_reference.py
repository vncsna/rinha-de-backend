from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from app.core.algorithms import (
    WindowState,
    estimate_count,
    evaluate_reference,
    milliseconds_until_allowed,
    normalize_state,
)

WINDOW_MS = 60_000
NOW_MS = 1_767_000_030_000  # elapsed = 30_000 (halfway)
WINDOW_START = 1_767_000_000_000


def state(prev: int, curr: int, ws: int = WINDOW_START) -> WindowState:
    return WindowState(ws, prev, curr)


def test_empty_key_first_request():
    decision = evaluate_reference(
        NOW_MS, None, limit=60, window_ms=WINDOW_MS, cost=1, record_denied=False
    )
    assert decision.allowed is True
    assert decision.remaining == 59
    assert decision.reset_ms == 30_000
    assert decision.retry_after_ms == 0
    assert decision.new_state == WindowState(WINDOW_START, 0, 1)


def test_allow_with_weighted_previous():
    d = evaluate_reference(
        NOW_MS, state(40, 19), limit=60, window_ms=WINDOW_MS, cost=1, record_denied=False
    )
    assert d.allowed is True
    assert d.remaining == 20
    assert d.new_state == WindowState(WINDOW_START, 40, 20)


def test_deny_does_not_write_unless_record_denied():
    d = evaluate_reference(
        NOW_MS, state(40, 20), limit=40, window_ms=WINDOW_MS, cost=1, record_denied=False
    )
    assert d.allowed is False
    assert d.remaining == 0
    assert d.retry_after_ms == 1500
    assert d.new_state == WindowState(WINDOW_START, 40, 20)

    recorded = evaluate_reference(
        NOW_MS, state(50, 35), limit=60, window_ms=WINDOW_MS, cost=1, record_denied=True
    )
    assert recorded.allowed is False
    assert recorded.new_state.current_count == 36
    assert recorded.retry_after_ms == 2400


def test_rollover_and_multi_window_gap():
    rolled = normalize_state(state(30, 12, WINDOW_START - WINDOW_MS), NOW_MS, WINDOW_MS)
    assert rolled == WindowState(WINDOW_START, 12, 0)
    fresh = normalize_state(state(30, 12, WINDOW_START - 2 * WINDOW_MS), NOW_MS, WINDOW_MS)
    assert fresh == WindowState(WINDOW_START, 0, 0)


def test_retry_after_crosses_window_boundary():
    # prev=0, curr=9 at 30s into window, limit 10, cost 1. Cannot fit this
    # window (prev contributes nothing); after the boundary curr becomes prev
    # and decays at 9/60000 per ms: need 0? Actually at boundary estimate=9,
    # +1 = 10 -> allowed exactly at boundary.
    wait = milliseconds_until_allowed(0, 9, WINDOW_MS, 30_000, 10, 1)
    assert wait == 30_000

    # prev=0, curr=10, limit 10, cost 1: after boundary need excess 1 to decay
    # from 10 at 10/60000 per ms -> 6000 ms after boundary.
    wait = milliseconds_until_allowed(0, 10, WINDOW_MS, 30_000, 10, 1)
    assert wait == 30_000 + 6000


def test_first_window_from_empty_allows_exactly_limit():
    state_ = None
    allowed_count = 0
    for _ in range(200):
        decision = evaluate_reference(
            NOW_MS, state_, limit=50, window_ms=WINDOW_MS, cost=1, record_denied=False
        )
        state_ = decision.new_state
        allowed_count += int(decision.allowed)
    assert allowed_count == 50


@given(
    prev=st.integers(min_value=0, max_value=200),
    curr=st.integers(min_value=0, max_value=200),
    elapsed=st.integers(min_value=0, max_value=WINDOW_MS),
    limit=st.integers(min_value=1, max_value=200),
    cost=st.integers(min_value=1, max_value=200),
)
@settings(max_examples=200, deadline=None)
def test_estimate_formula_bounds(prev, curr, elapsed, limit, cost):
    estimate = estimate_count(prev, curr, WINDOW_MS, elapsed)
    assert curr <= estimate <= prev + curr
    wait = milliseconds_until_allowed(
        prev, curr, WINDOW_MS, elapsed, limit, cost
    )
    assert wait >= 0
    if estimate + cost <= limit:
        assert wait == 0


def test_random_traffic_never_exceeds_documented_two_x_bound():
    """Compare against an exact sliding-log oracle over random request bursts."""

    import random

    rng = random.Random(42)
    now = 1_767_000_000_000
    limit = 10
    state_: WindowState | None = None
    allowed_times: list[int] = []
    # Simulate 3000 requests with random inter-arrival times over 50 windows.
    for _ in range(3000):
        now += rng.randint(1, 400)
        decision = evaluate_reference(
            now, state_, limit=limit, window_ms=WINDOW_MS, cost=1, record_denied=False
        )
        state_ = decision.new_state
        if decision.allowed:
            allowed_times.append(now)

        # Exact count of allowed requests in the trailing window.
        cutoff = now - WINDOW_MS
        while allowed_times and allowed_times[0] <= cutoff:
            allowed_times.pop(0)
        # Sliding-window counter can over-admit up to the documented 2x cap.
        assert len(allowed_times) <= 2 * limit


def test_smooth_traffic_stays_within_limit():
    """Evenly spaced requests at the limit rate never exceed the limit."""

    limit = 10
    now = 1_767_000_000_000
    spacing = WINDOW_MS // limit
    state_: WindowState | None = None
    allowed_times: list[int] = []
    for step in range(100):
        current = now + step * spacing
        decision = evaluate_reference(
            current, state_, limit=limit, window_ms=WINDOW_MS, cost=1, record_denied=False
        )
        state_ = decision.new_state
        if decision.allowed:
            allowed_times.append(current)
        cutoff = current - WINDOW_MS
        while allowed_times and allowed_times[0] <= cutoff:
            allowed_times.pop(0)
        assert len(allowed_times) <= limit
