"""Tests for the Phase 12.3 multi-branch genkey emitter.

These exercise the keyword-grammar shapes verified against
OLGA-shipped sample cases (see ``.github/instructions/fa-olga-reference.instructions.md``)
and confirmed end-to-end by ``src/fabot/tools/genkey_emit_verifier.py``
(NORMAL STOP on the emitted manifold case).

Phase 12.3b unified steady and transient behind one renderer that
**always** emits MASSFLOW sources as ``SOURCE`` keywords inside the
hosting FLOWPATH (no node promotion). Closed inlet nodes always emit
``TYPE=CLOSED``; junction nodes emit ``TYPE=INTERNAL``; outlet pressure
nodes carry composition for back-flow boundary parity with the legacy
emitter.
"""

from __future__ import annotations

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
from fabot.olga.adapter import BoundaryFrame, ValveCommand
from fabot.olga.genkey_emitter import (
    MultiBranchRenderOptions,
    render_multibranch_genkey,
)


# ---------------------------------------------------------------------------
# Fixture builders
# ---------------------------------------------------------------------------


def _pipe(name: str = "p", length_m: float = 1000.0, diameter_m: float = 0.2) -> PipeSegment:
    return PipeSegment(
        name=name,
        length_m=length_m,
        inner_diameter_m=diameter_m,
        wall_thickness_m=0.012,
        roughness_m=4.5e-5,
        inclination_deg=0.0,
        u_value_W_m2K=5.0,
        ambient_temperature_C=4.0,
    )


def _loc(branch: str, pipe: int = 1, section: int = 1) -> ResolvedSourceLocation:
    return ResolvedSourceLocation(branch_name=branch, pipe_index=pipe, section=section)


@pytest.fixture()
def fluid(mini_fluid: Fluid) -> Fluid:
    return mini_fluid


def _single_branch_with_massflow() -> MultiBranchNetwork:
    return MultiBranchNetwork(
        name="trunk",
        branches=(Branch(name="trunk", pipes=(_pipe("trunk-1"),)),),
        nodes=(
            Node(name="src", kind="closed"),
            Node(name="sink", kind="pressure", pressure_pa=5e6, temperature_C=20.0,
                 gas_mass_fraction=1.0),
        ),
        connections=(
            Connection(node="src", endpoints=(EndpointRef(branch="trunk", terminal="inlet"),)),
            Connection(node="sink", endpoints=(EndpointRef(branch="trunk", terminal="outlet"),)),
        ),
        sources=(
            SourceState(
                name="well", kind=SourceKind.MASSFLOW, location=_loc("trunk"),
                mass_flow_kg_s=10.0, temperature_C=60.0, gas_mass_fraction=0.5,
            ),
        ),
    )


# ---------------------------------------------------------------------------
# Single-branch with in-line SOURCE
# ---------------------------------------------------------------------------


class TestSingleBranchSource:
    def test_inlet_node_stays_closed(self, fluid: Fluid) -> None:
        text = render_multibranch_genkey(
            _single_branch_with_massflow(), fluid,
            options=MultiBranchRenderOptions(case_name="Steady1"),
        )
        # Closed inlet node is preserved verbatim.
        assert "NETWORKCOMPONENT TYPE=NODE, TAG=NODE_SRC" in text
        assert "TYPE=CLOSED" in text
        # Mass-flow inlet is a SOURCE inside the FLOWPATH.
        assert 'SOURCE LABEL="SRC_well"' in text
        assert 'PIPE="PIPE-1", SECTION=1' in text
        assert "MASSFLOW=(10.0) kg/s" in text
        assert "TEMPERATURE=(60.0) C" in text
        assert "GASFRACTION=(0.5) -" in text
        # Pressure outlet preserved.
        assert "TYPE=PRESSURE, PRESSURE=5000000.0 Pa" in text
        # Connections fully qualified.
        assert "CONNECTION TERMINALS = (FP_TRUNK INLET, NODE_SRC FLOWTERM_1)" in text
        assert "CONNECTION TERMINALS = (FP_TRUNK OUTLET, NODE_SINK FLOWTERM_1)" in text

    def test_pvt_path_in_header(self, fluid: Fluid) -> None:
        text = render_multibranch_genkey(_single_branch_with_massflow(), fluid)
        assert f"FILES PVTFILE=./{fluid.pvt_table_path.name}" in text
        assert text.rstrip().endswith("ENDCASE")

    def test_options_block_steady(self, fluid: Fluid) -> None:
        text = render_multibranch_genkey(_single_branch_with_massflow(), fluid)
        assert "OPTIONS FLOWMODEL=OLGAHD, STEADYSTATE=ON" in text
        assert "RESTART READFILE=OFF" in text


# ---------------------------------------------------------------------------
# Two-well manifold (the headline multi-branch case)
# ---------------------------------------------------------------------------


def _two_well_manifold() -> MultiBranchNetwork:
    return MultiBranchNetwork(
        name="ManifoldTwoWell",
        branches=(
            Branch(name="A", pipes=(_pipe("a1", 2000.0),)),
            Branch(name="B", pipes=(_pipe("b1", 1500.0),)),
            Branch(name="trunk", pipes=(_pipe("t1", 5000.0),)),
        ),
        nodes=(
            Node(name="ai", kind="closed"),
            Node(name="bi", kind="closed"),
            Node(name="manifold", kind="junction"),
            Node(name="host", kind="pressure", pressure_pa=8e6, temperature_C=25.0,
                 gas_mass_fraction=1.0),
        ),
        connections=(
            Connection(node="ai", endpoints=(EndpointRef(branch="A", terminal="inlet"),)),
            Connection(node="bi", endpoints=(EndpointRef(branch="B", terminal="inlet"),)),
            Connection(node="manifold", endpoints=(
                EndpointRef(branch="A", terminal="outlet"),
                EndpointRef(branch="B", terminal="outlet"),
                EndpointRef(branch="trunk", terminal="inlet"),
            )),
            Connection(node="host", endpoints=(
                EndpointRef(branch="trunk", terminal="outlet"),)),
        ),
        sources=(
            SourceState(name="wA", kind=SourceKind.MASSFLOW, location=_loc("A"),
                        mass_flow_kg_s=8.0, temperature_C=70.0, gas_mass_fraction=0.4),
            SourceState(name="wB", kind=SourceKind.MASSFLOW, location=_loc("B"),
                        mass_flow_kg_s=6.0, temperature_C=65.0, gas_mass_fraction=0.5),
        ),
    )


class TestTwoWellManifold:
    def test_three_flowpaths_emitted(self, fluid: Fluid) -> None:
        text = render_multibranch_genkey(_two_well_manifold(), fluid)
        assert "TAG=FP_A" in text
        assert "TAG=FP_B" in text
        assert "TAG=FP_TRUNK" in text

    def test_junction_uses_internal_type(self, fluid: Fluid) -> None:
        text = render_multibranch_genkey(_two_well_manifold(), fluid)
        assert "NETWORKCOMPONENT TYPE=NODE, TAG=NODE_MANIFOLD" in text
        # OLGA spells junction "INTERNAL" — not "JUNCTION".
        assert "TYPE=INTERNAL" in text
        assert "TYPE=JUNCTION" not in text

    def test_each_well_emits_source_on_its_branch(self, fluid: Fluid) -> None:
        text = render_multibranch_genkey(_two_well_manifold(), fluid)
        # Both inlet nodes stay CLOSED.
        assert "TAG=NODE_AI" in text
        assert "TAG=NODE_BI" in text
        # Each well becomes a SOURCE; routed to its own FLOWPATH.
        a_start = text.index("TAG=FP_A\n")
        a_end = text.index("ENDNETWORKCOMPONENT", a_start)
        a_block = text[a_start:a_end]
        assert 'SOURCE LABEL="SRC_wA"' in a_block
        assert "MASSFLOW=(8.0) kg/s" in a_block
        b_start = text.index("TAG=FP_B")
        b_end = text.index("ENDNETWORKCOMPONENT", b_start)
        b_block = text[b_start:b_end]
        assert 'SOURCE LABEL="SRC_wB"' in b_block
        assert "MASSFLOW=(6.0) kg/s" in b_block

    def test_junction_emits_three_flowterms(self, fluid: Fluid) -> None:
        text = render_multibranch_genkey(_two_well_manifold(), fluid)
        # Manifold is the meeting point — 3 connections, FLOWTERM_1..3.
        assert "(FP_A OUTLET, NODE_MANIFOLD FLOWTERM_1)" in text
        assert "(FP_B OUTLET, NODE_MANIFOLD FLOWTERM_2)" in text
        assert "(FP_TRUNK INLET, NODE_MANIFOLD FLOWTERM_3)" in text


# ---------------------------------------------------------------------------
# Mid-branch SOURCE (in-line withdrawal — negative MASSFLOW)
# ---------------------------------------------------------------------------


class TestInLineSink:
    def test_negative_massflow_emitted_as_source_keyword(self, fluid: Fluid) -> None:
        net = MultiBranchNetwork(
            name="trunk",
            branches=(Branch(name="trunk", pipes=(_pipe("p1", 1000.0), _pipe("p2", 1000.0))),),
            nodes=(
                Node(name="src", kind="closed"),
                Node(name="sink", kind="pressure", pressure_pa=5e6, temperature_C=20.0,
                     gas_mass_fraction=1.0),
            ),
            connections=(
                Connection(node="src", endpoints=(EndpointRef(branch="trunk", terminal="inlet"),)),
                Connection(node="sink", endpoints=(EndpointRef(branch="trunk", terminal="outlet"),)),
            ),
            sources=(
                SourceState(name="well", kind=SourceKind.MASSFLOW, location=_loc("trunk"),
                            mass_flow_kg_s=12.0, temperature_C=60.0, gas_mass_fraction=0.5),
                # In-line withdrawal at PIPE-2 sec 1.
                SourceState(name="leak", kind=SourceKind.MASSFLOW,
                            location=_loc("trunk", pipe=2, section=1),
                            mass_flow_kg_s=-2.0, temperature_C=40.0, gas_mass_fraction=0.5),
            ),
        )
        text = render_multibranch_genkey(net, fluid)
        # Both sources show up as SOURCE keywords.
        assert 'SOURCE LABEL="SRC_well"' in text
        assert "MASSFLOW=(12.0) kg/s" in text
        assert 'SOURCE LABEL="SRC_leak"' in text
        assert 'PIPE="PIPE-2", SECTION=1' in text
        assert "MASSFLOW=(-2.0) kg/s" in text


# ---------------------------------------------------------------------------
# PRESSUREDRIVEN (linear IPR via LINEAR + RESERVOIRCONTACT)
# ---------------------------------------------------------------------------


class TestPressureDrivenSource:
    def test_linear_library_and_reservoirconnect(self, fluid: Fluid) -> None:
        net = MultiBranchNetwork(
            name="well",
            branches=(Branch(name="well", pipes=(_pipe("p1", 1000.0),)),),
            nodes=(
                Node(name="src", kind="closed"),
                Node(name="sink", kind="pressure", pressure_pa=5e6, temperature_C=20.0,
                     gas_mass_fraction=1.0),
            ),
            connections=(
                Connection(node="src", endpoints=(EndpointRef(branch="well", terminal="inlet"),)),
                Connection(node="sink", endpoints=(EndpointRef(branch="well", terminal="outlet"),)),
            ),
            sources=(
                SourceState(
                    name="ipr1", kind=SourceKind.PRESSUREDRIVEN, location=_loc("well"),
                    temperature_C=70.0, gas_mass_fraction=0.4,
                    reservoir_pressure_pa=2.0e7,
                    productivity_index_kg_s_per_pa=1.0e-6,
                ),
            ),
        )
        text = render_multibranch_genkey(net, fluid)
        assert 'LINEAR LABEL="IPR_IPR1", MODELOPTION=MASS, A=0 kg/s, B=1e-06 kg/s-Pa' in text
        assert 'POSITION LABEL="POS_IPR1", PIPE="PIPE-1", SECTION=1' in text
        assert (
            'RESERVOIRCONTACT LABEL="RC_IPR1", PRODIPR="IPR_IPR1", '
            'INJIPR="IPR_IPR1", POSITION="POS_IPR1", '
            "PRESSURE=20000000.0 Pa, TEMPERATURE=70.0 C"
        ) in text
        # No SOURCE emitted for IPR-driven inlet.
        assert "SRC_ipr1" not in text
        # Inlet node stays CLOSED.
        assert "TYPE=CLOSED" in text


# ---------------------------------------------------------------------------
# INFLOWRELATION (TABLE + TABULAR + RESERVOIRCONTACT)
# ---------------------------------------------------------------------------


class TestInflowRelationSource:
    def test_table_keyed_on_deltap(self, fluid: Fluid) -> None:
        net = MultiBranchNetwork(
            name="well",
            branches=(Branch(name="well", pipes=(_pipe("p1"),)),),
            nodes=(
                Node(name="src", kind="closed"),
                Node(name="sink", kind="pressure", pressure_pa=5e6, temperature_C=20.0,
                     gas_mass_fraction=1.0),
            ),
            connections=(
                Connection(node="src", endpoints=(EndpointRef(branch="well", terminal="inlet"),)),
                Connection(node="sink", endpoints=(EndpointRef(branch="well", terminal="outlet"),)),
            ),
            sources=(
                SourceState(
                    name="ipr2", kind=SourceKind.INFLOWRELATION, location=_loc("well"),
                    temperature_C=70.0, gas_mass_fraction=0.4,
                    pressure_pa_table=(1.0e6, 1.5e6, 2.0e6),
                    mass_flow_kg_s_table=(8.0, 5.0, 1.0),
                ),
            ),
        )
        text = render_multibranch_genkey(net, fluid)
        assert 'TABLE LABEL="TBL_IPR2"' in text
        assert "XVARIABLE=DELTAP bar, YVARIABLE=FLOW kg/s" in text
        assert "POINT=(10.0, 8.0, 5.0, 5.0, 0.0, 1.0)" in text
        assert 'TABULAR LABEL="IPR_IPR2", TABLE="TBL_IPR2"' in text
        assert 'PRODIPR="IPR_IPR2"' in text
        assert "PRESSURE=2000000.0 Pa, TEMPERATURE=70.0 C" in text


# ---------------------------------------------------------------------------
# Per-branch extra trend points
# ---------------------------------------------------------------------------


class TestExtraTrendPoints:
    def test_per_branch_trends_routed_to_their_flowpath(self, fluid: Fluid) -> None:
        net = _two_well_manifold()
        opts = MultiBranchRenderOptions(
            extra_trend_points={
                "trunk": (("PIPE-1", 25),),
                "A": (("PIPE-1", 5),),
            },
        )
        text = render_multibranch_genkey(net, fluid, options=opts)
        trunk_start = text.index("TAG=FP_TRUNK")
        trunk_end = text.index("ENDNETWORKCOMPONENT", trunk_start)
        trunk_block = text[trunk_start:trunk_end]
        assert 'PIPE="PIPE-1", SECTION=25' in trunk_block
        a_start = text.index("TAG=FP_A\n")
        a_end = text.index("ENDNETWORKCOMPONENT", a_start)
        a_block = text[a_start:a_end]
        assert 'PIPE="PIPE-1", SECTION=5' in a_block
        assert 'SECTION=5' not in trunk_block


# ---------------------------------------------------------------------------
# Branch-scalar trends (LIQC, WATC) — always emitted per branch
# ---------------------------------------------------------------------------


class TestBranchScalarTrends:
    def test_branch_scalar_line_emitted_per_branch(self, fluid: Fluid) -> None:
        net = _two_well_manifold()
        text = render_multibranch_genkey(net, fluid)
        # One bare ``TRENDDATA VARIABLE=(LIQC, WATC)`` line (no PIPE /
        # SECTION qualifier) per FLOWPATH.
        for tag in ("FP_TRUNK", "FP_A", "FP_B"):
            start = text.index(f"TAG={tag}")
            end = text.index("ENDNETWORKCOMPONENT", start)
            block = text[start:end]
            assert " TRENDDATA VARIABLE=(LIQC, WATC)\n" in block, (
                f"branch-scalar TRENDDATA missing in {tag}: {block!r}"
            )

    def test_single_branch_emits_branch_scalar_line(self, fluid: Fluid) -> None:
        net = _single_branch_with_massflow()
        text = render_multibranch_genkey(net, fluid)
        assert " TRENDDATA VARIABLE=(LIQC, WATC)\n" in text


# ---------------------------------------------------------------------------
# Transient mode (Phase 12.3b)
# ---------------------------------------------------------------------------


class TestTransientSchedule:
    def test_source_carries_time_array(self, fluid: Fluid) -> None:
        sched = (
            BoundaryFrame(time_s=0.0, inlet_mass_flow_kg_s=10.0,
                          inlet_temperature_C=60.0, inlet_gas_mass_fraction=0.5,
                          outlet_pressure_pa=5e6),
            BoundaryFrame(time_s=300.0, inlet_mass_flow_kg_s=5.0,
                          inlet_temperature_C=60.0, inlet_gas_mass_fraction=0.5,
                          outlet_pressure_pa=5e6),
            BoundaryFrame(time_s=600.0, inlet_mass_flow_kg_s=0.0,
                          inlet_temperature_C=60.0, inlet_gas_mass_fraction=0.5,
                          outlet_pressure_pa=5e6),
        )
        text = render_multibranch_genkey(
            _single_branch_with_massflow(), fluid,
            options=MultiBranchRenderOptions(
                case_name="Cool",
                end_time_s=600.0,
                schedule=sched,
            ),
        )
        # Transient mode disables steady-state preprocessor.
        assert "STEADYSTATE=ON" not in text
        # Time arrays carried straight through.
        assert "TIME=(0.0, 300.0, 600.0) s" in text
        assert "MASSFLOW=(10.0, 5.0, 0.0) kg/s" in text
        # Outlet pressure constant in this schedule → static node form.
        assert "TYPE=PRESSURE, PRESSURE=5000000.0 Pa" in text
        assert "ENDTIME=600.0 s" in text

    def test_outlet_pressure_array_when_varying(self, fluid: Fluid) -> None:
        sched = (
            BoundaryFrame(time_s=0.0, inlet_mass_flow_kg_s=10.0,
                          inlet_temperature_C=60.0, inlet_gas_mass_fraction=0.5,
                          outlet_pressure_pa=5e6),
            BoundaryFrame(time_s=600.0, inlet_mass_flow_kg_s=10.0,
                          inlet_temperature_C=60.0, inlet_gas_mass_fraction=0.5,
                          outlet_pressure_pa=2e6),
        )
        text = render_multibranch_genkey(
            _single_branch_with_massflow(), fluid,
            options=MultiBranchRenderOptions(end_time_s=600.0, schedule=sched),
        )
        # Outlet flips to TIME=(...)/PRESSURE=(...) array form.
        assert "TYPE=PRESSURE, TIME=" in text
        assert "PRESSURE=(5000000.0, 2000000.0) Pa" in text


class TestRestart:
    def test_restart_emits_readfile_and_omits_starttime(self, fluid: Fluid) -> None:
        text = render_multibranch_genkey(
            _single_branch_with_massflow(), fluid,
            options=MultiBranchRenderOptions(
                end_time_s=300.0,
                start_time_s=600.0,
                restart_filename="parent.rsw",
                schedule=(
                    BoundaryFrame(time_s=0.0, inlet_mass_flow_kg_s=10.0,
                                  inlet_temperature_C=60.0,
                                  inlet_gas_mass_fraction=0.5,
                                  outlet_pressure_pa=5e6),
                ),
            ),
        )
        assert 'RESTART READFILE=ON, FILE="./parent.rsw"' in text
        assert "STARTTIME" not in text
        # ENDTIME is absolute on the chain timeline.
        assert "ENDTIME=900.0 s" in text


class TestValveOnSectionBoundary:
    def test_outlet_valve_emits_hydrovalve_keyword(self, fluid: Fluid) -> None:
        valves = (
            ValveCommand(
                location="outlet",
                schedule=((0.0, 1.0), (60.0, 0.0)),
                stroke_time_s=30.0,
            ),
        )
        text = render_multibranch_genkey(
            _single_branch_with_massflow(), fluid,
            options=MultiBranchRenderOptions(
                end_time_s=120.0,
                schedule=(
                    BoundaryFrame(time_s=0.0, inlet_mass_flow_kg_s=10.0,
                                  inlet_temperature_C=60.0,
                                  inlet_gas_mass_fraction=0.5,
                                  outlet_pressure_pa=5e6),
                ),
                valves=valves,
            ),
        )
        assert 'VALVE LABEL="VALVE_OUTLET"' in text
        assert "MODEL=HYDROVALVE" in text
        # Single-pipe trunk = 10 sections (1000 m / 100 m) → boundary 10.
        assert "SECTIONBOUNDARY=10" in text
        assert "STROKETIME=30.0 s" in text
        assert "TIME=(0.0, 60.0) s" in text
        assert "OPENING=(1.0, 0.0) -" in text


# ---------------------------------------------------------------------------
# Discretisation overrides (LSEGMENT)
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------


from fabot.olga.case_runner import Discretisation as _Disc


def _pipe_with_disc(d: _Disc, length_m: float = 1000.0) -> PipeSegment:
    return PipeSegment(
        name="trunk-1",
        length_m=length_m,
        inner_diameter_m=0.2,
        wall_thickness_m=0.012,
        roughness_m=4.5e-5,
        inclination_deg=0.0,
        u_value_W_m2K=5.0,
        ambient_temperature_C=4.0,
        discretisation=d,
    )


def _net_with_pipe(pipe: PipeSegment) -> MultiBranchNetwork:
    return MultiBranchNetwork(
        name="trunk",
        branches=(Branch(name="trunk", pipes=(pipe,)),),
        nodes=(
            Node(name="src", kind="closed"),
            Node(name="sink", kind="pressure", pressure_pa=5e6,
                 temperature_C=20.0, gas_mass_fraction=1.0),
        ),
        connections=(
            Connection(node="src", endpoints=(EndpointRef(branch="trunk", terminal="inlet"),)),
            Connection(node="sink", endpoints=(EndpointRef(branch="trunk", terminal="outlet"),)),
        ),
        sources=(
            SourceState(
                name="well", kind=SourceKind.MASSFLOW, location=_loc("trunk"),
                mass_flow_kg_s=10.0, temperature_C=60.0, gas_mass_fraction=0.5,
            ),
        ),
    )


class TestRestartWriteTimes:
    def _transient_opts(
        self, *, write_times: tuple[float, ...] = (), start_time_s: float = 0.0
    ) -> MultiBranchRenderOptions:
        return MultiBranchRenderOptions(
            end_time_s=10800.0,
            start_time_s=start_time_s,
            schedule=(
                BoundaryFrame(time_s=0.0, inlet_mass_flow_kg_s=10.0,
                              inlet_temperature_C=60.0,
                              inlet_gas_mass_fraction=0.5,
                              outlet_pressure_pa=5e6),
            ),
            restart_write_times=write_times,
        )

    def test_empty_write_times_emits_no_write_line(self, fluid: Fluid) -> None:
        text = render_multibranch_genkey(
            _single_branch_with_massflow(), fluid,
            options=self._transient_opts(),
        )
        assert "WRITE=APPEND" not in text
        assert "WRITETIME" not in text

    def test_write_times_emits_append_line(self, fluid: Fluid) -> None:
        text = render_multibranch_genkey(
            _single_branch_with_massflow(), fluid,
            options=self._transient_opts(write_times=(3600.0, 7200.0)),
        )
        assert "RESTART WRITE=APPEND, WRITETIME=(3600.0, 7200.0) s" in text

    def test_steady_ignores_write_times(self, fluid: Fluid) -> None:
        # Steady = no schedule. Even if restart_write_times is set, no
        # WRITE line should be emitted (OLGA steady runs don't sweep time).
        text = render_multibranch_genkey(
            _single_branch_with_massflow(), fluid,
            options=MultiBranchRenderOptions(
                restart_write_times=(1.0, 2.0),
            ),
        )
        assert "WRITE=APPEND" not in text


class TestDiscretisationOverride:
    def test_explicit_lsegment_emits_verbatim(self, fluid: Fluid) -> None:
        d = _Disc(lsegment_m=(20.0, 40.0, 80.0, 80.0, 80.0, 80.0, 80.0, 80.0,
                              80.0, 80.0, 80.0, 80.0, 80.0, 40.0, 20.0))
        # sums to 1000.0
        net = _net_with_pipe(_pipe_with_disc(d))
        text = render_multibranch_genkey(net, fluid)
        assert "NSEGMENT=15" in text
        assert "LSEGMENT=(20.0, 40.0, 80.0," in text

    def test_nsegment_only_no_lsegment(self, fluid: Fluid) -> None:
        d = _Disc(nsegment=20)
        net = _net_with_pipe(_pipe_with_disc(d))
        text = render_multibranch_genkey(net, fluid)
        assert "NSEGMENT=20" in text
        assert "LSEGMENT=" not in text

    def test_builder_with_pin_emits_lsegment(self, fluid: Fluid) -> None:
        # 1000 m pipe, target 100 m, refine inlet to 10 m, pin at 600 m.
        d = _Disc(
            target_length_m=100.0,
            boundary_in_m=10.0,
            pin_distances_m=(600.0,),
        )
        net = _net_with_pipe(_pipe_with_disc(d, length_m=1000.0))
        text = render_multibranch_genkey(net, fluid)
        assert "LSEGMENT=(" in text
        # Default-rule comparison: no LSEGMENT keyword would normally appear.
        # Confirm the emitted NSEGMENT differs from the default 10.
        import re
        m = re.search(r"NSEGMENT=(\d+)", text)
        assert m is not None
        assert int(m.group(1)) > 10  # boundary refinement adds segments
