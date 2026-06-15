"""Tests for the flat case-spec → run_case → CaseResult pipeline."""

from __future__ import annotations

import csv
import warnings
from pathlib import Path

import pytest

from fabot.olga.case_runner import (
    ArrayRef,
    BoundaryConditions,
    CaseResult,
    CaseSpec,
    PipeSpec,
    ProfileRequest,
    ScalarRequest,
    TransientKpiRequest,
    TransientSpec,
    TransientStep,
    TrendRequest,
    _resolve_location,
    make_single_branch_network,
    run_case,
)
from fabot.olga.stub_adapter import StubAdapter

DATA = Path(__file__).parent / "data"


def _spec(**overrides) -> CaseSpec:
    pipes = overrides.pop(
        "pipes",
        (
            PipeSpec(length_m=500.0, inner_diameter_m=0.20),
            PipeSpec(length_m=1000.0, inner_diameter_m=0.20, inclination_deg=2.0),
            PipeSpec(length_m=500.0, inner_diameter_m=0.20, inclination_deg=-1.0),
        ),
    )
    boundary = overrides.pop(
        "boundary",
        BoundaryConditions(
            inlet_mass_flow_kg_s=5.0,
            inlet_temperature_C=60.0,
            inlet_gas_mass_fraction=0.2,
            outlet_pressure_pa=5.0e6,
        ),
    )
    base = dict(
        name="case",
        network=make_single_branch_network(pipes, boundary),
        fluid_path=DATA / "mini.tab",
    )
    base.update(overrides)
    return CaseSpec(**base)


def test_casespec_validates_fluid_path() -> None:
    with pytest.raises(ValueError):
        _spec(fluid_path=Path("/no/such/file.tab"))


def test_casespec_rejects_unknown_fields() -> None:
    with pytest.raises(Exception):
        CaseSpec(
            name="x",
            network=make_single_branch_network(
                (PipeSpec(length_m=100.0, inner_diameter_m=0.2),),
                BoundaryConditions(
                    inlet_mass_flow_kg_s=1.0,
                    inlet_temperature_C=20.0,
                    outlet_pressure_pa=1e6,
                ),
            ),
            fluid_path=DATA / "mini.tab",
            extra_garbage=True,  # type: ignore[call-arg]
        )


def test_resolve_location_inlet_outlet_and_pipe_n() -> None:
    pipes = (
        PipeSpec(length_m=200.0, inner_diameter_m=0.2),
        PipeSpec(length_m=300.0, inner_diameter_m=0.2),
    )
    network = make_single_branch_network(
        pipes,
        BoundaryConditions(
            inlet_mass_flow_kg_s=1.0,
            inlet_temperature_C=20.0,
            outlet_pressure_pa=1e6,
        ),
    )
    assert _resolve_location("inlet", network) == ("trunk", "PIPE-1", 1)
    assert _resolve_location("outlet", network) == ("trunk", "PIPE-2", 3)
    assert _resolve_location("PIPE-1", network) == ("trunk", "PIPE-1", 1)
    assert _resolve_location("PIPE-2:2", network) == ("trunk", "PIPE-2", 2)
    with pytest.raises(ValueError):
        _resolve_location("PIPE-9", network)
    with pytest.raises(ValueError):
        _resolve_location("FL-001", network)


def test_run_case_with_stub_returns_kpis_and_csvs(tmp_path: Path) -> None:
    spec = _spec(
        scalars=(
            ScalarRequest(name="p_in", variable="PT", location="inlet"),
            ScalarRequest(name="t_out", variable="TM", location="outlet"),
        ),
        profiles=(ProfileRequest(name="p_along", variable="PT"),),
        trends=(TrendRequest(name="p_in_t", variable="PT", location="inlet"),),
    )
    result = run_case(spec, StubAdapter(), tmp_path)

    assert isinstance(result, CaseResult)
    assert result.status == "ok"
    assert result.error is None

    # KPIs always populated by the runner
    assert result.kpis["arrival_pressure_pa"] is not None
    assert result.kpis["total_pressure_drop_pa"] is not None
    assert result.kpis["pressure_drop_per_km_pa"] is not None
    assert result.kpis["max_segment_holdup"] is not None

    # Scalars: stub has no .tpl, so values come from SegmentResults fallback
    outlet_p = next(
        n for n in spec.network.nodes if n.kind == "pressure"
    ).pressure_pa
    assert result.scalars["p_in"].value == pytest.approx(outlet_p * 2.0)
    assert result.scalars["t_out"].value is not None
    assert result.scalars["t_out"].unit == "C"

    # Profile CSV exists with one row per pipe
    p_ref = result.profiles["p_along"]
    assert isinstance(p_ref, ArrayRef)
    assert p_ref.n_rows == len(spec.network.branches[0].pipes)
    with Path(p_ref.path).open() as fh:
        reader = csv.reader(fh)
        header = next(reader)
        rows = list(reader)
    assert header == ["segment_index", "PT"]
    assert len(rows) == len(spec.network.branches[0].pipes)

    # Trend CSV exists but is empty (stub produces no .tpl)
    t_ref = result.trends["p_in_t"]
    assert isinstance(t_ref, ArrayRef)
    assert t_ref.n_rows == 0
    assert t_ref.note is not None


def test_run_case_round_trips_to_json(tmp_path: Path) -> None:
    spec = _spec()
    result = run_case(spec, StubAdapter(), tmp_path)
    payload = result.model_dump(mode="json")
    restored = CaseResult.model_validate(payload)
    assert restored.status == result.status
    assert restored.kpis == result.kpis


def test_run_case_populates_case_uid_and_restart_artefacts(tmp_path: Path) -> None:
    """Phase 4A.4: CaseResult mirrors spec.case_uid and lists restart chunks."""
    spec = _spec()
    result = run_case(spec, StubAdapter(), tmp_path)
    assert result.case_uid == spec.case_uid
    # Steady run: one final chunk only.
    assert len(result.restart_artefacts) == 1
    assert result.restart_artefacts[0].kind == "final"
    assert result.restart_artefacts[0].chunk_index == 0


def test_run_case_failure_returned_as_status_failed(tmp_path: Path) -> None:
    class BoomAdapter(StubAdapter):
        def run_steady(self, case, *, workdir):  # type: ignore[override]
            raise RuntimeError("boom")

    result = run_case(_spec(), BoomAdapter(), tmp_path)
    assert result.status == "failed"
    assert result.error is not None
    assert "boom" in result.error


def test_run_case_marks_solver_ok_nonconverged_physics_as_fail(
    tmp_path: Path,
) -> None:
    from dataclasses import replace

    from fabot.olga.log_reader import parse_olga_log

    class NonConvergedAdapter(StubAdapter):
        def run_steady(self, case, *, workdir):  # type: ignore[override]
            result = super().run_steady(case, workdir=workdir)
            return replace(
                result,
                log_summary=parse_olga_log(
                    "WARNING The steady state preprocessor did not converge."
                ),
            )

    result = run_case(_spec(), NonConvergedAdapter(), tmp_path)

    assert result.status == "ok"
    assert result.physical_validity.verdict == "fail"
    assert any("did not converge" in r for r in result.physical_validity.reasons)


# ---------------------------------------------------------------------------
# Transient mode
# ---------------------------------------------------------------------------


def test_transient_spec_validates_first_row_at_zero() -> None:
    with pytest.raises(ValueError):
        TransientSpec(schedule=(TransientStep(time_s=10.0),))


def test_transient_spec_rejects_non_monotonic_schedule() -> None:
    with pytest.raises(ValueError):
        TransientSpec(
            schedule=(
                TransientStep(time_s=0.0),
                TransientStep(time_s=300.0),
                TransientStep(time_s=200.0),
            )
        )


def test_casespec_rejects_end_time_shorter_than_schedule() -> None:
    with pytest.raises(ValueError):
        _spec(
            end_time_s=100.0,
            transient=TransientSpec(
                schedule=(
                    TransientStep(time_s=0.0),
                    TransientStep(time_s=600.0, inlet_mass_flow_kg_s=0.0),
                )
            ),
        )


def test_run_case_transient_dispatches_and_marks_mode(tmp_path: Path) -> None:
    spec = _spec(
        end_time_s=600.0,
        transient=TransientSpec(
            schedule=(
                TransientStep(time_s=0.0),
                TransientStep(time_s=300.0, inlet_mass_flow_kg_s=0.5),
                TransientStep(time_s=600.0, inlet_mass_flow_kg_s=0.0),
            ),
            kpis=(
                TransientKpiRequest(
                    name="t_cold",
                    variable="TM",
                    location="outlet",
                    threshold=20.0,
                    direction="below",
                ),
            ),
        ),
        trends=(TrendRequest(name="t_out_t", variable="TM", location="outlet"),),
    )
    result = run_case(spec, StubAdapter(), tmp_path)
    assert result.status == "ok"
    assert result.mode == "transient"
    # Transient KPI key is present (value may be None — Stub has no .tpl).
    assert "t_cold" in result.transient_kpis
    # Trend CSV was created (empty, since stub emits no .tpl).
    assert "t_out_t" in result.trends


# ---------------------------------------------------------------------------
# Restart fields
# ---------------------------------------------------------------------------


def _transient_overrides(**extra) -> dict:
    base = dict(
        end_time_s=600.0,
        transient=TransientSpec(
            schedule=(
                TransientStep(time_s=0.0),
                TransientStep(time_s=600.0, inlet_mass_flow_kg_s=0.0),
            )
        ),
    )
    base.update(extra)
    return base


def test_casespec_rejects_missing_restart_file(tmp_path: Path) -> None:
    bogus = tmp_path / "missing.rsw"
    with pytest.raises(ValueError):
        _spec(**_transient_overrides(restart_from=bogus))


def test_casespec_rejects_non_rsw_restart(tmp_path: Path) -> None:
    bad = tmp_path / "parent.txt"
    bad.write_bytes(b"")
    with pytest.raises(ValueError):
        _spec(**_transient_overrides(restart_from=bad))


def test_casespec_requires_transient_for_restart(tmp_path: Path) -> None:
    rsw = tmp_path / "parent.rsw"
    rsw.write_bytes(b"")
    with pytest.raises(ValueError):
        _spec(restart_from=rsw)  # no transient block


def test_casespec_accepts_valid_restart(tmp_path: Path) -> None:
    rsw = tmp_path / "parent.rsw"
    rsw.write_bytes(b"")
    spec = _spec(**_transient_overrides(restart_from=rsw, start_time_s=600.0))
    assert spec.restart_from == rsw.resolve()
    assert spec.start_time_s == 600.0


def test_run_case_populates_restart_fields(tmp_path: Path) -> None:
    spec = _spec(**_transient_overrides())
    result = run_case(spec, StubAdapter(), tmp_path)
    assert result.status == "ok"
    # Stub adapter writes a .rsw next to the genkey on every run.
    assert result.restart_file is not None
    assert Path(result.restart_file).name.endswith(".rsw")
    assert result.start_time_s == 0.0
    assert result.end_time_s_absolute == spec.end_time_s
    assert result.restart_parent is None


def test_run_case_reports_absolute_window_when_restarting(tmp_path: Path) -> None:
    parent_rsw = tmp_path / "parent.rsw"
    parent_rsw.write_bytes(b"")
    spec = _spec(
        **_transient_overrides(restart_from=parent_rsw, start_time_s=600.0)
    )
    result = run_case(spec, StubAdapter(), tmp_path)
    assert result.status == "ok"
    assert result.restart_parent == str(parent_rsw.resolve())
    assert result.start_time_s == 600.0
    assert result.end_time_s_absolute == 600.0 + spec.end_time_s


# ---------------------------------------------------------------------------
# Multi-source transient broadcast warning (v1 caveat)
# ---------------------------------------------------------------------------


def _two_well_manifold_spec(*, transient_schedule, well_b_mflow=6.0):
    """Two MASSFLOW wells commingling at a junction → single PRESSURE sink.

    ``transient_schedule`` is the case-level schedule (TransientStep tuple).
    """
    from fabot.olga.network_builder import (
        BranchSpec,
        ConnectionSpec,
        EndpointRef,
        MassFlowSourceSpec,
        NetworkSpec,
        NodeSpec,
    )

    pipe_a = PipeSpec(length_m=1000.0, inner_diameter_m=0.2)
    pipe_b = PipeSpec(length_m=1500.0, inner_diameter_m=0.2)
    pipe_trunk = PipeSpec(length_m=3000.0, inner_diameter_m=0.3)
    network = NetworkSpec(
        branches=(
            BranchSpec(name="A", pipes=(pipe_a,)),
            BranchSpec(name="B", pipes=(pipe_b,)),
            BranchSpec(name="trunk", pipes=(pipe_trunk,)),
        ),
        nodes=(
            NodeSpec(name="A_in", kind="closed"),
            NodeSpec(name="B_in", kind="closed"),
            NodeSpec(name="J", kind="junction"),
            NodeSpec(name="sink", kind="pressure",
                     pressure_pa=8e6, temperature_C=25.0),
        ),
        connections=(
            ConnectionSpec(node="A_in", endpoints=(
                EndpointRef(branch="A", terminal="inlet"),)),
            ConnectionSpec(node="B_in", endpoints=(
                EndpointRef(branch="B", terminal="inlet"),)),
            ConnectionSpec(node="J", endpoints=(
                EndpointRef(branch="A", terminal="outlet"),
                EndpointRef(branch="B", terminal="outlet"),
                EndpointRef(branch="trunk", terminal="inlet"),
            )),
            ConnectionSpec(node="sink", endpoints=(
                EndpointRef(branch="trunk", terminal="outlet"),)),
        ),
        sources=(
            MassFlowSourceSpec(
                name="wellA", location="BRANCH-A:PIPE-1",
                temperature_C=70.0, mass_flow_kg_s=8.0,
            ),
            MassFlowSourceSpec(
                name="wellB", location="BRANCH-B:PIPE-1",
                temperature_C=65.0, mass_flow_kg_s=well_b_mflow,
            ),
        ),
    )
    return CaseSpec(
        name="two-well",
        network=network,
        fluid_path=DATA / "mini.tab",
        end_time_s=1200.0,
        transient=TransientSpec(schedule=tuple(transient_schedule)),
    )


def test_multi_source_nonzero_rate_emits_broadcast_warning(tmp_path: Path) -> None:
    from fabot.olga.case_runner import _schedule_frames

    spec = _two_well_manifold_spec(
        transient_schedule=(
            TransientStep(time_s=0.0),
            TransientStep(time_s=600.0, inlet_mass_flow_kg_s=4.0),  # non-zero ramp
        ),
    )
    with pytest.warns(UserWarning, match="broadcast"):
        _schedule_frames(spec)


def test_multi_source_shutin_does_not_warn() -> None:
    from fabot.olga.case_runner import _schedule_frames

    spec = _two_well_manifold_spec(
        transient_schedule=(
            TransientStep(time_s=0.0),
            TransientStep(time_s=60.0, inlet_mass_flow_kg_s=0.0),  # shut-in: safe
        ),
        well_b_mflow=8.0,  # match seed so seeds-disagree branch also doesn't fire
    )
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        _schedule_frames(spec)


def test_transient_schedule_shutin_emits_zero_massflow_frame() -> None:
    """Regression: transient.schedule with mass_flow_kg_s=0 must reach the
    BoundaryFrame; previously the case builder read SourceSpec.schedule
    instead and silently emitted a flat seed array (the cooldown bug).

    Inlet forward-fill now happens per-source inside the OLGA emitter
    rather than in ``_schedule_frames`` — frames carry the literal
    step values (None where the step said None). The shut-in step's
    ``mass_flow_kg_s = 0`` still has to land on the frame; the seed
    is recovered downstream by the emitter from each source's seed.
    """
    from fabot.olga.case_runner import _schedule_frames

    spec = _two_well_manifold_spec(
        transient_schedule=(
            TransientStep(time_s=0.0),
            TransientStep(time_s=60.0, inlet_mass_flow_kg_s=0.0),
        ),
        well_b_mflow=8.0,
    )
    frames = _schedule_frames(spec)
    assert len(frames) == 2
    assert frames[0].time_s == 0.0
    assert frames[0].inlet_mass_flow_kg_s is None  # literal step (no override)
    assert frames[1].time_s == 60.0
    assert frames[1].inlet_mass_flow_kg_s == 0.0  # the shut-in


# ---------------------------------------------------------------------------
# Per-source addressing (TransientStep.source)
# ---------------------------------------------------------------------------


def test_targeted_step_does_not_warn_on_multi_source() -> None:
    """A source-targeted ramp on a multi-MASSFLOW-source network is
    safe — only this source's SOURCE block sees the schedule. The
    untargeted-broadcast warning must NOT fire."""
    from fabot.olga.case_runner import _schedule_frames

    spec = _two_well_manifold_spec(
        transient_schedule=(
            TransientStep(time_s=0.0),
            TransientStep(
                time_s=600.0, inlet_mass_flow_kg_s=4.0, source="wellA",
            ),
        ),
    )
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        _schedule_frames(spec)


def test_targeted_step_with_unknown_source_rejected() -> None:
    """source must name an existing MASSFLOW source on the network."""
    from fabot.olga.case_runner import _schedule_frames

    spec = _two_well_manifold_spec(
        transient_schedule=(
            TransientStep(time_s=0.0),
            TransientStep(
                time_s=600.0, inlet_mass_flow_kg_s=4.0, source="wellZ",
            ),
        ),
    )
    with pytest.raises(ValueError, match="wellZ"):
        _schedule_frames(spec)


def test_step_source_and_outlet_pressure_mutually_exclusive() -> None:
    """A targeted step cannot also carry outlet_pressure_pa — scopes
    are different. Validator must refuse at construction time."""
    with pytest.raises(ValueError, match="outlet_pressure_pa"):
        TransientStep(
            time_s=10.0,
            source="wellA",
            outlet_pressure_pa=5.0e5,
        )


def test_targeted_ramp_emits_per_source_arrays(tmp_path: Path) -> None:
    """End-to-end: a schedule that ramps wellA only must produce
    a wellA SOURCE block with the ramp and a wellB SOURCE block
    that stays at its steady seed."""
    from fabot.olga.case_runner import _materialize, _schedule_frames
    from fabot.olga.adapter import TransientCase
    from fabot.olga.genkey_builder import GenkeyCaseBuilder

    spec = _two_well_manifold_spec(
        transient_schedule=(
            TransientStep(time_s=0.0),
            TransientStep(
                time_s=600.0, inlet_mass_flow_kg_s=2.0, source="wellA",
            ),
        ),
    )
    mb_network, _net, fluid = _materialize(spec)
    case = TransientCase(
        name=spec.name,
        network=mb_network,
        fluid=fluid,
        end_time_s=spec.end_time_s,
        boundary_schedule=_schedule_frames(spec),
        start_time_s=spec.start_time_s,
    )
    text = GenkeyCaseBuilder().write_transient(case, tmp_path).genkey_path.read_text(
        encoding="utf-8"
    )
    # wellA: two-row TIME / MASSFLOW arrays carrying the ramp.
    import re
    a = re.search(
        r'SOURCE LABEL="SRC_wellA"[^\n]*TIME=\(([^)]+)\)[^\n]*'
        r"MASSFLOW=\(([^)]+)\)",
        text,
    )
    assert a is not None, "wellA SOURCE not found"
    a_times = [v.strip() for v in a.group(1).split(",")]
    a_mflows = [v.strip() for v in a.group(2).split(",")]
    assert a_times == ["0.0", "600.0"]
    assert a_mflows == ["8.0", "2.0"]  # seed at t=0, ramp to 2.0 at t=600
    # wellB: also has a 2-row array (it sees the global frames at t=0 and
    # t=600), but the value stays at wellB's seed because no targeted
    # step touches it.
    b = re.search(
        r'SOURCE LABEL="SRC_wellB"[^\n]*TIME=\(([^)]+)\)[^\n]*'
        r"MASSFLOW=\(([^)]+)\)",
        text,
    )
    assert b is not None, "wellB SOURCE not found"
    b_mflows = [v.strip() for v in b.group(2).split(",")]
    assert all(v == "6.0" for v in b_mflows), (
        f"wellB should hold at its 6.0 kg/s seed; got {b_mflows}"
    )


def test_staggered_per_source_shutin(tmp_path: Path) -> None:
    """The motivating use case: shut wellA in first, then wellB later.
    Each source must see only its own ramp."""
    from fabot.olga.case_runner import _materialize, _schedule_frames
    from fabot.olga.adapter import TransientCase
    from fabot.olga.genkey_builder import GenkeyCaseBuilder

    spec = _two_well_manifold_spec(
        transient_schedule=(
            TransientStep(time_s=0.0),
            TransientStep(
                time_s=300.0, inlet_mass_flow_kg_s=0.0, source="wellA",
            ),
            TransientStep(
                time_s=900.0, inlet_mass_flow_kg_s=0.0, source="wellB",
            ),
        ),
    )
    mb_network, _net, fluid = _materialize(spec)
    case = TransientCase(
        name=spec.name,
        network=mb_network,
        fluid=fluid,
        end_time_s=spec.end_time_s,
        boundary_schedule=_schedule_frames(spec),
        start_time_s=spec.start_time_s,
    )
    text = GenkeyCaseBuilder().write_transient(case, tmp_path).genkey_path.read_text(
        encoding="utf-8"
    )
    import re

    # wellA sees the t=0 global + its t=300 step (skipping wellB's t=900).
    a = re.search(
        r'SOURCE LABEL="SRC_wellA"[^\n]*TIME=\(([^)]+)\)[^\n]*'
        r"MASSFLOW=\(([^)]+)\)",
        text,
    )
    assert a is not None
    assert [v.strip() for v in a.group(1).split(",")] == ["0.0", "300.0"]
    assert [v.strip() for v in a.group(2).split(",")] == ["8.0", "0.0"]

    # wellB sees the t=0 global + its t=900 step (skipping wellA's t=300).
    b = re.search(
        r'SOURCE LABEL="SRC_wellB"[^\n]*TIME=\(([^)]+)\)[^\n]*'
        r"MASSFLOW=\(([^)]+)\)",
        text,
    )
    assert b is not None
    assert [v.strip() for v in b.group(1).split(",")] == ["0.0", "900.0"]
    assert [v.strip() for v in b.group(2).split(",")] == ["6.0", "0.0"]




# ---------------------------------------------------------------------------
# Schema-level refusals (validators)
# ---------------------------------------------------------------------------


def test_outlet_pressure_step_refused_on_multibranch() -> None:
    """A TransientStep.outlet_pressure_pa is silently dropped by the
    OLGA emitter on multi-branch / multi-pressure-node networks. The
    validator must refuse it before the case ever reaches OLGA.
    """
    with pytest.raises(ValueError, match="outlet_pressure_pa"):
        _two_well_manifold_spec(
            transient_schedule=(
                TransientStep(time_s=0.0),
                TransientStep(time_s=60.0, outlet_pressure_pa=5.0e5),
            ),
        )


def test_valve_on_non_branch0_accepted() -> None:
    """Valves on any branch + any section boundary are accepted.
    Previously only branches[0] inlet/outlet were allowed; the
    multi-branch valve emitter (Phase 12.6) lifts that restriction.
    """
    from fabot.olga.case_runner import ValveSpec, ValveStep
    from fabot.olga.network_builder import (
        BranchSpec, ConnectionSpec, EndpointRef,
        MassFlowSourceSpec, NetworkSpec, NodeSpec,
    )

    pipe_a = PipeSpec(length_m=1000.0, inner_diameter_m=0.2)
    pipe_t = PipeSpec(length_m=2000.0, inner_diameter_m=0.3)
    network = NetworkSpec(
        branches=(
            BranchSpec(name="A", pipes=(pipe_a,)),
            BranchSpec(name="trunk", pipes=(pipe_t,)),
        ),
        nodes=(
            NodeSpec(name="A_in", kind="closed"),
            NodeSpec(name="J", kind="junction"),
            NodeSpec(name="sink", kind="pressure",
                     pressure_pa=8e6, temperature_C=25.0),
        ),
        connections=(
            ConnectionSpec(node="A_in", endpoints=(
                EndpointRef(branch="A", terminal="inlet"),)),
            ConnectionSpec(node="J", endpoints=(
                EndpointRef(branch="A", terminal="outlet"),
                EndpointRef(branch="trunk", terminal="inlet"),
            )),
            ConnectionSpec(node="sink", endpoints=(
                EndpointRef(branch="trunk", terminal="outlet"),)),
        ),
        sources=(
            MassFlowSourceSpec(
                name="src", location="BRANCH-A:PIPE-1",
                temperature_C=70.0, mass_flow_kg_s=8.0,
            ),
        ),
    )
    # Valve on branches[1] (the trunk) is now accepted.
    spec = CaseSpec(
        name="ok-valve",
        network=network,
        fluid_path=DATA / "mini.tab",
        end_time_s=600.0,
        valves=(ValveSpec(
            location="BRANCH-trunk:PIPE-1:1",
            schedule=(ValveStep(time_s=0.0, opening=1.0),
                      ValveStep(time_s=60.0, opening=0.0)),
        ),),
    )
    # Out-of-range section is still rejected.
    nseg_trunk = network.branch("trunk").n_sections(1)
    with pytest.raises(ValueError, match="out of range"):
        CaseSpec(
            name="bad-section",
            network=network,
            fluid_path=DATA / "mini.tab",
            end_time_s=600.0,
            valves=(ValveSpec(
                location=f"BRANCH-trunk:PIPE-1:{nseg_trunk + 5}",
                schedule=(ValveStep(time_s=0.0, opening=1.0),
                          ValveStep(time_s=60.0, opening=0.0)),
            ),),
        )
    # Sanity: spec is constructed and valves resolved.
    assert len(spec.valves) == 1


def test_leak_spec_validates_schedule_and_uniqueness() -> None:
    """``LeakSpec`` mirrors ``ValveSpec`` validators (schedule[0]==0,
    monotone time) and ``CaseSpec`` enforces unique LEAK labels.
    """
    from fabot.olga.case_runner import LeakSpec, LeakStep

    # Schedule[0].time_s != 0 → reject.
    with pytest.raises(ValueError, match="schedule\\[0\\]"):
        LeakSpec(
            label="BD-01",
            location="outlet",
            diameter_m=0.05,
            backpressure_pa=5e5,
            schedule=(LeakStep(time_s=10.0, opening=1.0),),
        )

    # Non-monotone → reject.
    with pytest.raises(ValueError, match="time-increasing"):
        LeakSpec(
            label="BD-01",
            location="outlet",
            diameter_m=0.05,
            backpressure_pa=5e5,
            schedule=(
                LeakStep(time_s=0.0, opening=0.0),
                LeakStep(time_s=30.0, opening=1.0),
                LeakStep(time_s=20.0, opening=0.5),
            ),
        )

    # Two LEAKs with the same label inside one CaseSpec → reject.
    with pytest.raises(ValueError, match="duplicate leak label"):
        _spec(
            name="leak-dup",
            end_time_s=600.0,
            leaks=(
                LeakSpec(
                    label="BD-01", location="outlet",
                    diameter_m=0.05, backpressure_pa=5e5,
                    schedule=(LeakStep(time_s=0.0, opening=0.0),
                              LeakStep(time_s=30.0, opening=1.0)),
                ),
                LeakSpec(
                    label="BD-01", location="outlet",
                    diameter_m=0.06, backpressure_pa=5e5,
                    schedule=(LeakStep(time_s=0.0, opening=0.0),
                              LeakStep(time_s=30.0, opening=1.0)),
                ),
            ),
        )


def test_leak_emission_in_genkey_uses_section_not_sectionboundary() -> None:
    """Render a CaseSpec with a LEAK at outlet and confirm the genkey
    contains a ``LEAK ... SECTION=...`` (interior section number, NOT
    SECTIONBOUNDARY which is the HYDROVALVE convention).
    """
    from fabot.olga.case_runner import LeakSpec, LeakStep
    from fabot.olga.adapter import LeakCommand
    from fabot.olga.genkey_emitter import (
        MultiBranchRenderOptions, render_multibranch_genkey,
    )
    from fabot.olga.case_runner import _materialize

    spec = _spec(
        name="leak-emit",
        end_time_s=600.0,
        leaks=(LeakSpec(
            label="BD-01",
            location="outlet",
            diameter_m=0.060,
            backpressure_pa=5.0e5,
            discharge_coefficient=0.85,
            stroke_time_s=30.0,
            schedule=(LeakStep(time_s=0.0, opening=0.0),
                      LeakStep(time_s=30.0, opening=1.0)),
        ),),
    )
    mb_network, _, fluid = _materialize(spec)
    text = render_multibranch_genkey(
        mb_network, fluid,
        options=MultiBranchRenderOptions(
            case_name=spec.name,
            end_time_s=spec.end_time_s,
            leaks=(LeakCommand(
                label="BD-01",
                location="outlet",
                schedule=((0.0, 0.0), (30.0, 1.0)),
                diameter_m=0.060,
                backpressure_pa=5.0e5,
                discharge_coefficient=0.85,
                stroke_time_s=30.0,
            ),),
        ),
    )
    assert 'LEAK LABEL="BD-01"' in text
    assert "SECTION=" in text  # not SECTIONBOUNDARY
    assert "SECTIONBOUNDARY=" not in text or text.count("SECTIONBOUNDARY=") == 0
    assert "BACKPRESSURE=500000.0 Pa" in text
    assert "CD=0.85" in text
    assert "DIAMETER=0.06 m" in text
    assert "VALVEOPENING=(0.0, 1.0) -" in text

