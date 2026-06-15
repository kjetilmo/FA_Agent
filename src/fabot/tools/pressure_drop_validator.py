"""Single-phase Darcy–Weisbach pressure-drop estimator.

Pure-Python sanity bound used to validate OLGA results from
:func:`fabot.olga.case_runner.run_case`. No I/O, no OLGA, no PVT-table coupling — the
caller supplies a representative bulk density and viscosity.

Friction factor: Swamee–Jain for fully turbulent flow (Re >= 4000),
``64/Re`` for laminar (Re < 2300), linear blend in the transition band.

Hydrostatic head per segment: ``rho * g * L * sin(inclination_deg)``.

Limitations (documented in the MCP tool description):

* Single-phase, incompressible — total mass flow is taken straight from
  ``boundary.inlet_mass_flow_kg_s`` and density is held constant along
  the line.
* Fittings, bends, and acceleration losses are ignored.
* Intended only as a sanity bound — not a replacement for OLGA.
"""

from __future__ import annotations

import math

from pydantic import BaseModel, ConfigDict, Field

from fabot.olga.case_runner import CaseSpec

_G = 9.80665  # m/s^2
_RE_LAMINAR = 2300.0
_RE_TURBULENT = 4000.0


class SegmentEstimate(BaseModel):
    """Per-segment Darcy–Weisbach breakdown."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    pipe_index: int = Field(ge=1, description="1-based, matches PIPE-N in run_case.")
    length_m: float
    inner_diameter_m: float
    velocity_m_s: float
    reynolds: float
    friction_factor: float
    dp_friction_pa: float
    dp_hydrostatic_pa: float
    branch: str = ""
    """Branch name (empty string for legacy single-branch payloads)."""


class BranchEstimate(BaseModel):
    """Per-branch ΔP breakdown."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    branch: str
    dp_friction_pa: float
    dp_hydrostatic_pa: float
    dp_total_pa: float
    inlet_mass_flow_kg_s: float
    """Sum of MASSFLOW sources injected on this branch (signed)."""
    skipped_sources: tuple[str, ...] = ()
    """Source names skipped (PRESSUREDRIVEN / INFLOWRELATION — not modelled)."""
    per_segment: tuple[SegmentEstimate, ...] = ()


class PressureDropEstimate(BaseModel):
    """Network-level estimate plus per-segment and per-branch breakdown."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    dp_friction_pa: float
    dp_hydrostatic_pa: float
    dp_total_pa: float
    per_segment: tuple[SegmentEstimate, ...]
    per_branch: dict[str, BranchEstimate] = Field(default_factory=dict)
    assumptions: dict[str, float]


def _friction_factor(reynolds: float, relative_roughness: float) -> float:
    """Swamee–Jain with laminar branch and a linear transition blend."""
    if reynolds <= 0.0:
        # Zero flow ⇒ no friction; caller still gets hydrostatic head.
        return 0.0
    if reynolds < _RE_LAMINAR:
        return 64.0 / reynolds
    f_turb = _swamee_jain(reynolds, relative_roughness)
    if reynolds >= _RE_TURBULENT:
        return f_turb
    f_lam = 64.0 / _RE_LAMINAR
    w = (reynolds - _RE_LAMINAR) / (_RE_TURBULENT - _RE_LAMINAR)
    return (1.0 - w) * f_lam + w * f_turb


def _swamee_jain(reynolds: float, relative_roughness: float) -> float:
    arg = relative_roughness / 3.7 + 5.74 / (reynolds**0.9)
    return 0.25 / (math.log10(arg) ** 2)


def darcy_weisbach_estimate(
    spec: CaseSpec,
    mixture_density_kg_m3: float,
    mixture_viscosity_pa_s: float,
) -> PressureDropEstimate:
    """Estimate total pressure drop using Darcy–Weisbach.

    Parameters
    ----------
    spec
        Same :class:`~fabot.olga.case_runner.CaseSpec` payload sent to ``run_case``.
        Per-branch decomposition: each branch is integrated
        independently (no junction-pressure balance — see Phase 12 plan).
        On a multi-branch network the top-level ``dp_total_pa`` reports
        the **largest** branch ΔP (longest hop in pressure terms);
        ``per_branch`` carries the full breakdown.
    mixture_density_kg_m3
        Bulk mixture density [kg/m³]. Caller-chosen; must be > 0.
    mixture_viscosity_pa_s
        Bulk mixture dynamic viscosity [Pa·s]. Caller-chosen; must be > 0.

    Returns
    -------
    PressureDropEstimate
        Per-segment, per-branch and network-level friction and
        hydrostatic ΔP. PRESSUREDRIVEN / INFLOWRELATION sources are
        listed in ``per_branch[*].skipped_sources`` — the estimator
        cannot evaluate them without solving the inflow relation
        against an unknown local pressure.
    """
    if mixture_density_kg_m3 <= 0.0:
        raise ValueError(
            f"mixture_density_kg_m3 must be > 0 (got {mixture_density_kg_m3})."
        )
    if mixture_viscosity_pa_s <= 0.0:
        raise ValueError(
            f"mixture_viscosity_pa_s must be > 0 (got {mixture_viscosity_pa_s})."
        )

    from fabot.olga.network_builder import MassFlowSourceSpec

    rho = mixture_density_kg_m3
    mu = mixture_viscosity_pa_s

    # Group sources by branch using the location resolver.
    by_branch: dict[str, list] = {b.name: [] for b in spec.network.branches}
    skipped_by_branch: dict[str, list[str]] = {b.name: [] for b in spec.network.branches}
    for src in spec.network.sources:
        try:
            r = spec.network.resolve_location(src.location)
        except ValueError:
            continue
        if isinstance(src, MassFlowSourceSpec):
            by_branch.setdefault(r.branch, []).append((r.pipe_index, r.section, src))
        else:
            skipped_by_branch.setdefault(r.branch, []).append(src.name)

    per_branch: dict[str, BranchEstimate] = {}
    all_segments: list[SegmentEstimate] = []
    total_friction = 0.0
    total_hydrostatic = 0.0
    branch_totals: list[float] = []

    for branch in spec.network.branches:
        # Build cumulative running mass flow per pipe (sum of MASSFLOW
        # injections at or before that pipe), starting from 0 at the
        # closed inlet.
        injections = sorted(
            by_branch.get(branch.name, []),
            key=lambda t: (t[0], t[1]),
        )
        # Per-pipe running flow: include injections whose pipe_index <= i+1.
        b_friction = 0.0
        b_hyd = 0.0
        b_segments: list[SegmentEstimate] = []
        running = 0.0
        # Distribute injections by which pipe they happen on.
        per_pipe_injections: dict[int, float] = {}
        for pi, _sec, src in injections:
            per_pipe_injections[pi] = per_pipe_injections.get(pi, 0.0) + src.mass_flow_kg_s
        inlet_mass_flow = sum(s.mass_flow_kg_s for _, _, s in injections)
        for i, pipe in enumerate(branch.pipes, start=1):
            running += per_pipe_injections.get(i, 0.0)
            mass_flow = abs(running)
            d = pipe.inner_diameter_m
            if d <= 0.0:
                raise ValueError(
                    f"branch {branch.name!r} PIPE-{i} inner_diameter_m must be > 0 (got {d})."
                )
            area = math.pi * d * d / 4.0
            velocity = mass_flow / (rho * area) if mass_flow > 0 else 0.0
            reynolds = rho * velocity * d / mu if velocity > 0 else 0.0
            rel_rough = pipe.roughness_m / d
            f = _friction_factor(reynolds, rel_rough)
            dp_fric = f * (pipe.length_m / d) * 0.5 * rho * velocity * velocity
            dz = pipe.length_m * math.sin(math.radians(pipe.inclination_deg))
            dp_hyd = rho * _G * dz
            seg = SegmentEstimate(
                pipe_index=i,
                length_m=pipe.length_m,
                inner_diameter_m=d,
                velocity_m_s=velocity,
                reynolds=reynolds,
                friction_factor=f,
                dp_friction_pa=dp_fric,
                dp_hydrostatic_pa=dp_hyd,
                branch=branch.name,
            )
            b_segments.append(seg)
            b_friction += dp_fric
            b_hyd += dp_hyd
        per_branch[branch.name] = BranchEstimate(
            branch=branch.name,
            dp_friction_pa=b_friction,
            dp_hydrostatic_pa=b_hyd,
            dp_total_pa=b_friction + b_hyd,
            inlet_mass_flow_kg_s=inlet_mass_flow,
            skipped_sources=tuple(skipped_by_branch.get(branch.name, [])),
            per_segment=tuple(b_segments),
        )
        all_segments.extend(b_segments)
        total_friction += b_friction
        total_hydrostatic += b_hyd
        branch_totals.append(b_friction + b_hyd)

    # Network-level top-line: report the largest single-branch ΔP, since
    # branches do not share a pressure basis (no junction-pressure balance).
    if len(spec.network.branches) == 1:
        top_friction = total_friction
        top_hyd = total_hydrostatic
        top_total = total_friction + total_hydrostatic
    else:
        # Pick the branch with the largest |dp_total|.
        worst = max(
            per_branch.values(),
            key=lambda b: abs(b.dp_total_pa),
            default=None,
        )
        if worst is None:
            top_friction = top_hyd = top_total = 0.0
        else:
            top_friction = worst.dp_friction_pa
            top_hyd = worst.dp_hydrostatic_pa
            top_total = worst.dp_total_pa

    # Aggregate inlet flow for the assumptions block — sum of all
    # positive MASSFLOW sources (a coarse proxy on multi-branch).
    total_mass_flow = sum(
        s.mass_flow_kg_s for s in spec.network.sources
        if isinstance(s, MassFlowSourceSpec) and s.mass_flow_kg_s > 0
    )

    return PressureDropEstimate(
        dp_friction_pa=top_friction,
        dp_hydrostatic_pa=top_hyd,
        dp_total_pa=top_total,
        per_segment=tuple(all_segments),
        per_branch=per_branch,
        assumptions={
            "mixture_density_kg_m3": rho,
            "mixture_viscosity_pa_s": mu,
            "total_mass_flow_kg_s": total_mass_flow,
            "gravity_m_s2": _G,
        },
    )
