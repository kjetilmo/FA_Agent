"""Residence-time estimator for steady-state convergence horizon.

OLGA's ``STEADYSTATE=ON`` pre-solver leaves boundary artifacts that
must be washed out by dynamic integration before the result is a
true steady state. The relaxation timescale is the **fluid residence
time** in the line:

    t_res = V / Q_volumetric = Σ (L_i · A_i) / (ṁ / ρ_avg)

For long, passively-cooling lines (subsea tiebacks > 50 km, deep
risers, gas lines with end-to-end ΔP > 50 bar) the heuristic is to
set ``end_time_s ≥ 2 · t_res``. Anything shorter risks publishing
KPIs drawn off a transient still propagating through the line — see
the "End-time horizon vs fluid residence time" section in
``.github/instructions/fa-heuristics.instructions.md`` and the
fixed-defect log in
``.github/instructions/fa-internals.instructions.md``.

This module computes ``t_res`` from a :class:`fabot.olga.case_runner.CaseSpec`
without running OLGA. Density is estimated from:

* For :class:`fabot.domain.fluid.BlackOilFluid`: ideal-gas / dead-oil
  approximation at the average line P/T (boundary mean), with Z=0.85
  for gas regimes.
* For :class:`fabot.domain.fluid.TabFluid`: a coarse fall-back using
  the standard-condition densities recorded on the spec (when
  available) — the full ``.tab`` is not parsed here.

The estimate is intentionally coarse (factor-of-2 ok). Its purpose
is to bracket the right end_time_s, not predict it precisely.

Risers and very-different-cross-section sections are integrated
uniformly via ``Σ (L_i · A_i)`` — the heuristic assumes mass-flow-
driven transit, not buoyancy-driven oscillation in a riser.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from fabot.domain.fluid import BlackOilFluid, TabFluid

# Reasonable default. The +17 °C tail in the Gro / IRPA study was at
# 1 residence time; clean asymptote at 2; bit-converged at 3-4.
DEFAULT_END_TIME_MULTIPLIER = 2.0


@dataclass(frozen=True)
class ResidenceEstimate:
    """Result of :func:`estimate_residence_time`."""

    t_residence_s: float
    """Estimated residence time of the line [s]."""

    rho_avg_kg_m3: float
    """Average bulk density used in the estimate [kg/m³]."""

    velocity_avg_m_s: float
    """Implied bulk velocity at the average cross-section [m/s]."""

    total_volume_m3: float
    """Σ (L_i · A_i), the line's pipe volume [m³]."""

    total_mass_flow_kg_s: float
    """Sum of MASSFLOW source rates feeding the line [kg/s]."""

    method: str
    """Tag for how density was estimated ("blackoil-gas",
    "blackoil-oil", "tab-fallback", "no-source", "no-density")."""

    note: str
    """Human-readable summary, suitable for inclusion in a CaseResult
    warning or report."""

    def recommended_end_time_s(
        self, multiplier: float = DEFAULT_END_TIME_MULTIPLIER
    ) -> float:
        return max(600.0, multiplier * self.t_residence_s)


def estimate_residence_time(spec) -> ResidenceEstimate | None:
    """Compute the fluid residence time for a steady ``CaseSpec``.

    Returns ``None`` if the spec is too sparse to estimate (no
    MASSFLOW source, no density data). Never raises.

    The function deliberately accepts ``CaseSpec`` as ``Any`` — it is
    called from inside ``fabot.olga.case_runner`` and importing ``CaseSpec`` here
    would cause a circular import.
    """
    pipes = []
    for branch in spec.network.branches:
        pipes.extend(branch.pipes)
    if not pipes:
        return None

    total_volume = sum(
        p.length_m * math.pi * (p.inner_diameter_m / 2.0) ** 2 for p in pipes
    )
    a_avg = sum(
        math.pi * (p.inner_diameter_m / 2.0) ** 2 for p in pipes
    ) / len(pipes)

    # Sum mass flow over MASSFLOW sources (positive only).
    mflow_total = 0.0
    for src in spec.network.sources:
        # Only MASSFLOW carries a static rate; PRESSUREDRIVEN and
        # INFLOWRELATION rates depend on local P. Skip them — the
        # estimate would need a spike OLGA run we want to avoid.
        if getattr(src, "kind", None) == "massflow":
            mflow_total += max(0.0, getattr(src, "mass_flow_kg_s", 0.0))
    if mflow_total <= 0.0:
        return ResidenceEstimate(
            t_residence_s=float("nan"),
            rho_avg_kg_m3=float("nan"),
            velocity_avg_m_s=float("nan"),
            total_volume_m3=total_volume,
            total_mass_flow_kg_s=0.0,
            method="no-source",
            note=(
                "No MASSFLOW source with positive rate found; cannot "
                "estimate residence time. (PRESSUREDRIVEN / INFLOW sources "
                "compute their own rate inside OLGA.)"
            ),
        )

    # Average boundary P / T from pressure nodes (back-pressure side
    # is typically the cold/low-P end; inlet T is on the source).
    p_avg, t_avg_C = _avg_boundary_p_t(spec)

    rho_avg, method = _density_estimate(
        spec.fluid, p_avg, t_avg_C
    )
    if rho_avg is None or rho_avg <= 0.0:
        return ResidenceEstimate(
            t_residence_s=float("nan"),
            rho_avg_kg_m3=float("nan"),
            velocity_avg_m_s=float("nan"),
            total_volume_m3=total_volume,
            total_mass_flow_kg_s=mflow_total,
            method=method,
            note=(
                "Could not estimate fluid density from the spec "
                f"(method={method}); residence time unavailable. "
                "Provide BlackOilFluid SGs, or set TabFluid "
                "std_*_density_kg_m3 fields."
            ),
        )

    v_avg = mflow_total / (rho_avg * a_avg)
    t_res = total_volume / (mflow_total / rho_avg)  # = V / Q_vol

    return ResidenceEstimate(
        t_residence_s=t_res,
        rho_avg_kg_m3=rho_avg,
        velocity_avg_m_s=v_avg,
        total_volume_m3=total_volume,
        total_mass_flow_kg_s=mflow_total,
        method=method,
        note=(
            f"t_res={t_res:.0f} s ({t_res / 60:.1f} min) at "
            f"ṁ={mflow_total:.2f} kg/s, ρ={rho_avg:.1f} kg/m³, "
            f"v_avg={v_avg:.2f} m/s, V={total_volume:.1f} m³ "
            f"(method={method}). Recommend end_time_s ≥ "
            f"{2 * t_res:.0f} s."
        ),
    )


# ---------------------------------------------------------------------------
# Internals
# ---------------------------------------------------------------------------

def _avg_boundary_p_t(spec) -> tuple[float, float]:
    """Crude P, T averages from the spec's pressure nodes + sources.

    P: mean of pressure-node ``pressure_pa``. T: mean of (pressure-node
    ``temperature_C``, source ``temperature_C``). Falls back to
    100 bara / 30 °C when the spec is too sparse.
    """
    p_vals: list[float] = []
    t_vals: list[float] = []
    for node in spec.network.nodes:
        if getattr(node, "kind", None) == "pressure":
            if node.pressure_pa is not None:
                p_vals.append(node.pressure_pa)
            if node.temperature_C is not None:
                t_vals.append(node.temperature_C)
    for src in spec.network.sources:
        t_C = getattr(src, "temperature_C", None)
        if t_C is not None:
            t_vals.append(t_C)
    p_avg = sum(p_vals) / len(p_vals) if p_vals else 100.0e5
    t_avg = sum(t_vals) / len(t_vals) if t_vals else 30.0
    return p_avg, t_avg


# Universal-gas constant and air molar mass (for gas density).
_R_J_MOL_K = 8.314
_M_AIR_KG_MOL = 28.97e-3


def _density_estimate(
    fluid, p_avg_pa: float, t_avg_C: float
) -> tuple[float | None, str]:
    """Return (rho_kg_m3, method-tag) for a representative density.

    Branches on fluid type. Crude — meant to bracket residence time
    to factor of 2, not predict it.
    """
    if isinstance(fluid, BlackOilFluid):
        t_K = t_avg_C + 273.15
        if fluid.regime == "gas_condensate":
            # Real-gas density at avg line P/T. Z=0.85 typical for
            # natural-gas blackoil at line conditions; accurate to
            # ~10% over 50–250 bara.
            M = fluid.gas_specific_gravity * _M_AIR_KG_MOL
            Z = 0.85
            rho = p_avg_pa * M / (Z * _R_J_MOL_K * t_K)
            return rho, "blackoil-gas"
        # Oil regime: use oil SG at SC as a coarse proxy. A real
        # estimate would need a Bo correlation; for sizing this is
        # within factor 1.3.
        rho = fluid.rho_oil_sc_kg_m3
        return rho, "blackoil-oil"
    if isinstance(fluid, TabFluid):
        # Fall back to recorded standard-condition values when present.
        # Without parsing the .tab there's no better number available.
        if fluid.std_oil_density_kg_m3 is not None:
            return fluid.std_oil_density_kg_m3, "tab-oil-sc"
        if fluid.std_gas_density_kg_m3 is not None:
            # Crude: scale gas SC density to line P (ideal-gas-ish).
            rho_sc = fluid.std_gas_density_kg_m3
            return rho_sc * (p_avg_pa / 1.013e5), "tab-gas-sc-scaled"
        return None, "tab-no-density"
    return None, "no-density"


__all__ = [
    "DEFAULT_END_TIME_MULTIPLIER",
    "ResidenceEstimate",
    "estimate_residence_time",
]
