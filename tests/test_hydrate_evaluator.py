"""Tests for fabot.tools.hydrate_evaluator."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from fabot.tools.hydrate_evaluator import (
    DEFAULT_NO_MEG_CURVE,
    HydrateCurve,
    HydrateMarginResult,
    evaluate_hydrate_margin,
)
from fabot.tools.ppl_reader import PplBranch, PplData, PplVariable


# --------------------------------------------------------------------------- #
# HydrateCurve schema and interpolators
# --------------------------------------------------------------------------- #


def test_default_curve_loads_and_is_monotone() -> None:
    c = DEFAULT_NO_MEG_CURVE
    assert c.name == "default-no-MEG"
    Ts = [p[0] for p in c.points]
    Ps = [p[1] for p in c.points]
    assert all(Ts[i + 1] > Ts[i] for i in range(len(Ts) - 1))
    assert all(Ps[i + 1] > Ps[i] for i in range(len(Ps) - 1))


def test_curve_rejects_non_monotone_T() -> None:
    with pytest.raises(ValueError, match="ascending temperatures"):
        HydrateCurve(
            name="bad",
            points=((10.0, 20.0), (5.0, 30.0), (15.0, 40.0), (20.0, 50.0)),
            source="test",
        )


def test_curve_rejects_non_monotone_P() -> None:
    with pytest.raises(ValueError, match="ascending pressures"):
        HydrateCurve(
            name="bad",
            points=((5.0, 30.0), (10.0, 20.0), (15.0, 40.0), (20.0, 50.0)),
            source="test",
        )


def test_curve_rejects_too_few_points() -> None:
    with pytest.raises(ValueError):
        HydrateCurve(
            name="bad",
            points=((5.0, 10.0), (10.0, 20.0), (15.0, 30.0)),
            source="test",
        )


def test_curve_rejects_implausible_pressure() -> None:
    with pytest.raises(ValueError, match="outside plausible range"):
        HydrateCurve(
            name="bad",
            points=((5.0, 12.0), (10.0, 22.0), (15.0, 38.0), (20.0, 1000.0)),
            source="test",
        )


def test_temperature_at_pressure() -> None:
    # default curve has (5, 12), (10, 22), (15, 38), (20, 70), (25, 130)
    # at 50 bara, T_hyd should sit between (15, 38) and (20, 70):
    # linear interp: 15 + (50-38)/(70-38) * 5 = 15 + 12/32*5 = 15 + 1.875 = 16.875
    T = float(DEFAULT_NO_MEG_CURVE.temperature_at(50.0))
    assert T == pytest.approx(16.875, abs=1e-6)


def test_pressure_at_temperature() -> None:
    P = float(DEFAULT_NO_MEG_CURVE.pressure_at(12.5))
    # between (10, 22) and (15, 38): 22 + 0.5 * (38-22) = 30
    assert P == pytest.approx(30.0, abs=1e-6)


def test_margin_positive_above_curve() -> None:
    # At 50 bara, T_hyd ≈ 16.875. T = 25 °C is well above → +8.125.
    m = float(DEFAULT_NO_MEG_CURVE.margin_C(25.0, 50.0))
    assert m == pytest.approx(8.125, abs=1e-6)


def test_margin_negative_below_curve() -> None:
    m = float(DEFAULT_NO_MEG_CURVE.margin_C(10.0, 50.0))
    assert m < 0
    assert m == pytest.approx(10.0 - 16.875, abs=1e-6)


def test_extrapolation_is_flat_at_endpoints() -> None:
    # T below table min should give P = first endpoint pressure
    P_low = float(DEFAULT_NO_MEG_CURVE.pressure_at(-10.0))
    assert P_low == DEFAULT_NO_MEG_CURVE.points[0][1]
    # T above table max
    P_high = float(DEFAULT_NO_MEG_CURVE.pressure_at(100.0))
    assert P_high == DEFAULT_NO_MEG_CURVE.points[-1][1]


def test_vectorized_call() -> None:
    Ts = np.array([10.0, 15.0, 20.0])
    Ps = np.array([22.0, 38.0, 70.0])
    margins = DEFAULT_NO_MEG_CURVE.margin_C(Ts, Ps)
    np.testing.assert_allclose(margins, [0.0, 0.0, 0.0], atol=1e-9)


# --------------------------------------------------------------------------- #
# evaluate_hydrate_margin on a synthetic PplData
# --------------------------------------------------------------------------- #


def _make_synthetic_ppl(
    times_s: np.ndarray, distances_m: np.ndarray, PT_pa: np.ndarray, TM_C: np.ndarray
) -> PplData:
    """Build a minimal in-memory PplData with PT, TM at SECTION centres."""
    n_x = distances_m.shape[0]
    boundaries = np.concatenate(
        [[distances_m[0] - 1.0], 0.5 * (distances_m[:-1] + distances_m[1:]), [distances_m[-1] + 1.0]]
    )
    elev = np.zeros_like(boundaries)
    branch = PplBranch(
        name="BR-1",
        n_sections=n_x,
        boundary_distance_m=boundaries,
        boundary_elevation_m=elev,
    )
    pt_var = PplVariable(name="PT", location_type="SECTION", branch="BR-1", unit="PA", description="Pressure")
    tm_var = PplVariable(name="TM", location_type="SECTION", branch="BR-1", unit="C", description="Temperature")
    return PplData(
        title="synth",
        project="test",
        variables=(pt_var, tm_var),
        branches=(branch,),
        time_s=np.asarray(times_s, dtype=float),
        values={0: PT_pa.astype(float), 1: TM_C.astype(float)},
        source_path=Path("synth.ppl"),
    )


def test_margin_grid_finds_min_cell(tmp_path: Path) -> None:
    """Plant a known cold spot and verify the post-processor locates it."""
    times = np.array([0.0, 100.0, 200.0])
    distances = np.array([0.0, 500.0, 1000.0])
    # All cells at 50 bara, 25 °C (warm) → margin ≈ +8.1
    # Plant ONE cold cell at (t=100, x=500): TM = 5 °C → margin = 5 - 16.875 ≈ -11.9
    PT = np.full((3, 3), 50.0e5)
    TM = np.full((3, 3), 25.0)
    TM[1, 1] = 5.0

    ppl = _make_synthetic_ppl(times, distances, PT, TM)
    res = evaluate_hydrate_margin(
        ppl, DEFAULT_NO_MEG_CURVE, out_csv=tmp_path / "grid.csv"
    )

    assert res.curve_name == "default-no-MEG"
    assert res.min_margin_C == pytest.approx(5.0 - 16.875, abs=1e-6)
    assert res.time_at_min_margin_s == 100.0
    assert res.distance_at_min_margin_m == 500.0
    # only one cell breached
    assert res.time_to_first_breach_s == 100.0
    assert res.distance_at_first_breach_m == 500.0
    assert res.fraction_unsafe == pytest.approx(1 / 9, abs=1e-9)
    # CSV side file written and well-formed
    grid = (tmp_path / "grid.csv").read_text().splitlines()
    assert grid[0] == "time_s,distance_m,margin_C"
    assert len(grid) == 1 + 3 * 3


def test_margin_grid_no_breach() -> None:
    """All cells safe → no breach reported."""
    times = np.array([0.0, 50.0])
    distances = np.array([0.0, 100.0])
    PT = np.full((2, 2), 20.0e5)  # 20 bara
    TM = np.full((2, 2), 30.0)  # well above hydrate

    ppl = _make_synthetic_ppl(times, distances, PT, TM)
    res = evaluate_hydrate_margin(ppl, DEFAULT_NO_MEG_CURVE)

    assert res.min_margin_C > 0
    assert res.time_to_first_breach_s is None
    assert res.distance_at_first_breach_m is None
    assert res.fraction_unsafe == 0.0


def test_breach_threshold_enforces_safety_margin() -> None:
    """A positive breach_threshold makes warm-but-thin-margin cells count."""
    times = np.array([0.0, 100.0])
    distances = np.array([0.0])
    # Margin at this point is about 25 - 16.875 = 8.125 °C
    PT = np.full((2, 1), 50.0e5)
    TM = np.full((2, 1), 25.0)

    ppl = _make_synthetic_ppl(times, distances, PT, TM)

    # threshold = 0 → no breach
    res0 = evaluate_hydrate_margin(ppl, DEFAULT_NO_MEG_CURVE)
    assert res0.time_to_first_breach_s is None

    # threshold = 10 °C → all cells breach
    res10 = evaluate_hydrate_margin(ppl, DEFAULT_NO_MEG_CURVE, breach_threshold_C=10.0)
    assert res10.time_to_first_breach_s == 0.0
    assert res10.fraction_unsafe == 1.0


def test_missing_PT_raises() -> None:
    """A .ppl without PT must error clearly."""
    times = np.array([0.0])
    distances = np.array([0.0])
    branch = PplBranch(
        name="BR-1", n_sections=1,
        boundary_distance_m=np.array([-1.0, 1.0]),
        boundary_elevation_m=np.array([0.0, 0.0]),
    )
    tm_var = PplVariable(name="TM", location_type="SECTION", branch="BR-1", unit="C", description="T")
    ppl = PplData(
        title="t", project="p", variables=(tm_var,), branches=(branch,),
        time_s=times, values={0: np.array([[10.0]])}, source_path=Path("x.ppl"),
    )
    with pytest.raises(ValueError, match="requires PT and TM"):
        evaluate_hydrate_margin(ppl, DEFAULT_NO_MEG_CURVE)
