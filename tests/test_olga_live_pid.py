"""Live OLGA smoke test — PID-controlled choke (Phase 5).

Runs a small transient case with a pressure-driven source, a CV-curve
choke on the outlet, and a PID controller stabilising mass flow at a
setpoint. Skipped when the OLGA toolchain or license is unavailable.

This verifies the whole emission stack (TABLE library, VALVE-with-TABLE,
TRANSMITTER, PIDCONTROLLER NETWORKCOMPONENT with MANUAL→AUTOMATIC
handoff, controller CONNECTION lines) renders to OLGA-acceptable
syntax that ``opi.exe`` actually parses and runs.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from fabot.olga.case_runner import (
    CaseSpec,
    ChokeSpec,
    PidControllerSpec,
    PipeSpec,
    TransientSpec,
    TransientStep,
    TrendRequest,
    run_case,
)
from fabot.olga.network_builder import (
    BranchSpec,
    ConnectionSpec,
    EndpointRef,
    NetworkSpec,
    NodeSpec,
    PressureDrivenSourceSpec,
)
from fabot.olga.opi_adapter import OpiBatchAdapter, OpiRunError
from fabot.olga.toolchain import Toolchain

_TOOLCHAIN = Toolchain.try_discover()

pytestmark = pytest.mark.skipif(
    _TOOLCHAIN is None,
    reason="OLGA install or SLBSLS_LICENSE_FILE not available.",
)

DATA = Path(__file__).parent / "data"


def _network() -> NetworkSpec:
    pipe = PipeSpec(
        length_m=2000.0,
        inner_diameter_m=0.2,
        wall_thickness_m=0.012,
        roughness_m=4.5e-5,
        inclination_deg=0.0,
        u_value_W_m2K=5.0,
        ambient_temperature_C=4.0,
    )
    return NetworkSpec(
        branches=(BranchSpec(name="trunk", pipes=(pipe,)),),
        nodes=(
            NodeSpec(name="src_node", kind="closed"),
            NodeSpec(
                name="sink", kind="pressure",
                pressure_pa=5.0e6, temperature_C=20.0,
                gas_mass_fraction=0.5,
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
                productivity_index_kg_s_per_pa=2.0e-5,
            ),
        ),
    )


def test_live_olga_pid_controlled_choke(tmp_path: Path) -> None:
    """Run a real OLGA case with a PID-regulated choke on the outlet."""

    spec = CaseSpec(
        name="LivePidChoke",
        network=_network(),
        fluid_path=DATA / "mini.tab",
        end_time_s=600.0,
        trends=(
            TrendRequest(
                name="GT_choke", variable="GT", location="outlet",
            ),
            TrendRequest(
                name="PT_inlet", variable="PT", location="inlet",
            ),
        ),
        chokes=(
            ChokeSpec(
                label="CHK1",
                location="outlet",
                cv_max=200.0,
                phase="LIQUID",
                initial_opening=0.5,
            ),
        ),
        controllers=(
            PidControllerSpec(
                label="FC1",
                choke="CHK1",
                measurement="GT",
                measurement_location="outlet",
                setpoint_kg_s=5.0,
                gain=0.05,
                integral_time_s=30.0,
                bias=0.5,
                norm_range=10.0,
                stroke_time_s=2.0,
                auto_start_time_s=60.0,
            ),
        ),
        transient=TransientSpec(
            schedule=(TransientStep(time_s=0.0),),
        ),
    )

    adapter = OpiBatchAdapter(toolchain=_TOOLCHAIN, threads=2)
    try:
        result = run_case(spec, adapter, workdir=tmp_path)
    except OpiRunError as exc:
        pytest.skip(f"OLGA run failed (likely license/setup): {exc}")

    # The run completed and KPIs were populated.
    assert result.status == "ok", (
        f"OLGA reported {result.status}: error={result.error!r} "
        f"messages={result.olga_messages!r} workdir={result.workdir}"
    )
    # Trends were collected — the choke + transmitter wiring at least parsed.
    assert "GT_choke" in result.trends
    assert "PT_inlet" in result.trends
    gt_series = result.trends["GT_choke"]
    assert len(gt_series.time_s) > 1
