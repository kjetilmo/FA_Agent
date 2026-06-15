"""Tests for topology path discovery used by stitched profile plots."""

from __future__ import annotations

from fabot.olga.case_runner import PipeSpec
from fabot.olga.network_builder import (
    BranchSpec,
    ConnectionSpec,
    EndpointRef,
    MassFlowSourceSpec,
    NetworkSpec,
    NodeSpec,
)
from fabot.tools.topology_paths import source_to_pressure_paths


def _pipe(length_m: float = 1000.0) -> PipeSpec:
    return PipeSpec(length_m=length_m, inner_diameter_m=0.2)


def _two_well_manifold(*, duplicate_source_on_a: bool = False) -> NetworkSpec:
    sources = [
        MassFlowSourceSpec(
            name="wellA", location="BRANCH-A:PIPE-1",
            temperature_C=70.0, mass_flow_kg_s=8.0,
        ),
        MassFlowSourceSpec(
            name="wellB", location="BRANCH-B:PIPE-1",
            temperature_C=65.0, mass_flow_kg_s=6.0,
        ),
    ]
    if duplicate_source_on_a:
        sources.append(
            MassFlowSourceSpec(
                name="wellA2", location="BRANCH-A:PIPE-1",
                temperature_C=68.0, mass_flow_kg_s=2.0,
            )
        )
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
            NodeSpec(name="host", kind="pressure", pressure_pa=8e6, temperature_C=25.0),
        ),
        connections=(
            ConnectionSpec(node="A_in", endpoints=(EndpointRef(branch="A", terminal="inlet"),)),
            ConnectionSpec(node="B_in", endpoints=(EndpointRef(branch="B", terminal="inlet"),)),
            ConnectionSpec(node="manifold", endpoints=(
                EndpointRef(branch="A", terminal="outlet"),
                EndpointRef(branch="B", terminal="outlet"),
                EndpointRef(branch="trunk", terminal="inlet"),
            )),
            ConnectionSpec(node="host", endpoints=(EndpointRef(branch="trunk", terminal="outlet"),)),
        ),
        sources=tuple(sources),
    )


def test_source_to_pressure_paths_follow_manifold_to_trunk() -> None:
    paths = source_to_pressure_paths(_two_well_manifold())

    assert [p.branches for p in paths] == [("A", "trunk"), ("B", "trunk")]
    assert [p.source_names for p in paths] == [("wellA",), ("wellB",)]
    assert [p.outlet_node for p in paths] == ["host", "host"]
    assert paths[0].spans[0].x0_m == 0.0
    assert paths[0].spans[0].x1_m == 2000.0
    assert paths[0].spans[1].x0_m == 2000.0
    assert paths[0].spans[1].x1_m == 7000.0


def test_duplicate_sources_share_one_path_with_source_metadata() -> None:
    paths = source_to_pressure_paths(_two_well_manifold(duplicate_source_on_a=True))

    assert [p.branches for p in paths] == [("A", "trunk"), ("B", "trunk")]
    assert paths[0].source_names == ("wellA", "wellA2")
    assert paths[0].name == "wellA+wellA2 -> host"


def test_split_emits_one_path_per_pressure_outlet() -> None:
    network = NetworkSpec(
        branches=(
            BranchSpec(name="A", pipes=(_pipe(1000.0),)),
            BranchSpec(name="export1", pipes=(_pipe(2000.0),)),
            BranchSpec(name="export2", pipes=(_pipe(3000.0),)),
        ),
        nodes=(
            NodeSpec(name="A_in", kind="closed"),
            NodeSpec(name="split", kind="junction"),
            NodeSpec(name="host1", kind="pressure", pressure_pa=7e6, temperature_C=20.0),
            NodeSpec(name="host2", kind="pressure", pressure_pa=8e6, temperature_C=20.0),
        ),
        connections=(
            ConnectionSpec(node="A_in", endpoints=(EndpointRef(branch="A", terminal="inlet"),)),
            ConnectionSpec(node="split", endpoints=(
                EndpointRef(branch="A", terminal="outlet"),
                EndpointRef(branch="export1", terminal="inlet"),
                EndpointRef(branch="export2", terminal="inlet"),
            )),
            ConnectionSpec(node="host1", endpoints=(EndpointRef(branch="export1", terminal="outlet"),)),
            ConnectionSpec(node="host2", endpoints=(EndpointRef(branch="export2", terminal="outlet"),)),
        ),
        sources=(
            MassFlowSourceSpec(
                name="wellA", location="BRANCH-A:PIPE-1",
                temperature_C=70.0, mass_flow_kg_s=8.0,
            ),
        ),
    )

    paths = source_to_pressure_paths(network)

    assert [p.branches for p in paths] == [("A", "export1"), ("A", "export2")]
    assert [p.outlet_node for p in paths] == ["host1", "host2"]


def test_root_branch_fallback_when_no_sources_exist() -> None:
    network = NetworkSpec(
        branches=(BranchSpec(name="line", pipes=(_pipe(1000.0),)),),
        nodes=(
            NodeSpec(name="closed", kind="closed"),
            NodeSpec(name="host", kind="pressure", pressure_pa=8e6, temperature_C=20.0),
        ),
        connections=(
            ConnectionSpec(node="closed", endpoints=(EndpointRef(branch="line", terminal="inlet"),)),
            ConnectionSpec(node="host", endpoints=(EndpointRef(branch="line", terminal="outlet"),)),
        ),
    )

    paths = source_to_pressure_paths(network)

    assert len(paths) == 1
    assert paths[0].branches == ("line",)
    assert paths[0].source_names == ()
    assert paths[0].name == "line -> host"