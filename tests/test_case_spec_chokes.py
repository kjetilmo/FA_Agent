"""Schema tests for ChokeSpec / PidControllerSpec on CaseSpec.

These tests exercise the Phase-2 schema only — emitter and adapter
wiring land in later phases. We validate construction, default
backfilling of the plug-and-cage CV curve, and the cross-field
validators (label uniqueness, missing choke ref, MASSFLOW refusal,
unresolvable locations).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from fabot.olga.case_runner import (
    CaseSpec,
    ChokeSpec,
    CvCurvePoint,
    PidControllerSpec,
    PipeSpec,
    TrendRequest,
)
from fabot.olga.choke_presets import default_plug_and_cage, linear_characteristic
from fabot.olga.network_builder import (
    BranchSpec,
    ConnectionSpec,
    EndpointRef,
    MassFlowSourceSpec,
    NetworkSpec,
    NodeSpec,
    PressureDrivenSourceSpec,
)

DATA = Path(__file__).parent / "data"


# ---------------------------------------------------------------------------
# Network fixtures (PressureDriven / InflowRelation upstream, no MASSFLOW)
# ---------------------------------------------------------------------------


def _pressure_driven_network() -> NetworkSpec:
    """Single-branch network fed by an IPR source (PID-compatible)."""

    pipe = PipeSpec(length_m=1000.0, inner_diameter_m=0.2)
    return NetworkSpec(
        branches=(BranchSpec(name="trunk", pipes=(pipe,)),),
        nodes=(
            NodeSpec(name="src_node", kind="closed"),
            NodeSpec(
                name="sink", kind="pressure",
                pressure_pa=5e6, temperature_C=20.0,
            ),
        ),
        connections=(
            ConnectionSpec(
                node="src_node",
                endpoints=(EndpointRef(branch="trunk", terminal="inlet"),),
            ),
            ConnectionSpec(
                node="sink",
                endpoints=(EndpointRef(branch="trunk", terminal="outlet"),),
            ),
        ),
        sources=(
            PressureDrivenSourceSpec(
                name="well",
                location="BRANCH-trunk:PIPE-1:1",
                temperature_C=70.0,
                reservoir_pressure_pa=2.0e7,
                productivity_index_kg_s_per_pa=1.0e-5,
            ),
        ),
    )


def _massflow_network() -> NetworkSpec:
    """Single-branch network fed by a stiff MASSFLOW source."""

    pipe = PipeSpec(length_m=1000.0, inner_diameter_m=0.2)
    return NetworkSpec(
        branches=(BranchSpec(name="trunk", pipes=(pipe,)),),
        nodes=(
            NodeSpec(name="src_node", kind="closed"),
            NodeSpec(
                name="sink", kind="pressure",
                pressure_pa=5e6, temperature_C=20.0,
            ),
        ),
        connections=(
            ConnectionSpec(
                node="src_node",
                endpoints=(EndpointRef(branch="trunk", terminal="inlet"),),
            ),
            ConnectionSpec(
                node="sink",
                endpoints=(EndpointRef(branch="trunk", terminal="outlet"),),
            ),
        ),
        sources=(
            MassFlowSourceSpec(
                name="well",
                location="BRANCH-trunk:PIPE-1:1",
                temperature_C=70.0,
                mass_flow_kg_s=5.0,
            ),
        ),
    )


def _trend(name: str = "GT_outlet", *, loc: str = "outlet") -> TrendRequest:
    return TrendRequest(name=name, variable="GT", location=loc)


# ---------------------------------------------------------------------------
# Choke preset / CV curve
# ---------------------------------------------------------------------------


def test_default_plug_and_cage_shape() -> None:
    curve = default_plug_and_cage()
    assert curve[0] == (0.0, 0.0)
    assert curve[-1] == (1.0, 1.0)
    # Monotone non-decreasing in both axes.
    openings = [o for o, _ in curve]
    cvs = [c for _, c in curve]
    assert openings == sorted(openings)
    assert cvs == sorted(cvs)
    # 11 points (10 % spacing).
    assert len(curve) == 11


def test_linear_characteristic_is_two_points() -> None:
    assert linear_characteristic() == ((0.0, 0.0), (1.0, 1.0))


def test_choke_default_curve_is_backfilled() -> None:
    """A ChokeSpec without an explicit cv_curve gets the plug-and-cage default."""

    ch = ChokeSpec(label="C1", location="outlet")
    assert len(ch.cv_curve) == 11
    assert ch.cv_curve[0].opening == 0.0
    assert ch.cv_curve[-1].opening == 1.0
    assert ch.cv_curve[-1].cv_norm == 1.0
    # Default sizing + phase + initial opening.
    assert ch.cv_max == 200.0
    assert ch.phase == "LIQUID"
    assert ch.initial_opening == 1.0


def test_choke_explicit_linear_curve() -> None:
    ch = ChokeSpec(
        label="C1",
        location="outlet",
        cv_curve=(
            CvCurvePoint(opening=0.0, cv_norm=0.0),
            CvCurvePoint(opening=1.0, cv_norm=1.0),
        ),
        phase="GAS",
        cv_max=150.0,
    )
    assert ch.phase == "GAS"
    assert ch.cv_max == 150.0


def test_choke_rejects_curve_not_starting_at_zero() -> None:
    with pytest.raises(ValueError, match="cv_curve\\[0\\].opening must be 0.0"):
        ChokeSpec(
            label="C1",
            location="outlet",
            cv_curve=(
                CvCurvePoint(opening=0.1, cv_norm=0.0),
                CvCurvePoint(opening=1.0, cv_norm=1.0),
            ),
        )


def test_choke_rejects_curve_not_ending_at_one() -> None:
    with pytest.raises(ValueError, match="cv_curve\\[-1\\].opening must be 1.0"):
        ChokeSpec(
            label="C1",
            location="outlet",
            cv_curve=(
                CvCurvePoint(opening=0.0, cv_norm=0.0),
                CvCurvePoint(opening=0.9, cv_norm=1.0),
            ),
        )


def test_choke_rejects_non_monotone_opening() -> None:
    with pytest.raises(ValueError, match="opening-increasing"):
        ChokeSpec(
            label="C1",
            location="outlet",
            cv_curve=(
                CvCurvePoint(opening=0.0, cv_norm=0.0),
                CvCurvePoint(opening=0.6, cv_norm=0.5),
                CvCurvePoint(opening=0.5, cv_norm=0.7),
                CvCurvePoint(opening=1.0, cv_norm=1.0),
            ),
        )


def test_choke_rejects_decreasing_cv() -> None:
    with pytest.raises(ValueError, match="non-decreasing"):
        ChokeSpec(
            label="C1",
            location="outlet",
            cv_curve=(
                CvCurvePoint(opening=0.0, cv_norm=0.0),
                CvCurvePoint(opening=0.5, cv_norm=0.8),
                CvCurvePoint(opening=1.0, cv_norm=0.4),
            ),
        )


def test_choke_rejects_curve_not_normalised_to_one() -> None:
    with pytest.raises(ValueError, match="cv_norm must be 1.0"):
        ChokeSpec(
            label="C1",
            location="outlet",
            cv_curve=(
                CvCurvePoint(opening=0.0, cv_norm=0.0),
                CvCurvePoint(opening=1.0, cv_norm=0.8),
            ),
        )


# ---------------------------------------------------------------------------
# CaseSpec wiring — happy paths
# ---------------------------------------------------------------------------


def test_case_spec_accepts_choke_and_controller_on_ipr_branch() -> None:
    network = _pressure_driven_network()
    spec = CaseSpec(
        name="pid-ok",
        network=network,
        fluid_path=DATA / "mini.tab",
        end_time_s=600.0,
        trends=(_trend(),),
        chokes=(ChokeSpec(label="C1", location="outlet"),),
        controllers=(
            PidControllerSpec(label="P1", choke="C1", setpoint_kg_s=5.0),
        ),
    )
    assert spec.chokes[0].label == "C1"
    assert spec.controllers[0].choke == "C1"
    # measurement_location stays None; the runner falls back to the
    # choke's location at emit time.
    assert spec.controllers[0].measurement_location is None


def test_controller_with_explicit_measurement_location() -> None:
    network = _pressure_driven_network()
    spec = CaseSpec(
        name="pid-meas",
        network=network,
        fluid_path=DATA / "mini.tab",
        end_time_s=600.0,
        trends=(_trend(),),
        chokes=(ChokeSpec(label="C1", location="outlet"),),
        controllers=(
            PidControllerSpec(
                label="P1", choke="C1",
                setpoint_kg_s=5.0,
                measurement_location="BRANCH-trunk:PIPE-1:1",
            ),
        ),
    )
    assert spec.controllers[0].measurement_location == "BRANCH-trunk:PIPE-1:1"


# ---------------------------------------------------------------------------
# CaseSpec wiring — refusals
# ---------------------------------------------------------------------------


def test_case_spec_rejects_duplicate_choke_labels() -> None:
    network = _pressure_driven_network()
    with pytest.raises(ValueError, match="duplicate choke label"):
        CaseSpec(
            name="dup",
            network=network,
            fluid_path=DATA / "mini.tab",
            end_time_s=600.0,
            trends=(_trend(),),
            chokes=(
                ChokeSpec(label="C1", location="outlet"),
                ChokeSpec(label="C1", location="outlet"),
            ),
        )


def test_case_spec_rejects_duplicate_controller_labels() -> None:
    network = _pressure_driven_network()
    with pytest.raises(ValueError, match="duplicate controller label"):
        CaseSpec(
            name="dup-ctl",
            network=network,
            fluid_path=DATA / "mini.tab",
            end_time_s=600.0,
            trends=(_trend(),),
            chokes=(ChokeSpec(label="C1", location="outlet"),),
            controllers=(
                PidControllerSpec(label="P1", choke="C1", setpoint_kg_s=5.0),
                PidControllerSpec(label="P1", choke="C1", setpoint_kg_s=5.0),
            ),
        )


def test_case_spec_rejects_controller_referencing_missing_choke() -> None:
    network = _pressure_driven_network()
    with pytest.raises(ValueError, match="references choke 'NOPE'"):
        CaseSpec(
            name="bad-ref",
            network=network,
            fluid_path=DATA / "mini.tab",
            end_time_s=600.0,
            trends=(_trend(),),
            chokes=(ChokeSpec(label="C1", location="outlet"),),
            controllers=(
                PidControllerSpec(label="P1", choke="NOPE", setpoint_kg_s=5.0),
            ),
        )


def test_case_spec_rejects_controller_on_massflow_branch() -> None:
    network = _massflow_network()
    with pytest.raises(ValueError, match="MASSFLOW source"):
        CaseSpec(
            name="stiff",
            network=network,
            fluid_path=DATA / "mini.tab",
            end_time_s=600.0,
            trends=(_trend(),),
            chokes=(ChokeSpec(label="C1", location="outlet"),),
            controllers=(
                PidControllerSpec(label="P1", choke="C1", setpoint_kg_s=5.0),
            ),
        )


def test_case_spec_allows_orphan_choke_without_controller() -> None:
    """A choke without a PID is a plain HYDROVALVE; even on a MASSFLOW
    branch that's fine — only the PID-on-MASSFLOW combination is unsafe."""

    network = _massflow_network()
    spec = CaseSpec(
        name="orphan",
        network=network,
        fluid_path=DATA / "mini.tab",
        end_time_s=600.0,
        trends=(_trend(),),
        chokes=(ChokeSpec(label="C1", location="outlet"),),
    )
    assert spec.chokes[0].label == "C1"
    assert spec.controllers == ()


def test_case_spec_rejects_choke_with_bad_location() -> None:
    network = _pressure_driven_network()
    with pytest.raises(ValueError, match="choke 'C1' location"):
        CaseSpec(
            name="bad-loc",
            network=network,
            fluid_path=DATA / "mini.tab",
            end_time_s=600.0,
            trends=(_trend(),),
            chokes=(ChokeSpec(label="C1", location="BRANCH-nope:PIPE-1:1"),),
        )


def test_case_spec_rejects_controller_with_bad_measurement_location() -> None:
    network = _pressure_driven_network()
    with pytest.raises(ValueError, match="measurement_location"):
        CaseSpec(
            name="bad-meas",
            network=network,
            fluid_path=DATA / "mini.tab",
            end_time_s=600.0,
            trends=(_trend(),),
            chokes=(ChokeSpec(label="C1", location="outlet"),),
            controllers=(
                PidControllerSpec(
                    label="P1", choke="C1", setpoint_kg_s=5.0,
                    measurement_location="BRANCH-nope:PIPE-1:1",
                ),
            ),
        )


def test_case_spec_rejects_controller_auto_start_beyond_end_time() -> None:
    network = _pressure_driven_network()
    with pytest.raises(ValueError, match="auto_start_time_s"):
        CaseSpec(
            name="late-auto",
            network=network,
            fluid_path=DATA / "mini.tab",
            end_time_s=300.0,
            trends=(_trend(),),
            chokes=(ChokeSpec(label="C1", location="outlet"),),
            controllers=(
                PidControllerSpec(
                    label="P1", choke="C1", setpoint_kg_s=5.0,
                    auto_start_time_s=600.0,
                ),
            ),
        )
