"""Tests for `_adapter_chokes` / `_adapter_controllers` translation.

Phase 3 wiring: CaseSpec.chokes / .controllers → adapter ChokeCommand /
PidControllerCommand. Validates location resolution, label / tag
synthesis, and the measurement-location fallback (controller without
an explicit measurement_location reads from its choke's location).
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
    _adapter_chokes,
    _adapter_controllers,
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
        name="adapter-pid",
        network=_network(),
        fluid_path=DATA / "mini.tab",
        end_time_s=600.0,
        trends=(TrendRequest(name="GT_outlet", variable="GT", location="outlet"),),
    )
    base.update(overrides)
    return CaseSpec(**base)


def test_adapter_chokes_resolves_and_carries_defaults() -> None:
    spec = _spec(chokes=(ChokeSpec(label="C1", location="outlet"),))
    cmds = _adapter_chokes(spec)
    assert len(cmds) == 1
    cmd = cmds[0]
    assert isinstance(cmd, ChokeCommand)
    assert cmd.label == "C1"
    assert cmd.branch_name == "trunk"
    assert cmd.pipe_index == 1
    # outlet of a 1-pipe / N-section branch → section_boundary = nsegment+1
    assert cmd.section_boundary >= 2
    assert cmd.cv_max == 200.0
    assert cmd.phase == "LIQUID"
    assert cmd.initial_opening == 1.0
    # Default plug-and-cage backfill.
    assert cmd.cv_curve[0] == (0.0, 0.0)
    assert cmd.cv_curve[-1] == (1.0, 1.0)
    assert len(cmd.cv_curve) == 11


def test_adapter_chokes_empty_when_none_requested() -> None:
    spec = _spec()
    assert _adapter_chokes(spec) == ()


def test_adapter_controllers_fall_back_to_choke_location() -> None:
    spec = _spec(
        chokes=(ChokeSpec(label="C1", location="outlet"),),
        controllers=(
            PidControllerSpec(label="P1", choke="C1", setpoint_kg_s=5.0),
        ),
    )
    chokes = _adapter_chokes(spec)
    ctls = _adapter_controllers(spec)
    assert len(ctls) == 1
    ctl = ctls[0]
    assert isinstance(ctl, PidControllerCommand)
    assert ctl.label == "P1"
    assert ctl.choke_label == "C1"
    assert ctl.transmitter_label == "XMIT_P1"
    assert ctl.tag == "PID_P1"
    # Falls back to the choke's resolved location.
    assert ctl.meas_branch_name == chokes[0].branch_name
    assert ctl.meas_pipe_index == chokes[0].pipe_index
    assert ctl.meas_section == chokes[0].section_boundary
    # Defaults propagate through.
    assert ctl.measurement == "GT"
    assert ctl.setpoint_kg_s == 5.0
    assert ctl.gain == 0.001
    assert ctl.integral_time_s == 60.0
    assert ctl.bias == 0.5
    assert ctl.auto_start_time_s == 0.0


def test_adapter_controllers_uses_explicit_measurement_location() -> None:
    spec = _spec(
        chokes=(ChokeSpec(label="C1", location="outlet"),),
        controllers=(
            PidControllerSpec(
                label="P1", choke="C1", setpoint_kg_s=5.0,
                measurement="GG",
                measurement_location="BRANCH-trunk:PIPE-1:1",
            ),
        ),
    )
    ctls = _adapter_controllers(spec)
    assert ctls[0].measurement == "GG"
    assert ctls[0].meas_branch_name == "trunk"
    assert ctls[0].meas_pipe_index == 1
    assert ctls[0].meas_section == 1
