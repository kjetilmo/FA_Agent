"""Tests for fabot.tools.profile_builder — schema, screening, and run orchestration."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from fabot import cli
from fabot.olga.stub_adapter import StubAdapter
from fabot.workspace import find_case_json, find_result_json
from fabot.tools.profile_builder import (
    DEFAULT_SCREEN_TOP_K,
    RUN_PROFILE_HARD_CAP,
    ProductionProfile,
    ProfileBudgetExceeded,
    identify_critical,
    materialise_case,
    run_profile,
)
from tests.conftest import single_branch_network_dict

DATA = Path(__file__).parent / "data"
ROOT = Path(__file__).resolve().parents[1]


def _base_case() -> dict:
    pipes = [
        {"length_m": 1000.0, "inner_diameter_m": 0.20},
        {"length_m": 1000.0, "inner_diameter_m": 0.20, "inclination_deg": 1.0},
    ]
    boundary = {
        "inlet_mass_flow_kg_s": 30.0,
        "inlet_temperature_C": 60.0,
        "inlet_gas_mass_fraction": 0.2,
        "outlet_pressure_pa": 5.0e6,
    }
    return {
        "name": "base",
        "network": single_branch_network_dict(pipes, boundary),
        "fluid_path": str(DATA / "mini.tab"),
        "scalars": [
            {"name": "p_in", "variable": "PT", "location": "inlet"},
            {"name": "p_out", "variable": "PT", "location": "outlet"},
            {"name": "t_in", "variable": "TM", "location": "inlet"},
            {"name": "t_out", "variable": "TM", "location": "outlet"},
        ],
        "trends": [
            {"name": "p_in_t", "variable": "PT", "location": "inlet"},
            {"name": "p_out_t", "variable": "PT", "location": "outlet"},
        ],
    }


def _three_point_profile() -> ProductionProfile:
    return ProductionProfile.model_validate(
        {
            "name": "demo",
            "points": [
                {
                    "name": "plateau",
                    "inlet_mass_flow_kg_s": 30.0,
                    "inlet_temperature_C": 60.0,
                    "inlet_gas_mass_fraction": 0.20,
                    "outlet_pressure_pa": 5.0e6,
                },
                {
                    "name": "midlife",
                    "inlet_mass_flow_kg_s": 25.0,
                    "inlet_temperature_C": 60.0,
                    "inlet_gas_mass_fraction": 0.10,
                    "outlet_pressure_pa": 5.0e6,
                    "water_cut": 0.5,
                },
                {
                    "name": "latelife",
                    "inlet_mass_flow_kg_s": 20.0,
                    "inlet_temperature_C": 60.0,
                    "inlet_gas_mass_fraction": 0.05,
                    "outlet_pressure_pa": 5.0e6,
                    "water_cut": 0.83,
                },
            ],
        }
    )


# ---------------------------------------------------------------------------
# Schema + ingestion
# ---------------------------------------------------------------------------


def test_from_json_loads_tieback_reference_profile() -> None:
    path = ROOT / "examples" / "Tieback20km" / "production_profile.json"
    profile = ProductionProfile.from_json(path)
    assert len(profile.points) == 3
    names = [p.name for p in profile.points]
    assert names == ["plateau", "midlife", "latelife"]
    # Constants block flattened in: outlet pressure copied from the
    # top-level constants into each point.
    for p in profile.points:
        assert p.outlet_pressure_pa == pytest.approx(2.5e6)
        assert p.inlet_temperature_C == pytest.approx(75.0)


def test_duplicate_names_rejected() -> None:
    with pytest.raises(Exception):
        ProductionProfile.model_validate(
            {
                "points": [
                    {
                        "name": "a", "inlet_mass_flow_kg_s": 1.0,
                        "inlet_temperature_C": 50.0,
                        "inlet_gas_mass_fraction": 0.1,
                        "outlet_pressure_pa": 1.0e6,
                    },
                    {
                        "name": "a", "inlet_mass_flow_kg_s": 1.0,
                        "inlet_temperature_C": 50.0,
                        "inlet_gas_mass_fraction": 0.1,
                        "outlet_pressure_pa": 1.0e6,
                    },
                ]
            }
        )


def test_materialise_case_overwrites_boundary() -> None:
    profile = _three_point_profile()
    case = materialise_case(profile.points[1], _base_case())
    assert case["name"] == "midlife"
    massflow = next(
        s for s in case["network"]["sources"]
        if (s.get("kind") or "massflow") == "massflow"
    )
    assert massflow["mass_flow_kg_s"] == 25.0
    assert massflow["gas_mass_fraction"] == 0.10
    # Pipes inherited from base
    assert len(case["network"]["branches"][0]["pipes"]) == 2


# ---------------------------------------------------------------------------
# Critical-case screening
# ---------------------------------------------------------------------------


def test_identify_critical_picks_envelope_corners() -> None:
    profile = _three_point_profile()
    report = identify_critical(
        profile,
        _base_case(),
        mixture_density_kg_m3=600.0,
        mixture_viscosity_pa_s=2.0e-3,
    )
    # The 3-point profile has all three points as some envelope corner:
    #   plateau   = max_flow + max_gmf
    #   midlife   = (between)  but min_water_cut
    #   latelife  = min_flow + min_gmf + max_water_cut
    assert set(report.selected) == {"plateau", "midlife", "latelife"}
    assert "max_flow" in report.reasons["plateau"]
    assert "min_flow" in report.reasons["latelife"]
    assert "max_water_cut" in report.reasons["latelife"]
    # Metrics populated for every point
    assert set(report.screened_metrics) == {"plateau", "midlife", "latelife"}
    for m in report.screened_metrics.values():
        assert m["Usg_min_sweep_m_s"] > 0
        assert m["Um_m_s"] > 0


def test_identify_critical_user_tag_flag() -> None:
    profile = ProductionProfile.model_validate(
        {
            "points": [
                {
                    "name": "p1", "inlet_mass_flow_kg_s": 30.0,
                    "inlet_temperature_C": 60.0,
                    "inlet_gas_mass_fraction": 0.2,
                    "outlet_pressure_pa": 5.0e6,
                },
                {
                    "name": "p2", "inlet_mass_flow_kg_s": 30.0,
                    "inlet_temperature_C": 60.0,
                    "inlet_gas_mass_fraction": 0.2,
                    "outlet_pressure_pa": 5.0e6,
                    "critical": True,
                },
            ]
        }
    )
    report = identify_critical(
        profile, _base_case(),
        mixture_density_kg_m3=600.0, mixture_viscosity_pa_s=2.0e-3,
    )
    assert "p2" in report.selected
    assert "user_tagged" in report.reasons["p2"]


def test_identify_critical_top_k_cap() -> None:
    points = []
    for i in range(5):
        points.append({
            "name": f"p{i}",
            "inlet_mass_flow_kg_s": 10.0 + i,
            "inlet_temperature_C": 60.0,
            "inlet_gas_mass_fraction": 0.05 + i * 0.05,
            "outlet_pressure_pa": 5.0e6,
            "critical": True,
        })
    profile = ProductionProfile.model_validate({"points": points})
    report = identify_critical(
        profile, _base_case(),
        mixture_density_kg_m3=600.0, mixture_viscosity_pa_s=2.0e-3,
        top_k=2,
    )
    assert len(report.selected) == 2
    assert report.top_k_applied == 2


# ---------------------------------------------------------------------------
# Run-profile orchestrator
# ---------------------------------------------------------------------------


def test_run_profile_writes_per_point_artifacts(tmp_path: Path) -> None:
    profile = _three_point_profile()
    result = run_profile(profile, _base_case(), StubAdapter(), tmp_path)

    assert result.n_requested == 3
    assert result.n_ok == 3
    assert result.n_failed == 0
    for point in result.points:
        assert point.status == "ok"
        case_dir = Path(point.case_dir)
        assert find_case_json(case_dir) is not None
        assert find_result_json(case_dir) is not None
        # KPIs populated by stub
        assert point.arrival_pressure_bar is not None
        assert point.arrival_temperature_C is not None

    # Aggregates only over ok rows
    assert result.aggregates["arrival_pressure_bar"]["n"] == 3


def test_run_profile_subset_via_point_names(tmp_path: Path) -> None:
    profile = _three_point_profile()
    result = run_profile(
        profile, _base_case(), StubAdapter(), tmp_path,
        point_names=["plateau"],
    )
    assert result.n_requested == 1
    assert [p.name for p in result.points] == ["plateau"]


def test_run_profile_unknown_point_raises(tmp_path: Path) -> None:
    profile = _three_point_profile()
    with pytest.raises(KeyError):
        run_profile(
            profile, _base_case(), StubAdapter(), tmp_path,
            point_names=["nope"],
        )


def test_run_profile_budget_guard(tmp_path: Path) -> None:
    n = RUN_PROFILE_HARD_CAP + 1
    points = [
        {
            "name": f"p{i}",
            "inlet_mass_flow_kg_s": 10.0 + i * 0.1,
            "inlet_temperature_C": 60.0,
            "inlet_gas_mass_fraction": 0.2,
            "outlet_pressure_pa": 5.0e6,
        }
        for i in range(n)
    ]
    profile = ProductionProfile.model_validate({"points": points})
    with pytest.raises(ProfileBudgetExceeded):
        run_profile(profile, _base_case(), StubAdapter(), tmp_path)


def test_run_profile_parallel_matches_sequential(tmp_path: Path) -> None:
    profile = _three_point_profile()
    seq = run_profile(profile, _base_case(), StubAdapter(), tmp_path / "seq")
    par = run_profile(
        profile, _base_case(), StubAdapter(), tmp_path / "par",
        max_workers=3,
    )
    # Order preserved + same KPIs regardless of worker count.
    assert [p.name for p in par.points] == [p.name for p in seq.points]
    for sp, pp in zip(seq.points, par.points):
        assert pp.status == sp.status == "ok"
        assert pp.arrival_pressure_bar == pytest.approx(sp.arrival_pressure_bar)
        assert pp.total_dp_bar == pytest.approx(sp.total_dp_bar)


def test_run_profile_rejects_zero_workers(tmp_path: Path) -> None:
    profile = _three_point_profile()
    with pytest.raises(ValueError, match="max_workers"):
        run_profile(
            profile, _base_case(), StubAdapter(), tmp_path,
            max_workers=0,
        )


# ---------------------------------------------------------------------------
# CLI smoke
# ---------------------------------------------------------------------------


def _write_demo(tmp_path: Path) -> tuple[Path, Path]:
    profile_path = tmp_path / "profile.json"
    case_path = tmp_path / "case.json"
    profile_path.write_text(
        json.dumps(_three_point_profile().model_dump(mode="json"))
    )
    case_path.write_text(json.dumps(_base_case()))
    return profile_path, case_path


def test_cli_identify_critical_writes_shortlist(tmp_path: Path) -> None:
    profile_path, case_path = _write_demo(tmp_path)
    out = tmp_path / "critical.json"
    args = SimpleNamespace(
        profile_path=str(profile_path),
        case_path=str(case_path),
        rho=600.0, mu=2.0e-3,
        top_k=None, service=None,
        out=str(out),
    )
    rc = cli._cmd_identify_critical(args)
    assert rc == 0
    payload = json.loads(out.read_text())
    assert payload["profile_name"] == "demo"
    assert set(payload["selected"]) == {"plateau", "midlife", "latelife"}


def test_cli_run_profile_end_to_end(tmp_path: Path) -> None:
    profile_path, case_path = _write_demo(tmp_path)
    workdir = tmp_path / "wd"
    args = SimpleNamespace(
        profile_path=str(profile_path),
        case_path=str(case_path),
        workdir=str(workdir),
        only_critical=False,
        rho=None, mu=None,
        top_k=None, service=None,
        confirm=False,
        plots=True,
        workers=1,
        out="auto",
    )
    rc = cli._cmd_run_profile(args, adapter=StubAdapter())
    assert rc == 0
    assert (workdir / "profile_result.json").is_file()
    assert (workdir / "summary.csv").is_file()
    assert (workdir / "report.md").is_file()
    # Per-point case/result files
    for name in ("plateau", "midlife", "latelife"):
        assert find_case_json(workdir / name) is not None
        assert find_result_json(workdir / name) is not None
    # Plots
    plot_files = list((workdir / "plots").glob("*.png"))
    assert len(plot_files) == 4


def test_cli_run_profile_only_critical_requires_rho_mu(tmp_path: Path) -> None:
    profile_path, case_path = _write_demo(tmp_path)
    args = SimpleNamespace(
        profile_path=str(profile_path),
        case_path=str(case_path),
        workdir=str(tmp_path / "wd"),
        only_critical=True,
        rho=None, mu=None,
        top_k=None, service=None,
        confirm=False,
        plots=False,
        workers=1,
        out="auto",
    )
    with pytest.raises(ValueError):
        cli._cmd_run_profile(args, adapter=StubAdapter())


# ---------------------------------------------------------------------------
# Default screen cap value
# ---------------------------------------------------------------------------


def test_default_screen_top_k_is_twenty() -> None:
    assert DEFAULT_SCREEN_TOP_K == 20


# ---------------------------------------------------------------------------
# Phase 12.6 — per-source / per-outlet overrides
# ---------------------------------------------------------------------------


def _two_well_base_case() -> dict:
    """Manifold base case: two MASSFLOW wells, one PRESSURE outlet."""
    return {
        "name": "manifold_base",
        "network": {
            "branches": [
                {"name": "A", "pipes": [{"length_m": 1000.0, "inner_diameter_m": 0.2}]},
                {"name": "B", "pipes": [{"length_m": 1500.0, "inner_diameter_m": 0.2}]},
                {"name": "trunk", "pipes": [{"length_m": 5000.0, "inner_diameter_m": 0.3}]},
            ],
            "nodes": [
                {"name": "A_in", "kind": "closed"},
                {"name": "B_in", "kind": "closed"},
                {"name": "manifold", "kind": "junction"},
                {"name": "host", "kind": "pressure",
                 "pressure_pa": 5.0e6, "temperature_C": 20.0},
            ],
            "connections": [
                {"node": "A_in",
                 "endpoints": [{"branch": "A", "terminal": "inlet"}]},
                {"node": "B_in",
                 "endpoints": [{"branch": "B", "terminal": "inlet"}]},
                {"node": "manifold",
                 "endpoints": [{"branch": "A", "terminal": "outlet"},
                               {"branch": "B", "terminal": "outlet"},
                               {"branch": "trunk", "terminal": "inlet"}]},
                {"node": "host",
                 "endpoints": [{"branch": "trunk", "terminal": "outlet"}]},
            ],
            "sources": [
                {"name": "wellA", "location": "BRANCH-A:PIPE-1",
                 "temperature_C": 70.0, "gas_mass_fraction": 0.4,
                 "kind": "massflow", "mass_flow_kg_s": 8.0},
                {"name": "wellB", "location": "BRANCH-B:PIPE-1",
                 "temperature_C": 65.0, "gas_mass_fraction": 0.6,
                 "kind": "massflow", "mass_flow_kg_s": 6.0},
            ],
        },
        "fluid_path": str(DATA / "mini.tab"),
    }


def test_materialise_case_per_source_overrides() -> None:
    point = ProductionProfile.model_validate({
        "points": [{
            "name": "midlife_manifold",
            "sources": {
                "wellA": {"mass_flow_kg_s": 5.0, "gas_mass_fraction": 0.5},
                "wellB": {"mass_flow_kg_s": 3.0},
            },
            "outlet_pressures": {"host": 4.0e6},
        }]
    }).points[0]
    case = materialise_case(point, _two_well_base_case())
    by_name = {s["name"]: s for s in case["network"]["sources"]}
    assert by_name["wellA"]["mass_flow_kg_s"] == 5.0
    assert by_name["wellA"]["gas_mass_fraction"] == 0.5
    # Untouched fields preserved
    assert by_name["wellA"]["temperature_C"] == 70.0
    assert by_name["wellB"]["mass_flow_kg_s"] == 3.0
    assert by_name["wellB"]["gas_mass_fraction"] == 0.6
    host = next(n for n in case["network"]["nodes"] if n["name"] == "host")
    assert host["pressure_pa"] == 4.0e6


def test_materialise_case_unknown_source_rejected() -> None:
    point = ProductionProfile.model_validate({
        "points": [{
            "name": "bad",
            "sources": {"wellC": {"mass_flow_kg_s": 1.0}},
        }]
    }).points[0]
    with pytest.raises(ValueError, match="unknown source"):
        materialise_case(point, _two_well_base_case())


def test_materialise_case_unknown_outlet_node_rejected() -> None:
    point = ProductionProfile.model_validate({
        "points": [{
            "name": "bad",
            "outlet_pressures": {"host_extra": 1.0e6},
        }]
    }).points[0]
    with pytest.raises(ValueError, match="unknown PRESSURE node"):
        materialise_case(point, _two_well_base_case())


def test_materialise_case_flat_shorthand_fails_on_multi_source() -> None:
    """Flat fields can't drive a manifold — error must be explicit."""
    point = ProductionProfile.model_validate({
        "points": [{
            "name": "p",
            "inlet_mass_flow_kg_s": 10.0,
            "inlet_temperature_C": 60.0,
            "inlet_gas_mass_fraction": 0.5,
            "outlet_pressure_pa": 5.0e6,
        }]
    }).points[0]
    with pytest.raises(ValueError, match="exactly one MASSFLOW"):
        materialise_case(point, _two_well_base_case())
