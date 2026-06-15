"""Production-profile ingestion, critical-case screening, and run-all.

A *production profile* is a list of named operating points covering a
field's life (plateau / midlife / latelife, quarterly forecasts,
etc.). Each point is pre-commingled to a single inlet — the schema
maps one-to-one onto :class:`fabot.olga.case_runner.BoundaryConditions`. Multiple
SOURCE blocks at different network locations are explicitly out of
scope for v1.

Three operations:

1. :class:`ProductionProfile.from_json` ingests a profile file (the
   shape used by ``examples/Tieback20km/production_profile.json`` is
   fully supported — top-level ``constants`` are flattened into each
   point as defaults, ``_comment`` keys are stripped).
2. :func:`identify_critical` screens a profile (no OLGA) and returns
   a deduplicated shortlist with per-point reasons. Three orthogonal
   screens combine: envelope corners (min/max of flow / GMF / water
   cut), heuristic flags (low ``Usg`` vs sweep velocity, low ``Um``,
   estimator ΔP/km outside the plausibility band), and user tags
   (``critical=True`` on any point).
3. :func:`run_profile` materialises one :class:`CaseSpec` per
   selected point, runs each through the supplied
   :class:`OlgaAdapter`, and returns a :class:`ProfileResult` with
   per-point KPIs and aggregate stats. Hard-capped at 30 cases
   without ``confirm=True``.

The CLI / MCP layer wraps these with a default screen cap of K=20
(see ``fabot.cli`` and ``fabot.mcp.server``).
"""

from __future__ import annotations

import copy
import json
import math
import statistics
from dataclasses import dataclass, field
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Iterable, Sequence

from pydantic import BaseModel, ConfigDict, Field, model_validator

from fabot.olga.case_runner import CaseResult, CaseSpec, run_case
from fabot.olga.adapter import OlgaAdapter
from fabot.tools import flow_regime_classifier as flow_mod
from fabot.tools import kpi_calculator as kpi_mod
from fabot.tools.pressure_drop_validator import darcy_weisbach_estimate

# Hard cap used by run_profile. The CLI/MCP layer applies an additional
# K=20 screen cap before reaching here so the agent gets safe defaults.
RUN_PROFILE_HARD_CAP: int = 30
DEFAULT_SCREEN_TOP_K: int = 20

#: Boundary fields that may appear on a ProfilePoint **or** be inherited
#: from a top-level ``constants`` block during ingestion.
_BOUNDARY_FIELDS: tuple[str, ...] = (
    "inlet_mass_flow_kg_s",
    "inlet_temperature_C",
    "inlet_gas_mass_fraction",
    "outlet_pressure_pa",
)

#: Plausibility bands for ΔP/km (kPa/km), mapped from the heuristics
#: pack section "Plausible pressure-drop bands". Used by the heuristic
#: screen — values *outside* the band fire a flag (the band is a
#: typicality range, not an acceptance limit, so it is informational).
_DP_PER_KM_BANDS_KPA: dict[str, tuple[float, float]] = {
    "single_phase_oil": (5.0, 90.0),
    "single_phase_gas": (1.0, 30.0),
    "multiphase_oil_dom": (20.0, 300.0),
    "multiphase_gas_dom": (5.0, 150.0),
}


# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------


class ProfilePoint(BaseModel):
    """One operating point in a production profile.

    The four boundary fields (``inlet_mass_flow_kg_s``,
    ``inlet_temperature_C``, ``inlet_gas_mass_fraction``,
    ``outlet_pressure_pa``) are required for case materialisation.
    Everything else is reporting metadata that the screen / report
    may use but ``run_case`` ignores.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)

    # Boundary state — populated after constants are flattened in.
    # Required for the **single-source / single-pressure-node** shorthand
    # (most profiles); for multi-source / multi-outlet networks the
    # caller may instead populate ``sources`` / ``outlet_pressures``.
    inlet_mass_flow_kg_s: float | None = Field(default=None, gt=0)
    inlet_temperature_C: float | None = None
    inlet_gas_mass_fraction: float | None = Field(default=None, ge=0, le=1)
    outlet_pressure_pa: float | None = Field(default=None, gt=0)

    # Multi-source / multi-outlet overrides (Phase 12.6). When these are
    # set they take precedence over the flat ``inlet_*`` shorthand.
    sources: dict[str, dict[str, Any]] | None = Field(
        default=None,
        description="Per-source overrides keyed on source name. Values"
        " are subsets of source-spec fields (mass_flow_kg_s,"
        " temperature_C, gas_mass_fraction, reservoir_pressure_pa, …).",
    )
    outlet_pressures: dict[str, float] | None = Field(
        default=None,
        description="Per-PRESSURE-node outlet-pressure overrides keyed"
        " on node name. Values are pressures in Pa (must be > 0).",
    )

    # Screening / reporting metadata
    critical: bool = False
    time_label: float | None = Field(
        default=None,
        description="Numeric time index (years, days, …) for plotting; "
        "auto-detected as the x-axis when present on every point.",
    )
    water_cut: float | None = Field(default=None, ge=0, le=1)

    # Informational rate breakdown — echoed into reports, not used by
    # the case builder. Names match the existing
    # examples/Tieback20km/production_profile.json fields.
    oil_bbl_d: float | None = Field(default=None, ge=0)
    water_bbl_d: float | None = Field(default=None, ge=0)
    q_oil_kg_s: float | None = Field(default=None, ge=0)
    q_water_kg_s: float | None = Field(default=None, ge=0)
    q_gas_kg_s: float | None = Field(default=None, ge=0)
    notes: str | None = None

    def to_boundary(self) -> dict[str, float]:
        """Return the four-field BoundaryConditions dict for case build.

        Raises ``ValueError`` when any of the four flat fields is
        unset (the profile is in pure override-only mode and there is
        no single-source shorthand to map onto).
        """
        out: dict[str, float] = {}
        for f in _BOUNDARY_FIELDS:
            v = getattr(self, f)
            if v is None:
                raise ValueError(
                    f"profile point {self.name!r}: field {f!r} is unset; "
                    "override-only profiles cannot be reduced to a flat "
                    "BoundaryConditions block."
                )
            out[f] = v
        return out


class ProductionProfile(BaseModel):
    """A named list of operating points.

    Use :meth:`from_json` to load from disk — that classmethod handles
    the top-level ``constants`` flattening and ``_comment`` stripping
    that the v1 schema needs.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(default="profile", min_length=1)
    points: tuple[ProfilePoint, ...] = Field(min_length=1)
    notes: str | None = None
    constants: dict[str, Any] | None = Field(
        default=None,
        description="Echoed informational block (the merged values "
        "already live on each point).",
    )

    @model_validator(mode="after")
    def _unique_names(self) -> "ProductionProfile":
        names = [p.name for p in self.points]
        if len(set(names)) != len(names):
            raise ValueError(
                "ProductionProfile.points must have unique names; "
                f"got duplicates in {names!r}."
            )
        return self

    @classmethod
    def from_json(cls, path: Path | str) -> "ProductionProfile":
        """Load + validate a profile JSON file.

        Pre-processing applied before validation:

        1. Top-level ``_comment`` (and any other ``_*`` keys at the
           root) are dropped.
        2. ``constants`` (a free-form dict) is merged into every point
           as defaults — only keys that are valid :class:`ProfilePoint`
           fields are forwarded; the rest are kept on the
           :class:`ProductionProfile.constants` field for echoing.
        3. Each point also has its own ``_*`` keys dropped.
        """
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("Profile JSON must be an object at the top level.")
        return cls.model_validate(_normalise_profile_dict(raw))


def _normalise_profile_dict(raw: dict[str, Any]) -> dict[str, Any]:
    """Strip ``_*`` keys and flatten ``constants`` into each point."""
    cleaned = {k: v for k, v in raw.items() if not k.startswith("_")}
    constants = cleaned.get("constants") or {}
    valid_keys = set(ProfilePoint.model_fields.keys())
    inheritable = {k: v for k, v in constants.items() if k in valid_keys}

    points_in = cleaned.get("points") or []
    points_out: list[dict[str, Any]] = []
    for p in points_in:
        if not isinstance(p, dict):
            raise ValueError("Each profile point must be a JSON object.")
        clean = {k: v for k, v in p.items() if not k.startswith("_")}
        # Constants are *defaults* — explicit point fields win.
        merged = {**inheritable, **clean}
        points_out.append(merged)
    cleaned["points"] = points_out
    return cleaned


# ---------------------------------------------------------------------------
# Case materialisation
# ---------------------------------------------------------------------------


def materialise_case(
    point: ProfilePoint, base_case: dict[str, Any] | CaseSpec
) -> dict[str, Any]:
    """Clone ``base_case`` and override its sources / outlets from ``point``.

    Two override modes:

    * **Single-source shorthand** (back-compat): when ``point.sources``
      and ``point.outlet_pressures`` are both ``None`` the runner
      requires exactly one MASSFLOW source and one PRESSURE node on
      the base case, and the four flat ``inlet_*`` / ``outlet_*``
      fields are applied to them.

    * **Per-source / per-node override**: when ``point.sources`` is set,
      each entry's value dict (a subset of source-spec fields) is
      merged into the named source. Likewise ``point.outlet_pressures``
      maps PRESSURE-node names to their new pressure. Sources / nodes
      not mentioned in the dicts are left untouched. Mixed-mode (one
      override dict set, the other ``None``) is allowed: the unset
      side falls through to the flat-field shorthand if the flat
      fields are present, or is skipped otherwise.

    Returns a validated :class:`CaseSpec` dict. ``base_case`` is not
    mutated.
    """
    if isinstance(base_case, CaseSpec):
        case = base_case.model_dump(mode="json")
    else:
        case = copy.deepcopy(base_case)
    case["name"] = point.name
    # Each materialised case is a distinct case with its own lineage;
    # drop the inherited case_uid so CaseSpec.model_validate mints a
    # fresh one via its default_factory.
    case.pop("case_uid", None)

    network = case.get("network")
    if not isinstance(network, dict):
        raise ValueError(
            "materialise_case: base_case is missing a `network` block."
        )
    sources = network.get("sources") or []
    nodes = network.get("nodes") or []

    # ---- Source overrides ------------------------------------------
    if point.sources is not None:
        by_name = {s.get("name"): s for s in sources}
        for src_name, overrides in point.sources.items():
            if src_name not in by_name:
                raise ValueError(
                    f"profile point {point.name!r}: override targets "
                    f"unknown source {src_name!r}; base-case sources are "
                    f"{list(by_name)}."
                )
            by_name[src_name].update(overrides)
    elif point.inlet_mass_flow_kg_s is not None:
        massflow_sources = [
            s for s in sources if (s.get("kind") or "massflow") == "massflow"
        ]
        if len(massflow_sources) != 1:
            raise ValueError(
                "materialise_case: flat-field shorthand needs exactly one "
                f"MASSFLOW source on the base case (got {len(massflow_sources)}). "
                "Use ProfilePoint.sources={...} for multi-source overrides."
            )
        src = massflow_sources[0]
        src["mass_flow_kg_s"] = point.inlet_mass_flow_kg_s
        if point.inlet_temperature_C is not None:
            src["temperature_C"] = point.inlet_temperature_C
        if point.inlet_gas_mass_fraction is not None:
            src["gas_mass_fraction"] = point.inlet_gas_mass_fraction

    # ---- Outlet-pressure overrides ---------------------------------
    if point.outlet_pressures is not None:
        by_name = {n.get("name"): n for n in nodes if n.get("kind") == "pressure"}
        for node_name, p_pa in point.outlet_pressures.items():
            if node_name not in by_name:
                raise ValueError(
                    f"profile point {point.name!r}: outlet override targets "
                    f"unknown PRESSURE node {node_name!r}; base-case PRESSURE "
                    f"nodes are {list(by_name)}."
                )
            by_name[node_name]["pressure_pa"] = p_pa
    elif point.outlet_pressure_pa is not None:
        pressure_nodes = [n for n in nodes if n.get("kind") == "pressure"]
        if len(pressure_nodes) != 1:
            raise ValueError(
                "materialise_case: flat-field shorthand needs exactly one "
                f"PRESSURE node on the base case (got {len(pressure_nodes)}). "
                "Use ProfilePoint.outlet_pressures={...} for multi-outlet overrides."
            )
        pressure_nodes[0]["pressure_pa"] = point.outlet_pressure_pa

    # Round-trip through CaseSpec so any mismatch surfaces here, not
    # deep inside run_case.
    CaseSpec.model_validate(case)
    return case


# ---------------------------------------------------------------------------
# Critical-case screening
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CriticalReport:
    """Shortlist of points to simulate in detail, plus per-point reasons.

    ``selected`` is a deduplicated, ordered list of point names.
    ``reasons`` maps each selected name to all reasons it was flagged
    (a point can satisfy several screens). ``screened_metrics`` carries
    the cheap quantities each point was scored on so the report can
    cite them without re-computing.
    """

    selected: tuple[str, ...]
    reasons: dict[str, tuple[str, ...]]
    screened_metrics: dict[str, dict[str, float]]
    top_k_applied: int | None = None


def identify_critical(
    profile: ProductionProfile,
    base_case: dict[str, Any] | CaseSpec,
    *,
    mixture_density_kg_m3: float,
    mixture_viscosity_pa_s: float,
    top_k: int | None = None,
    service: str | None = None,
) -> CriticalReport:
    """Run the three-screen critical-case selector (no OLGA).

    Parameters
    ----------
    profile
        The :class:`ProductionProfile` to screen.
    base_case
        The CaseSpec dict (or model) used as the geometry / fluid
        backbone. Only its first pipe's diameter is used by the
        heuristic screen (matches single-ID profile sweeps).
    mixture_density_kg_m3, mixture_viscosity_pa_s
        Fluid properties for the cheap Darcy–Weisbach pre-estimate
        (heuristics-pack defaults; document the choice in any report).
    top_k
        If set, keep at most this many points (sorted by reason count
        descending; stable tie-break by profile order). ``None`` = no
        cap. CLI / MCP layers pass ``DEFAULT_SCREEN_TOP_K`` (20) so
        the agent gets a safe default.
    service
        Optional service tag to pick the ΔP/km plausibility band
        (one of :data:`_DP_PER_KM_BANDS_KPA` keys). Auto-detected from
        the *base_case* GMF when omitted: GMF > 0.7 → gas-dominated
        multiphase, otherwise oil-dominated multiphase.
    """
    if not profile.points:
        raise ValueError("identify_critical: profile has no points.")

    base_dict = (
        base_case.model_dump(mode="json")
        if isinstance(base_case, CaseSpec)
        else copy.deepcopy(base_case)
    )
    network = base_dict.get("network") or {}
    branches = network.get("branches") or []
    if not branches:
        raise ValueError("identify_critical: base_case network has no branches.")
    pipes = branches[0].get("pipes") or []
    if not pipes:
        raise ValueError("identify_critical: base_case first branch has no pipes.")
    diameter_m = float(pipes[0]["inner_diameter_m"])
    total_length_m = sum(
        float(p["length_m"]) for b in branches for p in (b.get("pipes") or [])
    )
    if total_length_m <= 0:
        raise ValueError("identify_critical: base_case total length is 0.")

    band_key = service or _autodetect_service(base_dict)
    band = _DP_PER_KM_BANDS_KPA.get(band_key, _DP_PER_KM_BANDS_KPA["multiphase_oil_dom"])
    usg_min = flow_mod.usg_min_sweep(diameter_m)

    # --- Score each point individually ---
    metrics: dict[str, dict[str, float]] = {}
    reasons: dict[str, list[str]] = {p.name: [] for p in profile.points}

    # Envelope corners — needs a second pass over the population.
    # In override-mode some flat fields may be ``None``; skip those points.
    flows = [(p.name, p.inlet_mass_flow_kg_s) for p in profile.points
             if p.inlet_mass_flow_kg_s is not None]
    gmfs = [(p.name, p.inlet_gas_mass_fraction) for p in profile.points
            if p.inlet_gas_mass_fraction is not None]
    wcs = [(p.name, p.water_cut) for p in profile.points if p.water_cut is not None]
    if len(profile.points) > 1:
        _flag_corner(reasons, flows, "min_flow", which="min")
        _flag_corner(reasons, flows, "max_flow", which="max")
        _flag_corner(reasons, gmfs, "min_gmf", which="min")
        _flag_corner(reasons, gmfs, "max_gmf", which="max")
        if len(wcs) > 1:
            _flag_corner(reasons, wcs, "min_water_cut", which="min")
            _flag_corner(reasons, wcs, "max_water_cut", which="max")

    # Per-point screens
    for p in profile.points:
        case = materialise_case(p, base_dict)
        spec = CaseSpec.model_validate(case)
        est = darcy_weisbach_estimate(
            spec, mixture_density_kg_m3, mixture_viscosity_pa_s
        )
        # Use point fields when available, else aggregate from the
        # materialised network (handles override-mode profiles).
        from fabot.olga.network_builder import MassFlowSourceSpec
        if p.inlet_mass_flow_kg_s is not None:
            mflow = p.inlet_mass_flow_kg_s
            gmf = p.inlet_gas_mass_fraction if p.inlet_gas_mass_fraction is not None else 0.5
        else:
            mf_srcs = [s for s in spec.network.sources if isinstance(s, MassFlowSourceSpec)]
            mflow = sum(abs(s.mass_flow_kg_s) for s in mf_srcs if s.mass_flow_kg_s > 0)
            if mflow > 0:
                gmf = sum(s.gas_mass_fraction * s.mass_flow_kg_s
                          for s in mf_srcs if s.mass_flow_kg_s > 0) / mflow
            else:
                gmf = 0.5
        v = flow_mod.superficial_velocities(
            mflow, diameter_m, gas_mass_fraction=gmf,
        )
        dp_per_km_kpa = (est.dp_total_pa / 1.0e3) / (total_length_m / 1000.0)
        metrics[p.name] = {
            "Usg_m_s": v.Usg,
            "Usl_m_s": v.Usl,
            "Um_m_s": v.Um,
            "Usg_min_sweep_m_s": usg_min,
            "estimator_dp_total_pa": est.dp_total_pa,
            "estimator_dp_per_km_kpa": dp_per_km_kpa,
        }

        # Heuristic flags — heuristics pack "Low-velocity gating".
        if v.Usg < usg_min:
            reasons[p.name].append("low_sweep_velocity")
        if v.Um < 1.0:
            reasons[p.name].append("low_mixture_velocity")
        if dp_per_km_kpa < band[0]:
            reasons[p.name].append("dp_per_km_below_band")
        elif dp_per_km_kpa > band[1]:
            reasons[p.name].append("dp_per_km_above_band")

        # User tag
        if p.critical:
            reasons[p.name].append("user_tagged")

    # --- Build the shortlist ---
    selected: list[tuple[str, int, int]] = []  # (name, reason_count, profile_idx)
    for idx, p in enumerate(profile.points):
        if reasons[p.name]:
            selected.append((p.name, len(reasons[p.name]), idx))

    # Sort: most reasons first, then profile order. Cap by top_k.
    selected.sort(key=lambda t: (-t[1], t[2]))
    top_k_applied: int | None = None
    if top_k is not None and len(selected) > top_k:
        selected = selected[:top_k]
        top_k_applied = top_k

    selected_names = tuple(t[0] for t in selected)
    reasons_out = {n: tuple(reasons[n]) for n in selected_names}
    return CriticalReport(
        selected=selected_names,
        reasons=reasons_out,
        screened_metrics=metrics,
        top_k_applied=top_k_applied,
    )


def _autodetect_service(case_dict: dict[str, Any]) -> str:
    # Pull the GMF from the only MASSFLOW source; default 0.5 if absent.
    sources = (case_dict.get("network") or {}).get("sources") or []
    massflow = [
        s for s in sources if (s.get("kind") or "massflow") == "massflow"
    ]
    if massflow:
        gmf = float(massflow[0].get("gas_mass_fraction", 0.5))
    else:
        gmf = 0.5
    return "multiphase_gas_dom" if gmf > 0.7 else "multiphase_oil_dom"


def _flag_corner(
    reasons: dict[str, list[str]],
    pairs: Sequence[tuple[str, float]],
    label: str,
    *,
    which: str,
) -> None:
    if not pairs:
        return
    target = min(pairs, key=lambda t: t[1]) if which == "min" else max(pairs, key=lambda t: t[1])
    name = target[0]
    if label not in reasons[name]:
        reasons[name].append(label)


# ---------------------------------------------------------------------------
# Run-profile orchestrator
# ---------------------------------------------------------------------------


class ProfileBudgetExceeded(RuntimeError):
    """Raised when run_profile is asked to run more cases than the cap.

    Pass ``confirm=True`` to override (the agent contract still requires
    a human ack above the standard 10-case threshold; this guard is the
    final stop before OLGA wall-clock costs accrue).
    """


@dataclass(frozen=True)
class PointResult:
    """One row of :class:`ProfileResult` — flat KPIs for downstream tables."""

    name: str
    status: str  # "ok" | "failed"
    case_dir: str
    error: str | None
    arrival_pressure_bar: float | None
    arrival_temperature_C: float | None
    total_dp_bar: float | None
    dp_per_km_kpa: float | None
    heat_loss_kW: float | None
    liquid_inventory_m3: float | None
    mean_holdup: float | None
    max_segment_holdup: float | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "status": self.status,
            "case_dir": self.case_dir,
            "error": self.error,
            "arrival_pressure_bar": self.arrival_pressure_bar,
            "arrival_temperature_C": self.arrival_temperature_C,
            "total_dp_bar": self.total_dp_bar,
            "dp_per_km_kpa": self.dp_per_km_kpa,
            "heat_loss_kW": self.heat_loss_kW,
            "liquid_inventory_m3": self.liquid_inventory_m3,
            "mean_holdup": self.mean_holdup,
            "max_segment_holdup": self.max_segment_holdup,
        }


@dataclass(frozen=True)
class ProfileResult:
    """All per-point :class:`PointResult` rows + aggregate stats."""

    profile_name: str
    workdir: str
    n_requested: int
    n_ok: int
    n_failed: int
    points: tuple[PointResult, ...]
    aggregates: dict[str, dict[str, float | None]] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "profile_name": self.profile_name,
            "workdir": self.workdir,
            "n_requested": self.n_requested,
            "n_ok": self.n_ok,
            "n_failed": self.n_failed,
            "points": [p.to_dict() for p in self.points],
            "aggregates": self.aggregates,
        }


def _safe_segment(label: str) -> str:
    return "".join(c if c.isalnum() or c in "-_." else "_" for c in label)


def run_profile(
    profile: ProductionProfile,
    base_case: dict[str, Any] | CaseSpec,
    adapter: OlgaAdapter,
    workdir: Path | str,
    *,
    point_names: Iterable[str] | None = None,
    confirm: bool = False,
    max_workers: int = 1,
) -> ProfileResult:
    """Run every selected operating point through the OLGA adapter.

    Parameters
    ----------
    profile
        The :class:`ProductionProfile` to evaluate.
    base_case
        Geometry + fluid + output-request backbone. Boundary is
        overwritten per point.
    adapter
        Live or stub :class:`OlgaAdapter`.
    workdir
        Root directory for per-point subdirs. Each point lands in
        ``<workdir>/<safe(point.name)>/`` with ``case.json`` +
        ``result.json`` (matches the flat layout that
        :func:`fabot.reporting.result_collector.walk_cases` understands).
    point_names
        Optional subset to run (typically the ``CriticalReport.selected``
        list). ``None`` = run every point in the profile.
    confirm
        Required when the requested set exceeds
        :data:`RUN_PROFILE_HARD_CAP`. Defends against accidental
        full-profile sweeps with high OLGA wall-clock cost.
    max_workers
        Number of OLGA cases to run concurrently. Default ``1`` keeps the
        current sequential behaviour. ``> 1`` dispatches the per-point
        loop through a :class:`ThreadPoolExecutor` — each point still
        gets its own workdir, so subprocess outputs are isolated, and
        the adapter is invoked once per point. Note that OLGA shares a
        network license; raise the count only after confirming license
        headroom for concurrent ``opi.exe`` sessions.

    Per-point failures are non-fatal — the run continues, the failed
    point's :class:`PointResult` carries ``status="failed"`` and the
    error string, and aggregate stats are computed only over the ``ok``
    rows. The order of :attr:`ProfileResult.points` matches the
    selection order regardless of completion order in parallel mode.
    """
    if max_workers < 1:
        raise ValueError(f"max_workers must be >= 1, got {max_workers}")
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)

    by_name = {p.name: p for p in profile.points}
    if point_names is None:
        selected = list(profile.points)
    else:
        names = list(point_names)
        missing = [n for n in names if n not in by_name]
        if missing:
            raise KeyError(
                f"run_profile: point names not in profile: {missing}"
            )
        selected = [by_name[n] for n in names]

    if not selected:
        raise ValueError("run_profile: no points selected.")
    if len(selected) > RUN_PROFILE_HARD_CAP and not confirm:
        raise ProfileBudgetExceeded(
            f"run_profile: requested {len(selected)} cases exceeds the "
            f"{RUN_PROFILE_HARD_CAP}-case hard cap. Pass confirm=True "
            "to override after the user has acknowledged the cost."
        )

    # Write the wave manifest before any case starts so an external
    # poller (CLI ``wave-status`` / MCP ``wave_status``) can show
    # ``queued`` rows for the cases that haven't begun yet.
    from fabot.olga.wave_runner import PlannedCase, write_manifest
    from fabot.olga.lineage import (
        lineage_from_result,
        make_sequence_id,
        write_case_lineage,
    )
    from fabot.workspace import case_json_path, result_json_path, try_resolve_wave_context

    _layout_ctx = try_resolve_wave_context(workdir)
    _project = _layout_ctx[1] if _layout_ctx else None
    _scope = _layout_ctx[2] if _layout_ctx else None
    _wave = _layout_ctx[3] if _layout_ctx else None
    _scope_key = f"{_project}/{_scope}" if _project and _scope else None
    _wave_key = (
        f"{_project}/{_scope}/{_wave}" if _project and _scope and _wave else None
    )

    planned_cases = [
        PlannedCase(
            name=p.name,
            case_dir=str(workdir / _safe_segment(p.name)),
        )
        for p in selected
    ]
    write_manifest(
        workdir,
        name=profile.name,
        kind="profile",
        cases=planned_cases,
        project=_project,
        scope=_scope,
    )

    # Pre-compute sequence id so every per-point lineage row shares it.
    _sequence_id = make_sequence_id(workdir, profile.name)

    rows: list[PointResult] = []
    base_dict = (
        base_case.model_dump(mode="json")
        if isinstance(base_case, CaseSpec)
        else base_case
    )
    total_length_m = sum(
        float(p["length_m"])
        for branch in base_dict["network"]["branches"]
        for p in branch["pipes"]
    )

    def _run_one(point) -> PointResult:
        case_dir = workdir / _safe_segment(point.name)
        case_dir.mkdir(parents=True, exist_ok=True)
        try:
            case_dict = materialise_case(point, base_case)
        except Exception as exc:  # noqa: BLE001 — record + continue
            return _failed_row(point.name, case_dir, f"materialise: {exc}")
        # Persist the per-point case.json (Playbook F flat layout).
        spec = CaseSpec.model_validate(case_dict)
        case_json_path(case_dir, uid=spec.case_uid).write_text(
            spec.model_dump_json(indent=2), encoding="utf-8"
        )
        try:
            result: CaseResult = run_case(spec, adapter, case_dir)
        except Exception as exc:  # noqa: BLE001 — adapter blew up; record
            return _failed_row(point.name, case_dir, f"run_case: {exc}")

        result_payload = result.model_dump(mode="json")
        # run_case writes result.json on success; mirror it for failures
        # so the workdir layout is uniform.
        result_path = result_json_path(case_dir, uid=spec.case_uid)
        if not result_path.exists():
            result_path.write_text(
                json.dumps(result_payload, indent=2), encoding="utf-8"
            )

        # Per-point lineage row (wave membership, no chain parent).
        try:
            lineage = lineage_from_result(
                sequence_id=_sequence_id,
                sequence_label=profile.name,
                sequence_root=workdir,
                case_key=case_dir.name,
                case_dir=case_dir,
                case_index=selected.index(point),
                case_name=point.name,
                result=result,
                network=spec.network,
                scope_key=_scope_key,
                wave_key=_wave_key,
            )
            write_case_lineage(case_dir, lineage)
        except Exception:  # noqa: BLE001 — lineage is best-effort
            pass

        if result.status != "ok":
            return _failed_row(point.name, case_dir, result.error or "unknown")
        return _ok_row(point.name, case_dir, result_payload, total_length_m)

    if max_workers == 1:
        rows = [_run_one(p) for p in selected]
    else:
        # Each point has its own workdir, so concurrent ``opi.exe``
        # subprocesses do not collide on output files. Result order is
        # restored to match the selection order.
        with ThreadPoolExecutor(max_workers=max_workers) as ex:
            future_for_point = {ex.submit(_run_one, p): p for p in selected}
            results_by_name: dict[str, PointResult] = {}
            for fut in future_for_point:
                pt = future_for_point[fut]
                results_by_name[pt.name] = fut.result()
        rows = [results_by_name[p.name] for p in selected]

    aggregates = _aggregate(rows)
    return ProfileResult(
        profile_name=profile.name,
        workdir=str(workdir),
        n_requested=len(selected),
        n_ok=sum(1 for r in rows if r.status == "ok"),
        n_failed=sum(1 for r in rows if r.status == "failed"),
        points=tuple(rows),
        aggregates=aggregates,
    )


def _failed_row(name: str, case_dir: Path, error: str) -> PointResult:
    return PointResult(
        name=name,
        status="failed",
        case_dir=str(case_dir),
        error=error,
        arrival_pressure_bar=None,
        arrival_temperature_C=None,
        total_dp_bar=None,
        dp_per_km_kpa=None,
        heat_loss_kW=None,
        liquid_inventory_m3=None,
        mean_holdup=None,
        max_segment_holdup=None,
    )


def _ok_row(
    name: str,
    case_dir: Path,
    result: dict[str, Any],
    total_length_m: float,
) -> PointResult:
    return PointResult(
        name=name,
        status="ok",
        case_dir=str(case_dir),
        error=None,
        arrival_pressure_bar=kpi_mod.arrival_pressure_bar(result),
        arrival_temperature_C=kpi_mod.arrival_temperature_C(result),
        total_dp_bar=kpi_mod.total_dp_bar(result),
        dp_per_km_kpa=kpi_mod.dp_per_km_kpa(result, total_length_m),
        heat_loss_kW=kpi_mod.heat_loss_kW(result),
        liquid_inventory_m3=kpi_mod.liquid_inventory_m3(result),
        mean_holdup=kpi_mod.mean_holdup(result),
        max_segment_holdup=kpi_mod.max_segment_holdup(result),
    )


_AGGREGATE_KEYS: tuple[str, ...] = (
    "arrival_pressure_bar",
    "arrival_temperature_C",
    "total_dp_bar",
    "dp_per_km_kpa",
    "heat_loss_kW",
    "liquid_inventory_m3",
    "mean_holdup",
    "max_segment_holdup",
)


def _aggregate(rows: Sequence[PointResult]) -> dict[str, dict[str, float | None]]:
    out: dict[str, dict[str, float | None]] = {}
    for key in _AGGREGATE_KEYS:
        vals = [
            float(getattr(r, key))
            for r in rows
            if r.status == "ok" and getattr(r, key) is not None
        ]
        if not vals:
            out[key] = {"min": None, "max": None, "mean": None, "n": 0}
            continue
        out[key] = {
            "min": min(vals),
            "max": max(vals),
            "mean": statistics.fmean(vals),
            "n": len(vals),
        }
    return out


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------


def write_summary_csv(result: ProfileResult, path: Path | str) -> Path:
    """Write the per-point KPI table as CSV (one row per point)."""
    import csv as _csv

    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    cols = ("name", "status", *_AGGREGATE_KEYS, "error")
    with out.open("w", encoding="utf-8", newline="") as fh:
        w = _csv.writer(fh)
        w.writerow(cols)
        for row in result.points:
            d = row.to_dict()
            w.writerow([d.get(c) for c in cols])
    return out


def write_profile_report(
    result: ProfileResult,
    profile: ProductionProfile,
    critical: CriticalReport | None,
    path: Path | str,
    *,
    assumptions: dict[str, float] | None = None,
) -> Path:
    """Produce a markdown summary report at ``path``."""
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    lines.append(f"# Production-profile run: {result.profile_name}")
    lines.append("")
    lines.append(
        f"- Workdir: `{result.workdir}`"
    )
    lines.append(
        f"- Requested: {result.n_requested}  "
        f"OK: {result.n_ok}  Failed: {result.n_failed}"
    )
    if assumptions:
        lines.append("- Heuristic-screen assumptions:")
        for k, v in assumptions.items():
            lines.append(f"  - `{k}` = {v}")
    lines.append("")

    if critical is not None:
        lines.append("## Critical-case selection")
        lines.append("")
        if critical.top_k_applied is not None:
            lines.append(
                f"Top-K cap applied: {critical.top_k_applied}."
            )
            lines.append("")
        lines.append("| Point | Reasons |")
        lines.append("|---|---|")
        for n in critical.selected:
            lines.append(f"| {n} | {', '.join(critical.reasons[n]) or '—'} |")
        lines.append("")

    lines.append("## Per-point KPIs")
    lines.append("")
    lines.append(
        "| Name | Status | P_arr [bar] | T_arr [°C] | ΔP [bar] | "
        "ΔP/km [kPa/km] | Q_loss [kW] | Inventory [m³] | mean HOL | max HOL |"
    )
    lines.append("|---|---|---|---|---|---|---|---|---|---|")
    for r in result.points:
        lines.append(
            "| "
            + " | ".join(
                _fmt_cell(v)
                for v in (
                    r.name,
                    r.status,
                    r.arrival_pressure_bar,
                    r.arrival_temperature_C,
                    r.total_dp_bar,
                    r.dp_per_km_kpa,
                    r.heat_loss_kW,
                    r.liquid_inventory_m3,
                    r.mean_holdup,
                    r.max_segment_holdup,
                )
            )
            + " |"
        )
    lines.append("")

    lines.append("## Operating-envelope aggregates (ok rows only)")
    lines.append("")
    lines.append("| KPI | min | mean | max | n |")
    lines.append("|---|---|---|---|---|")
    for k, agg in result.aggregates.items():
        lines.append(
            f"| {k} | {_fmt_cell(agg['min'])} | {_fmt_cell(agg['mean'])} | "
            f"{_fmt_cell(agg['max'])} | {agg['n']} |"
        )
    lines.append("")

    out.write_text("\n".join(lines), encoding="utf-8")
    return out


def _fmt_cell(v: Any) -> str:
    if v is None:
        return "—"
    if isinstance(v, float):
        if math.isnan(v):
            return "—"
        return f"{v:.3g}"
    return str(v)


def plot_profile(
    result: ProfileResult, profile: ProductionProfile, plots_dir: Path | str
) -> list[Path]:
    """Write four standard KPI-vs-point PNG plots into ``plots_dir``.

    X axis is each point's ``time_label`` when present on every
    selected point (numeric x), otherwise the categorical point name.
    Critical-flagged points are coloured separately when the caller has
    set ``ProfilePoint.critical=True``.

    Returns the list of files written. Skips silently and returns an
    empty list when the result has zero ``ok`` rows (nothing to plot).
    """
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    plots_dir = Path(plots_dir)
    plots_dir.mkdir(parents=True, exist_ok=True)

    by_name = {p.name: p for p in profile.points}
    ok_rows = [r for r in result.points if r.status == "ok"]
    if not ok_rows:
        return []

    have_time = all(
        by_name.get(r.name) is not None and by_name[r.name].time_label is not None
        for r in ok_rows
    )
    if have_time:
        x = [by_name[r.name].time_label for r in ok_rows]
        x_label = "time"
    else:
        x = list(range(len(ok_rows)))
        x_label = "point"
    labels = [r.name for r in ok_rows]
    crit_mask = [bool(by_name.get(r.name) and by_name[r.name].critical) for r in ok_rows]

    specs: list[tuple[str, str, str]] = [
        ("arrival_pressure_bar", "Arrival pressure [bar]", "arrival_p_vs_point.png"),
        ("arrival_temperature_C", "Arrival temperature [°C]", "arrival_t_vs_point.png"),
        ("dp_per_km_kpa", "ΔP per km [kPa/km]", "dp_per_km_vs_point.png"),
        ("mean_holdup", "Mean holdup [-]", "mean_holdup_vs_point.png"),
    ]
    written: list[Path] = []
    for attr, ylabel, fname in specs:
        ys = [getattr(r, attr) for r in ok_rows]
        fig, ax = plt.subplots(figsize=(8, 4))
        ax.plot(x, ys, marker="o", linestyle="-", color="C0", label="profile")
        if any(crit_mask):
            ax.scatter(
                [xi for xi, m in zip(x, crit_mask) if m],
                [yi for yi, m in zip(ys, crit_mask) if m],
                color="C3",
                zorder=5,
                label="critical",
            )
        if not have_time:
            ax.set_xticks(list(range(len(labels))))
            ax.set_xticklabels(labels, rotation=30, ha="right")
        ax.set_xlabel(x_label)
        ax.set_ylabel(ylabel)
        ax.set_title(f"{ylabel} — {result.profile_name}")
        ax.grid(True, alpha=0.3)
        if any(crit_mask):
            ax.legend()
        fig.tight_layout()
        out = plots_dir / fname
        fig.savefig(out, dpi=120)
        plt.close(fig)
        written.append(out)
    return written


__all__ = [
    "RUN_PROFILE_HARD_CAP",
    "DEFAULT_SCREEN_TOP_K",
    "ProfilePoint",
    "ProductionProfile",
    "CriticalReport",
    "PointResult",
    "ProfileResult",
    "ProfileBudgetExceeded",
    "materialise_case",
    "identify_critical",
    "run_profile",
    "write_summary_csv",
    "write_profile_report",
    "plot_profile",
]
