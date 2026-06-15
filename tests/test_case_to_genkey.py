"""End-to-end tests: ``CaseSpec`` (user-facing schema) → genkey text.

The bug that prompted this test layer: an earlier
``_schedule_frames`` implementation read the wrong schedule field
and silently dropped every user-supplied transient step, emitting
``MASSFLOW=(seed, seed)`` regardless of what the schedule said. Unit
tests on the schema layer (``test_case.py``) and on the emitter
layer (``test_case_builder.py``) both passed because each tested
its own slice — the bug lived in the seam between them.

These tests close that gap by going schema → materialise →
write_transient → assert on the rendered genkey text. Any future
regression where the schedule is dropped, broadcast wrongly, or
truncated will trip a string assertion here.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from fabot.olga.case_runner import (
    CaseSpec,
    PipeSpec,
    TransientSpec,
    TransientStep,
    _materialize,
    _schedule_frames,
)
from fabot.olga.adapter import TransientCase
from fabot.olga.genkey_builder import GenkeyCaseBuilder

DATA = Path(__file__).parent / "data"


def _single_pipe_spec(*, transient: TransientSpec) -> CaseSpec:
    """Minimum CaseSpec the materialiser will accept: one pipe, one
    MASSFLOW source at the inlet, one PRESSURE node at the outlet.
    """
    from fabot.olga.network_builder import (
        BranchSpec,
        ConnectionSpec,
        EndpointRef,
        MassFlowSourceSpec,
        NetworkSpec,
        NodeSpec,
    )

    pipe = PipeSpec(length_m=1000.0, inner_diameter_m=0.2)
    network = NetworkSpec(
        branches=(BranchSpec(name="line", pipes=(pipe,)),),
        nodes=(
            NodeSpec(name="inlet", kind="closed"),
            NodeSpec(name="outlet", kind="pressure",
                     pressure_pa=5.0e6, temperature_C=25.0),
        ),
        connections=(
            ConnectionSpec(node="inlet", endpoints=(
                EndpointRef(branch="line", terminal="inlet"),)),
            ConnectionSpec(node="outlet", endpoints=(
                EndpointRef(branch="line", terminal="outlet"),)),
        ),
        sources=(
            MassFlowSourceSpec(
                name="src", location="BRANCH-line:PIPE-1",
                temperature_C=70.0, mass_flow_kg_s=8.0,
                gas_mass_fraction=0.4,
            ),
        ),
    )
    return CaseSpec(
        name="schedule-genkey",
        network=network,
        fluid_path=DATA / "mini.tab",
        end_time_s=600.0,
        transient=transient,
    )


def _render(spec: CaseSpec, workdir: Path) -> str:
    """Walk the same path ``run_case`` does, stopping at the genkey
    file. Returns the rendered text.
    """
    mb_network, _network, fluid = _materialize(spec)
    case = TransientCase(
        name=spec.name,
        network=mb_network,
        fluid=fluid,
        end_time_s=spec.end_time_s,
        boundary_schedule=_schedule_frames(spec),
        start_time_s=spec.start_time_s,
    )
    generated = GenkeyCaseBuilder().write_transient(case, workdir)
    return generated.genkey_path.read_text(encoding="utf-8")


def test_shutin_schedule_reaches_massflow_array(tmp_path: Path) -> None:
    """The exact bug class: a (t=0, t=60 mflow=0) schedule must
    produce ``MASSFLOW=(8.0, 0.0) kg/s`` in the genkey, not the
    flat seed array.
    """
    spec = _single_pipe_spec(transient=TransientSpec(schedule=(
        TransientStep(time_s=0.0),
        TransientStep(time_s=60.0, inlet_mass_flow_kg_s=0.0),
    )))
    text = _render(spec, tmp_path)
    assert "TIME=(0.0, 60.0) s" in text
    assert "MASSFLOW=(8.0, 0.0) kg/s" in text


def test_rate_ramp_schedule_reaches_massflow_array(tmp_path: Path) -> None:
    spec = _single_pipe_spec(transient=TransientSpec(schedule=(
        TransientStep(time_s=0.0),
        TransientStep(time_s=300.0, inlet_mass_flow_kg_s=4.0),
        TransientStep(time_s=600.0, inlet_mass_flow_kg_s=2.0),
    )))
    text = _render(spec, tmp_path)
    assert "TIME=(0.0, 300.0, 600.0) s" in text
    assert "MASSFLOW=(8.0, 4.0, 2.0) kg/s" in text


def test_schedule_horizon_array_length_matches_steps(tmp_path: Path) -> None:
    """Length invariant: every TransientStep contributes exactly one
    column to the SOURCE TIME / MASSFLOW arrays. A length mismatch
    here was the symptom of the silent-drop bug.
    """
    n_steps = 5
    schedule = tuple(
        TransientStep(time_s=float(i * 100), inlet_mass_flow_kg_s=8.0 - i)
        for i in range(n_steps)
    )
    spec = _single_pipe_spec(transient=TransientSpec(schedule=schedule))
    text = _render(spec, tmp_path)

    # Pull the first SOURCE block's TIME=(...) array out and count.
    import re
    m = re.search(r"SOURCE LABEL=\"SRC_src\"[^\n]*TIME=\(([^)]+)\)", text)
    assert m is not None, "no SOURCE block found in genkey"
    time_values = [v.strip() for v in m.group(1).split(",")]
    assert len(time_values) == n_steps, (
        f"SOURCE TIME has {len(time_values)} entries, schedule has {n_steps}"
    )


def test_outlet_pressure_step_reaches_pressure_array(tmp_path: Path) -> None:
    spec = _single_pipe_spec(transient=TransientSpec(schedule=(
        TransientStep(time_s=0.0),
        TransientStep(time_s=60.0, outlet_pressure_pa=2.0e5),
    )))
    text = _render(spec, tmp_path)
    # Outlet NODE switches to time-array form when pressure varies.
    assert "TYPE=PRESSURE, TIME=" in text
    assert "PRESSURE=(5000000.0, 200000.0) Pa" in text


def _single_pipe_steady_spec(*, end_time_s: float) -> CaseSpec:
    """Steady-mode twin of `_single_pipe_spec` (no transient block)."""
    from fabot.olga.network_builder import (
        BranchSpec,
        ConnectionSpec,
        EndpointRef,
        MassFlowSourceSpec,
        NetworkSpec,
        NodeSpec,
    )

    pipe = PipeSpec(length_m=1000.0, inner_diameter_m=0.2)
    network = NetworkSpec(
        branches=(BranchSpec(name="line", pipes=(pipe,)),),
        nodes=(
            NodeSpec(name="inlet", kind="closed"),
            NodeSpec(name="outlet", kind="pressure",
                     pressure_pa=5.0e6, temperature_C=25.0),
        ),
        connections=(
            ConnectionSpec(node="inlet", endpoints=(
                EndpointRef(branch="line", terminal="inlet"),)),
            ConnectionSpec(node="outlet", endpoints=(
                EndpointRef(branch="line", terminal="outlet"),)),
        ),
        sources=(
            MassFlowSourceSpec(
                name="src", location="BRANCH-line:PIPE-1",
                temperature_C=70.0, mass_flow_kg_s=8.0,
                gas_mass_fraction=0.4,
            ),
        ),
    )
    return CaseSpec(
        name="steady-endtime",
        network=network,
        fluid_path=DATA / "mini.tab",
        end_time_s=end_time_s,
    )


def _render_steady(spec: CaseSpec, workdir: Path) -> str:
    from fabot.olga.adapter import SteadyCase
    from fabot.olga.case_runner import (
        _adapter_leaks,
        _adapter_valves,
        _required_trend_points_per_branch,
    )

    mb_network, _network, fluid = _materialize(spec)
    case = SteadyCase(
        name=spec.name,
        network=mb_network,
        fluid=fluid,
        extra_trend_points=_required_trend_points_per_branch(spec),
        valves=_adapter_valves(spec),
        leaks=_adapter_leaks(spec),
        end_time_s=spec.end_time_s,
        dt_max_s=spec.numerics.max_dt_s,
        dt_min_s=spec.numerics.min_dt_s,
        dt_start_s=spec.numerics.dt_start_s,
    )
    return GenkeyCaseBuilder().write_steady(case, workdir).genkey_path.read_text("utf-8")


@pytest.mark.parametrize("end_time_s", [600.0, 3600.0, 14400.0, 12345.0])
def test_steady_end_time_reaches_integration_endtime(
    tmp_path: Path, end_time_s: float
) -> None:
    """Regression test for the P1.1 bug class.

    Previously ``GenkeyCaseBuilder.write_steady`` hard-coded
    ``end_time_s=600.0`` in the renderer call, so every steady case
    ran 600 s of post-STEADYSTATE dynamic regardless of the spec.
    The bug was invisible (status=ok, KPIs populated) and caused
    several published sizing studies to be drawn off un-converged
    OLGA runs. This test asserts the spec's value reaches the
    INTEGRATION ENDTIME line in the genkey.
    """
    spec = _single_pipe_steady_spec(end_time_s=end_time_s)
    text = _render_steady(spec, tmp_path)
    # ENDTIME must reflect the spec; STARTTIME stays 0 for cold starts.
    assert "STEADYSTATE=ON" in text
    assert f"INTEGRATION ENDTIME={end_time_s} s" in text

