"""Genkey emission tests for ChokeCommand + PidControllerCommand.

Phase 4 wiring. Verifies the TABLE library line, the VALVE-with-TABLE
inside the FLOWPATH block, the TRANSMITTER inside the same block, the
top-level PIDCONTROLLER NETWORKCOMPONENT, and the two CONNECTION
TERMINALS lines that wire transmitter → controller → choke.

The schema validators (Phase 2) and the adapter translation (Phase 3)
are not re-tested here — those have their own suites. These tests
operate directly on `MultiBranchRenderOptions` with hand-crafted
``ChokeCommand`` / ``PidControllerCommand`` values so emitter output
can be asserted without going through the whole CaseSpec pipeline.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from fabot.olga.adapter import ChokeCommand, PidControllerCommand
from fabot.olga.case_runner import (
    CaseSpec,
    ChokeSpec,
    PidControllerSpec,
    PipeSpec,
    TrendRequest,
    _materialize,
)
from fabot.olga.genkey_emitter import (
    MultiBranchRenderOptions,
    render_multibranch_genkey,
)
from fabot.olga.network_builder import (
    BranchSpec,
    ConnectionSpec,
    EndpointRef,
    NetworkSpec,
    NodeSpec,
    PressureDrivenSourceSpec,
)

DATA = Path(__file__).parent / "data"


def _network() -> NetworkSpec:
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


def _spec(**overrides) -> CaseSpec:
    base = dict(
        name="emit-pid",
        network=_network(),
        fluid_path=DATA / "mini.tab",
        end_time_s=600.0,
        trends=(TrendRequest(name="GT_outlet", variable="GT", location="outlet"),),
    )
    base.update(overrides)
    return CaseSpec(**base)


def _render(spec: CaseSpec, *, schedule=None) -> str:
    """Render via the same code path the runner uses."""

    mb_network, _, fluid = _materialize(spec)
    from fabot.olga.case_runner import _adapter_chokes, _adapter_controllers

    return render_multibranch_genkey(
        mb_network,
        fluid,
        options=MultiBranchRenderOptions(
            case_name=spec.name,
            end_time_s=spec.end_time_s,
            chokes=_adapter_chokes(spec),
            controllers=_adapter_controllers(spec),
            schedule=schedule,
        ),
    )


# ---------------------------------------------------------------------------
# TABLE library
# ---------------------------------------------------------------------------


def test_choke_emits_cv_table_library_line() -> None:
    spec = _spec(chokes=(ChokeSpec(label="C1", location="outlet"),))
    text = _render(spec)
    # The TABLE label is "CV_<choke_label>".
    assert 'TABLE LABEL="CV_C1"' in text
    assert "XVARIABLE=OPEN" in text
    assert "YVARIABLE=CV" in text
    # First and last absolute CV values follow from cv_max=200 and the
    # plug-and-cage curve endpoints (0, 0) and (1, 1).
    # Sniff the POINT=( ... ) tuple — opening 0 → CV 0.0, opening 1 → CV 200.0.
    assert "POINT=(0.0, 0.0," in text
    assert "1.0, 200.0)" in text


def test_choke_table_emitted_before_flowpath() -> None:
    spec = _spec(chokes=(ChokeSpec(label="C1", location="outlet"),))
    text = _render(spec)
    tbl_pos = text.index("TABLE LABEL=\"CV_C1\"")
    fp_pos = text.index("NETWORKCOMPONENT TYPE=FLOWPATH")
    assert tbl_pos < fp_pos


def test_no_table_when_no_chokes() -> None:
    spec = _spec()
    text = _render(spec)
    assert "TABLE LABEL=\"CV_" not in text


# ---------------------------------------------------------------------------
# VALVE-with-TABLE inside FLOWPATH
# ---------------------------------------------------------------------------


def test_choke_emits_valve_table_line_inside_flowpath() -> None:
    spec = _spec(
        chokes=(ChokeSpec(label="C1", location="outlet", phase="GAS"),),
    )
    text = _render(spec)
    # VALVE line with the TABLE reference, PHASE, OPENING.
    assert 'VALVE LABEL="C1"' in text
    assert 'TABLE="CV_C1"' in text
    assert "PHASE=GAS" in text
    assert "OPENING=1.0" in text
    # The VALVE line sits inside its hosting FLOWPATH block.
    fp_open = text.index("NETWORKCOMPONENT TYPE=FLOWPATH, TAG=FP_TRUNK")
    fp_close = text.index("ENDNETWORKCOMPONENT", fp_open)
    valve_pos = text.index('VALVE LABEL="C1"')
    assert fp_open < valve_pos < fp_close


# ---------------------------------------------------------------------------
# TRANSMITTER + PIDCONTROLLER + CONNECTION wiring
# ---------------------------------------------------------------------------


def test_controller_emits_transmitter_inside_flowpath() -> None:
    spec = _spec(
        chokes=(ChokeSpec(label="C1", location="outlet"),),
        controllers=(
            PidControllerSpec(label="P1", choke="C1", setpoint_kg_s=5.0),
        ),
    )
    text = _render(spec)
    assert 'TRANSMITTER LABEL="XMIT_P1"' in text
    assert "VARIABLE=GT" in text
    # Inside the FLOWPATH block.
    fp_open = text.index("NETWORKCOMPONENT TYPE=FLOWPATH, TAG=FP_TRUNK")
    fp_close = text.index("ENDNETWORKCOMPONENT", fp_open)
    xmit_pos = text.index('TRANSMITTER LABEL="XMIT_P1"')
    assert fp_open < xmit_pos < fp_close


def test_controller_emits_pid_block_at_top_level() -> None:
    spec = _spec(
        chokes=(ChokeSpec(label="C1", location="outlet"),),
        controllers=(
            PidControllerSpec(
                label="P1", choke="C1", setpoint_kg_s=5.0,
                gain=0.5, bias=0.3, integral_time_s=30.0,
                norm_range=20.0, stroke_time_s=2.0,
            ),
        ),
    )
    text = _render(spec)
    assert "NETWORKCOMPONENT TYPE=PIDCONTROLLER, TAG=PID_P1" in text
    assert 'PARAMETERS LABEL="P1"' in text
    assert "AMPLIFICATION=0.5" in text
    assert "BIAS=0.3" in text
    assert "INTEGRALCONST=30.0 s" in text
    assert "NORMRANGE=20.0" in text
    assert "STROKETIME=2.0 s" in text


def test_steady_controller_uses_manual_mode() -> None:
    spec = _spec(
        chokes=(ChokeSpec(label="C1", location="outlet"),),
        controllers=(
            PidControllerSpec(label="P1", choke="C1", setpoint_kg_s=5.0),
        ),
    )
    text = _render(spec)  # no schedule ⇒ steady
    # Steady mode collapses to a single MANUAL row.
    assert "MODE=MANUAL" in text
    assert "MODE=(MANUAL, AUTOMATIC)" not in text


def test_transient_controller_uses_auto_handoff() -> None:
    from fabot.olga.adapter import BoundaryFrame

    spec = _spec(
        chokes=(ChokeSpec(label="C1", location="outlet"),),
        controllers=(
            PidControllerSpec(
                label="P1", choke="C1", setpoint_kg_s=5.0,
                auto_start_time_s=10.0,
            ),
        ),
    )
    text = _render(spec, schedule=(BoundaryFrame(time_s=0.0),))
    assert "MODE=(MANUAL, AUTOMATIC)" in text
    assert "TIME=(0, 10.0) s" in text
    assert "SETPOINT=(5.0, 5.0)" in text


def test_controller_connection_lines_wire_transmitter_to_choke() -> None:
    spec = _spec(
        chokes=(ChokeSpec(label="C1", location="outlet"),),
        controllers=(
            PidControllerSpec(label="P1", choke="C1", setpoint_kg_s=5.0),
        ),
    )
    text = _render(spec)
    # Transmitter output → controller input.
    assert (
        "CONNECTION TERMINALS = (FP_TRUNK XMIT_P1@OUTSIG_1, PID_P1 MEASRD)"
        in text
    )
    # Controller output → choke valve input.
    assert (
        "CONNECTION TERMINALS = (PID_P1 CONTR_1, FP_TRUNK C1@VALVESIG)"
        in text
    )


def test_full_round_trip_includes_choke_pid_and_connections() -> None:
    """Single smoke check that all five emission sites land in one render."""

    spec = _spec(
        chokes=(ChokeSpec(label="C1", location="outlet"),),
        controllers=(
            PidControllerSpec(label="P1", choke="C1", setpoint_kg_s=5.0),
        ),
    )
    text = _render(spec)
    for needle in (
        'TABLE LABEL="CV_C1"',
        'VALVE LABEL="C1"',
        'TRANSMITTER LABEL="XMIT_P1"',
        "TAG=PID_P1",
        "PID_P1 MEASRD",
        "C1@VALVESIG",
    ):
        assert needle in text, f"missing emission: {needle!r}"
