"""Single-phase / multiphase flow primitives shared by helper scripts.

Every per-study script that screens a sweep for the bathtub minimum,
or checks the liquid sweep velocity on a gas line, has been
re-defining the same handful of constants and formulas with copy-pasted
``RHO_L=700``, ``RHO_G=50``, ``G=9.81``. This module is the single
source of truth.

Defaults match the heuristics pack ("Bulk fluid properties for
``estimate_pressure_drop``"):

- Multiphase mixture, GMF ≈ 0.5: ``rho_l=700``, ``rho_g=50``.
- Liquid phase: water-equivalent ``rho_l=1010`` is *not* the default;
  use the explicit kwarg.

All formulas are vectorised so they work on plain floats or
:class:`numpy.ndarray` inputs.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import overload

import numpy as np

# Physical constants
G_M_S2: float = 9.81

# Heuristics-pack defaults for a multiphase mixture (GMF ≈ 0.5)
DEFAULT_RHO_L: float = 700.0
DEFAULT_RHO_G: float = 50.0


def cross_section_m2(diameter_m: float) -> float:
    """Pipe cross-sectional area, m²."""
    return math.pi * diameter_m ** 2 / 4.0


@overload
def superficial_gas_velocity(
    mass_flow_kg_s: float, diameter_m: float, *,
    gas_mass_fraction: float = ..., rho_g: float = ...,
) -> float: ...
@overload
def superficial_gas_velocity(
    mass_flow_kg_s: np.ndarray, diameter_m: float, *,
    gas_mass_fraction: float = ..., rho_g: float = ...,
) -> np.ndarray: ...
def superficial_gas_velocity(
    mass_flow_kg_s, diameter_m, *,
    gas_mass_fraction=0.5, rho_g=DEFAULT_RHO_G,
):
    """Usg = m_dot · GMF / (rho_g · A)  [m/s]."""
    A = cross_section_m2(diameter_m)
    return mass_flow_kg_s * gas_mass_fraction / (rho_g * A)


@overload
def superficial_liquid_velocity(
    mass_flow_kg_s: float, diameter_m: float, *,
    gas_mass_fraction: float = ..., rho_l: float = ...,
) -> float: ...
@overload
def superficial_liquid_velocity(
    mass_flow_kg_s: np.ndarray, diameter_m: float, *,
    gas_mass_fraction: float = ..., rho_l: float = ...,
) -> np.ndarray: ...
def superficial_liquid_velocity(
    mass_flow_kg_s, diameter_m, *,
    gas_mass_fraction=0.5, rho_l=DEFAULT_RHO_L,
):
    """Usl = m_dot · (1 - GMF) / (rho_l · A)  [m/s]."""
    A = cross_section_m2(diameter_m)
    return mass_flow_kg_s * (1.0 - gas_mass_fraction) / (rho_l * A)


@dataclass(frozen=True)
class SuperficialVelocities:
    """All three superficial-velocity quantities in one object."""

    Usl: float  # m/s, liquid
    Usg: float  # m/s, gas
    Um: float   # m/s, mixture (Usl + Usg)


def superficial_velocities(
    mass_flow_kg_s: float,
    diameter_m: float,
    *,
    gas_mass_fraction: float = 0.5,
    rho_l: float = DEFAULT_RHO_L,
    rho_g: float = DEFAULT_RHO_G,
) -> SuperficialVelocities:
    """Compute (Usl, Usg, Um) for one operating point.

    Densities default to the heuristics-pack multiphase mixture
    values; pass per-fluid values when the case is closer to a pure
    phase.
    """
    Usl = superficial_liquid_velocity(
        mass_flow_kg_s, diameter_m,
        gas_mass_fraction=gas_mass_fraction, rho_l=rho_l,
    )
    Usg = superficial_gas_velocity(
        mass_flow_kg_s, diameter_m,
        gas_mass_fraction=gas_mass_fraction, rho_g=rho_g,
    )
    return SuperficialVelocities(Usl=Usl, Usg=Usg, Um=Usl + Usg)


def usg_min_sweep(
    diameter_m: float,
    *,
    rho_l: float = DEFAULT_RHO_L,
    rho_g: float = DEFAULT_RHO_G,
) -> float:
    """Turner-style minimum gas superficial velocity to keep liquid swept.

    ``Usg_min ≈ √((rho_l - rho_g) · g · D / rho_g)``  [m/s].

    From the heuristics pack section "Liquid-sweep velocity": below
    this, gas/condensate lines pool liquid in low spots and at uphill
    segments. For oil-dominated lines the criterion is different — use
    a 1 m/s mixture-velocity check instead (see playbooks).
    """
    if diameter_m <= 0:
        raise ValueError("diameter_m must be > 0.")
    return math.sqrt((rho_l - rho_g) * G_M_S2 * diameter_m / rho_g)


def gravity_fraction(
    dp_total_pa: float, dp_hydrostatic_pa: float
) -> float:
    """f_grav = |dp_hydrostatic| / |dp_total|  [-].

    Matches the heuristics-pack sizing-band table:

    | f_grav | Regime |
    |---|---|
    | < 0.2 | friction-dominated |
    | 0.2 – 0.6 | mixed |
    | 0.6 – 0.9 | gravity-dominated |
    | > 0.9 | hydrostatic head only |

    Returns 0.0 when ``dp_total_pa`` is exactly zero (rather than
    raising) so the caller can treat a perfectly-balanced line as
    friction-dominated by default.
    """
    if dp_total_pa == 0:
        return 0.0
    return abs(dp_hydrostatic_pa) / abs(dp_total_pa)


def classify_gravity_band(f_grav: float) -> str:
    """Map ``f_grav`` to one of four heuristics-pack regime labels."""
    if f_grav < 0.2:
        return "friction-dominated"
    if f_grav < 0.6:
        return "mixed"
    if f_grav < 0.9:
        return "gravity-dominated"
    return "hydrostatic-only"


__all__ = [
    "G_M_S2",
    "DEFAULT_RHO_L",
    "DEFAULT_RHO_G",
    "SuperficialVelocities",
    "cross_section_m2",
    "superficial_gas_velocity",
    "superficial_liquid_velocity",
    "superficial_velocities",
    "usg_min_sweep",
    "gravity_fraction",
    "classify_gravity_band",
]
