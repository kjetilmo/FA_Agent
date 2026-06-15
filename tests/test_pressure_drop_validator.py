"""Tests for the single-phase Darcy–Weisbach pressure-drop estimator."""

from __future__ import annotations

import math
from pathlib import Path

import pytest

from fabot.olga.case_runner import BoundaryConditions, CaseSpec, PipeSpec, make_single_branch_network
from fabot.tools.pressure_drop_validator import (
    PressureDropEstimate,
    _friction_factor,
    darcy_weisbach_estimate,
)

DATA = Path(__file__).parent / "data"


def _spec(pipes: tuple[PipeSpec, ...], mass_flow_kg_s: float = 10.0) -> CaseSpec:
    return CaseSpec(
        name="dw",
        network=make_single_branch_network(
            pipes,
            BoundaryConditions(
                inlet_mass_flow_kg_s=mass_flow_kg_s,
                inlet_temperature_C=20.0,
                inlet_gas_mass_fraction=0.5,
                outlet_pressure_pa=5.0e6,
            ),
        ),
        fluid_path=DATA / "mini.tab",
    )


def test_horizontal_single_phase_matches_hand_calculation() -> None:
    # 1 km × 0.2 m ID horizontal pipe, water-like fluid, 10 kg/s.
    rho = 1000.0
    mu = 1.0e-3
    length = 1000.0
    diameter = 0.2
    roughness = 5e-5
    mass_flow = 10.0

    pipe = PipeSpec(
        length_m=length,
        inner_diameter_m=diameter,
        roughness_m=roughness,
        inclination_deg=0.0,
    )
    spec = _spec((pipe,), mass_flow_kg_s=mass_flow)

    est = darcy_weisbach_estimate(spec, rho, mu)

    area = math.pi * diameter * diameter / 4.0
    velocity = mass_flow / (rho * area)
    reynolds = rho * velocity * diameter / mu
    arg = (roughness / diameter) / 3.7 + 5.74 / (reynolds**0.9)
    f = 0.25 / (math.log10(arg) ** 2)
    expected_dp = f * (length / diameter) * 0.5 * rho * velocity * velocity

    assert est.dp_hydrostatic_pa == pytest.approx(0.0, abs=1e-9)
    assert est.dp_friction_pa == pytest.approx(expected_dp, rel=1e-6)
    assert est.dp_total_pa == pytest.approx(expected_dp, rel=1e-6)
    assert len(est.per_segment) == 1
    seg = est.per_segment[0]
    assert seg.pipe_index == 1
    assert seg.velocity_m_s == pytest.approx(velocity, rel=1e-9)
    assert seg.reynolds == pytest.approx(reynolds, rel=1e-9)
    assert seg.friction_factor == pytest.approx(f, rel=1e-6)
    assert est.assumptions["mixture_density_kg_m3"] == rho
    assert est.assumptions["total_mass_flow_kg_s"] == mass_flow


def test_pure_hydrostatic_segment() -> None:
    # Tiny mass flow so friction is negligible, steep incline.
    rho = 800.0
    mu = 1.0e-3
    length = 500.0
    angle = 30.0
    pipe = PipeSpec(
        length_m=length,
        inner_diameter_m=0.5,  # large ID further suppresses friction
        inclination_deg=angle,
    )
    spec = _spec((pipe,), mass_flow_kg_s=1e-6)

    est = darcy_weisbach_estimate(spec, rho, mu)

    expected_hyd = rho * 9.80665 * length * math.sin(math.radians(angle))
    assert est.dp_hydrostatic_pa == pytest.approx(expected_hyd, rel=1e-9)
    # Friction should be many orders of magnitude smaller than hydrostatic.
    assert abs(est.dp_friction_pa) < 1e-3 * abs(expected_hyd)


def test_multi_segment_friction_is_additive() -> None:
    rho = 1000.0
    mu = 1.0e-3
    one_pipe = (
        PipeSpec(length_m=1000.0, inner_diameter_m=0.2, roughness_m=5e-5),
    )
    two_pipes = (
        PipeSpec(length_m=500.0, inner_diameter_m=0.2, roughness_m=5e-5),
        PipeSpec(length_m=500.0, inner_diameter_m=0.2, roughness_m=5e-5),
    )

    est_one = darcy_weisbach_estimate(_spec(one_pipe), rho, mu)
    est_two = darcy_weisbach_estimate(_spec(two_pipes), rho, mu)

    assert est_two.dp_friction_pa == pytest.approx(est_one.dp_friction_pa, rel=1e-9)
    assert est_two.dp_hydrostatic_pa == pytest.approx(0.0, abs=1e-9)
    assert len(est_two.per_segment) == 2


def test_negative_inclination_gives_negative_hydrostatic() -> None:
    rho = 1000.0
    mu = 1.0e-3
    pipe = PipeSpec(length_m=1000.0, inner_diameter_m=0.2, inclination_deg=-5.0)
    est = darcy_weisbach_estimate(_spec((pipe,)), rho, mu)
    assert est.dp_hydrostatic_pa < 0.0
    assert est.dp_friction_pa > 0.0


def test_rejects_nonpositive_density() -> None:
    pipe = PipeSpec(length_m=100.0, inner_diameter_m=0.2)
    with pytest.raises(ValueError, match="mixture_density"):
        darcy_weisbach_estimate(_spec((pipe,)), 0.0, 1e-3)


def test_rejects_nonpositive_viscosity() -> None:
    pipe = PipeSpec(length_m=100.0, inner_diameter_m=0.2)
    with pytest.raises(ValueError, match="mixture_viscosity"):
        darcy_weisbach_estimate(_spec((pipe,)), 1000.0, 0.0)


def test_friction_factor_branches() -> None:
    # Laminar
    f_lam = _friction_factor(1000.0, 1e-4)
    assert f_lam == pytest.approx(64.0 / 1000.0, rel=1e-9)
    # Fully turbulent (matches raw Swamee–Jain)
    re = 1.0e5
    eps_d = 1e-4
    arg = eps_d / 3.7 + 5.74 / (re**0.9)
    expected = 0.25 / (math.log10(arg) ** 2)
    assert _friction_factor(re, eps_d) == pytest.approx(expected, rel=1e-9)
    # Zero flow
    assert _friction_factor(0.0, 1e-4) == 0.0


def test_estimate_round_trips_through_pydantic() -> None:
    pipe = PipeSpec(length_m=1000.0, inner_diameter_m=0.2)
    est = darcy_weisbach_estimate(_spec((pipe,)), 1000.0, 1e-3)
    dumped = est.model_dump(mode="json")
    reloaded = PressureDropEstimate.model_validate(dumped)
    assert reloaded == est


def test_per_branch_estimate_on_two_well_manifold() -> None:
    """Per-branch decomposition: two wells commingling, no junction balance."""
    from fabot.olga.network_builder import (
        BranchSpec,
        ConnectionSpec,
        EndpointRef,
        MassFlowSourceSpec,
        NetworkSpec,
        NodeSpec,
    )
    pipe_short = PipeSpec(length_m=1000.0, inner_diameter_m=0.2, roughness_m=5e-5)
    pipe_long = PipeSpec(length_m=2000.0, inner_diameter_m=0.2, roughness_m=5e-5)
    pipe_trunk = PipeSpec(length_m=5000.0, inner_diameter_m=0.3, roughness_m=5e-5)
    spec = CaseSpec(
        name="manifold",
        network=NetworkSpec(
            branches=(
                BranchSpec(name="A", pipes=(pipe_short,)),
                BranchSpec(name="B", pipes=(pipe_long,)),
                BranchSpec(name="trunk", pipes=(pipe_trunk,)),
            ),
            nodes=(
                NodeSpec(name="A_in", kind="closed"),
                NodeSpec(name="B_in", kind="closed"),
                NodeSpec(name="J", kind="junction"),
                NodeSpec(name="sink", kind="pressure",
                         pressure_pa=5e6, temperature_C=20.0),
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
                    temperature_C=65.0, mass_flow_kg_s=6.0,
                ),
            ),
        ),
        fluid_path=DATA / "mini.tab",
    )
    est = darcy_weisbach_estimate(spec, 1000.0, 1e-3)
    assert set(est.per_branch) == {"A", "B", "trunk"}
    bA = est.per_branch["A"]
    bB = est.per_branch["B"]
    bT = est.per_branch["trunk"]
    # Source flows recorded per branch.
    assert bA.inlet_mass_flow_kg_s == pytest.approx(8.0)
    assert bB.inlet_mass_flow_kg_s == pytest.approx(6.0)
    # Trunk has no source on it — junction-balance is intentionally skipped,
    # so the estimator integrates trunk at zero mass flow (no friction).
    assert bT.inlet_mass_flow_kg_s == 0.0
    assert bT.dp_friction_pa == pytest.approx(0.0, abs=1.0)
    # Branch A is shorter than B → A friction < B friction at equal ID and
    # similar flow regime.
    assert bA.dp_friction_pa < bB.dp_friction_pa
    # Top-level dp_total reports the worst branch (largest |dp_total|).
    worst = max(est.per_branch.values(), key=lambda b: abs(b.dp_total_pa))
    assert est.dp_total_pa == pytest.approx(worst.dp_total_pa)


def test_in_line_negative_source_reduces_downstream_flow() -> None:
    """A negative MASSFLOW source is a withdrawal — friction drops after it."""
    from fabot.olga.network_builder import (
        BranchSpec,
        ConnectionSpec,
        EndpointRef,
        MassFlowSourceSpec,
        NetworkSpec,
        NodeSpec,
    )
    pipe = PipeSpec(length_m=1000.0, inner_diameter_m=0.2, roughness_m=5e-5)
    spec = CaseSpec(
        name="withdrawal",
        network=NetworkSpec(
            branches=(BranchSpec(name="trunk", pipes=(pipe, pipe)),),
            nodes=(
                NodeSpec(name="src", kind="closed"),
                NodeSpec(name="snk", kind="pressure",
                         pressure_pa=5e6, temperature_C=20.0),
            ),
            connections=(
                ConnectionSpec(node="src", endpoints=(
                    EndpointRef(branch="trunk", terminal="inlet"),)),
                ConnectionSpec(node="snk", endpoints=(
                    EndpointRef(branch="trunk", terminal="outlet"),)),
            ),
            sources=(
                MassFlowSourceSpec(
                    name="inlet", location="BRANCH-trunk:PIPE-1",
                    temperature_C=70.0, mass_flow_kg_s=10.0,
                ),
                MassFlowSourceSpec(
                    name="offtake", location="BRANCH-trunk:PIPE-2",
                    temperature_C=70.0, mass_flow_kg_s=-7.0,
                ),
            ),
        ),
        fluid_path=DATA / "mini.tab",
    )
    est = darcy_weisbach_estimate(spec, 1000.0, 1e-3)
    segs = est.per_branch["trunk"].per_segment
    assert len(segs) == 2
    # Pipe 1 sees 10 kg/s; pipe 2 sees 3 kg/s.
    assert segs[0].velocity_m_s > segs[1].velocity_m_s
    assert segs[0].dp_friction_pa > segs[1].dp_friction_pa
