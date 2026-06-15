"""Tests for the multi-branch domain types added in Phase 12.2.

These exercise:
- The new domain carriers (Branch, Node, Connection, MultiBranchNetwork,
  SourceState) directly — structural invariants the OLGA emitter relies
  on.
- The NetworkSpec.to_domain() bridge — round-trip from the LLM-facing
  spec layer to the domain layer.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from fabot.olga.case_runner import PipeSpec
from fabot.domain import (
    Branch,
    Connection,
    EndpointRef,
    MultiBranchNetwork,
    Node,
    PipeSegment,
    ResolvedSourceLocation,
    SourceKind,
    SourceState,
)
from fabot.olga.network_builder import (
    BranchSpec,
    ConnectionSpec,
    InflowRelationSourceSpec,
    MassFlowSourceSpec,
    NetworkSpec,
    NodeSpec,
    PressureDrivenSourceSpec,
)
from fabot.olga.network_builder import EndpointRef as SpecEndpointRef


def _pipe_seg(name: str = "p1", length_m: float = 1000.0) -> PipeSegment:
    return PipeSegment(
        name=name,
        length_m=length_m,
        inner_diameter_m=0.2,
        wall_thickness_m=0.012,
        roughness_m=4.5e-5,
        inclination_deg=0.0,
        u_value_W_m2K=5.0,
        ambient_temperature_C=4.0,
    )


# ---------------------------------------------------------------------------
# Source state
# ---------------------------------------------------------------------------


class TestSourceState:
    def _loc(self) -> ResolvedSourceLocation:
        return ResolvedSourceLocation(branch_name="trunk", pipe_index=1, section=1)

    def test_massflow_requires_mass_flow(self) -> None:
        with pytest.raises(ValidationError):
            SourceState(
                name="s", kind=SourceKind.MASSFLOW, location=self._loc(),
                temperature_C=20.0, gas_mass_fraction=0.5,
            )

    def test_massflow_requires_temperature_and_gmf(self) -> None:
        with pytest.raises(ValidationError):
            SourceState(
                name="s", kind=SourceKind.MASSFLOW, location=self._loc(),
                mass_flow_kg_s=5.0,
            )

    def test_massflow_negative_is_sink(self) -> None:
        s = SourceState(
            name="s", kind=SourceKind.MASSFLOW, location=self._loc(),
            mass_flow_kg_s=-3.0, temperature_C=20.0, gas_mass_fraction=0.5,
        )
        assert s.is_sink

    def test_pressuredriven_requires_ipr_fields(self) -> None:
        with pytest.raises(ValidationError):
            SourceState(
                name="s", kind=SourceKind.PRESSUREDRIVEN, location=self._loc(),
                temperature_C=20.0, gas_mass_fraction=0.5,
                reservoir_pressure_pa=1e7,
            )

    def test_inflowrelation_table_lengths_must_match(self) -> None:
        with pytest.raises(ValidationError):
            SourceState(
                name="s", kind=SourceKind.INFLOWRELATION, location=self._loc(),
                temperature_C=20.0, gas_mass_fraction=0.5,
                pressure_pa_table=(1e5, 2e5, 3e5),
                mass_flow_kg_s_table=(1.0, 2.0),
            )

    def test_inflowrelation_pressure_strictly_increasing(self) -> None:
        with pytest.raises(ValidationError):
            SourceState(
                name="s", kind=SourceKind.INFLOWRELATION, location=self._loc(),
                temperature_C=20.0, gas_mass_fraction=0.5,
                pressure_pa_table=(1e5, 1e5),
                mass_flow_kg_s_table=(1.0, 2.0),
            )

    def test_inflowrelation_ok(self) -> None:
        s = SourceState(
            name="s", kind=SourceKind.INFLOWRELATION, location=self._loc(),
            temperature_C=20.0, gas_mass_fraction=0.5,
            pressure_pa_table=(1e5, 2e5, 3e5),
            mass_flow_kg_s_table=(5.0, 3.0, 1.0),
        )
        assert not s.is_sink


# ---------------------------------------------------------------------------
# Branch / Node / Connection / MultiBranchNetwork
# ---------------------------------------------------------------------------


class TestNode:
    def test_pressure_requires_pressure_and_temperature(self) -> None:
        with pytest.raises(ValidationError):
            Node(name="n", kind="pressure", pressure_pa=1e7)
        with pytest.raises(ValidationError):
            Node(name="n", kind="pressure", temperature_C=20.0)

    def test_closed_cannot_carry_pressure(self) -> None:
        with pytest.raises(ValidationError):
            Node(name="n", kind="closed", pressure_pa=1e7)

    def test_junction_minimal(self) -> None:
        n = Node(name="j", kind="junction")
        assert n.pressure_pa is None


def _minimal_mbnet() -> MultiBranchNetwork:
    return MultiBranchNetwork(
        name="net",
        branches=(Branch(name="trunk", pipes=(_pipe_seg(),)),),
        nodes=(
            Node(name="src", kind="closed"),
            Node(name="sink", kind="pressure", pressure_pa=5e6, temperature_C=20.0),
        ),
        connections=(
            Connection(node="src", endpoints=(EndpointRef(branch="trunk", terminal="inlet"),)),
            Connection(node="sink", endpoints=(EndpointRef(branch="trunk", terminal="outlet"),)),
        ),
    )


class TestMultiBranchNetwork:
    def test_minimal_ok(self) -> None:
        net = _minimal_mbnet()
        assert net.total_length_m == pytest.approx(1000.0)
        assert net.n_pipes == 1
        assert net.branch_by_name("trunk").name == "trunk"
        assert net.node_by_name("sink").pressure_pa == 5e6

    def test_unique_branch_names(self) -> None:
        with pytest.raises(ValidationError):
            MultiBranchNetwork(
                name="net",
                branches=(
                    Branch(name="a", pipes=(_pipe_seg("a1"),)),
                    Branch(name="a", pipes=(_pipe_seg("a2"),)),
                ),
                nodes=(
                    Node(name="src", kind="closed"),
                    Node(name="sink", kind="pressure", pressure_pa=5e6, temperature_C=20.0),
                ),
                connections=(
                    Connection(node="src", endpoints=(EndpointRef(branch="a", terminal="inlet"),)),
                    Connection(node="sink", endpoints=(EndpointRef(branch="a", terminal="outlet"),)),
                ),
            )

    def test_connection_unknown_node_rejected(self) -> None:
        with pytest.raises(ValidationError):
            MultiBranchNetwork(
                name="net",
                branches=(Branch(name="trunk", pipes=(_pipe_seg(),)),),
                nodes=(
                    Node(name="src", kind="closed"),
                    Node(name="sink", kind="pressure", pressure_pa=5e6, temperature_C=20.0),
                ),
                connections=(
                    Connection(node="ghost", endpoints=(EndpointRef(branch="trunk", terminal="inlet"),)),
                    Connection(node="sink", endpoints=(EndpointRef(branch="trunk", terminal="outlet"),)),
                ),
            )

    def test_source_branch_must_exist(self) -> None:
        with pytest.raises(ValidationError):
            MultiBranchNetwork(
                name="net",
                branches=(Branch(name="trunk", pipes=(_pipe_seg(),)),),
                nodes=(
                    Node(name="src", kind="closed"),
                    Node(name="sink", kind="pressure", pressure_pa=5e6, temperature_C=20.0),
                ),
                connections=(
                    Connection(node="src", endpoints=(EndpointRef(branch="trunk", terminal="inlet"),)),
                    Connection(node="sink", endpoints=(EndpointRef(branch="trunk", terminal="outlet"),)),
                ),
                sources=(
                    SourceState(
                        name="s", kind=SourceKind.MASSFLOW,
                        location=ResolvedSourceLocation(
                            branch_name="ghost", pipe_index=1, section=1,
                        ),
                        mass_flow_kg_s=1.0,
                        temperature_C=20.0, gas_mass_fraction=0.5,
                    ),
                ),
            )

    def test_source_pipe_index_in_range(self) -> None:
        with pytest.raises(ValidationError):
            MultiBranchNetwork(
                name="net",
                branches=(Branch(name="trunk", pipes=(_pipe_seg(),)),),
                nodes=(
                    Node(name="src", kind="closed"),
                    Node(name="sink", kind="pressure", pressure_pa=5e6, temperature_C=20.0),
                ),
                connections=(
                    Connection(node="src", endpoints=(EndpointRef(branch="trunk", terminal="inlet"),)),
                    Connection(node="sink", endpoints=(EndpointRef(branch="trunk", terminal="outlet"),)),
                ),
                sources=(
                    SourceState(
                        name="s", kind=SourceKind.MASSFLOW,
                        location=ResolvedSourceLocation(
                            branch_name="trunk", pipe_index=99, section=1,
                        ),
                        mass_flow_kg_s=1.0,
                        temperature_C=20.0, gas_mass_fraction=0.5,
                    ),
                ),
            )

    def test_iter_pipes(self) -> None:
        net = MultiBranchNetwork(
            name="net",
            branches=(
                Branch(name="A", pipes=(_pipe_seg("a1"), _pipe_seg("a2"))),
                Branch(name="B", pipes=(_pipe_seg("b1"),)),
            ),
            nodes=(
                Node(name="ai", kind="closed"),
                Node(name="bi", kind="closed"),
                Node(name="sink", kind="pressure", pressure_pa=5e6, temperature_C=20.0),
            ),
            connections=(
                Connection(node="ai", endpoints=(EndpointRef(branch="A", terminal="inlet"),)),
                Connection(node="bi", endpoints=(EndpointRef(branch="B", terminal="inlet"),)),
                Connection(node="sink", endpoints=(
                    EndpointRef(branch="A", terminal="outlet"),
                    EndpointRef(branch="B", terminal="outlet"),
                )),
            ),
        )
        items = list(net.iter_pipes())
        assert [(b, i) for b, i, _ in items] == [("A", 1), ("A", 2), ("B", 1)]

    def test_flat_sequence_protocol(self) -> None:
        """``MultiBranchNetwork`` mirrors the legacy ``Network`` sequence
        contract — ``len()``, iteration, and indexing all walk pipes
        in branch order. Required by the legacy steady-result fallback
        in ``opi_adapter._segments_from_outputs`` and the transient
        no-.ppl fallback in ``case.run_case``."""
        a1, a2, b1 = _pipe_seg("a1"), _pipe_seg("a2"), _pipe_seg("b1")
        net = MultiBranchNetwork(
            name="net",
            branches=(
                Branch(name="A", pipes=(a1, a2)),
                Branch(name="B", pipes=(b1,)),
            ),
            nodes=(
                Node(name="ai", kind="closed"),
                Node(name="bi", kind="closed"),
                Node(name="sink", kind="pressure", pressure_pa=5e6, temperature_C=20.0),
            ),
            connections=(
                Connection(node="ai", endpoints=(EndpointRef(branch="A", terminal="inlet"),)),
                Connection(node="bi", endpoints=(EndpointRef(branch="B", terminal="inlet"),)),
                Connection(node="sink", endpoints=(
                    EndpointRef(branch="A", terminal="outlet"),
                    EndpointRef(branch="B", terminal="outlet"),
                )),
            ),
        )
        assert len(net) == 3
        assert tuple(p.name for p in net) == ("a1", "a2", "b1")
        assert net[0] is a1
        assert net[2] is b1


# ---------------------------------------------------------------------------
# Spec → domain bridge
# ---------------------------------------------------------------------------


def _spec_pipe(length_m: float = 1000.0) -> PipeSpec:
    return PipeSpec(length_m=length_m, inner_diameter_m=0.2)


class TestSpecToDomain:
    def test_single_branch_round_trip(self) -> None:
        spec = NetworkSpec(
            branches=(BranchSpec(name="trunk", pipes=(_spec_pipe(),)),),
            nodes=(
                NodeSpec(name="src", kind="closed"),
                NodeSpec(
                    name="sink", kind="pressure",
                    pressure_pa=5e6, temperature_C=20.0,
                ),
            ),
            connections=(
                ConnectionSpec(node="src", endpoints=(
                    SpecEndpointRef(branch="trunk", terminal="inlet"),)),
                ConnectionSpec(node="sink", endpoints=(
                    SpecEndpointRef(branch="trunk", terminal="outlet"),)),
            ),
            sources=(
                MassFlowSourceSpec(
                    name="well", location="BRANCH-trunk:PIPE-1:1",
                    temperature_C=60.0, gas_mass_fraction=0.5,
                    mass_flow_kg_s=10.0,
                ),
            ),
        )
        net = spec.to_domain()
        assert net.n_pipes == 1
        assert len(net.sources) == 1
        s = net.sources[0]
        assert s.kind is SourceKind.MASSFLOW
        assert s.mass_flow_kg_s == 10.0
        assert s.location.branch_name == "trunk"
        assert s.location.pipe_index == 1
        assert s.location.section == 1
        # Pipe segment inherited PipeSpec defaults.
        pipe = net.branches[0].pipes[0]
        assert pipe.length_m == 1000.0
        assert pipe.name == "trunk-PIPE-1"

    def test_pressuredriven_and_inflowrelation_translate(self) -> None:
        spec = NetworkSpec(
            branches=(BranchSpec(name="trunk", pipes=(_spec_pipe(),)),),
            nodes=(
                NodeSpec(name="src", kind="closed"),
                NodeSpec(
                    name="sink", kind="pressure",
                    pressure_pa=5e6, temperature_C=20.0,
                ),
            ),
            connections=(
                ConnectionSpec(node="src", endpoints=(
                    SpecEndpointRef(branch="trunk", terminal="inlet"),)),
                ConnectionSpec(node="sink", endpoints=(
                    SpecEndpointRef(branch="trunk", terminal="outlet"),)),
            ),
            sources=(
                PressureDrivenSourceSpec(
                    name="ipr1", location="BRANCH-trunk:PIPE-1:1",
                    temperature_C=70.0, gas_mass_fraction=0.4,
                    reservoir_pressure_pa=2e7,
                    productivity_index_kg_s_per_pa=1e-6,
                ),
                InflowRelationSourceSpec(
                    name="ipr2", location="BRANCH-trunk:PIPE-1:1",
                    temperature_C=65.0, gas_mass_fraction=0.3,
                    pressure_pa_table=(1e6, 2e6, 3e6),
                    mass_flow_kg_s_table=(8.0, 5.0, 2.0),
                ),
            ),
        )
        net = spec.to_domain()
        kinds = [s.kind for s in net.sources]
        assert SourceKind.PRESSUREDRIVEN in kinds
        assert SourceKind.INFLOWRELATION in kinds
        ipr1 = next(s for s in net.sources if s.kind is SourceKind.PRESSUREDRIVEN)
        assert ipr1.reservoir_pressure_pa == 2e7
        ipr2 = next(s for s in net.sources if s.kind is SourceKind.INFLOWRELATION)
        assert ipr2.pressure_pa_table == (1e6, 2e6, 3e6)

    def test_multi_branch_translates(self) -> None:
        spec = NetworkSpec(
            branches=(
                BranchSpec(name="A", pipes=(_spec_pipe(2000.0),)),
                BranchSpec(name="B", pipes=(_spec_pipe(1500.0),)),
                BranchSpec(name="trunk", pipes=(_spec_pipe(5000.0),)),
            ),
            nodes=(
                NodeSpec(name="ai", kind="closed"),
                NodeSpec(name="bi", kind="closed"),
                NodeSpec(name="manifold", kind="junction"),
                NodeSpec(
                    name="host", kind="pressure",
                    pressure_pa=8e6, temperature_C=25.0,
                ),
            ),
            connections=(
                ConnectionSpec(node="ai", endpoints=(
                    SpecEndpointRef(branch="A", terminal="inlet"),)),
                ConnectionSpec(node="bi", endpoints=(
                    SpecEndpointRef(branch="B", terminal="inlet"),)),
                ConnectionSpec(node="manifold", endpoints=(
                    SpecEndpointRef(branch="A", terminal="outlet"),
                    SpecEndpointRef(branch="B", terminal="outlet"),
                    SpecEndpointRef(branch="trunk", terminal="inlet"),
                )),
                ConnectionSpec(node="host", endpoints=(
                    SpecEndpointRef(branch="trunk", terminal="outlet"),)),
            ),
            sources=(
                MassFlowSourceSpec(
                    name="wA", location="BRANCH-A:PIPE-1",
                    temperature_C=70.0, gas_mass_fraction=0.4,
                    mass_flow_kg_s=8.0,
                ),
                MassFlowSourceSpec(
                    name="wB", location="BRANCH-B:PIPE-1",
                    temperature_C=65.0, gas_mass_fraction=0.5,
                    mass_flow_kg_s=6.0,
                ),
            ),
        )
        net = spec.to_domain()
        assert net.n_pipes == 3
        assert {b.name for b in net.branches} == {"A", "B", "trunk"}
        assert net.total_length_m == pytest.approx(8500.0)
        # Manifold junction connection survives translation.
        manifold = next(c for c in net.connections if c.node == "manifold")
        assert len(manifold.endpoints) == 3
