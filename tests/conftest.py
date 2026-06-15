"""Shared fixtures."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from fabot.domain import (
    Branch,
    Connection,
    EndpointRef,
    Fluid,
    MultiBranchNetwork,
    Network,
    Node,
    OperatingPoint,
    PipeSegment,
    ResolvedSourceLocation,
    SourceKind,
    SourceState,
    TabFluid,
)


def single_branch_network_dict(
    pipes: list[dict[str, Any]],
    boundary: dict[str, Any],
    *,
    branch_name: str = "trunk",
) -> dict[str, Any]:
    """Return a JSON-shaped NetworkSpec dict for the v1 ``pipes+boundary`` shape.

    Mirrors :func:`fabot.olga.case_runner.make_single_branch_network` but emits raw
    dicts so it can be merged into JSON-style ``CaseSpec`` payloads
    used in CLI / MCP tests.
    """
    return {
        "branches": [{"name": branch_name, "pipes": list(pipes)}],
        "nodes": [
            {"name": "src", "kind": "closed"},
            {
                "name": "sink",
                "kind": "pressure",
                "pressure_pa": float(boundary["outlet_pressure_pa"]),
                "temperature_C": float(boundary["inlet_temperature_C"]),
            },
        ],
        "connections": [
            {"node": "src", "endpoints": [{"branch": branch_name, "terminal": "inlet"}]},
            {"node": "sink", "endpoints": [{"branch": branch_name, "terminal": "outlet"}]},
        ],
        "sources": [
            {
                "kind": "massflow",
                "name": "inlet_well",
                "location": f"BRANCH-{branch_name}:PIPE-1:1",
                "mass_flow_kg_s": float(boundary["inlet_mass_flow_kg_s"]),
                "temperature_C": float(boundary["inlet_temperature_C"]),
                "gas_mass_fraction": float(
                    boundary.get("inlet_gas_mass_fraction", 0.5)
                ),
            }
        ],
    }

DATA = Path(__file__).parent / "data"


def pytest_addoption(parser) -> None:
    parser.addoption(
        "--update-golden",
        action="store_true",
        default=False,
        help="Overwrite golden snapshots instead of asserting.",
    )


@pytest.fixture()
def mini_fluid() -> Fluid:
    return TabFluid(label="MiniFluid", pvt_table_path=DATA / "mini.tab")


@pytest.fixture()
def three_segment_network() -> Network:
    return Network(
        name="line",
        segments=(
            PipeSegment(
                name="S1",
                length_m=500.0,
                inner_diameter_m=0.20,
                wall_thickness_m=0.012,
                roughness_m=4.5e-5,
                inclination_deg=0.0,
                u_value_W_m2K=5.0,
                ambient_temperature_C=4.0,
            ),
            PipeSegment(
                name="S2",
                length_m=1000.0,
                inner_diameter_m=0.20,
                wall_thickness_m=0.012,
                roughness_m=4.5e-5,
                inclination_deg=2.0,
                u_value_W_m2K=5.0,
                ambient_temperature_C=4.0,
            ),
            PipeSegment(
                name="S3",
                length_m=500.0,
                inner_diameter_m=0.20,
                wall_thickness_m=0.012,
                roughness_m=4.5e-5,
                inclination_deg=-1.0,
                u_value_W_m2K=5.0,
                ambient_temperature_C=4.0,
            ),
        ),
    )


@pytest.fixture()
def base_operating_point() -> OperatingPoint:
    return OperatingPoint(
        p_inlet_pa=1.5e7,
        p_outlet_pa=5.0e6,
        t_inlet_C=60.0,
        t_ambient_C=4.0,
        mass_flow_gas_kg_s=1.0,
        mass_flow_liquid_kg_s=4.0,
    )


@pytest.fixture()
def three_pipe_mb_network() -> MultiBranchNetwork:
    """Single-branch, three-pipe :class:`MultiBranchNetwork` fixture.

    Geometry mirrors :func:`three_segment_network` (500 m + 1000 m + 500 m
    pipes; the middle pipe inclines +2°, the last −1°). Carries a single
    MASSFLOW source at the inlet (5 kg/s, 60 °C, 20 % gas) and a single
    PRESSURE outlet node at 5 MPa, 20 °C.
    """
    return MultiBranchNetwork(
        name="line",
        branches=(
            Branch(
                name="line",
                pipes=(
                    PipeSegment(
                        name="S1", length_m=500.0, inner_diameter_m=0.20,
                        wall_thickness_m=0.012, roughness_m=4.5e-5,
                        inclination_deg=0.0, u_value_W_m2K=5.0,
                        ambient_temperature_C=4.0,
                    ),
                    PipeSegment(
                        name="S2", length_m=1000.0, inner_diameter_m=0.20,
                        wall_thickness_m=0.012, roughness_m=4.5e-5,
                        inclination_deg=2.0, u_value_W_m2K=5.0,
                        ambient_temperature_C=4.0,
                    ),
                    PipeSegment(
                        name="S3", length_m=500.0, inner_diameter_m=0.20,
                        wall_thickness_m=0.012, roughness_m=4.5e-5,
                        inclination_deg=-1.0, u_value_W_m2K=5.0,
                        ambient_temperature_C=4.0,
                    ),
                ),
            ),
        ),
        nodes=(
            Node(name="inlet", kind="closed"),
            Node(
                name="outlet", kind="pressure",
                pressure_pa=5.0e6, temperature_C=20.0,
                gas_mass_fraction=1.0,
            ),
        ),
        connections=(
            Connection(
                node="inlet",
                endpoints=(EndpointRef(branch="line", terminal="inlet"),),
            ),
            Connection(
                node="outlet",
                endpoints=(EndpointRef(branch="line", terminal="outlet"),),
            ),
        ),
        sources=(
            SourceState(
                name="src", kind=SourceKind.MASSFLOW,
                location=ResolvedSourceLocation(
                    branch_name="line", pipe_index=1, section=1,
                ),
                mass_flow_kg_s=5.0, temperature_C=60.0,
                gas_mass_fraction=0.2,
            ),
        ),
    )
