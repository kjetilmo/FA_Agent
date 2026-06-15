"""Tests for fabot.reporting.case_study_runner — derived-case builders.

The single most important behaviour: every helper round-trips through
``CaseSpec.model_validate`` so it refuses to emit cases that violate
the schema rules — including the empty-trends defect rule (caught by
``run_case``, not ``CaseSpec``, so the helpers add a softer line of
defence) and the valve / transient invariants enforced by Pydantic.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from fabot.reporting import case_study_runner as cases
from tests.conftest import single_branch_network_dict

DATA = Path(__file__).parent / "data"


def _basic_case() -> dict:
    pipes = [
        {"length_m": 1000.0, "inner_diameter_m": 0.20, "inclination_deg": 0.0},
    ]
    boundary = {
        "inlet_mass_flow_kg_s": 5.0,
        "inlet_temperature_C": 60.0,
        "inlet_gas_mass_fraction": 0.5,
        "outlet_pressure_pa": 5.0e6,
    }
    return {
        "name": "base",
        "network": single_branch_network_dict(pipes, boundary),
        "fluid_path": str(DATA / "mini.tab"),
        "end_time_s": 600.0,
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


def test_clone_case_from_dict_renames(tmp_path: Path) -> None:
    out = cases.clone_case(_basic_case(), name="cloned")
    assert out["name"] == "cloned"


def test_clone_case_from_path(tmp_path: Path) -> None:
    src = tmp_path / "case.json"
    src.write_text(json.dumps(_basic_case()))
    out = cases.clone_case(src, name="from-disk")
    assert out["name"] == "from-disk"


def test_clone_case_pipe_overrides_apply_to_every_pipe() -> None:
    case = _basic_case()
    case["network"]["branches"][0]["pipes"].append(
        {"length_m": 500.0, "inner_diameter_m": 0.20, "inclination_deg": 2.0}
    )
    out = cases.clone_case(case, pipe_overrides={"inner_diameter_m": 0.12,
                                                  "u_value_W_m2K": 1.5})
    for p in out["network"]["branches"][0]["pipes"]:
        assert p["inner_diameter_m"] == 0.12
        assert p["u_value_W_m2K"] == 1.5


def test_clone_case_does_not_mutate_input() -> None:
    case = _basic_case()
    original_name = case["name"]
    cases.clone_case(case, name="cloned")
    assert case["name"] == original_name  # input unchanged


def test_clone_case_rejects_invalid_boundary() -> None:
    """Negative outlet_pressure_pa must fail the round-trip validation."""
    with pytest.raises(ValidationError):
        cases.clone_case(_basic_case(), boundary={
            "inlet_mass_flow_kg_s": 5.0,
            "inlet_temperature_C": 60.0,
            "inlet_gas_mass_fraction": 0.5,
            "outlet_pressure_pa": -1.0,
        })


def test_with_transient_appends_block() -> None:
    out = cases.with_transient(
        _basic_case(),
        schedule=[
            {"time_s": 0.0},
            {"time_s": 60.0, "inlet_mass_flow_kg_s": 0.0},
        ],
        profile_snapshots_s=[0.0, 60.0, 600.0],
    )
    assert "transient" in out
    assert out["transient"]["schedule"][0]["time_s"] == 0.0
    assert out["transient"]["profile_snapshots_s"] == [0.0, 60.0, 600.0]


def test_with_transient_rejects_non_zero_first_step() -> None:
    """Pydantic validator enforces schedule[0].time_s == 0."""
    with pytest.raises(ValidationError):
        cases.with_transient(
            _basic_case(),
            schedule=[{"time_s": 60.0}, {"time_s": 600.0}],
        )


def test_with_transient_rejects_horizon_beyond_end_time() -> None:
    """Schedule horizon > end_time_s must fail validation."""
    case = _basic_case()
    case["end_time_s"] = 100.0
    with pytest.raises(ValidationError):
        cases.with_transient(
            case,
            schedule=[{"time_s": 0.0}, {"time_s": 200.0}],
        )


def test_with_valve_appends_to_list() -> None:
    case = cases.with_transient(
        _basic_case(),
        schedule=[{"time_s": 0.0}, {"time_s": 60.0}],
    )
    out = cases.with_valve(
        case,
        location="outlet",
        stroke_time_s=30.0,
        schedule=[
            {"time_s": 0.0, "opening": 1.0},
            {"time_s": 60.0, "opening": 0.0},
        ],
    )
    assert len(out["valves"]) == 1
    assert out["valves"][0]["location"] == "outlet"
    assert out["valves"][0]["stroke_time_s"] == 30.0


def test_with_valve_rejects_non_zero_first_step() -> None:
    case = cases.with_transient(
        _basic_case(),
        schedule=[{"time_s": 0.0}, {"time_s": 60.0}],
    )
    with pytest.raises(ValidationError):
        cases.with_valve(
            case, schedule=[{"time_s": 5.0, "opening": 1.0}]
        )


def test_with_leak_appends_to_list() -> None:
    case = cases.with_transient(
        _basic_case(),
        schedule=[{"time_s": 0.0}, {"time_s": 60.0}],
    )
    out = cases.with_leak(
        case,
        label="BD-01",
        location="outlet",
        diameter_m=0.06,
        backpressure_pa=5.0e5,
        discharge_coefficient=0.85,
        stroke_time_s=30.0,
        schedule=[
            {"time_s": 0.0, "opening": 0.0},
            {"time_s": 30.0, "opening": 1.0},
        ],
    )
    assert len(out["leaks"]) == 1
    leak = out["leaks"][0]
    assert leak["label"] == "BD-01"
    assert leak["diameter_m"] == 0.06
    assert leak["backpressure_pa"] == 5.0e5
    assert leak["discharge_coefficient"] == 0.85


def test_with_leak_rejects_non_zero_first_step() -> None:
    case = cases.with_transient(
        _basic_case(),
        schedule=[{"time_s": 0.0}, {"time_s": 60.0}],
    )
    with pytest.raises(ValidationError):
        cases.with_leak(
            case,
            diameter_m=0.05,
            backpressure_pa=5.0e5,
            schedule=[{"time_s": 5.0, "opening": 1.0}],
        )


def test_with_hydrate_curve_dict() -> None:
    case = cases.with_transient(
        _basic_case(),
        schedule=[{"time_s": 0.0}, {"time_s": 60.0}],
    )
    out = cases.with_hydrate_curve(case, {
        "name": "test", "source": "unit-test",
        "points": [[5.0, 12.0], [10.0, 22.0], [15.0, 38.0], [20.0, 70.0]],
    })
    assert out["hydrate_curve"]["name"] == "test"


def test_with_hydrate_curve_pydantic() -> None:
    from fabot.tools.hydrate_evaluator import DEFAULT_NO_MEG_CURVE
    case = cases.with_transient(
        _basic_case(),
        schedule=[{"time_s": 0.0}, {"time_s": 60.0}],
    )
    out = cases.with_hydrate_curve(case, DEFAULT_NO_MEG_CURVE)
    assert out["hydrate_curve"]["name"] == DEFAULT_NO_MEG_CURVE.name


def test_write_case_round_trips(tmp_path: Path) -> None:
    out_path = tmp_path / "case.json"
    cases.write_case(_basic_case(), out_path)
    assert out_path.is_file()
    reloaded = json.loads(out_path.read_text())
    assert reloaded["name"] == "base"


def test_write_case_creates_parent_dirs(tmp_path: Path) -> None:
    out_path = tmp_path / "wave-1" / "case-A" / "case.json"
    cases.write_case(_basic_case(), out_path)
    assert out_path.is_file()
