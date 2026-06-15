"""Closed-loop step-response scorer for PID-on-flow tuning sweeps.

Source lesson: ``runs/north-sea-lean-gas-tieback/lessons-learned.md``
2026-06-01 *well-tubing-depletion (PID tuning pilot)*. Eyeballing
``Kp`` / ``Ti`` against a single trend is unreliable — too small a
gain and the controller never moves the choke, too large and the
loop overshoots with a multi-thousand-second integral unwind. The
practice is to run a small Ziegler-Nichols-style grid on a
single-well surrogate and pick the lowest-ITAE candidate that meets
overshoot, settling, and oscillation guards. This module implements
the scorer half of that protocol.

The scorer is pure-Python (``numpy`` only) and reads OLGA trends
*after* they have been extracted to CSV by the case runner —
typically the per-controller ``trend_<name>.csv`` carrying ``GT``
at the choke location for the measured flow. Inputs are plain
arrays so the scorer is equally usable from notebooks and from
per-scope post-processing scripts. The choke opening (used for
``saturation_fraction``) is optional; the OLGA-side controller
diagnostics (``CONTR``, ``ERRVAR``, ``INTGVAR``, ``MEASVAR``,
``SETPVAR``) are written to the ``.tpl`` by the emitter but are
not exposed as ``TrendRequest`` variables — pull them via
:mod:`fabot.tools.tpl_reader` when debugging polarity.

Typical use::

    from fabot.tools.pid_tuning_scorer import (
        score_step_response, AcceptanceCriteria, select_best,
    )

    metrics = score_step_response(
        time_s=t, flow_kg_s=q, setpoint_kg_s=23.75,
        opening=opening, spinup_s=0.0,
    )
    if metrics.passes(AcceptanceCriteria()).overall:
        ...

For grid selection across a wave, build a ``{case_name: metrics}``
mapping and pass it to :func:`select_best`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable, Mapping

import numpy as np


# --- metrics ----------------------------------------------------------------


@dataclass(frozen=True)
class StepResponseMetrics:
    """Classic step-response metrics for a single closed-loop trace.

    All time-based quantities are measured from ``spinup_s`` onward —
    the spinup window is dropped before any metric is computed.

    Attributes
    ----------
    setpoint_kg_s:
        The flow setpoint used.
    n_samples:
        Number of samples in the post-spinup window.
    overshoot_pct:
        Peak excursion above the setpoint, expressed as a percentage
        of the setpoint. ``0.0`` if the trace never crosses the
        setpoint from below.
    settling_time_s:
        Time from spinup until the trace last leaves a
        ``±settling_band`` envelope around the setpoint. ``None``
        when the trace never settles inside the band.
    steady_state_error_kg_s:
        ``|mean(flow over last 10 % of post-spinup window) − setpoint|``.
    itae:
        ``∫ t · |setpoint − flow| dt`` with ``t`` measured from the
        spinup start. Lower is better.
    oscillation_count:
        Number of zero-crossings of ``(flow − setpoint)`` after
        ``oscillation_after_s`` (measured from spinup), divided by 2
        to give full cycles.
    saturation_fraction:
        Fraction of the post-spinup window during which the choke
        opening sat at 0 or 1 (within ``saturation_eps``). ``None``
        when no opening trace was supplied.
    settling_band:
        The fractional band used for the settling-time computation.
    """

    setpoint_kg_s: float
    n_samples: int
    overshoot_pct: float
    settling_time_s: float | None
    steady_state_error_kg_s: float
    itae: float
    oscillation_count: int
    saturation_fraction: float | None
    settling_band: float

    def passes(
        self, criteria: AcceptanceCriteria
    ) -> AcceptanceResult:
        """Evaluate the metrics against an :class:`AcceptanceCriteria`."""
        return _evaluate(self, criteria)


# --- acceptance gate --------------------------------------------------------


@dataclass(frozen=True)
class AcceptanceCriteria:
    """Pass/fail thresholds for :meth:`StepResponseMetrics.passes`.

    Defaults match the lessons-learned recommendation
    (``overshoot ≤ 30 %``, ``settling ≤ 600 s``,
    ``oscillations ≤ 2`` after ``t = 200 s``). Tighten or loosen on
    a per-study basis; the criteria object is plain data so reports
    can echo what was actually enforced.
    """

    max_overshoot_pct: float = 30.0
    max_settling_time_s: float = 600.0
    max_oscillation_count: int = 2
    max_steady_state_error_kg_s: float | None = None
    max_saturation_fraction: float | None = None


@dataclass(frozen=True)
class AcceptanceResult:
    """Per-criterion pass/fail plus the overall verdict."""

    overall: bool
    overshoot_ok: bool
    settling_ok: bool
    oscillation_ok: bool
    steady_state_ok: bool
    saturation_ok: bool
    reasons: tuple[str, ...]


def _evaluate(
    m: StepResponseMetrics, c: AcceptanceCriteria
) -> AcceptanceResult:
    reasons: list[str] = []

    overshoot_ok = m.overshoot_pct <= c.max_overshoot_pct
    if not overshoot_ok:
        reasons.append(
            f"overshoot {m.overshoot_pct:.1f}% > {c.max_overshoot_pct:.1f}%"
        )

    settling_ok = (
        m.settling_time_s is not None
        and m.settling_time_s <= c.max_settling_time_s
    )
    if not settling_ok:
        if m.settling_time_s is None:
            reasons.append(
                f"never settled within ±{m.settling_band:.0%} of setpoint"
            )
        else:
            reasons.append(
                f"settling {m.settling_time_s:.0f}s > "
                f"{c.max_settling_time_s:.0f}s"
            )

    oscillation_ok = m.oscillation_count <= c.max_oscillation_count
    if not oscillation_ok:
        reasons.append(
            f"oscillations {m.oscillation_count} > {c.max_oscillation_count}"
        )

    if c.max_steady_state_error_kg_s is None:
        steady_state_ok = True
    else:
        steady_state_ok = (
            m.steady_state_error_kg_s <= c.max_steady_state_error_kg_s
        )
        if not steady_state_ok:
            reasons.append(
                f"steady-state error {m.steady_state_error_kg_s:.3f} kg/s > "
                f"{c.max_steady_state_error_kg_s:.3f} kg/s"
            )

    if c.max_saturation_fraction is None or m.saturation_fraction is None:
        saturation_ok = True
    else:
        saturation_ok = m.saturation_fraction <= c.max_saturation_fraction
        if not saturation_ok:
            reasons.append(
                f"saturation {m.saturation_fraction:.1%} > "
                f"{c.max_saturation_fraction:.1%}"
            )

    overall = (
        overshoot_ok
        and settling_ok
        and oscillation_ok
        and steady_state_ok
        and saturation_ok
    )
    return AcceptanceResult(
        overall=overall,
        overshoot_ok=overshoot_ok,
        settling_ok=settling_ok,
        oscillation_ok=oscillation_ok,
        steady_state_ok=steady_state_ok,
        saturation_ok=saturation_ok,
        reasons=tuple(reasons),
    )


# --- scoring ----------------------------------------------------------------


def score_step_response(
    *,
    time_s: Iterable[float],
    flow_kg_s: Iterable[float],
    setpoint_kg_s: float,
    opening: Iterable[float] | None = None,
    spinup_s: float = 0.0,
    settling_band: float = 0.05,
    oscillation_after_s: float = 200.0,
    saturation_eps: float = 1.0e-3,
) -> StepResponseMetrics:
    """Score one closed-loop flow trace against the setpoint.

    Parameters
    ----------
    time_s, flow_kg_s:
        Paired 1-D arrays from the OLGA trend file (``GT`` at the
        choke location), sampled at the trend write interval.
    setpoint_kg_s:
        Flow setpoint the controller was driving toward. Must be
        positive.
    opening:
        Optional 1-D array of choke opening (0…1), same length as
        ``time_s``. When supplied, :attr:`StepResponseMetrics.saturation_fraction`
        is the fraction of post-spinup samples for which the opening
        is within ``saturation_eps`` of 0 or 1.
    spinup_s:
        Drop everything earlier than this time before scoring. Use
        a non-zero value when the case begins from a non-physical
        seed (e.g. a fixed-opening steady state at well below the
        setpoint).
    settling_band:
        Settling-time band as a fraction of the setpoint. Default
        0.05 (the standard 5 % band).
    oscillation_after_s:
        Only count zero-crossings of ``flow − setpoint`` that occur
        after this time (measured from spinup). Suppresses the
        initial step transient.
    saturation_eps:
        Tolerance used to test whether the choke opening sits at
        either limit.

    Returns
    -------
    StepResponseMetrics
        Frozen dataclass — safe to embed in result manifests.
    """
    if setpoint_kg_s <= 0:
        raise ValueError("setpoint_kg_s must be > 0.")
    if not 0.0 < settling_band < 1.0:
        raise ValueError("settling_band must be in (0, 1).")
    if spinup_s < 0:
        raise ValueError("spinup_s must be >= 0.")

    t = np.asarray(list(time_s), dtype=float)
    q = np.asarray(list(flow_kg_s), dtype=float)
    if t.shape != q.shape:
        raise ValueError("time_s and flow_kg_s must have the same length.")
    if t.size < 2:
        raise ValueError("need at least 2 samples to score a step response.")
    if not np.all(np.diff(t) > 0):
        raise ValueError("time_s must be strictly increasing.")

    opening_arr: np.ndarray | None = None
    if opening is not None:
        opening_arr = np.asarray(list(opening), dtype=float)
        if opening_arr.shape != t.shape:
            raise ValueError(
                "opening must have the same length as time_s when supplied."
            )

    mask = t >= spinup_s
    if mask.sum() < 2:
        raise ValueError(
            f"spinup_s={spinup_s} leaves < 2 samples; check the trace."
        )
    t_post = t[mask] - spinup_s
    q_post = q[mask]
    sp = float(setpoint_kg_s)

    # Overshoot — only count excursions above the setpoint.
    peak = float(np.max(q_post))
    overshoot_pct = max(0.0, (peak - sp) / sp * 100.0)

    # Settling time — last sample outside the band. Reported as the
    # *next* sample's time, i.e. when the trace re-entered the band
    # and stayed in.
    band = settling_band * sp
    outside = np.abs(q_post - sp) > band
    if not outside.any():
        settling_time_s: float | None = 0.0
    elif outside.all():
        settling_time_s = None
    else:
        last_outside = int(np.where(outside)[0][-1])
        if last_outside + 1 >= t_post.size:
            settling_time_s = None
        else:
            settling_time_s = float(t_post[last_outside + 1])

    # Steady-state error — mean over the trailing 10 %.
    tail_start = int(0.9 * t_post.size)
    tail = q_post[tail_start:]
    if tail.size == 0:
        tail = q_post[-1:]
    sse = float(abs(np.mean(tail) - sp))

    # ITAE — trapezoidal integration of t * |error|.
    err = np.abs(sp - q_post)
    itae = float(np.trapezoid(t_post * err, t_post))

    # Oscillation count — zero-crossings of (q - sp) after the
    # transient window.
    osc_mask = t_post >= oscillation_after_s
    if osc_mask.sum() >= 2:
        signal = q_post[osc_mask] - sp
        # Drop exact zeros to avoid double-counting touch events.
        nonzero = signal[signal != 0.0]
        if nonzero.size >= 2:
            crossings = int(np.sum(np.diff(np.sign(nonzero)) != 0))
        else:
            crossings = 0
        oscillation_count = crossings // 2
    else:
        oscillation_count = 0

    # Saturation fraction — only meaningful when opening was supplied.
    saturation_fraction: float | None = None
    if opening_arr is not None:
        op_post = opening_arr[mask]
        at_min = np.abs(op_post) <= saturation_eps
        at_max = np.abs(op_post - 1.0) <= saturation_eps
        saturation_fraction = float(np.mean(at_min | at_max))

    return StepResponseMetrics(
        setpoint_kg_s=sp,
        n_samples=int(t_post.size),
        overshoot_pct=overshoot_pct,
        settling_time_s=settling_time_s,
        steady_state_error_kg_s=sse,
        itae=itae,
        oscillation_count=oscillation_count,
        saturation_fraction=saturation_fraction,
        settling_band=settling_band,
    )


# --- grid selection ---------------------------------------------------------


@dataclass(frozen=True)
class GridSelection:
    """Outcome of :func:`select_best` across a tuning grid."""

    best: str | None
    ranked: tuple[tuple[str, StepResponseMetrics, AcceptanceResult], ...]
    passing: tuple[str, ...] = field(default_factory=tuple)


def select_best(
    metrics: Mapping[str, StepResponseMetrics],
    criteria: AcceptanceCriteria | None = None,
) -> GridSelection:
    """Pick the lowest-ITAE passing case from a wave of tuning candidates.

    The mapping key is the case name (``Mapping[case_name, metrics]``).
    Cases that fail any criterion are still returned in ``ranked`` —
    they sort to the end so callers can show the full grid in a
    report — but ``best`` is the lowest-ITAE *passing* case, or
    ``None`` when the grid has no winner.
    """
    crit = criteria or AcceptanceCriteria()
    rows: list[tuple[str, StepResponseMetrics, AcceptanceResult]] = []
    for name, m in metrics.items():
        rows.append((name, m, m.passes(crit)))

    def _sort_key(row: tuple[str, StepResponseMetrics, AcceptanceResult]):
        _, m, ar = row
        # Passing cases first (False sorts before True), then ITAE asc.
        return (not ar.overall, m.itae)

    rows.sort(key=_sort_key)
    passing = tuple(name for name, _, ar in rows if ar.overall)
    best = passing[0] if passing else None
    return GridSelection(best=best, ranked=tuple(rows), passing=passing)


__all__ = [
    "AcceptanceCriteria",
    "AcceptanceResult",
    "GridSelection",
    "StepResponseMetrics",
    "score_step_response",
    "select_best",
]
