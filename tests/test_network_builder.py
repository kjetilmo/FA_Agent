"""Tests for fabot.olga.network_builder — multi-branch topology schema."""

from __future__ import annotations

import pytest

from fabot.olga.case_runner import PipeSpec
from fabot.olga.network_builder import (
    BranchSpec,
    ConnectionSpec,
    EndpointRef,
    InflowRelationSourceSpec,
    MassFlowSourceSpec,
    NetworkSpec,
    NodeSpec,
    PressureDrivenSourceSpec,
    parse_location,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _pipe(length_m: float = 1000.0, d: float = 0.2) -> PipeSpec:
    return PipeSpec(length_m=length_m, inner_diameter_m=d)


@pytest.fixture
def single_branch_net() -> NetworkSpec:
    return NetworkSpec(
        branches=(BranchSpec(name="trunk", pipes=(_pipe(),)),),
        nodes=(
            NodeSpec(name="src", kind="closed"),
            NodeSpec(
                name="sink", kind="pressure",
                pressure_pa=5_000_000.0, temperature_C=20.0,
            ),
        ),
        connections=(
            ConnectionSpec(node="src", endpoints=(
                EndpointRef(branch="trunk", terminal="inlet"),)),
            ConnectionSpec(node="sink", endpoints=(
                EndpointRef(branch="trunk", terminal="outlet"),)),
        ),
        sources=(
            MassFlowSourceSpec(
                name="well", location="BRANCH-trunk:PIPE-1:1",
                temperature_C=60.0, gas_mass_fraction=0.5,
                mass_flow_kg_s=10.0,
            ),
        ),
    )


@pytest.fixture
def two_branch_tree() -> NetworkSpec:
    """Two well branches commingling at a junction, then to a riser."""
    return NetworkSpec(
        branches=(
            BranchSpec(name="A", pipes=(_pipe(2000.0),)),
            BranchSpec(name="B", pipes=(_pipe(1500.0),)),
            BranchSpec(name="trunk", pipes=(_pipe(5000.0),)),
        ),
        nodes=(
            NodeSpec(name="A_in", kind="closed"),
            NodeSpec(name="B_in", kind="closed"),
            NodeSpec(name="manifold", kind="junction"),
            NodeSpec(name="host", kind="pressure",
                     pressure_pa=8_000_000.0, temperature_C=25.0),
        ),
        connections=(
            ConnectionSpec(node="A_in", endpoints=(
                EndpointRef(branch="A", terminal="inlet"),)),
            ConnectionSpec(node="B_in", endpoints=(
                EndpointRef(branch="B", terminal="inlet"),)),
            ConnectionSpec(node="manifold", endpoints=(
                EndpointRef(branch="A", terminal="outlet"),
                EndpointRef(branch="B", terminal="outlet"),
                EndpointRef(branch="trunk", terminal="inlet"),
            )),
            ConnectionSpec(node="host", endpoints=(
                EndpointRef(branch="trunk", terminal="outlet"),)),
        ),
        sources=(
            MassFlowSourceSpec(
                name="wellA", location="BRANCH-A:PIPE-1",
                temperature_C=70.0, gas_mass_fraction=0.4,
                mass_flow_kg_s=8.0,
            ),
            MassFlowSourceSpec(
                name="wellB", location="BRANCH-B:PIPE-1",
                temperature_C=65.0, gas_mass_fraction=0.6,
                mass_flow_kg_s=6.0,
            ),
        ),
    )


# ---------------------------------------------------------------------------
# parse_location
# ---------------------------------------------------------------------------


class TestParseLocation:
    def test_inlet_outlet_shorthand(self):
        assert parse_location("inlet") == ("inlet", None, None, None, None)
        assert parse_location("outlet") == ("outlet", None, None, None, None)
        assert parse_location("INLET") == ("inlet", None, None, None, None)

    def test_branch_pipe_section(self):
        assert parse_location("BRANCH-A:PIPE-3:5") == ("A", 3, 5, None, None)
        assert parse_location("BRANCH-A:PIPE-3:section-5") == ("A", 3, 5, None, None)
        assert parse_location("branch-trunk:pipe-1") == ("trunk", 1, None, None, None)

    def test_pipe_only_no_branch(self):
        # On single-branch networks, callers may omit BRANCH-.
        assert parse_location("PIPE-2:3") == (None, 2, 3, None, None)
        assert parse_location("PIPE-2") == (None, 2, None, None, None)

    def test_branch_only(self):
        assert parse_location("BRANCH-A") == ("A", None, None, None, None)

    def test_invalid_pipe_segment_rejected(self):
        with pytest.raises(ValueError, match="expected 'PIPE-N'"):
            parse_location("BRANCH-A:WALL-1:5")

    def test_section_must_be_int(self):
        with pytest.raises(ValueError, match="must be an integer"):
            parse_location("BRANCH-A:PIPE-1:foo")

    def test_empty_rejected(self):
        with pytest.raises(ValueError, match="empty location"):
            parse_location("")
        with pytest.raises(ValueError, match="empty location"):
            parse_location("   ")

    def test_distance_form_branch(self):
        assert parse_location("BRANCH-A@1200m") == ("A", None, None, 1200.0, "branch")
        assert parse_location("BRANCH-A@1.2km") == ("A", None, None, 1200.0, "branch")

    def test_distance_form_pipe(self):
        assert parse_location("BRANCH-A:PIPE-2@500m") == ("A", 2, None, 500.0, "pipe")
        assert parse_location("BRANCH-A:PIPE-2@0.5km") == ("A", 2, None, 500.0, "pipe")

    def test_distance_combined_with_section_rejected(self):
        with pytest.raises(ValueError, match="cannot combine"):
            parse_location("BRANCH-A:PIPE-2@500m:3")

    def test_branch_distance_with_pipe_rejected(self):
        with pytest.raises(ValueError, match="cannot combine"):
            parse_location("BRANCH-A@500m:PIPE-2")


# ---------------------------------------------------------------------------
# Single-branch shorthand resolution
# ---------------------------------------------------------------------------


class TestSingleBranchShorthand:
    def test_inlet_resolves(self, single_branch_net):
        r = single_branch_net.resolve_location("inlet")
        assert r.branch == "trunk"
        assert r.pipe_label == "PIPE-1"
        assert r.section == 1

    def test_outlet_resolves(self, single_branch_net):
        r = single_branch_net.resolve_location("outlet")
        assert r.branch == "trunk"
        assert r.pipe_label == "PIPE-1"
        # PIPE-1 has length 1000 m → NSEGMENT = 10 → last section = 10
        assert r.section == 10

    def test_pipe_only_resolves_on_single_branch(self, single_branch_net):
        r = single_branch_net.resolve_location("PIPE-1:3")
        assert r.branch == "trunk"
        assert r.section == 3

    def test_inlet_rejected_on_multibranch(self, two_branch_tree):
        with pytest.raises(ValueError, match="single-branch"):
            two_branch_tree.resolve_location("inlet")


class TestMultiBranchResolution:
    def test_branch_a(self, two_branch_tree):
        r = two_branch_tree.resolve_location("BRANCH-A:PIPE-1:5")
        assert r.branch == "A"
        assert r.pipe_index == 1
        assert r.section == 5

    def test_unknown_branch_raises(self, two_branch_tree):
        with pytest.raises(ValueError, match="branch 'Z' not in network"):
            two_branch_tree.resolve_location("BRANCH-Z:PIPE-1")

    def test_pipe_out_of_range(self, two_branch_tree):
        with pytest.raises(ValueError, match="PIPE-7 out of range"):
            two_branch_tree.resolve_location("BRANCH-A:PIPE-7")

    def test_section_out_of_range(self, two_branch_tree):
        # BRANCH-A:PIPE-1 has length 2000 → NSEGMENT=20 → max section 20
        with pytest.raises(ValueError, match="section 50 out of range"):
            two_branch_tree.resolve_location("BRANCH-A:PIPE-1:50")


# ---------------------------------------------------------------------------
# NetworkSpec validators
# ---------------------------------------------------------------------------


class TestNetworkValidators:
    def test_duplicate_branch_names(self):
        with pytest.raises(ValueError, match="branch names must be unique"):
            NetworkSpec(
                branches=(
                    BranchSpec(name="A", pipes=(_pipe(),)),
                    BranchSpec(name="a", pipes=(_pipe(),)),
                ),
                nodes=(
                    NodeSpec(name="i1", kind="closed"),
                    NodeSpec(name="i2", kind="closed"),
                    NodeSpec(name="o", kind="pressure",
                             pressure_pa=5e6, temperature_C=20.0),
                ),
                connections=(
                    ConnectionSpec(node="i1", endpoints=(
                        EndpointRef(branch="A", terminal="inlet"),)),
                    ConnectionSpec(node="i2", endpoints=(
                        EndpointRef(branch="a", terminal="inlet"),)),
                    ConnectionSpec(node="o", endpoints=(
                        EndpointRef(branch="A", terminal="outlet"),
                        EndpointRef(branch="a", terminal="outlet"),
                    )),
                ),
            )

    def test_endpoint_unknown_branch(self):
        with pytest.raises(ValueError, match="unknown branch 'Z'"):
            NetworkSpec(
                branches=(BranchSpec(name="A", pipes=(_pipe(),)),),
                nodes=(NodeSpec(name="i", kind="closed"),
                       NodeSpec(name="o", kind="pressure",
                                pressure_pa=5e6, temperature_C=20.0)),
                connections=(
                    ConnectionSpec(node="i", endpoints=(
                        EndpointRef(branch="A", terminal="inlet"),)),
                    ConnectionSpec(node="o", endpoints=(
                        EndpointRef(branch="Z", terminal="outlet"),)),
                ),
            )

    def test_endpoint_unknown_node(self):
        with pytest.raises(ValueError, match="unknown node"):
            NetworkSpec(
                branches=(BranchSpec(name="A", pipes=(_pipe(),)),),
                nodes=(NodeSpec(name="o", kind="pressure",
                                pressure_pa=5e6, temperature_C=20.0),),
                connections=(
                    ConnectionSpec(node="missing", endpoints=(
                        EndpointRef(branch="A", terminal="inlet"),)),
                    ConnectionSpec(node="o", endpoints=(
                        EndpointRef(branch="A", terminal="outlet"),)),
                ),
            )

    def test_terminal_double_connected(self):
        with pytest.raises(ValueError, match="connected twice"):
            NetworkSpec(
                branches=(BranchSpec(name="A", pipes=(_pipe(),)),),
                nodes=(NodeSpec(name="o1", kind="pressure",
                                pressure_pa=5e6, temperature_C=20.0),
                       NodeSpec(name="o2", kind="pressure",
                                pressure_pa=5e6, temperature_C=20.0),
                       NodeSpec(name="i", kind="closed")),
                connections=(
                    ConnectionSpec(node="i", endpoints=(
                        EndpointRef(branch="A", terminal="inlet"),)),
                    ConnectionSpec(node="o1", endpoints=(
                        EndpointRef(branch="A", terminal="outlet"),)),
                    ConnectionSpec(node="o2", endpoints=(
                        EndpointRef(branch="A", terminal="outlet"),)),
                ),
            )

    def test_terminal_unconnected(self):
        with pytest.raises(ValueError, match="not.*attached to any node"):
            NetworkSpec(
                branches=(BranchSpec(name="A", pipes=(_pipe(),)),),
                nodes=(NodeSpec(name="o", kind="pressure",
                                pressure_pa=5e6, temperature_C=20.0),),
                connections=(
                    ConnectionSpec(node="o", endpoints=(
                        EndpointRef(branch="A", terminal="outlet"),)),
                ),
            )

    def test_no_pressure_node(self):
        with pytest.raises(ValueError, match="no PRESSURE node"):
            NetworkSpec(
                branches=(BranchSpec(name="A", pipes=(_pipe(),)),),
                nodes=(NodeSpec(name="i", kind="closed"),
                       NodeSpec(name="j", kind="junction")),
                connections=(
                    ConnectionSpec(node="i", endpoints=(
                        EndpointRef(branch="A", terminal="inlet"),)),
                    ConnectionSpec(node="j", endpoints=(
                        EndpointRef(branch="A", terminal="outlet"),)),
                ),
            )

    def test_pressure_node_requires_p(self):
        with pytest.raises(ValueError, match="requires pressure_pa"):
            NodeSpec(name="o", kind="pressure", temperature_C=20.0)

    def test_pressure_node_requires_t(self):
        with pytest.raises(ValueError, match="requires temperature_C"):
            NodeSpec(name="o", kind="pressure", pressure_pa=5e6)

    def test_closed_node_no_pressure_field(self):
        with pytest.raises(ValueError, match="only valid when kind='pressure'"):
            NodeSpec(name="i", kind="closed", pressure_pa=5e6)

    def test_invalid_branch_name(self):
        with pytest.raises(ValueError, match="must start with a letter"):
            BranchSpec(name="1A", pipes=(_pipe(),))

    def test_two_branch_tree_validates(self, two_branch_tree):
        # smoke: fixture must construct
        assert len(two_branch_tree.branches) == 3
        assert two_branch_tree.total_length_m == pytest.approx(8500.0)


class TestCycleDetection:
    def test_cycle_via_two_junctions_rejected(self):
        # Z and W form a 2-cycle through junctions J1 and J2.
        # An orphan pressure node satisfies the "≥ 1 pressure node" rule;
        # the cycle check must still fire.
        with pytest.raises(ValueError, match="cycle"):
            NetworkSpec(
                branches=(
                    BranchSpec(name="Z", pipes=(_pipe(),)),
                    BranchSpec(name="W", pipes=(_pipe(),)),
                ),
                nodes=(
                    NodeSpec(name="J1", kind="junction"),
                    NodeSpec(name="J2", kind="junction"),
                    # Orphan pressure node (not referenced by any
                    # connection) — exists only to satisfy the
                    # "≥ 1 PRESSURE node" rule so the cycle check is
                    # the first one to fire.
                    NodeSpec(name="dst", kind="pressure",
                             pressure_pa=5e6, temperature_C=20.0),
                ),
                connections=(
                    # J1: Z.inlet (out-of-junction) + W.outlet (into-junction)
                    ConnectionSpec(node="J1", endpoints=(
                        EndpointRef(branch="Z", terminal="inlet"),
                        EndpointRef(branch="W", terminal="outlet"),
                    )),
                    # J2: Z.outlet (into-junction) + W.inlet (out-of-junction)
                    ConnectionSpec(node="J2", endpoints=(
                        EndpointRef(branch="Z", terminal="outlet"),
                        EndpointRef(branch="W", terminal="inlet"),
                    )),
                ),
            )


# ---------------------------------------------------------------------------
# Source kind dispatch
# ---------------------------------------------------------------------------


class TestSourceSpec:
    def test_massflow_signed(self):
        s = MassFlowSourceSpec(
            name="sink", location="BRANCH-A:PIPE-1",
            temperature_C=20.0, mass_flow_kg_s=-2.0,
        )
        assert s.mass_flow_kg_s == -2.0

    def test_pressuredriven_requires_fields(self):
        with pytest.raises(ValueError):
            PressureDrivenSourceSpec(
                name="well", location="BRANCH-A:PIPE-1",
                temperature_C=70.0, reservoir_pressure_pa=2e7,
                # missing productivity_index_kg_s_per_pa
            )

    def test_inflowrelation_table_lengths(self):
        with pytest.raises(ValueError, match="same length"):
            InflowRelationSourceSpec(
                name="well", location="BRANCH-A:PIPE-1",
                temperature_C=70.0,
                pressure_pa_table=(1e7, 2e7, 3e7),
                mass_flow_kg_s_table=(10.0, 5.0),
            )

    def test_inflowrelation_pressures_strictly_increasing(self):
        with pytest.raises(ValueError, match="strictly increasing"):
            InflowRelationSourceSpec(
                name="well", location="BRANCH-A:PIPE-1",
                temperature_C=70.0,
                pressure_pa_table=(2e7, 1e7),
                mass_flow_kg_s_table=(10.0, 5.0),
            )

    def test_per_source_schedule_field_removed(self):
        """Per-source ``schedule`` was dead code (parsed but never read by
        the OLGA emitter); removed to prevent silent schedule drops.
        Transient overrides go on :class:`TransientSpec.schedule`.
        """
        with pytest.raises(ValueError, match="[Ee]xtra"):
            MassFlowSourceSpec(
                name="w", location="BRANCH-A:PIPE-1",
                temperature_C=70.0, mass_flow_kg_s=10.0,
                schedule=(),  # type: ignore[call-arg]
            )


# ---------------------------------------------------------------------------
# Source location validation in NetworkSpec
# ---------------------------------------------------------------------------


class TestSourceLocationValidation:
    def test_unknown_branch_in_source_rejected(self):
        with pytest.raises(ValueError, match="branch 'Z' not in network"):
            NetworkSpec(
                branches=(BranchSpec(name="A", pipes=(_pipe(),)),),
                nodes=(NodeSpec(name="i", kind="closed"),
                       NodeSpec(name="o", kind="pressure",
                                pressure_pa=5e6, temperature_C=20.0)),
                connections=(
                    ConnectionSpec(node="i", endpoints=(
                        EndpointRef(branch="A", terminal="inlet"),)),
                    ConnectionSpec(node="o", endpoints=(
                        EndpointRef(branch="A", terminal="outlet"),)),
                ),
                sources=(MassFlowSourceSpec(
                    name="w", location="BRANCH-Z:PIPE-1",
                    temperature_C=70.0, mass_flow_kg_s=10.0,
                ),),
            )


# ---------------------------------------------------------------------------
# JSON roundtrip
# ---------------------------------------------------------------------------


class TestRoundtrip:
    def test_two_branch_tree_roundtrip(self, two_branch_tree):
        payload = two_branch_tree.model_dump()
        rebuilt = NetworkSpec.model_validate(payload)
        assert rebuilt == two_branch_tree

    def test_pressuredriven_source_roundtrip(self):
        spec = NetworkSpec(
            branches=(BranchSpec(name="A", pipes=(_pipe(),)),),
            nodes=(NodeSpec(name="i", kind="closed"),
                   NodeSpec(name="o", kind="pressure",
                            pressure_pa=5e6, temperature_C=20.0)),
            connections=(
                ConnectionSpec(node="i", endpoints=(
                    EndpointRef(branch="A", terminal="inlet"),)),
                ConnectionSpec(node="o", endpoints=(
                    EndpointRef(branch="A", terminal="outlet"),)),
            ),
            sources=(PressureDrivenSourceSpec(
                name="well", location="BRANCH-A:PIPE-1",
                temperature_C=70.0, gas_mass_fraction=0.4,
                reservoir_pressure_pa=2.5e7,
                productivity_index_kg_s_per_pa=1e-5,
            ),),
        )
        rebuilt = NetworkSpec.model_validate(spec.model_dump())
        assert rebuilt.sources[0].kind == "pressuredriven"
        assert rebuilt == spec

    def test_inflowrelation_source_roundtrip(self):
        spec = NetworkSpec(
            branches=(BranchSpec(name="A", pipes=(_pipe(),)),),
            nodes=(NodeSpec(name="i", kind="closed"),
                   NodeSpec(name="o", kind="pressure",
                            pressure_pa=5e6, temperature_C=20.0)),
            connections=(
                ConnectionSpec(node="i", endpoints=(
                    EndpointRef(branch="A", terminal="inlet"),)),
                ConnectionSpec(node="o", endpoints=(
                    EndpointRef(branch="A", terminal="outlet"),)),
            ),
            sources=(InflowRelationSourceSpec(
                name="well", location="BRANCH-A:PIPE-1",
                temperature_C=70.0,
                pressure_pa_table=(5e6, 1e7, 2e7),
                mass_flow_kg_s_table=(20.0, 12.0, 4.0),
            ),),
        )
        rebuilt = NetworkSpec.model_validate(spec.model_dump())
        assert rebuilt.sources[0].kind == "inflowrelation"
        assert rebuilt == spec


# ---------------------------------------------------------------------------
# Distance-based location resolution (@m / @km)
# ---------------------------------------------------------------------------

class TestDistanceResolution:
    def test_branch_distance_picks_pipe_and_section(self, two_branch_tree):
        # trunk: 5000 m, default 100 m sections -> 50 sections.
        # @1500m -> section 16 (1500 / 100 + 1 since on boundary, downstream).
        res = two_branch_tree.resolve_location("BRANCH-trunk@1500m")
        assert res.branch == "trunk"
        assert res.pipe_index == 1
        assert res.section == 16

    def test_pipe_distance_resolves_section(self, two_branch_tree):
        # Branch A: one 2000 m pipe @ 100 m sections = 20 sections.
        # @500m -> section 6 (boundary at 500 -> downstream side).
        res = two_branch_tree.resolve_location("BRANCH-A:PIPE-1@500m")
        assert res.branch == "A"
        assert res.pipe_index == 1
        assert res.section == 6

    def test_distance_in_km(self, two_branch_tree):
        res = two_branch_tree.resolve_location("BRANCH-trunk@1.5km")
        assert res.section == 16

    def test_distance_overshoot_rejected(self, two_branch_tree):
        with pytest.raises(ValueError, match="exceeds branch length"):
            two_branch_tree.resolve_location("BRANCH-trunk@10000m")

    def test_distance_with_discretisation_pin(self):
        """A pinned distance becomes a section boundary; @<pin>m lands on it."""
        from fabot.olga.case_runner import Discretisation
        pipe = PipeSpec(
            length_m=2000.0, inner_diameter_m=0.2,
            discretisation=Discretisation(
                target_length_m=100.0,
                boundary_in_m=10.0,
                pin_distances_m=(1200.0,),
            ),
        )
        spec = NetworkSpec(
            branches=(BranchSpec(name="trunk", pipes=(pipe,)),),
            nodes=(
                NodeSpec(name="src", kind="closed"),
                NodeSpec(name="sink", kind="pressure",
                         pressure_pa=5e6, temperature_C=20.0),
            ),
            connections=(
                ConnectionSpec(node="src", endpoints=(
                    EndpointRef(branch="trunk", terminal="inlet"),)),
                ConnectionSpec(node="sink", endpoints=(
                    EndpointRef(branch="trunk", terminal="outlet"),)),
            ),
        )
        res = spec.resolve_location("BRANCH-trunk@1200m")
        # 1200 m must land exactly on a boundary -> section index points to
        # the segment whose inlet is at 1200 m. We require: the cumulative
        # length of (section - 1) segments equals 1200 m within tolerance.
        from fabot.olga.case_runner import lsegment_for
        from fabot.tools.segmentation_builder import boundaries_from_lsegment
        lsegs = lsegment_for(pipe)
        assert lsegs is not None
        boundaries = boundaries_from_lsegment(lsegs)
        # boundaries[res.section - 1] is the inlet of section `res.section`
        import math
        assert math.isclose(boundaries[res.section - 1], 1200.0, abs_tol=1e-6)
