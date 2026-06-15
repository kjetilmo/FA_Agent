"""Tests for fabot.tools.pid_tuning_scorer.

The scorer is the analysis half of the lessons-learned PID-tuning
protocol — a small Ziegler-Nichols-style grid scored on classic
step-response metrics. These tests pin the metric definitions
(overshoot, settling time, ITAE, oscillation count, saturation),
the acceptance gate, and the grid ranker.

Source lesson:
``runs/north-sea-lean-gas-tieback/lessons-learned.md`` 2026-06-01
*well-tubing-depletion (PID tuning pilot)*.
"""

from __future__ import annotations

import numpy as np
import pytest

from fabot.tools.pid_tuning_scorer import (
    AcceptanceCriteria,
    score_step_response,
    select_best,
)


def _ramp_to_setpoint(
    sp: float,
    *,
    duration_s: float = 1000.0,
    dt: float = 10.0,
    rise_time_s: float = 300.0,
    overshoot_pct: float = 10.0,
    settle_time_s: float = 600.0,
) -> tuple[np.ndarray, np.ndarray]:
    """A clean exponential approach with an overshoot bump.

    Underdamped 2nd-order-ish shape: rises through the setpoint,
    overshoots, and decays back to the setpoint by ``settle_time_s``.
    """
    t = np.arange(0.0, duration_s + dt, dt)
    # Underdamped step: y = sp * (1 - exp(-t/tau) * cos(omega t))
    tau = rise_time_s / 3.0
    omega = np.pi / settle_time_s
    decay = np.exp(-t / tau)
    q = sp * (1.0 - decay * np.cos(omega * t))
    # Force the peak to match the requested overshoot.
    current_peak = float(np.max(q))
    desired_peak = sp * (1.0 + overshoot_pct / 100.0)
    if current_peak > sp:
        # Rescale only the part above the setpoint.
        above = np.maximum(q - sp, 0.0)
        scale = (desired_peak - sp) / (current_peak - sp)
        q = sp + above * scale + np.minimum(q - sp, 0.0)
    return t, q


def test_settled_step_response_passes_default_criteria():
    sp = 23.75
    t, q = _ramp_to_setpoint(sp, overshoot_pct=10.0, settle_time_s=500.0)
    m = score_step_response(time_s=t, flow_kg_s=q, setpoint_kg_s=sp)

    assert m.overshoot_pct == pytest.approx(10.0, abs=0.5)
    assert m.settling_time_s is not None
    assert m.settling_time_s <= 600.0
    assert m.steady_state_error_kg_s < 0.5
    assert m.oscillation_count <= 2
    assert m.saturation_fraction is None  # no opening supplied

    verdict = m.passes(AcceptanceCriteria())
    assert verdict.overall is True
    assert verdict.reasons == ()


def test_excessive_overshoot_is_flagged():
    sp = 23.75
    t, q = _ramp_to_setpoint(sp, overshoot_pct=70.0)
    m = score_step_response(time_s=t, flow_kg_s=q, setpoint_kg_s=sp)

    assert m.overshoot_pct > 30.0
    verdict = m.passes(AcceptanceCriteria())
    assert verdict.overall is False
    assert verdict.overshoot_ok is False
    assert any("overshoot" in r for r in verdict.reasons)


def test_undertuned_pid_never_reaches_setpoint():
    """The lessons-learned failure mode: Kp = 0.002, PID stuck at
    seed opening, flow plateaus at ~11 kg/s instead of 23.75."""
    sp = 23.75
    t = np.arange(0.0, 2000.0 + 10.0, 10.0)
    q = np.full_like(t, 11.0)
    m = score_step_response(time_s=t, flow_kg_s=q, setpoint_kg_s=sp)

    # Never overshoots, never settles inside ±5 % of 23.75.
    assert m.overshoot_pct == 0.0
    assert m.settling_time_s is None
    assert m.steady_state_error_kg_s == pytest.approx(12.75, abs=0.1)

    verdict = m.passes(AcceptanceCriteria())
    assert verdict.overall is False
    assert verdict.settling_ok is False
    assert any("never settled" in r for r in verdict.reasons)


def test_oscillation_count_after_transient_window():
    sp = 10.0
    t = np.arange(0.0, 1000.0 + 1.0, 1.0)
    # Three full cycles of a 0.5 kg/s amplitude sine starting at t=200s.
    q = np.full_like(t, sp)
    mask = t >= 200.0
    q[mask] = sp + 0.5 * np.sin(2 * np.pi * (t[mask] - 200.0) / 200.0)
    m = score_step_response(
        time_s=t, flow_kg_s=q, setpoint_kg_s=sp,
        oscillation_after_s=200.0,
    )
    # 3 full cycles → 6 zero crossings → oscillation_count == 3.
    assert m.oscillation_count == 3


def test_itae_punishes_late_error_more_than_early():
    sp = 10.0
    t = np.arange(0.0, 1000.0 + 10.0, 10.0)
    # Trace A: 1 kg/s error in the first 200 s, settled after.
    q_a = np.full_like(t, sp)
    q_a[t < 200.0] = sp - 1.0
    # Trace B: 1 kg/s error in the last 200 s, clean before.
    q_b = np.full_like(t, sp)
    q_b[t >= 800.0] = sp - 1.0

    m_a = score_step_response(time_s=t, flow_kg_s=q_a, setpoint_kg_s=sp)
    m_b = score_step_response(time_s=t, flow_kg_s=q_b, setpoint_kg_s=sp)
    assert m_b.itae > m_a.itae


def test_saturation_fraction_with_opening_trace():
    sp = 10.0
    t = np.arange(0.0, 1000.0 + 10.0, 10.0)
    q = np.full_like(t, sp)
    opening = np.full_like(t, 0.5)
    # Pin opening to 1.0 for the first 25 % of the trace (saturation).
    opening[: t.size // 4] = 1.0
    m = score_step_response(
        time_s=t, flow_kg_s=q, setpoint_kg_s=sp, opening=opening,
    )
    assert m.saturation_fraction == pytest.approx(0.25, abs=0.02)


def test_spinup_drops_initial_window():
    sp = 10.0
    t = np.arange(0.0, 1000.0 + 10.0, 10.0)
    q = np.full_like(t, sp)
    # A huge transient before t=200 s — should be ignored by the spinup.
    q[t < 200.0] = 50.0
    m = score_step_response(
        time_s=t, flow_kg_s=q, setpoint_kg_s=sp, spinup_s=200.0,
    )
    assert m.overshoot_pct == 0.0
    assert m.settling_time_s == 0.0
    assert m.steady_state_error_kg_s < 1e-9


def test_select_best_picks_lowest_itae_among_passing():
    sp = 10.0
    # Three candidates: A passes with high ITAE, B passes with low
    # ITAE (winner), C fails on overshoot.
    t = np.arange(0.0, 1000.0 + 10.0, 10.0)
    q_a = sp + 0.2 * np.exp(-t / 400.0)
    q_b = sp + 0.2 * np.exp(-t / 100.0)
    q_c = sp + 5.0 * np.exp(-t / 100.0)  # 50 % overshoot
    metrics = {
        "A": score_step_response(time_s=t, flow_kg_s=q_a, setpoint_kg_s=sp),
        "B": score_step_response(time_s=t, flow_kg_s=q_b, setpoint_kg_s=sp),
        "C": score_step_response(time_s=t, flow_kg_s=q_c, setpoint_kg_s=sp),
    }
    sel = select_best(metrics)
    assert sel.best == "B"
    assert "C" not in sel.passing
    # Failing case sorts to the end of ranked.
    assert sel.ranked[-1][0] == "C"


def test_setpoint_must_be_positive():
    t = np.array([0.0, 10.0])
    q = np.array([0.0, 1.0])
    with pytest.raises(ValueError, match="setpoint_kg_s must be > 0"):
        score_step_response(time_s=t, flow_kg_s=q, setpoint_kg_s=0.0)


def test_mismatched_lengths_rejected():
    t = np.array([0.0, 10.0, 20.0])
    q = np.array([0.0, 1.0])
    with pytest.raises(ValueError, match="same length"):
        score_step_response(time_s=t, flow_kg_s=q, setpoint_kg_s=5.0)


def test_non_monotonic_time_rejected():
    t = np.array([0.0, 10.0, 5.0])
    q = np.array([0.0, 1.0, 2.0])
    with pytest.raises(ValueError, match="strictly increasing"):
        score_step_response(time_s=t, flow_kg_s=q, setpoint_kg_s=5.0)
