"""Tests for the :mod:`fabot.olga.genkey_builder` facade.

The case builder is a thin wrapper around
:func:`fabot.olga.genkey_emitter.render_multibranch_genkey`. These
tests exercise the facade's responsibilities only: PVT + ``.rsw`` copy,
schedule handling, and the steady ↔ transient dispatch. The grammar of
the emitted genkey is covered in :mod:`tests.test_multibranch_emitter`.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from fabot.domain import (
    Branch,
    Connection,
    EndpointRef,
    Fluid,
    MultiBranchNetwork,
    Node,
    PipeSegment,
    ResolvedSourceLocation,
    SourceKind,
    SourceState,
)
from fabot.olga.adapter import BoundaryFrame, SteadyCase, TransientCase
from fabot.olga.genkey_builder import GenkeyCaseBuilder


def _pipe(name: str, length_m: float, inclination_deg: float = 0.0) -> PipeSegment:
    return PipeSegment(
        name=name,
        length_m=length_m,
        inner_diameter_m=0.20,
        wall_thickness_m=0.012,
        roughness_m=4.5e-5,
        inclination_deg=inclination_deg,
        u_value_W_m2K=5.0,
        ambient_temperature_C=4.0,
    )


def test_steady_genkey_renders_expected_blocks(
    tmp_path: Path, three_pipe_mb_network: MultiBranchNetwork, mini_fluid: Fluid,
) -> None:
    case = SteadyCase(
        name="SteadyA",
        network=three_pipe_mb_network,
        fluid=mini_fluid,
    )
    generated = GenkeyCaseBuilder().write_steady(case, tmp_path)
    text = generated.genkey_path.read_text(encoding="utf-8")

    assert "OPTIONS FLOWMODEL=OLGAHD, STEADYSTATE=ON" in text
    assert "FILES PVTFILE=./mini.tab" in text
    for i in range(1, 4):
        assert f'PIPE LABEL="PIPE-{i}"' in text
    assert 'SOURCE LABEL="SRC_src"' in text
    assert "MASSFLOW=(5.0) kg/s" in text
    assert "TEMPERATURE=(60.0) C" in text
    assert "TYPE=PRESSURE, PRESSURE=5000000.0 Pa" in text
    assert "CONNECTION TERMINALS = (FP_LINE INLET, NODE_INLET FLOWTERM_1)" in text
    assert text.rstrip().endswith("ENDCASE")
    assert (tmp_path / "mini.tab").is_file()


def test_transient_genkey_uses_endtime(
    tmp_path: Path, three_pipe_mb_network: MultiBranchNetwork, mini_fluid: Fluid,
) -> None:
    case = TransientCase(
        name="Cool1",
        network=three_pipe_mb_network,
        fluid=mini_fluid,
        end_time_s=3600.0,
    )
    generated = GenkeyCaseBuilder().write_transient(case, tmp_path)
    text = generated.genkey_path.read_text(encoding="utf-8")
    # No schedule supplied → SOURCE keeps a single-row TIME=(0) array.
    assert "ENDTIME=3600.0 s" in text
    assert "STEADYSTATE=ON" not in text


def test_pipe_geometry_carries_to_keyword(
    tmp_path: Path, three_pipe_mb_network: MultiBranchNetwork, mini_fluid: Fluid,
) -> None:
    case = SteadyCase(
        name="GeoCheck",
        network=three_pipe_mb_network,
        fluid=mini_fluid,
    )
    text = GenkeyCaseBuilder().write_steady(case, tmp_path).genkey_path.read_text()
    assert "LENGTH=1000.0 m" in text
    assert "DIAMETER=0.2 m" in text
    assert "ROUGHNESS=4.5e-05 m" in text


def test_per_pipe_heat_transfer_blocks(
    tmp_path: Path, three_pipe_mb_network: MultiBranchNetwork, mini_fluid: Fluid,
) -> None:
    case = SteadyCase(
        name="HT",
        network=three_pipe_mb_network,
        fluid=mini_fluid,
    )
    text = GenkeyCaseBuilder().write_steady(case, tmp_path).genkey_path.read_text()
    for i in range(1, 4):
        assert f'HEATTRANSFER LABEL="HT_line_{i}"' in text


def test_transient_genkey_emits_schedule_and_outlet_p_array(
    tmp_path: Path, three_pipe_mb_network: MultiBranchNetwork, mini_fluid: Fluid,
) -> None:
    case = TransientCase(
        name="Schedule",
        network=three_pipe_mb_network,
        fluid=mini_fluid,
        end_time_s=900.0,
        boundary_schedule=(
            BoundaryFrame(time_s=0.0, inlet_mass_flow_kg_s=5.0,
                          outlet_pressure_pa=5.0e6),
            BoundaryFrame(time_s=300.0, inlet_mass_flow_kg_s=2.5,
                          outlet_pressure_pa=5.0e6),
            BoundaryFrame(
                time_s=600.0,
                inlet_mass_flow_kg_s=0.0,
                outlet_pressure_pa=2.0e6,
            ),
        ),
    )
    text = GenkeyCaseBuilder().write_transient(case, tmp_path).genkey_path.read_text()
    assert "TIME=(0.0, 300.0, 600.0) s" in text
    assert "MASSFLOW=(5.0, 2.5, 0.0) kg/s" in text
    assert "TYPE=PRESSURE, TIME=" in text
    assert "PRESSURE=(5000000.0, 5000000.0, 2000000.0) Pa" in text
    assert "ENDTIME=900.0 s" in text


def test_transient_genkey_steady_outlet_when_p_unchanged(
    tmp_path: Path, three_pipe_mb_network: MultiBranchNetwork, mini_fluid: Fluid,
) -> None:
    case = TransientCase(
        name="ConstP",
        network=three_pipe_mb_network,
        fluid=mini_fluid,
        end_time_s=600.0,
        boundary_schedule=(
            BoundaryFrame(time_s=0.0, inlet_mass_flow_kg_s=5.0,
                          outlet_pressure_pa=5.0e6),
            BoundaryFrame(time_s=600.0, inlet_mass_flow_kg_s=0.0,
                          outlet_pressure_pa=5.0e6),
        ),
    )
    text = GenkeyCaseBuilder().write_transient(case, tmp_path).genkey_path.read_text()
    assert "TYPE=PRESSURE, PRESSURE=" in text
    assert "TYPE=PRESSURE, TIME=" not in text


# ---------------------------------------------------------------------------
# Restart support
# ---------------------------------------------------------------------------


def test_genkey_emits_restart_read_when_restart_from_set(
    tmp_path: Path, three_pipe_mb_network: MultiBranchNetwork, mini_fluid: Fluid,
) -> None:
    parent_rsw = tmp_path / "parent.rsw"
    parent_rsw.write_bytes(b"PLACEHOLDER")
    case = TransientCase(
        name="Child",
        network=three_pipe_mb_network,
        fluid=mini_fluid,
        end_time_s=300.0,
        restart_from=parent_rsw,
        start_time_s=600.0,
    )
    generated = GenkeyCaseBuilder().write_transient(case, tmp_path)
    text = generated.genkey_path.read_text(encoding="utf-8")
    assert 'RESTART READFILE=ON, FILE="./parent.rsw"' in text
    copied = tmp_path / "parent.rsw"
    assert copied.is_file()
    assert copied.read_bytes() == b"PLACEHOLDER"
    # On a restart run STARTTIME is omitted; ENDTIME is absolute.
    assert "STARTTIME" not in text
    assert "ENDTIME=900.0 s" in text


def test_no_restart_keyword_when_restart_from_unset(
    tmp_path: Path, three_pipe_mb_network: MultiBranchNetwork, mini_fluid: Fluid,
) -> None:
    case = TransientCase(
        name="Solo",
        network=three_pipe_mb_network,
        fluid=mini_fluid,
        end_time_s=300.0,
    )
    text = GenkeyCaseBuilder().write_transient(case, tmp_path).genkey_path.read_text()
    assert "READFILE=ON" not in text
    assert "STARTTIME=0.0 s" in text or "STARTTIME=0 s" in text


def test_restart_offsets_schedule_times_to_absolute(
    tmp_path: Path, three_pipe_mb_network: MultiBranchNetwork, mini_fluid: Fluid,
) -> None:
    parent_rsw = tmp_path / "p.rsw"
    parent_rsw.write_bytes(b"")
    case = TransientCase(
        name="C",
        network=three_pipe_mb_network,
        fluid=mini_fluid,
        end_time_s=600.0,
        boundary_schedule=(
            BoundaryFrame(time_s=0.0, inlet_mass_flow_kg_s=5.0,
                          outlet_pressure_pa=5.0e6),
            BoundaryFrame(time_s=300.0, inlet_mass_flow_kg_s=2.5,
                          outlet_pressure_pa=5.0e6),
            BoundaryFrame(time_s=600.0, inlet_mass_flow_kg_s=0.0,
                          outlet_pressure_pa=5.0e6),
        ),
        restart_from=parent_rsw,
        start_time_s=1000.0,
    )
    text = GenkeyCaseBuilder().write_transient(case, tmp_path).genkey_path.read_text()
    # Schedule entries emitted in absolute simulation time.
    assert "TIME=(1000.0, 1300.0, 1600.0) s" in text
    assert "ENDTIME=1600.0 s" in text
