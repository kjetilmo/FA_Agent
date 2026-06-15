"""Tests for fabot.tools.kpi_calculator — canonical KPI extractors.

The single most important behaviour: every accessor must read from
the trustworthy scalars (``p_in``/``p_out``/``t_in``/``t_out``), not
from the buggy ``arrival_pressure_pa`` / ``arrival_temperature_C``
KPI fields. The single-pipe-defect test below documents that.
"""

from __future__ import annotations

from fabot.tools import kpi_calculator as kpis


def _make_result(
    *,
    p_in: float = 6.0e6,
    p_out: float = 5.0e6,
    t_in: float = 60.0,
    t_out: float = 32.0,
    kpi_overrides: dict | None = None,
) -> dict:
    """Build a minimal result block that mimics run_case output."""
    base_kpis = {
        # Default to the buggy "single-pipe defect" shape: arrival_*
        # equals the *inlet* values. Real run_case behaviour on a
        # single-pipe case.
        "arrival_pressure_pa": p_in,
        "arrival_temperature_C": t_in,
        "total_pressure_drop_pa": 0.0,
        "pressure_drop_per_km_pa": 0.0,
        "total_heat_loss_W": 12_000.0,
        "liquid_inventory_m3": 4.5,
        "mean_holdup": 0.32,
        "max_segment_holdup": 0.71,
    }
    if kpi_overrides:
        base_kpis.update(kpi_overrides)
    return {
        "status": "ok",
        "scalars": {
            "p_in": {"value": p_in, "unit": "Pa", "location": "inlet"},
            "p_out": {"value": p_out, "unit": "Pa", "location": "outlet"},
            "t_in": {"value": t_in, "unit": "C", "location": "inlet"},
            "t_out": {"value": t_out, "unit": "C", "location": "outlet"},
        },
        "kpis": base_kpis,
    }


def test_arrival_pressure_reads_scalar_not_kpi() -> None:
    """The arrival_pressure_pa KPI is the inlet value (defect); the
    scalar p_out is the trustworthy one."""
    r = _make_result(p_in=6.0e6, p_out=5.0e6)
    assert kpis.arrival_pressure_pa(r) == 5.0e6
    assert kpis.arrival_pressure_bar(r) == 50.0
    # Confirm we are NOT reading the buggy KPI field
    assert r["kpis"]["arrival_pressure_pa"] == 6.0e6


def test_arrival_temperature_reads_scalar_not_kpi() -> None:
    r = _make_result(t_in=60.0, t_out=32.0)
    assert kpis.arrival_temperature_C(r) == 32.0
    assert r["kpis"]["arrival_temperature_C"] == 60.0


def test_total_dp_computed_from_scalars() -> None:
    """The total_pressure_drop_pa KPI is 0 on single-pipe cases; the
    helper computes it from p_in - p_out instead."""
    r = _make_result(p_in=6.0e6, p_out=5.0e6)
    assert kpis.total_dp_pa(r) == 1.0e6
    assert kpis.total_dp_bar(r) == 10.0
    assert r["kpis"]["total_pressure_drop_pa"] == 0.0  # the defect


def test_total_dp_returns_none_when_scalars_missing() -> None:
    r = _make_result()
    del r["scalars"]["p_out"]
    assert kpis.total_dp_pa(r) is None
    assert kpis.total_dp_bar(r) is None


def test_dp_per_km_kpa() -> None:
    r = _make_result(p_in=6.0e6, p_out=5.0e6)
    assert kpis.dp_per_km_kpa(r, total_length_m=2000.0) == 500.0


def test_dp_per_km_zero_length_returns_none() -> None:
    r = _make_result()
    assert kpis.dp_per_km_kpa(r, total_length_m=0.0) is None


def test_inventory_per_km() -> None:
    r = _make_result(kpi_overrides={"liquid_inventory_m3": 5.0})
    assert kpis.liquid_inventory_per_km(r, total_length_m=5000.0) == 1.0


def test_heat_loss_unit_conversion() -> None:
    r = _make_result(kpi_overrides={"total_heat_loss_W": 12_500.0})
    assert kpis.heat_loss_kW(r) == 12.5


def test_trustworthy_kpis_pass_through() -> None:
    r = _make_result(kpi_overrides={
        "mean_holdup": 0.42, "max_segment_holdup": 0.88,
    })
    assert kpis.mean_holdup(r) == 0.42
    assert kpis.max_segment_holdup(r) == 0.88


def test_is_ok() -> None:
    assert kpis.is_ok({"status": "ok"})
    assert not kpis.is_ok({"status": "failed"})
    assert not kpis.is_ok({})
