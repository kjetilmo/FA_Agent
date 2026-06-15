"""Tests for the parametric blackoil fluid path (Phase: Black-oil v1).

Covers:

* ``BlackOilFluid`` schema validation and SC-density helpers.
* ``BlackOilFluid.feed_std_flow_Sm3_s`` — mass-flow → FEEDSTDFLOW
  conversion in both ``regime`` modes.
* Preset factories in :mod:`fabot.fluids.presets`.
* ``CaseSpec`` discriminated-union semantics — ``fluid`` and
  ``fluid_path`` are mutually exclusive; setting neither / both is
  a validation error.
* Genkey emission: blackoil cases emit ``COMPOSITIONAL=BLACKOIL``,
  the ``BLACKOILCOMPONENT`` / ``BLACKOILFEED`` block, no
  ``FILES PVTFILE=`` line, ``FEEDNAME / PHASE / FEEDSTDFLOW`` SOURCE
  syntax, and ``FEEDNAME / FEEDVOLFRACTION`` on the outlet PRESSURE
  node.
* Tab-fluid emission is unchanged — back-compat preserved.
* ``GenkeyCaseBuilder`` does not copy a ``.tab`` for blackoil cases.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from fabot.olga.case_runner import CaseSpec
from fabot.domain import (
    BlackOilFluid,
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
    TabFluid,
)
from fabot.fluids.presets import (
    heavy_oil,
    light_gas_condensate,
    medium_blackoil,
)
from fabot.olga.adapter import SteadyCase
from fabot.olga.genkey_builder import GenkeyCaseBuilder
from fabot.olga.genkey_emitter import (
    MultiBranchRenderOptions,
    render_multibranch_genkey,
)


# ---------------------------------------------------------------------------
# Domain schema
# ---------------------------------------------------------------------------


class TestBlackOilFluid:
    def test_minimal_construction(self) -> None:
        f = BlackOilFluid(
            label="Feed",
            regime="oil",
            oil_specific_gravity=0.85,
            gas_specific_gravity=0.75,
            gor_Sm3_Sm3=150.0,
        )
        assert f.kind == "blackoil"
        assert f.water_cut == 0.0
        assert f.co2_mole_fraction == 0.0

    def test_sc_densities(self) -> None:
        f = BlackOilFluid(
            label="Feed", regime="oil",
            oil_specific_gravity=0.85, gas_specific_gravity=0.75,
            gor_Sm3_Sm3=150.0,
        )
        assert f.rho_oil_sc_kg_m3 == pytest.approx(0.85 * 999.014)
        assert f.rho_gas_sc_kg_m3 == pytest.approx(0.75 * 1.2256)
        assert f.rho_water_sc_kg_m3 == pytest.approx(1.0 * 999.014)

    def test_feed_std_flow_oil_regime_round_trip(self) -> None:
        # m_per_Vsc_oil = ρ_oil_SC + GOR · ρ_gas_SC (no water).
        f = BlackOilFluid(
            label="Feed", regime="oil",
            oil_specific_gravity=0.85, gas_specific_gravity=0.75,
            gor_Sm3_Sm3=150.0,
        )
        m_per_vsc = f.rho_oil_sc_kg_m3 + 150.0 * f.rho_gas_sc_kg_m3
        assert f.feed_std_flow_Sm3_s(m_per_vsc) == pytest.approx(1.0)
        # Linearity:
        assert f.feed_std_flow_Sm3_s(2 * m_per_vsc) == pytest.approx(2.0)

    def test_feed_std_flow_oil_regime_with_water_cut(self) -> None:
        f = BlackOilFluid(
            label="Feed", regime="oil",
            oil_specific_gravity=0.85, gas_specific_gravity=0.75,
            gor_Sm3_Sm3=150.0, water_cut=0.2,
        )
        # WOR = 0.2 / 0.8 = 0.25 Sm³ water per Sm³ oil.
        m_per_vsc = (
            f.rho_oil_sc_kg_m3
            + 150.0 * f.rho_gas_sc_kg_m3
            + 0.25 * f.rho_water_sc_kg_m3
        )
        assert f.feed_std_flow_Sm3_s(m_per_vsc) == pytest.approx(1.0)

    def test_feed_std_flow_gas_condensate(self) -> None:
        f = BlackOilFluid(
            label="Feed", regime="gas_condensate",
            oil_specific_gravity=0.78, gas_specific_gravity=0.70,
            gor_Sm3_Sm3=8000.0,
        )
        # CGR = 1/8000 Sm³ oil per Sm³ gas.
        cgr = 1.0 / 8000.0
        m_per_vsc = f.rho_gas_sc_kg_m3 + cgr * f.rho_oil_sc_kg_m3
        assert f.feed_std_flow_Sm3_s(m_per_vsc) == pytest.approx(1.0)

    def test_feed_std_flow_gas_condensate_requires_positive_gor(self) -> None:
        f = BlackOilFluid(
            label="Feed", regime="gas_condensate",
            oil_specific_gravity=0.78, gas_specific_gravity=0.70,
            gor_Sm3_Sm3=0.0,
        )
        with pytest.raises(ValueError, match="GOR"):
            f.feed_std_flow_Sm3_s(1.0)

    def test_water_cut_must_be_strictly_below_one(self) -> None:
        with pytest.raises(ValidationError):
            BlackOilFluid(
                label="Feed", regime="oil",
                oil_specific_gravity=0.85, gas_specific_gravity=0.75,
                gor_Sm3_Sm3=150.0, water_cut=1.0,
            )

    def test_extra_fields_forbidden(self) -> None:
        with pytest.raises(ValidationError):
            BlackOilFluid(
                label="Feed", regime="oil",
                oil_specific_gravity=0.85, gas_specific_gravity=0.75,
                gor_Sm3_Sm3=150.0, bogus="ignored",
            )


# ---------------------------------------------------------------------------
# Presets
# ---------------------------------------------------------------------------


class TestPresets:
    def test_light_gas_condensate(self) -> None:
        f = light_gas_condensate()
        assert isinstance(f, BlackOilFluid)
        assert f.regime == "gas_condensate"
        assert f.gor_Sm3_Sm3 > 1000

    def test_medium_blackoil(self) -> None:
        f = medium_blackoil()
        assert f.regime == "oil"
        assert 50 <= f.gor_Sm3_Sm3 <= 500

    def test_heavy_oil(self) -> None:
        f = heavy_oil()
        assert f.regime == "oil"
        assert f.oil_specific_gravity > 0.9  # heavy

    def test_overrides(self) -> None:
        f = medium_blackoil(gor_Sm3_Sm3=200.0, label="MyLabel")
        assert f.label == "MyLabel"
        assert f.gor_Sm3_Sm3 == 200.0


# ---------------------------------------------------------------------------
# CaseSpec discriminated union
# ---------------------------------------------------------------------------


def _minimal_network_dict() -> dict:
    return {
        "branches": [
            {"name": "trunk", "pipes": [
                {"length_m": 1000.0, "inner_diameter_m": 0.2}
            ]},
        ],
        "nodes": [
            {"name": "inlet",  "kind": "closed"},
            {"name": "outlet", "kind": "pressure",
             "pressure_pa": 5e6, "temperature_C": 20.0},
        ],
        "connections": [
            {"node": "inlet",  "endpoints": [{"branch": "trunk", "terminal": "inlet"}]},
            {"node": "outlet", "endpoints": [{"branch": "trunk", "terminal": "outlet"}]},
        ],
        "sources": [
            {"kind": "massflow", "name": "well",
             "location": "BRANCH-trunk:PIPE-1:1",
             "mass_flow_kg_s": 5.0, "temperature_C": 60.0,
             "gas_mass_fraction": 0.0},
        ],
    }


class TestCaseSpecFluidUnion:
    def test_blackoil_via_fluid_field(self) -> None:
        spec = CaseSpec.model_validate({
            "name": "bo",
            "network": _minimal_network_dict(),
            "fluid": medium_blackoil().model_dump(),
        })
        assert spec.fluid is not None
        assert spec.fluid.kind == "blackoil"
        assert spec.fluid_path is None

    def test_legacy_fluid_path_still_works(self, mini_fluid: Fluid) -> None:
        spec = CaseSpec.model_validate({
            "name": "tab",
            "network": _minimal_network_dict(),
            "fluid_path": str(mini_fluid.pvt_table_path),
        })
        assert spec.fluid is None
        assert spec.fluid_path is not None

    def test_neither_fluid_nor_path_rejected(self) -> None:
        with pytest.raises(ValidationError, match="fluid"):
            CaseSpec.model_validate({
                "name": "x",
                "network": _minimal_network_dict(),
            })

    def test_both_rejected(self, mini_fluid: Fluid) -> None:
        with pytest.raises(ValidationError, match="not both"):
            CaseSpec.model_validate({
                "name": "x",
                "network": _minimal_network_dict(),
                "fluid": medium_blackoil().model_dump(),
                "fluid_path": str(mini_fluid.pvt_table_path),
            })


# ---------------------------------------------------------------------------
# Emitter dispatch
# ---------------------------------------------------------------------------


def _network_with_blackoil_label(feed_label: str) -> MultiBranchNetwork:
    return MultiBranchNetwork(
        name="trunk",
        branches=(Branch(name="trunk", pipes=(PipeSegment(
            name="p", length_m=1000.0, inner_diameter_m=0.2,
            wall_thickness_m=0.012, roughness_m=4.5e-5,
            inclination_deg=0.0, u_value_W_m2K=5.0,
            ambient_temperature_C=4.0,
        ),)),),
        nodes=(
            Node(name="src", kind="closed"),
            Node(name="sink", kind="pressure", pressure_pa=5e6,
                 temperature_C=20.0, gas_mass_fraction=1.0),
        ),
        connections=(
            Connection(node="src",  endpoints=(EndpointRef(branch="trunk", terminal="inlet"),)),
            Connection(node="sink", endpoints=(EndpointRef(branch="trunk", terminal="outlet"),)),
        ),
        sources=(
            SourceState(
                name="well", kind=SourceKind.MASSFLOW,
                location=ResolvedSourceLocation(branch_name="trunk", pipe_index=1, section=1),
                mass_flow_kg_s=5.0, temperature_C=60.0, gas_mass_fraction=0.5,
            ),
        ),
    )


class TestEmitterDispatch:
    def test_blackoil_options_and_library(self) -> None:
        bo = medium_blackoil(label="MyBO")
        net = _network_with_blackoil_label("MyBO")
        text = render_multibranch_genkey(
            net, bo, options=MultiBranchRenderOptions(case_name="bo"),
        )
        assert "OPTIONS COMPOSITIONAL=BLACKOIL, FLOWMODEL=OLGAHD, STEADYSTATE=ON" in text
        assert "FILES PVTFILE=" not in text
        assert 'BLACKOILCOMPONENT LABEL="MyBO-Oil"' in text
        assert 'BLACKOILCOMPONENT LABEL="MyBO-Gas"' in text
        assert 'BLACKOILFEED LABEL="MyBO"' in text
        assert "GOR=150.0 Sm3/Sm3" in text

    def test_blackoil_source_uses_feedstdflow(self) -> None:
        bo = medium_blackoil(label="MyBO")
        net = _network_with_blackoil_label("MyBO")
        text = render_multibranch_genkey(net, bo)
        assert 'FEEDNAME="MyBO"' in text
        assert "PHASE=OIL" in text
        assert "FEEDSTDFLOW=(" in text
        assert " Sm3/s" in text
        # Must NOT use the legacy MASSFLOW + GASFRACTION shape.
        assert "MASSFLOW=(" not in text
        assert "GASFRACTION=(" not in text

    def test_blackoil_pressure_node_uses_feedname(self) -> None:
        bo = medium_blackoil(label="MyBO")
        net = _network_with_blackoil_label("MyBO")
        text = render_multibranch_genkey(net, bo)
        assert "TYPE=PRESSURE" in text
        assert 'FEEDNAME="MyBO"' in text
        assert "FEEDVOLFRACTION=1 -" in text
        # Composition keys from .tab path must NOT be present on the
        # outlet node when blackoil is in use.
        outlet_block = text[text.index("NODE_SINK"):text.index("ENDNETWORKCOMPONENT", text.index("NODE_SINK"))]
        assert "GASFRACTION=" not in outlet_block
        assert "TOTALWATERFRACTION=" not in outlet_block

    def test_gas_condensate_phase_keyword(self) -> None:
        bo = light_gas_condensate(label="LC")
        net = _network_with_blackoil_label("LC")
        text = render_multibranch_genkey(net, bo)
        assert "PHASE=GAS" in text

    def test_water_cut_emits_water_component(self) -> None:
        bo = medium_blackoil(label="MyBO", water_cut=0.3)
        net = _network_with_blackoil_label("MyBO")
        text = render_multibranch_genkey(net, bo)
        assert 'BLACKOILCOMPONENT LABEL="MyBO-Water"' in text
        assert 'WATERCOMPONENT="MyBO-Water"' in text
        assert "WATERCUT=0.3 -" in text

    def test_no_water_cut_omits_water_component(self) -> None:
        bo = medium_blackoil(label="MyBO")
        net = _network_with_blackoil_label("MyBO")
        text = render_multibranch_genkey(net, bo)
        assert 'BLACKOILCOMPONENT LABEL="MyBO-Water"' not in text
        assert "WATERCOMPONENT" not in text


class TestMultiFeedGasLift:
    """Multiple BlackOilFluid feeds emitted in one case (gas-lift use case).

    Two MASSFLOW sources on the same branch — one injects the reservoir
    feed (primary ``fluid``), the other injects a gas-lift feed declared
    in ``extra_fluids`` and addressed via ``SourceState.feed_label``.
    """

    @staticmethod
    def _two_source_network() -> MultiBranchNetwork:
        return MultiBranchNetwork(
            name="trunk",
            branches=(Branch(name="trunk", pipes=(PipeSegment(
                name="p", length_m=1000.0, inner_diameter_m=0.2,
                wall_thickness_m=0.012, roughness_m=4.5e-5,
                inclination_deg=0.0, u_value_W_m2K=5.0,
                ambient_temperature_C=4.0,
            ),)),),
            nodes=(
                Node(name="src", kind="closed"),
                Node(name="sink", kind="pressure", pressure_pa=5e6,
                     temperature_C=20.0, gas_mass_fraction=1.0),
            ),
            connections=(
                Connection(node="src",  endpoints=(EndpointRef(branch="trunk", terminal="inlet"),)),
                Connection(node="sink", endpoints=(EndpointRef(branch="trunk", terminal="outlet"),)),
            ),
            sources=(
                SourceState(
                    name="well", kind=SourceKind.MASSFLOW,
                    location=ResolvedSourceLocation(
                        branch_name="trunk", pipe_index=1, section=1,
                    ),
                    mass_flow_kg_s=5.0, temperature_C=60.0,
                    gas_mass_fraction=0.5,
                ),
                SourceState(
                    name="gaslift", kind=SourceKind.MASSFLOW,
                    location=ResolvedSourceLocation(
                        branch_name="trunk", pipe_index=1, section=5,
                    ),
                    mass_flow_kg_s=0.4, temperature_C=40.0,
                    gas_mass_fraction=1.0,
                    feed_label="GLgas",
                ),
            ),
        )

    def test_extra_fluid_emits_second_feed_block(self) -> None:
        primary = medium_blackoil(label="Reservoir")
        gas_lift = light_gas_condensate(label="GLgas")
        net = self._two_source_network()
        text = render_multibranch_genkey(
            net, primary,
            options=MultiBranchRenderOptions(
                case_name="gl", extra_fluids=(gas_lift,),
            ),
        )
        # Both feeds in the library.
        assert 'BLACKOILFEED LABEL="Reservoir"' in text
        assert 'BLACKOILFEED LABEL="GLgas"' in text
        # Per-feed components are uniquely labelled.
        assert 'BLACKOILCOMPONENT LABEL="Reservoir-Oil"' in text
        assert 'BLACKOILCOMPONENT LABEL="GLgas-Oil"' in text
        # Reservoir source still references the primary feed.
        well_block = text[text.index('SRC_well'):text.index('SRC_gaslift')]
        assert 'FEEDNAME="Reservoir"' in well_block
        assert "PHASE=OIL" in well_block
        # Gas-lift source references the secondary feed with its own PHASE.
        gl_block = text[text.index('SRC_gaslift'):]
        assert 'FEEDNAME="GLgas"' in gl_block
        assert "PHASE=GAS" in gl_block

    def test_duplicate_feed_label_rejected_at_caserun(self) -> None:
        # CaseSpec validator catches duplicate labels (primary vs extra).
        from fabot.olga.case_runner import PipeSpec
        from fabot.olga.network_builder import (
            BranchSpec, ConnectionSpec, EndpointRef as SpecEndpointRef,
            MassFlowSourceSpec, NetworkSpec, NodeSpec,
        )
        primary = medium_blackoil(label="Same")
        dup = light_gas_condensate(label="Same")
        net = NetworkSpec(
            branches=(BranchSpec(name="trunk", pipes=(
                PipeSpec(length_m=1000.0, inner_diameter_m=0.2),
            )),),
            nodes=(
                NodeSpec(name="src", kind="closed"),
                NodeSpec(name="sink", kind="pressure",
                         pressure_pa=5e6, temperature_C=20.0),
            ),
            connections=(
                ConnectionSpec(node="src", endpoints=(
                    SpecEndpointRef(branch="trunk", terminal="inlet"),)),
                ConnectionSpec(node="sink", endpoints=(
                    SpecEndpointRef(branch="trunk", terminal="outlet"),)),
            ),
            sources=(MassFlowSourceSpec(
                name="well", location="BRANCH-trunk:PIPE-1",
                temperature_C=60.0, mass_flow_kg_s=5.0,
            ),),
        )
        with pytest.raises(ValidationError, match="duplicate feed label"):
            CaseSpec(
                name="dup", network=net, fluid=primary,
                extra_fluids=(dup,),
            )

    def test_unknown_feed_label_on_source_rejected(self) -> None:
        from fabot.olga.case_runner import PipeSpec
        from fabot.olga.network_builder import (
            BranchSpec, ConnectionSpec, EndpointRef as SpecEndpointRef,
            MassFlowSourceSpec, NetworkSpec, NodeSpec,
        )
        primary = medium_blackoil(label="Reservoir")
        net = NetworkSpec(
            branches=(BranchSpec(name="trunk", pipes=(
                PipeSpec(length_m=1000.0, inner_diameter_m=0.2),
            )),),
            nodes=(
                NodeSpec(name="src", kind="closed"),
                NodeSpec(name="sink", kind="pressure",
                         pressure_pa=5e6, temperature_C=20.0),
            ),
            connections=(
                ConnectionSpec(node="src", endpoints=(
                    SpecEndpointRef(branch="trunk", terminal="inlet"),)),
                ConnectionSpec(node="sink", endpoints=(
                    SpecEndpointRef(branch="trunk", terminal="outlet"),)),
            ),
            sources=(MassFlowSourceSpec(
                name="gaslift", location="BRANCH-trunk:PIPE-1",
                temperature_C=40.0, mass_flow_kg_s=0.4,
                feed_label="GLgas",
            ),),
        )
        with pytest.raises(ValidationError, match="feed_label='GLgas'"):
            CaseSpec(name="missing", network=net, fluid=primary)

    def test_extra_fluids_rejected_in_tab_mode(
        self, mini_fluid: TabFluid,
    ) -> None:
        # extra_fluids has no meaning when fluid_path (.tab) is used.
        from fabot.olga.case_runner import PipeSpec
        from fabot.olga.network_builder import (
            BranchSpec, ConnectionSpec, EndpointRef as SpecEndpointRef,
            MassFlowSourceSpec, NetworkSpec, NodeSpec,
        )
        net = NetworkSpec(
            branches=(BranchSpec(name="trunk", pipes=(
                PipeSpec(length_m=1000.0, inner_diameter_m=0.2),
            )),),
            nodes=(
                NodeSpec(name="src", kind="closed"),
                NodeSpec(name="sink", kind="pressure",
                         pressure_pa=5e6, temperature_C=20.0),
            ),
            connections=(
                ConnectionSpec(node="src", endpoints=(
                    SpecEndpointRef(branch="trunk", terminal="inlet"),)),
                ConnectionSpec(node="sink", endpoints=(
                    SpecEndpointRef(branch="trunk", terminal="outlet"),)),
            ),
            sources=(MassFlowSourceSpec(
                name="well", location="BRANCH-trunk:PIPE-1",
                temperature_C=60.0, mass_flow_kg_s=5.0,
            ),),
        )
        with pytest.raises(
            ValidationError, match="extra_fluids is only valid",
        ):
            CaseSpec(
                name="bad", network=net,
                fluid_path=mini_fluid.pvt_table_path,
                extra_fluids=(light_gas_condensate(label="GLgas"),),
            )


class TestBlackoilReservoirContact:
    """Black-oil ``RESERVOIRCONTACT`` lines must carry ``FEEDNAME`` /
    ``FEEDVOLFRACTION``.

    OLGA aborts black-oil verification at time 0 with
    ``RESERVOIRCONTACT: Key FEEDNAME must be given`` when these
    keywords are missing on a ``pressuredriven`` or ``inflowrelation``
    source. The MASSFLOW path has always emitted them; the PI / IPR
    path used to omit them. Regression guard for that defect.
    """

    @staticmethod
    def _pi_network(feed_label: str | None) -> MultiBranchNetwork:
        return MultiBranchNetwork(
            name="well",
            branches=(Branch(name="well", pipes=(PipeSegment(
                name="p", length_m=1000.0, inner_diameter_m=0.2,
                wall_thickness_m=0.012, roughness_m=4.5e-5,
                inclination_deg=0.0, u_value_W_m2K=5.0,
                ambient_temperature_C=4.0,
            ),)),),
            nodes=(
                Node(name="src", kind="closed"),
                Node(name="sink", kind="pressure", pressure_pa=5e6,
                     temperature_C=20.0, gas_mass_fraction=1.0),
            ),
            connections=(
                Connection(node="src",  endpoints=(EndpointRef(branch="well", terminal="inlet"),)),
                Connection(node="sink", endpoints=(EndpointRef(branch="well", terminal="outlet"),)),
            ),
            sources=(
                SourceState(
                    name="prod", kind=SourceKind.PRESSUREDRIVEN,
                    location=ResolvedSourceLocation(
                        branch_name="well", pipe_index=1, section=1,
                    ),
                    temperature_C=80.0, gas_mass_fraction=0.4,
                    reservoir_pressure_pa=2.5e7,
                    productivity_index_kg_s_per_pa=5.0e-6,
                    feed_label=feed_label,
                ),
            ),
        )

    @staticmethod
    def _ipr_network(feed_label: str | None) -> MultiBranchNetwork:
        return MultiBranchNetwork(
            name="well",
            branches=(Branch(name="well", pipes=(PipeSegment(
                name="p", length_m=1000.0, inner_diameter_m=0.2,
                wall_thickness_m=0.012, roughness_m=4.5e-5,
                inclination_deg=0.0, u_value_W_m2K=5.0,
                ambient_temperature_C=4.0,
            ),)),),
            nodes=(
                Node(name="src", kind="closed"),
                Node(name="sink", kind="pressure", pressure_pa=5e6,
                     temperature_C=20.0, gas_mass_fraction=1.0),
            ),
            connections=(
                Connection(node="src",  endpoints=(EndpointRef(branch="well", terminal="inlet"),)),
                Connection(node="sink", endpoints=(EndpointRef(branch="well", terminal="outlet"),)),
            ),
            sources=(
                SourceState(
                    name="prod", kind=SourceKind.INFLOWRELATION,
                    location=ResolvedSourceLocation(
                        branch_name="well", pipe_index=1, section=1,
                    ),
                    temperature_C=80.0, gas_mass_fraction=0.4,
                    pressure_pa_table=(1.0e7, 2.0e7, 2.5e7),
                    mass_flow_kg_s_table=(8.0, 4.0, 0.5),
                    feed_label=feed_label,
                ),
            ),
        )

    def test_pressuredriven_blackoil_appends_primary_feedname(self) -> None:
        bo = medium_blackoil(label="Reservoir")
        net = self._pi_network(feed_label=None)
        text = render_multibranch_genkey(net, bo)
        assert (
            'RESERVOIRCONTACT LABEL="RC_PROD", '
            'PRODIPR="IPR_PROD", INJIPR="IPR_PROD", '
            'POSITION="POS_PROD", '
            "PRESSURE=25000000.0 Pa, TEMPERATURE=80.0 C, "
            'FEEDNAME="Reservoir", FEEDVOLFRACTION=1 -'
        ) in text

    def test_inflowrelation_blackoil_appends_primary_feedname(self) -> None:
        bo = medium_blackoil(label="Reservoir")
        net = self._ipr_network(feed_label=None)
        text = render_multibranch_genkey(net, bo)
        assert 'FEEDNAME="Reservoir", FEEDVOLFRACTION=1 -' in text
        assert 'RESERVOIRCONTACT LABEL="RC_PROD"' in text

    def test_pressuredriven_blackoil_honours_extra_feed_label(self) -> None:
        primary = medium_blackoil(label="Reservoir")
        secondary = medium_blackoil(label="Secondary", gor_Sm3_Sm3=80.0)
        net = self._pi_network(feed_label="Secondary")
        text = render_multibranch_genkey(
            net, primary,
            options=MultiBranchRenderOptions(
                case_name="multi-feed-pi", extra_fluids=(secondary,),
            ),
        )
        rc_line = next(
            ln for ln in text.splitlines() if "RESERVOIRCONTACT" in ln
        )
        assert 'FEEDNAME="Secondary"' in rc_line
        assert "FEEDVOLFRACTION=1 -" in rc_line

    def test_pressuredriven_unknown_feed_label_raises(self) -> None:
        bo = medium_blackoil(label="Reservoir")
        net = self._pi_network(feed_label="Missing")
        with pytest.raises(ValueError, match="feed_label='Missing'"):
            render_multibranch_genkey(net, bo)

    def test_tab_pressuredriven_does_not_emit_feedname(
        self, mini_fluid: TabFluid,
    ) -> None:
        # Regression guard: .tab cases must keep the legacy RESERVOIRCONTACT
        # shape (no FEEDNAME / FEEDVOLFRACTION).
        net = self._pi_network(feed_label=None)
        text = render_multibranch_genkey(net, mini_fluid)
        rc_line = next(
            ln for ln in text.splitlines() if "RESERVOIRCONTACT" in ln
        )
        assert "FEEDNAME" not in rc_line
        assert "FEEDVOLFRACTION" not in rc_line
        assert rc_line.rstrip().endswith("TEMPERATURE=80.0 C")


class TestTabFluidUnchanged:
    """The .tab path must keep the legacy keyword shape verbatim."""

    def test_tab_options_line_unchanged(self, mini_fluid: TabFluid) -> None:
        net = _network_with_blackoil_label("ignored")  # geometry only
        text = render_multibranch_genkey(net, mini_fluid)
        assert "OPTIONS FLOWMODEL=OLGAHD, STEADYSTATE=ON" in text
        assert "COMPOSITIONAL=BLACKOIL" not in text
        assert f"FILES PVTFILE=./{mini_fluid.pvt_table_path.name}" in text

    def test_tab_source_keeps_massflow(self, mini_fluid: TabFluid) -> None:
        net = _network_with_blackoil_label("ignored")
        text = render_multibranch_genkey(net, mini_fluid)
        assert "MASSFLOW=(5.0) kg/s" in text
        assert "GASFRACTION=(0.5) -" in text
        assert "FEEDNAME=" not in text


# ---------------------------------------------------------------------------
# Case builder skips PVT copy for blackoil
# ---------------------------------------------------------------------------


class TestCaseBuilderPvtCopy:
    def test_blackoil_does_not_copy_tab(self, tmp_path: Path) -> None:
        bo = medium_blackoil()
        net = _network_with_blackoil_label(bo.label)
        case = SteadyCase(name="bo", network=net, fluid=bo)
        gen = GenkeyCaseBuilder().write_steady(case, workdir=tmp_path)
        assert gen.pvt_path is None
        assert not list(tmp_path.glob("*.tab"))
        assert (tmp_path / "bo.genkey").is_file()

    def test_tab_still_copies_tab(
        self, tmp_path: Path, mini_fluid: TabFluid
    ) -> None:
        net = _network_with_blackoil_label("ignored")
        case = SteadyCase(name="tab", network=net, fluid=mini_fluid)
        gen = GenkeyCaseBuilder().write_steady(case, workdir=tmp_path)
        assert gen.pvt_path is not None
        assert gen.pvt_path.is_file()
        assert gen.pvt_path.name == mini_fluid.pvt_table_path.name


# ---------------------------------------------------------------------------
# Example case round-trip
# ---------------------------------------------------------------------------


def test_example_blackoil_quick_validates() -> None:
    """The shipped example must validate with the discriminated union."""
    p = Path(__file__).resolve().parents[1] / "examples" / "BlackOilQuick" / "case.json"
    spec = CaseSpec.model_validate(json.loads(p.read_text()))
    assert spec.fluid is not None
    assert spec.fluid.kind == "blackoil"
    assert spec.fluid.label == "MediumBlackoil"
    assert spec.fluid_path is None
