"""Tests for the agent-controlled numerics knobs.

Covers:

* :class:`fabot.olga.case_runner.IntegrationSpec` validation.
* :attr:`fabot.olga.case_runner.PipeSpec.section_length_m` validation.
* :meth:`fabot.olga.network_builder.BranchSpec.n_sections` honouring the
  per-pipe override.
* :func:`fabot.olga.genkey_emitter.render_multibranch_genkey`
  emitting the new fields into the INTEGRATION line and NSEGMENT.

The defaults must reproduce today's behaviour byte-for-byte so the
existing snapshot-style tests keep passing — the regression check is
implicit in :file:`tests/test_multibranch_emitter.py`.
"""

from __future__ import annotations

import pytest

from fabot.olga.case_runner import IntegrationSpec, PipeSpec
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
from fabot.olga.network_builder import BranchSpec
from fabot.olga.genkey_emitter import (
    MultiBranchRenderOptions,
    render_multibranch_genkey,
)


# ---------------------------------------------------------------------------
# IntegrationSpec
# ---------------------------------------------------------------------------


class TestIntegrationSpec:
    def test_defaults_preserve_legacy_values(self) -> None:
        spec = IntegrationSpec()
        assert spec.max_dt_s is None  # ⇒ runner auto-default
        assert spec.min_dt_s == 0.001
        assert spec.dt_start_s == 0.01

    def test_extra_forbid(self) -> None:
        with pytest.raises(ValueError, match="extra"):
            IntegrationSpec.model_validate(
                {"min_dt_s": 0.001, "dtmax_s": 1.0}  # typo
            )

    def test_rejects_non_positive(self) -> None:
        with pytest.raises(ValueError):
            IntegrationSpec(min_dt_s=0.0)
        with pytest.raises(ValueError):
            IntegrationSpec(max_dt_s=-1.0)
        with pytest.raises(ValueError):
            IntegrationSpec(dt_start_s=0.0)

    def test_dt_start_below_min_rejected(self) -> None:
        with pytest.raises(ValueError, match=r"dt_start_s.*min_dt_s"):
            IntegrationSpec(min_dt_s=0.1, dt_start_s=0.01)

    def test_dt_start_above_max_rejected(self) -> None:
        with pytest.raises(ValueError, match=r"dt_start_s.*max_dt_s"):
            IntegrationSpec(max_dt_s=0.5, dt_start_s=1.0)


# ---------------------------------------------------------------------------
# PipeSpec.section_length_m
# ---------------------------------------------------------------------------


class TestPipeSpecSectionLength:
    def test_default_is_none(self) -> None:
        p = PipeSpec(length_m=1000.0, inner_diameter_m=0.2)
        assert p.section_length_m is None

    def test_positive_override(self) -> None:
        p = PipeSpec(length_m=1000.0, inner_diameter_m=0.2, section_length_m=50.0)
        assert p.section_length_m == 50.0

    def test_rejects_non_positive(self) -> None:
        with pytest.raises(ValueError):
            PipeSpec(length_m=1000.0, inner_diameter_m=0.2, section_length_m=0.0)


# ---------------------------------------------------------------------------
# BranchSpec.n_sections honours the override
# ---------------------------------------------------------------------------


class TestBranchSpecNSections:
    def test_default_uses_100m_rule(self) -> None:
        br = BranchSpec(
            name="trunk",
            pipes=(PipeSpec(length_m=500.0, inner_diameter_m=0.2),),
        )
        # round(500/100) = 5
        assert br.n_sections(1) == 5

    def test_custom_section_length(self) -> None:
        br = BranchSpec(
            name="trunk",
            pipes=(
                PipeSpec(
                    length_m=500.0, inner_diameter_m=0.2, section_length_m=25.0
                ),
            ),
        )
        # round(500/25) = 20
        assert br.n_sections(1) == 20

    def test_short_pipe_minimum_one(self) -> None:
        br = BranchSpec(
            name="trunk",
            pipes=(
                PipeSpec(
                    length_m=10.0, inner_diameter_m=0.1, section_length_m=100.0
                ),
            ),
        )
        assert br.n_sections(1) == 1


# ---------------------------------------------------------------------------
# Emitter — INTEGRATION line and NSEGMENT
# ---------------------------------------------------------------------------


def _domain_pipe(
    name: str = "p",
    length_m: float = 1000.0,
    diameter_m: float = 0.2,
    section_length_m: float | None = None,
) -> PipeSegment:
    return PipeSegment(
        name=name,
        length_m=length_m,
        inner_diameter_m=diameter_m,
        wall_thickness_m=0.012,
        roughness_m=4.5e-5,
        inclination_deg=0.0,
        u_value_W_m2K=5.0,
        ambient_temperature_C=4.0,
        section_length_m=section_length_m,
    )


def _network(pipe: PipeSegment) -> MultiBranchNetwork:
    return MultiBranchNetwork(
        name="trunk",
        branches=(Branch(name="trunk", pipes=(pipe,)),),
        nodes=(
            Node(name="src", kind="closed"),
            Node(
                name="sink", kind="pressure", pressure_pa=5e6, temperature_C=20.0,
                gas_mass_fraction=1.0,
            ),
        ),
        connections=(
            Connection(
                node="src", endpoints=(EndpointRef(branch="trunk", terminal="inlet"),),
            ),
            Connection(
                node="sink", endpoints=(EndpointRef(branch="trunk", terminal="outlet"),),
            ),
        ),
        sources=(
            SourceState(
                name="well", kind=SourceKind.MASSFLOW,
                location=ResolvedSourceLocation(
                    branch_name="trunk", pipe_index=1, section=1,
                ),
                mass_flow_kg_s=10.0, temperature_C=60.0, gas_mass_fraction=0.5,
            ),
        ),
    )


class TestEmitterNumerics:
    def test_default_integration_line(self, mini_fluid: Fluid) -> None:
        text = render_multibranch_genkey(
            _network(_domain_pipe()), mini_fluid,
            options=MultiBranchRenderOptions(case_name="Default"),
        )
        # Defaults: legacy values, byte-for-byte with old emitter.
        assert (
            "INTEGRATION ENDTIME=600.0 s, MAXDT=5.0 s, "
            "MINDT=0.001 s, STARTTIME=0.0 s, DTSTART=0.01 s"
        ) in text

    def test_custom_dt_knobs_emit_through(self, mini_fluid: Fluid) -> None:
        text = render_multibranch_genkey(
            _network(_domain_pipe()), mini_fluid,
            options=MultiBranchRenderOptions(
                case_name="Tight",
                dt_max_s=0.5,
                dt_min_s=1e-5,
                dt_start_s=0.05,
            ),
        )
        assert "MAXDT=0.5 s" in text
        assert "MINDT=1e-05 s" in text
        assert "DTSTART=0.05 s" in text

    def test_default_nsegment_uses_100m_rule(self, mini_fluid: Fluid) -> None:
        # 1000 m / 100 = 10 sections
        text = render_multibranch_genkey(
            _network(_domain_pipe(length_m=1000.0)), mini_fluid,
        )
        assert "NSEGMENT=10," in text

    def test_section_length_override_changes_nsegment(
        self, mini_fluid: Fluid
    ) -> None:
        # 1000 m / 25 = 40 sections
        text = render_multibranch_genkey(
            _network(_domain_pipe(length_m=1000.0, section_length_m=25.0)),
            mini_fluid,
        )
        assert "NSEGMENT=40," in text

    def test_integration_line_under_restart(self, mini_fluid: Fluid) -> None:
        # When a restart file is present, STARTTIME is omitted (RESTOREALL
        # provides it) but MINDT/DTSTART must still flow from options.
        text = render_multibranch_genkey(
            _network(_domain_pipe()), mini_fluid,
            options=MultiBranchRenderOptions(
                case_name="Restart",
                restart_filename="parent.rsw",
                dt_min_s=2e-4,
                dt_start_s=0.5,
                dt_max_s=2.0,
            ),
        )
        assert (
            "INTEGRATION ENDTIME=600.0 s, MAXDT=2.0 s, "
            "MINDT=0.0002 s, DTSTART=0.5 s"
        ) in text
        assert "STARTTIME" not in text.split("INTEGRATION", 1)[1].split("\n", 1)[0]
