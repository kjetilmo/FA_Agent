"""Tests for fabot.reporting.result_collector — wave / flat directory walkers."""

from __future__ import annotations

import json
from pathlib import Path

from fabot.reporting import result_collector as collect


def _make_case_dir(
    parent: Path,
    name: str,
    *,
    flow: float = 5.0,
    diameter: float = 0.12,
    u: float = 1.5,
    length: float = 1000.0,
    p_in: float = 6.0e6,
    p_out: float = 5.0e6,
    t_in: float = 60.0,
    t_out: float = 35.0,
    status: str = "ok",
    write_result: bool = True,
) -> Path:
    cd = parent / name
    cd.mkdir(parents=True)
    (cd / "case.json").write_text(json.dumps({
        "name": name,
        "pipes": [{"length_m": length, "inner_diameter_m": diameter,
                   "u_value_W_m2K": u, "inclination_deg": 0.0}],
        "boundary": {
            "inlet_mass_flow_kg_s": flow, "inlet_temperature_C": t_in,
            "inlet_gas_mass_fraction": 0.5, "outlet_pressure_pa": p_out,
        },
    }))
    if write_result:
        (cd / "result.json").write_text(json.dumps({
            "name": name, "status": status,
            "scalars": {
                "p_in": {"value": p_in, "unit": "Pa", "location": "inlet"},
                "p_out": {"value": p_out, "unit": "Pa", "location": "outlet"},
                "t_in": {"value": t_in, "unit": "C", "location": "inlet"},
                "t_out": {"value": t_out, "unit": "C", "location": "outlet"},
            },
            "kpis": {
                "total_heat_loss_W": 12_000.0,
                "liquid_inventory_m3": 1.5,
                "mean_holdup": 0.3, "max_segment_holdup": 0.6,
            },
        }))
    return cd


def test_walk_cases_flat_layout(tmp_path: Path) -> None:
    _make_case_dir(tmp_path, "case-A", flow=5.0)
    _make_case_dir(tmp_path, "case-B", flow=7.5)
    records = collect.walk_cases(tmp_path)
    assert [r.name for r in records] == ["case-A", "case-B"]
    assert all(r.is_ok for r in records)


def test_walk_cases_filters_status(tmp_path: Path) -> None:
    _make_case_dir(tmp_path, "case-A")
    _make_case_dir(tmp_path, "case-B", status="failed")
    ok_records = collect.walk_cases(tmp_path, status_filter="ok")
    assert [r.name for r in ok_records] == ["case-A"]


def test_walk_cases_reports_missing_result(tmp_path: Path) -> None:
    _make_case_dir(tmp_path, "case-A", write_result=False)
    [r] = collect.walk_cases(tmp_path)
    assert r.status == "missing"
    assert not r.is_ok


def test_walk_cases_skips_non_case_dirs(tmp_path: Path) -> None:
    (tmp_path / "plots").mkdir()
    _make_case_dir(tmp_path, "case-A")
    [r] = collect.walk_cases(tmp_path)
    assert r.name == "case-A"


def test_walk_waves_carries_wave_index(tmp_path: Path) -> None:
    _make_case_dir(tmp_path / "wave-1", "case-1a")
    _make_case_dir(tmp_path / "wave-1", "case-1b")
    _make_case_dir(tmp_path / "wave-2", "case-2a")
    records = collect.walk_waves(tmp_path)
    assert {(r.name, r.wave) for r in records} == {
        ("case-1a", 1), ("case-1b", 1), ("case-2a", 2),
    }


def test_record_derived_attributes_use_canonical_kpis(tmp_path: Path) -> None:
    """Derived attrs delegate to fabot.tools.kpi_calculator — make sure they
    return the scalar-derived ΔP, not the (defective) KPI field."""
    cd = _make_case_dir(
        tmp_path, "case-A",
        p_in=6.0e6, p_out=5.0e6, length=2000.0,
    )
    [r] = collect.walk_cases(tmp_path)
    assert r.arrival_pressure_bar == 50.0
    assert r.total_dp_bar == 10.0
    assert r.dp_per_km_kpa == 500.0
    assert r.heat_loss_kW == 12.0
    assert r.first_pipe_id_m == 0.12
    assert r.first_pipe_u_W_m2K == 1.5
    assert r.total_length_m == 2000.0


def test_iter_records_yields_dataframe_friendly_dicts(tmp_path: Path) -> None:
    import pandas as pd
    _make_case_dir(tmp_path, "case-A", flow=5.0)
    _make_case_dir(tmp_path, "case-B", flow=7.5)
    records = collect.walk_cases(tmp_path)
    df = pd.DataFrame(list(collect.iter_records(records)))
    assert set(df["name"]) == {"case-A", "case-B"}
    assert "arrival_pressure_bar" in df.columns
    assert "total_dp_bar" in df.columns


def test_failed_record_yields_none_outputs(tmp_path: Path) -> None:
    _make_case_dir(tmp_path, "case-A", status="failed")
    [r] = collect.walk_cases(tmp_path)
    assert r.status == "failed"
    rows = list(collect.iter_records([r]))
    assert rows[0]["arrival_pressure_bar"] is None
    assert rows[0]["total_dp_bar"] is None
