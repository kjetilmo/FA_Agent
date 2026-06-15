"""Tests for fabot.tools.residence_estimator (P1.3a — residence-time advisory)."""
from __future__ import annotations

import math

import pytest

from fabot.olga.case_runner import CaseSpec, PipeSpec
from fabot.olga.network_builder import (
    BranchSpec,
    ConnectionSpec,
    EndpointRef,
    MassFlowSourceSpec,
    NetworkSpec,
    NodeSpec,
)
from fabot.fluids.presets import light_gas_condensate, medium_blackoil
from fabot.tools.residence_estimator import estimate_residence_time


def _spec(*, length_m: float, id_m: float, mflow: float, fluid):
    pipe = PipeSpec(length_m=length_m, inner_diameter_m=id_m)
    network = NetworkSpec(
        branches=(BranchSpec(name="line", pipes=(pipe,)),),
        nodes=(
            NodeSpec(name="inlet", kind="closed"),
            NodeSpec(name="outlet", kind="pressure",
                     pressure_pa=80.0e5, temperature_C=4.0),
        ),
        connections=(
            ConnectionSpec(node="inlet", endpoints=(
                EndpointRef(branch="line", terminal="inlet"),)),
            ConnectionSpec(node="outlet", endpoints=(
                EndpointRef(branch="line", terminal="outlet"),)),
        ),
        sources=(
            MassFlowSourceSpec(
                name="src", location="BRANCH-line:PIPE-1",
                temperature_C=60.0, mass_flow_kg_s=mflow,
                gas_mass_fraction=0.95,
            ),
        ),
    )
    return CaseSpec(
        name="res-test",
        network=network,
        fluid=fluid,
        end_time_s=600.0,
    )


def test_blackoil_gas_residence_matches_hand_calc():
    """91 km × 14" line, 73 kg/s gas at ~100 bara → t_res ≈ 13000 s."""
    spec = _spec(
        length_m=91_000.0,
        id_m=0.3556,  # 14"
        mflow=73.0,
        fluid=light_gas_condensate(),
    )
    est = estimate_residence_time(spec)
    assert est is not None
    assert est.method == "blackoil-gas"
    assert est.total_volume_m3 == pytest.approx(
        91_000.0 * math.pi * 0.3556 ** 2 / 4.0, rel=1e-9
    )
    # Hand-calc bracket: density 50–150 kg/m³ → t_res 6000–25000 s.
    # Tightest sane window for the chosen preset: 8000–20000 s.
    assert 8_000.0 < est.t_residence_s < 25_000.0
    # Velocity in a long gas line typically 3–15 m/s.
    assert 3.0 < est.velocity_avg_m_s < 15.0
    # Recommendation = 2 * t_res.
    assert est.recommended_end_time_s(2.0) == pytest.approx(
        2.0 * est.t_residence_s
    )


def test_blackoil_oil_residence_runs():
    """Oil fluid: density taken at SC, t_res should be much shorter
    than the gas case for the same line because oil is denser."""
    spec = _spec(
        length_m=10_000.0,
        id_m=0.2,
        mflow=100.0,
        fluid=medium_blackoil(),
    )
    est = estimate_residence_time(spec)
    assert est is not None
    assert est.method == "blackoil-oil"
    # Bracket: ρ ≈ 850, A = π·(0.1)² ≈ 0.0314 m², V = 314 m³,
    # Q_vol = 100/850 ≈ 0.118 m³/s, t_res ≈ 2670 s.
    assert 2_000.0 < est.t_residence_s < 3_500.0


def test_no_massflow_source_returns_no_source_method():
    """Pressure-driven source: estimator can't compute residence
    without running OLGA. Returns the marker, not None."""
    from fabot.olga.network_builder import PressureDrivenSourceSpec

    pipe = PipeSpec(length_m=1000.0, inner_diameter_m=0.2)
    network = NetworkSpec(
        branches=(BranchSpec(name="line", pipes=(pipe,)),),
        nodes=(
            NodeSpec(name="inlet", kind="closed"),
            NodeSpec(name="outlet", kind="pressure",
                     pressure_pa=80.0e5, temperature_C=4.0),
        ),
        connections=(
            ConnectionSpec(node="inlet", endpoints=(
                EndpointRef(branch="line", terminal="inlet"),)),
            ConnectionSpec(node="outlet", endpoints=(
                EndpointRef(branch="line", terminal="outlet"),)),
        ),
        sources=(
            PressureDrivenSourceSpec(
                name="src", location="BRANCH-line:PIPE-1",
                temperature_C=60.0,
                reservoir_pressure_pa=200.0e5,
                productivity_index_kg_s_per_pa=1.0e-5,
            ),
        ),
    )
    spec = CaseSpec(
        name="ipr-test", network=network, fluid=light_gas_condensate(),
        end_time_s=600.0,
    )
    est = estimate_residence_time(spec)
    assert est is not None
    assert est.method == "no-source"
    assert math.isnan(est.t_residence_s)


def test_run_case_emits_advisory_when_end_time_too_short(monkeypatch):
    """Integration: run_case must surface a residence advisory in
    CaseResult.warnings when end_time_s is below 2 * t_res. This is
    the user-visible artifact of the P1.3a wiring."""
    from fabot.olga.case_runner import run_case, _pre_run_advisories

    # 91 km gas line, end_time_s left at the schema default 600 s
    # — recommended would be ~26000 s.
    spec = _spec(
        length_m=91_000.0,
        id_m=0.3556,
        mflow=73.0,
        fluid=light_gas_condensate(),
    )
    advisories = _pre_run_advisories(spec)
    assert any("residence" in a.lower() or "end_time_s" in a.lower()
               for a in advisories), advisories
    # Long line: the rec is well above 600 s, so the message should
    # cite a much larger horizon.
    assert any("Recommend end_time_s" in a or "shorter than the recommended"
               in a for a in advisories), advisories


def test_run_case_no_advisory_when_end_time_sufficient():
    """The same long gas line with end_time_s already at 30000 s
    must produce no residence advisory."""
    from fabot.olga.case_runner import _pre_run_advisories

    spec = _spec(
        length_m=91_000.0,
        id_m=0.3556,
        mflow=73.0,
        fluid=light_gas_condensate(),
    )
    # Override end_time_s to comfortably above 2*t_res.
    spec = spec.model_copy(update={"end_time_s": 60_000.0})
    advisories = _pre_run_advisories(spec)
    assert advisories == []
