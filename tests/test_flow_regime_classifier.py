"""Tests for fabot.tools.flow_regime_classifier — superficial velocity and sweep primitives."""

from __future__ import annotations

import math

import numpy as np
import pytest

from fabot.tools import flow_regime_classifier as flow


def test_cross_section_area() -> None:
    A = flow.cross_section_m2(0.2)
    assert A == pytest.approx(math.pi * 0.04 / 4)


def test_superficial_velocities_default_densities() -> None:
    """At m=5 kg/s, D=0.12 m, GMF=0.5, default rho_l=700, rho_g=50:
    Usl = 2.5/(700·A); Usg = 2.5/(50·A); Um = sum."""
    sv = flow.superficial_velocities(5.0, 0.12)
    A = math.pi * 0.12 ** 2 / 4
    assert sv.Usl == pytest.approx(2.5 / (700 * A))
    assert sv.Usg == pytest.approx(2.5 / (50 * A))
    assert sv.Um == pytest.approx(sv.Usl + sv.Usg)


def test_superficial_velocities_custom_densities() -> None:
    """Single-phase liquid: GMF=0 → Usg=0, Usl=m/(rho·A)."""
    sv = flow.superficial_velocities(
        10.0, 0.20, gas_mass_fraction=0.0, rho_l=1000.0,
    )
    A = math.pi * 0.20 ** 2 / 4
    assert sv.Usg == 0.0
    assert sv.Usl == pytest.approx(10.0 / (1000.0 * A))


def test_superficial_velocities_vectorised() -> None:
    flows = np.array([1.0, 2.0, 4.0])
    Usl = flow.superficial_liquid_velocity(flows, 0.10)
    # Usl scales linearly with flow
    assert Usl[1] == pytest.approx(2 * Usl[0])
    assert Usl[2] == pytest.approx(4 * Usl[0])


def test_usg_min_sweep_matches_heuristics_pack_example() -> None:
    """Heuristics pack example: rho_l=700, rho_g=80, D=0.2 → Usg_min ≈ 4 m/s.

    Use the same rho_g override (80, not the module default) and check
    we land in the documented ballpark."""
    v = flow.usg_min_sweep(0.2, rho_l=700.0, rho_g=80.0)
    assert 3.5 < v < 4.5


def test_usg_min_sweep_scales_with_sqrt_diameter() -> None:
    """Doubling D should multiply Usg_min by sqrt(2)."""
    a = flow.usg_min_sweep(0.10)
    b = flow.usg_min_sweep(0.20)
    assert b / a == pytest.approx(math.sqrt(2))


def test_usg_min_rejects_zero_diameter() -> None:
    with pytest.raises(ValueError):
        flow.usg_min_sweep(0.0)


def test_gravity_fraction_basic() -> None:
    assert flow.gravity_fraction(1.0e6, 5.0e5) == pytest.approx(0.5)
    assert flow.gravity_fraction(1.0e6, -5.0e5) == pytest.approx(0.5)


def test_gravity_fraction_zero_total_yields_zero() -> None:
    """Zero total ΔP → return 0 (don't divide by zero)."""
    assert flow.gravity_fraction(0.0, 100.0) == 0.0


def test_classify_gravity_band() -> None:
    assert flow.classify_gravity_band(0.05) == "friction-dominated"
    assert flow.classify_gravity_band(0.4) == "mixed"
    assert flow.classify_gravity_band(0.75) == "gravity-dominated"
    assert flow.classify_gravity_band(0.95) == "hydrostatic-only"
    # boundaries land on the upper band
    assert flow.classify_gravity_band(0.2) == "mixed"
    assert flow.classify_gravity_band(0.6) == "gravity-dominated"
    assert flow.classify_gravity_band(0.9) == "hydrostatic-only"
