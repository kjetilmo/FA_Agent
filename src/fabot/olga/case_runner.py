"""FA Bot v2 — flat case schema, OLGA runner, results.

Single module that defines:

* :class:`CaseSpec` — what the LLM sends in (pipes + fluid + boundary +
  which outputs to extract).
* :class:`CaseResult` — what comes back (KPIs + scalars inline; profiles
  & trends as CSV side files referenced by :class:`ArrayRef`).
* :func:`run_case` — render to ``.genkey``, call the OLGA adapter, parse
  the ``.tpl``, write CSVs, build the result.

There is no orchestration above this — one MCP call ⇒ one OLGA run.
"""

from __future__ import annotations

import csv
import math
import os
import re
import time
import warnings
from pathlib import Path
from typing import Any, Iterable, Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator

from fabot.domain import Fluid, MultiBranchNetwork, Network, PipeSegment
from fabot.domain.fluid import BlackOilFluid, TabFluid
from fabot.tools.hydrate_evaluator import HydrateCurve, HydrateMarginResult, evaluate_hydrate_margin
from fabot.olga.network_builder import (
    NetworkSpec,
    ResolvedLocation,
)
from fabot.olga.adapter import BoundaryFrame, OlgaAdapter, SteadyCase, TransientCase
from fabot.olga.log_reader import LogSummary, parse_olga_log
from fabot.tools.convergence_checker import NumericsHealth, evaluate_numerics
from fabot.olga.results import SteadyResult, TransientResult
from fabot.tools.tpl_reader import TplData, parse_tpl
from fabot.tools.ppl_reader import PplData, parse_ppl
from fabot.workspace.uid import mint_case_uid

ScalarVariable = Literal["PT", "TM", "HOL", "QLT", "QG", "GT", "GG", "GL"]
ProfileVariable = Literal["PT", "TM", "HOL"]
TrendVariable = Literal[
    "PT", "TM", "HOL", "QLT", "QG", "GT", "GG", "GL", "LIQC", "WATC",
]

# Branch-scalar trend variables — one value per branch per time step,
# emitted by OLGA on the bare ``TRENDDATA VARIABLE=(...)`` line (no
# PIPE / SECTION qualifier). Always emitted by the multi-branch
# genkey emitter; trend requests for these vars resolve by branch
# only and ignore any ``PIPE-N:section`` part of ``location``.
_BRANCH_SCALAR_TREND_VARS: frozenset[str] = frozenset({"LIQC", "WATC"})

_SCALAR_UNITS: dict[str, str] = {
    "PT": "Pa", "TM": "C", "HOL": "-",
    "QLT": "m3/s", "QG": "m3/s",
    "GT": "kg/s", "GG": "kg/s", "GL": "kg/s",
    "LIQC": "m3", "WATC": "m3",
}


# ---------------------------------------------------------------------------
# Input schema
# ---------------------------------------------------------------------------


class Discretisation(BaseModel):
    """Per-pipe segmentation override.

    All fields optional. Resolution precedence (highest first):

    1. ``lsegment_m`` — explicit per-segment lengths emitted verbatim.
    2. ``nsegment``    — uniform NSEGMENT.
    3. Builder fields  — ``target_length_m`` / ``boundary_in_m`` /
       ``boundary_out_m`` / ``grading_factor`` / ``pin_distances_m`` are
       fed to :func:`fabot.tools.segmentation_builder.build_lsegment` to produce
       a graded LSEGMENT honouring every pin.

    Mutually exclusive with a non-default ``PipeSpec.section_length_m``.
    Anchor distances (e.g. a valve at ``@1200m``) are merged into
    ``pin_distances_m`` automatically by the case-builder, so the agent
    only needs to specify intent (target / boundary refinement) here.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    lsegment_m: tuple[float, ...] | None = Field(
        default=None,
        description="Explicit per-segment lengths [m]; sum must equal pipe length.",
    )
    nsegment: int | None = Field(
        default=None,
        gt=0,
        description="Force NSEGMENT (uniform). Ignored if ``lsegment_m`` is set.",
    )
    target_length_m: float | None = Field(
        default=None, gt=0,
        description="Builder: interior section length [m].",
    )
    boundary_in_m: float | None = Field(
        default=None, gt=0,
        description="Builder: finer section length at the inlet end [m].",
    )
    boundary_out_m: float | None = Field(
        default=None, gt=0,
        description="Builder: finer section length at the outlet end [m].",
    )
    grading_factor: float = Field(
        default=1.5, ge=1.0,
        description="Builder: geometric ratio between adjacent graded segments.",
    )
    pin_distances_m: tuple[float, ...] = Field(
        default=(),
        description=(
            "Builder: distances [m] from pipe inlet that MUST be segment "
            "boundaries. Anchors resolved by ``@<m>m`` location strings are "
            "merged in automatically by the case builder."
        ),
    )
    min_segment_m: float = Field(
        default=1.0, gt=0,
        description="Minimum permitted segment length [m].",
    )

    @model_validator(mode="after")
    def _check_consistency(self) -> Discretisation:
        if self.lsegment_m is not None:
            if any(s <= 0 for s in self.lsegment_m):
                raise ValueError("lsegment_m: all entries must be > 0.")
            # Sum check happens at PipeSpec level (needs length_m).
        if self.lsegment_m is not None and self.nsegment is not None:
            raise ValueError(
                "Discretisation: at most one of lsegment_m / nsegment may be set."
            )
        return self


class PipeSpec(BaseModel):
    """One pipe segment. SI units throughout."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    length_m: float = Field(gt=0)
    inner_diameter_m: float = Field(gt=0)
    wall_thickness_m: float = Field(default=0.012, gt=0)
    roughness_m: float = Field(default=5e-5, ge=0)
    inclination_deg: float = Field(default=0.0, ge=-90, le=90)
    u_value_W_m2K: float = Field(default=5.0, ge=0)
    ambient_temperature_C: float = Field(default=4.0)
    section_length_m: float | None = Field(
        default=None,
        gt=0,
        description=(
            "Target OLGA section length [m]. ``None`` ⇒ default 100 m rule. "
            "NSEGMENT is computed as ``max(1, round(length_m / section_length_m))`` "
            "so a single short pipe always gets at least one section. "
            "Mutually exclusive with ``discretisation``."
        ),
    )
    discretisation: Discretisation | None = Field(
        default=None,
        description=(
            "Optional per-pipe segmentation override (LSEGMENT / NSEGMENT / "
            "graded builder). Mutually exclusive with ``section_length_m``."
        ),
    )

    @model_validator(mode="after")
    def _check_discretisation(self) -> PipeSpec:
        if self.discretisation is not None and self.section_length_m is not None:
            raise ValueError(
                "PipeSpec: discretisation and section_length_m are mutually "
                "exclusive. Use one or the other."
            )
        d = self.discretisation
        if d is not None and d.lsegment_m is not None:
            total = sum(d.lsegment_m)
            if not math.isclose(total, self.length_m, abs_tol=1e-6, rel_tol=1e-9):
                raise ValueError(
                    f"PipeSpec: discretisation.lsegment_m sums to {total} m, "
                    f"must equal length_m={self.length_m} m."
                )
        if d is not None:
            for p in d.pin_distances_m:
                if not (0 < p < self.length_m):
                    raise ValueError(
                        f"PipeSpec: discretisation.pin_distances_m: {p} must "
                        f"be strictly inside (0, {self.length_m})."
                    )
        return self


class IntegrationSpec(BaseModel):
    """Numerical-integration knobs forwarded to the OLGA INTEGRATION line.

    All three fields default to today's hard-coded values, so omitting the
    block reproduces existing behaviour byte-for-byte. ``max_dt_s=None``
    keeps the runner's auto-default (``5.0`` s steady,
    ``max(1.0, end_time_s / 200)`` transient) — set it explicitly to pin
    a tighter cap for stiff transients (valve strokes, blowdowns).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    max_dt_s: float | None = Field(
        default=None,
        gt=0,
        description=(
            "OLGA MAXDT [s]. ``None`` ⇒ runner auto-default "
            "(5.0 steady; max(1.0, end_time_s/200) transient)."
        ),
    )
    min_dt_s: float = Field(default=0.001, gt=0, description="OLGA MINDT [s].")
    dt_start_s: float = Field(default=0.01, gt=0, description="OLGA DTSTART [s].")

    @model_validator(mode="after")
    def _check_ordering(self) -> IntegrationSpec:
        if self.dt_start_s < self.min_dt_s:
            raise ValueError(
                f"dt_start_s ({self.dt_start_s}) must be ≥ min_dt_s "
                f"({self.min_dt_s})."
            )
        if self.max_dt_s is not None and self.dt_start_s > self.max_dt_s:
            raise ValueError(
                f"dt_start_s ({self.dt_start_s}) must be ≤ max_dt_s "
                f"({self.max_dt_s})."
            )
        return self


class ScalarRequest(BaseModel):
    """Pull one variable at one location at the final time step."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    variable: ScalarVariable
    location: str = Field(min_length=1, description='"inlet" | "outlet" | "PIPE-N" | "PIPE-N:section"')


class ProfileRequest(BaseModel):
    """Per-segment values along the network at the final time step."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    variable: ProfileVariable


class TrendRequest(BaseModel):
    """Time series at one location.

    For branch-scalar variables (``LIQC``, ``WATC``) only the branch
    portion of ``location`` matters — OLGA reports a single value per
    branch per time step. Any valid in-branch location works (e.g.
    ``"inlet"`` on a single-branch network or
    ``"BRANCH-<name>:PIPE-1"`` on a multi-branch one); the pipe /
    section parts are ignored at lookup time. ``LIQC`` and ``WATC`` are
    emitted on every branch by default, so a request just controls
    whether the time series is materialised as a CSV.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    variable: TrendVariable
    location: str = Field(min_length=1)


class BoundaryConditions(BaseModel):
    """Legacy v1 four-field boundary helper.

    Not embedded in :class:`CaseSpec` any more — the new schema puts
    inlet info on the MASSFLOW source and outlet pressure on the
    PRESSURE node — but the value object is still useful for tests,
    profile sweeps, and the :func:`make_single_branch_network` shim.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    inlet_mass_flow_kg_s: float = Field(gt=0)
    inlet_temperature_C: float
    inlet_gas_mass_fraction: float = Field(default=0.5, ge=0.0, le=1.0)
    outlet_pressure_pa: float = Field(gt=0)


def make_single_branch_network(
    pipes: Iterable[PipeSpec | dict[str, Any]],
    boundary: BoundaryConditions | dict[str, Any],
    *,
    branch_name: str = "trunk",
    inlet_node: str = "src",
    outlet_node: str = "sink",
    source_name: str = "inlet_well",
) -> NetworkSpec:
    """Build the canonical single-branch :class:`NetworkSpec`.

    Migration shim from the v1 ``pipes + boundary`` shape: produces a
    network with one branch, one CLOSED inlet node carrying one
    MASSFLOW source, and one PRESSURE outlet node. The ambient
    temperature on the outlet node is left unset (OLGA picks it up
    from the pipe wall).

    Equivalent to writing the network block out by hand. Used by
    tests and the :func:`materialise_case` profile path.
    """
    if isinstance(boundary, dict):
        bc = BoundaryConditions.model_validate(boundary)
    else:
        bc = boundary
    pipe_objs = [
        p if isinstance(p, PipeSpec) else PipeSpec.model_validate(p) for p in pipes
    ]
    return NetworkSpec.model_validate(
        {
            "branches": [{"name": branch_name, "pipes": pipe_objs}],
            "nodes": [
                {"name": inlet_node, "kind": "closed"},
                {
                    "name": outlet_node,
                    "kind": "pressure",
                    "pressure_pa": bc.outlet_pressure_pa,
                    "temperature_C": bc.inlet_temperature_C,
                },
            ],
            "connections": [
                {"node": inlet_node, "endpoints": [{"branch": branch_name, "terminal": "inlet"}]},
                {"node": outlet_node, "endpoints": [{"branch": branch_name, "terminal": "outlet"}]},
            ],
            "sources": [
                {
                    "kind": "massflow",
                    "name": source_name,
                    "location": f"BRANCH-{branch_name}:PIPE-1:1",
                    "mass_flow_kg_s": bc.inlet_mass_flow_kg_s,
                    "temperature_C": bc.inlet_temperature_C,
                    "gas_mass_fraction": bc.inlet_gas_mass_fraction,
                }
            ],
        }
    )


# ---------------------------------------------------------------------------
# Transient input schema
# ---------------------------------------------------------------------------


class TransientStep(BaseModel):
    """One row of the boundary schedule.

    Any field left ``None`` holds the value of the previous step (or, for the
    first step, the value from :class:`BoundaryConditions`). This is what
    lets one schema express ramps, shut-ins, blowdowns, and restarts without
    branching on a scenario name — the caller writes whichever rows matter.

    ``source`` selects which MASSFLOW source the step's inlet fields apply to:

    - ``source=None`` (default) — the inlet fields are *broadcast* to every
      MASSFLOW source on the network (legacy v1 behaviour). On a single-
      source network this is the right answer; on a multi-source network it
      collapses every source onto the same schedule and is only safe for
      synchronous shut-in (``inlet_mass_flow_kg_s = 0``). The case builder
      emits a UserWarning when an untargeted non-zero rate change appears
      on a multi-source network.
    - ``source="<name>"`` — the inlet fields apply *only* to the named
      MASSFLOW source. Use this to ramp / shut in / restart sources
      independently (e.g. ramp EKAM down first, then ST_well, then
      NT_well). Targeted steps may not also set ``outlet_pressure_pa`` —
      put pressure changes on a separate untargeted row so the scope is
      unambiguous.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    time_s: float = Field(ge=0)
    source: str | None = Field(default=None, min_length=1)
    inlet_mass_flow_kg_s: float | None = Field(default=None, ge=0)
    inlet_temperature_C: float | None = None
    inlet_gas_mass_fraction: float | None = Field(default=None, ge=0, le=1)
    outlet_pressure_pa: float | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def _check_source_outlet_exclusive(self) -> TransientStep:
        if self.source is not None and self.outlet_pressure_pa is not None:
            raise ValueError(
                "TransientStep cannot set outlet_pressure_pa when source is "
                f"targeted (source={self.source!r}); put outlet pressure "
                "changes on a separate row with source=None."
            )
        return self


class TransientKpiRequest(BaseModel):
    """First-passage KPI extracted from a trend series.

    Returns the time at which ``variable`` at ``location`` first crosses
    ``threshold`` from the side specified by ``direction``. Linear
    interpolation between bracketing samples; ``None`` if the threshold is
    never reached.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    variable: TrendVariable
    location: str = Field(min_length=1)
    threshold: float
    direction: Literal["below", "above"] = "below"


class ValveStep(BaseModel):
    """One row of a valve opening schedule.

    ``opening`` is the fractional area (1.0 fully open, 0.0 sealed). The
    valve travels linearly between consecutive rows.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    time_s: float = Field(ge=0)
    opening: float = Field(ge=0.0, le=1.0)


class LeakStep(BaseModel):
    """One row of a LEAK opening schedule.

    Mirrors :class:`ValveStep`: ``opening`` is the fractional orifice
    area (1.0 fully open, 0.0 sealed). The orifice travels linearly
    between consecutive rows.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    time_s: float = Field(ge=0)
    opening: float = Field(ge=0.0, le=1.0)


class ValveSpec(BaseModel):
    """Section-boundary valve attached to a branch's section boundary.

    Renders as a single ``VALVE ... MODEL=HYDROVALVE`` line inside the
    flowpath block. The valve sits on a section *boundary* (not in a
    section interior), so it does not change network topology — the
    flowpath ↔ NODE connections stay as they were.

    ``location`` is a branch-prefixed location string (same grammar as
    every other location field): ``"BRANCH-<name>:PIPE-<n>[:section]"``.
    On a single-branch network the bare ``"inlet"`` / ``"outlet"``
    shorthand is also accepted and resolves to PIPE-1 boundary 1 / last
    PIPE last boundary respectively.

    ``diameter_m`` defaults to the inner diameter of the adjacent pipe.
    ``stroke_time_s`` is OLGA's actuation time constant; the schedule's
    ``opening`` values are the *target* settings, OLGA interpolates with
    this stroke-time filter.

    The first schedule row must have ``time_s=0`` (validator) and should
    typically have ``opening=1.0`` so the steady seeding sees an open
    line; the transient schedule then closes it.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    location: str = Field(default="outlet", min_length=1)
    diameter_m: float | None = Field(default=None, gt=0)
    stroke_time_s: float = Field(default=1.0, gt=0)
    schedule: tuple[ValveStep, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _check_schedule(self) -> ValveSpec:
        if self.schedule[0].time_s != 0.0:
            raise ValueError("valve schedule[0].time_s must be 0.0.")
        last = -1.0
        for i, step in enumerate(self.schedule):
            if step.time_s <= last and i > 0:
                raise ValueError(
                    f"valve schedule must be strictly time-increasing; "
                    f"row {i} has time_s={step.time_s} <= {last}."
                )
            last = step.time_s
        return self


class LeakSpec(BaseModel):
    """Section-bounded LEAK boundary attached to one section of a branch.

    Renders as a single ``LEAK ...`` line inside the FLOWPATH block (the
    OLGA `LEAK` keyword — see ``.github/instructions/fa-olga-reference.instructions.md``).
    A LEAK draws fluid out of the line through an orifice of fixed
    ``diameter_m`` against a constant ``backpressure_pa``; the
    instantaneous draw rate follows the orifice equation with
    ``CD = discharge_coefficient`` and the local pipe state. Use one
    LEAK per controlled withdrawal point (typical case: a flare-blowdown
    orifice at the host end of a tieback).

    The opening schedule mirrors :class:`ValveSpec`: ``opening = 0`` is
    sealed, ``opening = 1`` is fully open. The first row must carry
    ``time_s = 0`` so the steady seed sees a defined orifice state
    (typically ``opening = 0`` so the steady run is undisturbed).

    Phase-1 LEAK emission supports only the inlet section
    (PIPE-1 SECTION=1) or outlet section (last PIPE last section) of
    ``branches[0]``. The validator catches anything else with an
    actionable message — mid-branch / branches[1:] LEAKs land later.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    label: str = Field(default="LEAK-1", min_length=1)
    location: str = Field(default="outlet", min_length=1)
    diameter_m: float = Field(gt=0)
    backpressure_pa: float = Field(gt=0)
    discharge_coefficient: float = Field(default=1.0, gt=0, le=1.0)
    stroke_time_s: float = Field(default=1.0, gt=0)
    schedule: tuple[LeakStep, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _check_schedule(self) -> LeakSpec:
        if self.schedule[0].time_s != 0.0:
            raise ValueError("leak schedule[0].time_s must be 0.0.")
        last = -1.0
        for i, step in enumerate(self.schedule):
            if step.time_s <= last and i > 0:
                raise ValueError(
                    f"leak schedule must be strictly time-increasing; "
                    f"row {i} has time_s={step.time_s} <= {last}."
                )
            last = step.time_s
        return self


# ---------------------------------------------------------------------------
# Choke + PID controller
# ---------------------------------------------------------------------------


class CvCurvePoint(BaseModel):
    """One (opening, normalised CV) point of a choke characteristic.

    ``opening`` is the fractional stem travel (0 = closed, 1 = fully
    open). ``cv_norm`` is the CV at that travel relative to the
    fully-open CV, i.e. ``cv_norm = CV(opening) / cv_max``. The
    emitter multiplies by :attr:`ChokeSpec.cv_max` when rendering the
    OLGA ``TABLE`` row, so the same normalised curve can drive any
    choke size.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    opening: float = Field(ge=0.0, le=1.0)
    cv_norm: float = Field(ge=0.0, le=1.0)


class ChokeSpec(BaseModel):
    """Section-boundary choke valve with a CV-vs-opening characteristic.

    Renders as a top-level ``TABLE LABEL="CV_<label>", POINT=(...),
    XVARIABLE=OPEN, YVARIABLE=CV`` plus a ``VALVE`` line inside the
    flowpath: ``VALVE LABEL="<label>", MODEL=HYDROVALVE, PIPE="PIPE-N",
    SECTIONBOUNDARY=B, OPENING=<initial>, TABLE="CV_<label>",
    PHASE=<phase>``. Wire a :class:`PidControllerSpec` to actuate the
    opening from a flow measurement.

    ``location`` uses the same grammar as every other location field
    (``BRANCH-<name>:PIPE-<n>[:section]`` or the single-branch
    ``"inlet"``/``"outlet"`` shorthand). The section number is
    interpreted as a *section boundary* (HYDROVALVE addressing).

    ``cv_max`` is the fully-open flow coefficient in OLGA's default CV
    unit (USGPM at 1 psi water-equivalent). Default 200 matches a
    Cameron CV-200 production choke. ``cv_curve`` defaults to the
    plug-and-cage equal-percentage characteristic from
    :func:`fabot.olga.choke_presets.default_plug_and_cage`.

    ``phase`` selects how OLGA interprets the CV table: ``"LIQUID"``
    (default, valid for oil/water-dominated lines) or ``"GAS"``
    (gas-dominated). The choice does not change the table values, only
    the equation OLGA uses to convert CV into mass / volume flow.

    ``initial_opening`` is the choke setting during steady seeding and
    while any attached :class:`PidControllerSpec` is in ``MANUAL``
    mode. Pick ``1.0`` for a wide-open seed (typical) so the steady
    pre-solver doesn't have to fight choke ΔP.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    label: str = Field(default="CHOKE-1", min_length=1)
    location: str = Field(min_length=1)
    cv_max: float = Field(default=200.0, gt=0)
    cv_curve: tuple[CvCurvePoint, ...] = Field(default=())
    phase: Literal["LIQUID", "GAS"] = "LIQUID"
    stroke_time_s: float = Field(default=5.0, gt=0)
    initial_opening: float = Field(default=1.0, ge=0.0, le=1.0)

    @model_validator(mode="after")
    def _check_curve(self) -> ChokeSpec:
        # Backfill the default plug-and-cage curve when the caller
        # didn't supply one. Import inside the validator to keep the
        # presets module a leaf dependency.
        if not self.cv_curve:
            from fabot.olga.choke_presets import default_plug_and_cage

            object.__setattr__(
                self,
                "cv_curve",
                tuple(
                    CvCurvePoint(opening=o, cv_norm=c)
                    for o, c in default_plug_and_cage()
                ),
            )
        curve = self.cv_curve
        if len(curve) < 2:
            raise ValueError(
                f"choke {self.label!r}: cv_curve needs >= 2 points, got "
                f"{len(curve)}."
            )
        if curve[0].opening != 0.0:
            raise ValueError(
                f"choke {self.label!r}: cv_curve[0].opening must be 0.0, "
                f"got {curve[0].opening}."
            )
        if curve[-1].opening != 1.0:
            raise ValueError(
                f"choke {self.label!r}: cv_curve[-1].opening must be 1.0, "
                f"got {curve[-1].opening}."
            )
        last_o = -1.0
        last_c = -1.0
        for i, pt in enumerate(curve):
            if pt.opening <= last_o and i > 0:
                raise ValueError(
                    f"choke {self.label!r}: cv_curve must be strictly "
                    f"opening-increasing; row {i} has opening={pt.opening} "
                    f"<= {last_o}."
                )
            if pt.cv_norm < last_c:
                raise ValueError(
                    f"choke {self.label!r}: cv_curve must be "
                    f"opening-monotone non-decreasing; row {i} has "
                    f"cv_norm={pt.cv_norm} < {last_c}."
                )
            last_o = pt.opening
            last_c = pt.cv_norm
        if curve[-1].cv_norm != 1.0:
            raise ValueError(
                f"choke {self.label!r}: cv_curve[-1].cv_norm must be 1.0 "
                f"(curve is normalised; cv_max carries the absolute scale), "
                f"got {curve[-1].cv_norm}."
            )
        return self


PidMeasurement = Literal["GT", "GG", "GLT"]


class PidControllerSpec(BaseModel):
    """PID controller driving a :class:`ChokeSpec`'s opening.

    Renders as a top-level ``NETWORKCOMPONENT TYPE=PIDCONTROLLER`` plus
    a per-flowpath ``TRANSMITTER`` reading the measurement, plus two
    ``CONNECTION TERMINALS`` lines wiring transmitter → controller →
    choke. See ``.github/instructions/fa-olga-reference.instructions.md``
    for the keyword grammar.

    Steady runs always seed in ``MODE=MANUAL`` with the controller's
    output held at ``bias`` (and the choke at
    :attr:`ChokeSpec.initial_opening`). Transient runs switch to
    ``MODE=AUTOMATIC`` at ``auto_start_time_s`` (default ``0`` — the
    controller goes live with the transient).

    Validation:

    * ``choke`` must reference an existing :attr:`ChokeSpec.label`.
    * ``measurement_location`` (if set) must resolve against the
      network; when ``None`` it falls back to the choke's location.
    * The choke's branch must **not** carry a
      :class:`fabot.olga.network_builder.MassFlowSourceSpec`. A PID-on-
      choke cannot regulate flow against a stiff prescribed mass-flow
      source — convert the source to ``PressureDrivenSourceSpec`` or
      ``InflowRelationSourceSpec`` first.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    label: str = Field(default="PID-1", min_length=1)
    choke: str = Field(min_length=1)
    measurement: PidMeasurement = "GT"
    measurement_location: str | None = Field(default=None)
    setpoint_kg_s: float = Field(gt=0)
    gain: float = Field(
        default=0.001,
        description=(
            "OLGA AMPLIFICATION. Sign matters: OLGA's PIDCONTROLLER "
            "computes ERRVAR = MEASUREMENT − SETPOINT (verified "
            "empirically — see runs/north-sea-lean-gas-tieback "
            "lessons-learned 2026-06-01), so for a flow-out-of-choke "
            "measurement driving the choke opening directly, a "
            "**negative** gain gives the expected negative feedback "
            "(flow over SP → output down → choke closes). A positive "
            "gain in that configuration is positive feedback and the "
            "choke slams open. When in doubt, dump CONTR / ERRVAR / "
            "MEASVAR / SETPVAR from the .tpl before re-tuning."
        ),
    )
    integral_time_s: float = Field(default=60.0, gt=0)
    bias: float = Field(default=0.5, ge=0.0, le=1.0)
    norm_range: float = Field(
        default=10.0,
        gt=0,
        description=(
            "OLGA NORMRANGE — the measurement-error span over which the "
            "controller's normalised output spans its full range. Pick "
            "of order the setpoint; tighten for sharper response, widen "
            "for stability."
        ),
    )
    stroke_time_s: float = Field(default=1.0, gt=0)
    auto_start_time_s: float = Field(default=0.0, ge=0.0)


class TransientSpec(BaseModel):
    """Optional transient block on top of the steady :class:`CaseSpec`.

    The first schedule row is forced to ``time_s=0`` (validator); the steady
    boundary values seed any unset fields. Together with the schedule, the
    runner switches the OLGA call from steady to transient.

    ``profile_snapshots_s`` lists times at which to extract a profile (one
    snapshot per variable in ``CaseSpec.profiles``). When empty, only the
    final time step is materialised — the steady-style profile.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    schedule: tuple[TransientStep, ...] = Field(min_length=1)
    kpis: tuple[TransientKpiRequest, ...] = ()
    profile_snapshots_s: tuple[float, ...] = ()

    @model_validator(mode="after")
    def _check_schedule(self) -> TransientSpec:
        if self.schedule[0].time_s != 0.0:
            raise ValueError("schedule[0].time_s must be 0.0 (initial state).")
        last = -1.0
        for i, step in enumerate(self.schedule):
            if step.time_s <= last and i > 0:
                raise ValueError(
                    f"schedule must be strictly time-increasing; "
                    f"row {i} has time_s={step.time_s} <= {last}."
                )
            last = step.time_s
        for t in self.profile_snapshots_s:
            if t < 0:
                raise ValueError("profile_snapshots_s entries must be >= 0.")
        return self


class CaseSpec(BaseModel):
    """Everything needed to run one OLGA case (steady by default).

    The network is described by :attr:`network` (a :class:`NetworkSpec`):
    one or more branches, nodes (closed / pressure / junction),
    connections, and sources (mass-flow, pressure-driven, or inflow-
    relation). Set :attr:`transient` to switch the run into transient
    mode; sources may then carry a per-row :attr:`SourceSpec.schedule`
    that overrides the steady values.

    .. note::
        Multi-branch genkey emission lands in Phase 3. Until then the
        runner accepts a multi-branch :class:`NetworkSpec` at validation
        time but raises a clear error inside ``run_case`` when the
        topology is anything other than a single-branch network with
        one MASSFLOW source and one PRESSURE outlet node.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(default="case", min_length=1)
    network: NetworkSpec
    fluid: BlackOilFluid | None = Field(
        default=None,
        description=(
            "Parametric blackoil fluid (OLGA COMPOSITIONAL=BLACKOIL). "
            "Set this OR ``fluid_path`` — exactly one must be provided. "
            "When set, no ``.tab`` file is needed; OLGA emits the "
            "``BLACKOILCOMPONENT`` / ``BLACKOILFEED`` library block "
            "and the source / pressure-node lines switch to the "
            "``FEEDNAME`` / ``PHASE`` / ``FEEDSTDFLOW`` / "
            "``FEEDVOLFRACTION`` keywords. See "
            "``fabot.fluids.presets`` for ready-made factories."
        ),
    )
    fluid_path: Path | None = Field(
        default=None,
        description=(
            "Absolute path to an OLGA-compatible ``.tab`` PVT table. "
            "Mutually exclusive with ``fluid``. When set the run uses "
            "the legacy ``FLOWMODEL=OLGAHD`` + ``FILES PVTFILE=…`` path."
        ),
    )
    extra_fluids: tuple[BlackOilFluid, ...] = Field(
        default=(),
        description=(
            "Secondary parametric blackoil feeds emitted into the "
            "``BLACKOILFEED`` library alongside ``fluid``. Use this to "
            "inject a different feed (gas-lift gas, MEG, secondary "
            "reservoir fluid) from a specific source — set "
            "``SourceSpec.feed_label`` on that source to one of these "
            "feeds' labels. Only valid when ``fluid`` is a "
            "``BlackOilFluid`` (``.tab`` mode has no feed library). "
            "Every feed label (primary + extras) must be unique."
        ),
    )
    fluid_label: str | None = Field(
        default=None,
        description="Auto-detected from .tab if omitted; ignored when ``fluid`` is set.",
    )
    end_time_s: float = Field(default=600.0, gt=0)
    scalars: tuple[ScalarRequest, ...] = ()
    profiles: tuple[ProfileRequest, ...] = ()
    trends: tuple[TrendRequest, ...] = ()
    valves: tuple[ValveSpec, ...] = ()
    leaks: tuple[LeakSpec, ...] = ()
    chokes: tuple[ChokeSpec, ...] = ()
    controllers: tuple[PidControllerSpec, ...] = ()
    transient: TransientSpec | None = None
    numerics: IntegrationSpec = Field(default_factory=IntegrationSpec)
    hydrate_curve: HydrateCurve | None = Field(
        default=None,
        description=(
            "Optional hydrate-formation boundary. When set on a transient "
            "run with a parsable .ppl, run_case attaches a HydrateMarginResult "
            "to the result and writes a (time, distance, margin_C) CSV side "
            "file. Ignored on steady runs."
        ),
    )
    # --- Restart support -------------------------------------------------
    # OLGA always writes a `<case>.rsw` file; we surface its path on
    # CaseResult. To *read* a parent restart, set ``restart_from`` to its
    # absolute path and ``start_time_s`` to the parent's end time on the
    # global chain timeline. Schedule entries (``transient.schedule[*].time_s``
    # and ``transient.profile_snapshots_s``) are always relative-to-this-run
    # — the case builder offsets them by ``start_time_s`` before emitting
    # the OLGA TIME=(...) arrays. Restart runs must be transient (the
    # restart file describes a transient state); the validator enforces it.
    restart_from: Path | None = Field(
        default=None,
        description="Absolute path to a parent .rsw restart file (optional).",
    )
    start_time_s: float = Field(
        default=0.0,
        ge=0.0,
        description=(
            "Absolute simulation time at which this run starts on the global "
            "chain timeline. Must equal the parent's end-time when restarting."
        ),
    )
    restart_snapshots: tuple[float, ...] | None = Field(
        default=None,
        description=(
            "Transient only. Times [s, relative to this run's window] at which "
            "OLGA should write an extra restart snapshot (``RESTART "
            "WRITE=APPEND, WRITETIME=(...)``). When ``None``, transient runs "
            "default to one snapshot per simulated hour up to ``end_time_s``. "
            "When an empty tuple ``()`` is passed, only OLGA's two default "
            "chunks (init + final) are written. Ignored on steady runs."
        ),
    )
    case_uid: str = Field(
        default_factory=mint_case_uid,
        description=(
            "Globally-unique case identifier (12-char Crockford base32, "
            "time-sortable). Echoed into ``result.json`` and ``lineage.json`` "
            "and used as the stable cross-reference for restart-parent "
            "lookups. Auto-minted when omitted; legacy ``case.json`` files "
            "without this field get a fresh UID on read (in-memory only — "
            "the file is not rewritten)."
        ),
    )

    @model_validator(mode="after")
    def _resolve_fluid(self) -> CaseSpec:
        # Exactly one of ``fluid`` or ``fluid_path`` must be set. The
        # ``fluid`` discriminated-union path is the v2 idiom; the
        # ``fluid_path`` shorthand stays for back-compat with legacy
        # case.json payloads.
        if self.fluid is None and self.fluid_path is None:
            raise ValueError(
                "CaseSpec requires either `fluid` (parametric blackoil) "
                "or `fluid_path` (.tab) to be set."
            )
        if self.fluid is not None and self.fluid_path is not None:
            raise ValueError(
                "CaseSpec accepts `fluid` OR `fluid_path`, not both."
            )
        if self.extra_fluids and self.fluid is None:
            raise ValueError(
                "CaseSpec.extra_fluids is only valid when `fluid` "
                "(parametric blackoil) is set — the .tab path has no "
                "feed library."
            )
        if self.extra_fluids:
            seen: set[str] = {self.fluid.label}
            for f in self.extra_fluids:
                if f.label in seen:
                    raise ValueError(
                        f"CaseSpec.extra_fluids: duplicate feed label "
                        f"{f.label!r} — every blackoil feed (primary + "
                        "extras) must have a unique label."
                    )
                seen.add(f.label)
        # Validate every source.feed_label (if set) against the
        # available feed library. Allowed labels are the primary
        # fluid's label plus every extra_fluid label. In .tab mode
        # ``feed_label`` is meaningless and must be left unset.
        allowed_feed_labels: set[str] | None
        if self.fluid is not None:
            allowed_feed_labels = {self.fluid.label} | {
                f.label for f in self.extra_fluids
            }
        else:
            allowed_feed_labels = None  # .tab mode
        for src in self.network.sources:
            lbl = getattr(src, "feed_label", None)
            if lbl is None:
                continue
            if allowed_feed_labels is None:
                raise ValueError(
                    f"source {src.name!r}: feed_label is only meaningful "
                    "in blackoil mode (set `fluid`, not `fluid_path`)."
                )
            if lbl not in allowed_feed_labels:
                raise ValueError(
                    f"source {src.name!r}: feed_label={lbl!r} is not in "
                    f"the case's blackoil feed library "
                    f"{sorted(allowed_feed_labels)!r}. Add it to "
                    "`extra_fluids` or pick an existing label."
                )
        if self.fluid_path is not None:
            # frozen → use object.__setattr__
            resolved = Path(self.fluid_path).expanduser().resolve()
            object.__setattr__(self, "fluid_path", resolved)
            if not resolved.exists():
                raise ValueError(f"fluid_path does not exist: {resolved}")
        if self.restart_from is not None:
            rs = Path(self.restart_from).expanduser().resolve()
            object.__setattr__(self, "restart_from", rs)
            if not rs.exists():
                raise ValueError(f"restart_from does not exist: {rs}")
            if rs.suffix.lower() != ".rsw":
                raise ValueError(
                    f"restart_from must be an OLGA .rsw file, got {rs.suffix!r}."
                )
            if self.transient is None:
                raise ValueError(
                    "restart_from requires a `transient` block — restart "
                    "continues a transient state."
                )
        if self.transient is not None:
            horizon = max(s.time_s for s in self.transient.schedule)
            if self.end_time_s < horizon:
                raise ValueError(
                    f"end_time_s={self.end_time_s} is shorter than the "
                    f"transient schedule horizon {horizon}."
                )
            for t in self.transient.profile_snapshots_s:
                if t > self.end_time_s:
                    raise ValueError(
                        f"profile_snapshots_s entry {t} exceeds end_time_s "
                        f"{self.end_time_s}."
                    )
            if self.restart_snapshots is not None:
                last_t = 0.0
                for i, t in enumerate(self.restart_snapshots):
                    if t <= 0.0:
                        raise ValueError(
                            f"restart_snapshots[{i}]={t} must be > 0."
                        )
                    if t > self.end_time_s:
                        raise ValueError(
                            f"restart_snapshots[{i}]={t} exceeds end_time_s "
                            f"{self.end_time_s}."
                        )
                    if t <= last_t:
                        raise ValueError(
                            "restart_snapshots must be strictly increasing; "
                            f"entry {i}={t} <= previous {last_t}."
                        )
                    last_t = t
            # ``TransientStep.outlet_pressure_pa`` only reaches the
            # outlet NODE on single-branch / single-pressure-node
            # topologies. On any other shape the field is silently
            # ignored by the genkey emitter — refuse it at validation
            # time with the canonical workaround. Same defect class as
            # the silent-schedule-drop bug; both fail loudly here.
            n_branches = len(self.network.branches)
            n_pressure_nodes = sum(
                1 for n in self.network.nodes if n.kind == "pressure"
            )
            if n_branches > 1 or n_pressure_nodes > 1:
                offenders = [
                    s for s in self.transient.schedule
                    if s.outlet_pressure_pa is not None
                ]
                if offenders:
                    times = ", ".join(f"{s.time_s}" for s in offenders)
                    raise ValueError(
                        f"transient.schedule contains outlet_pressure_pa "
                        f"steps at time(s) [{times}], but this network "
                        f"has {n_branches} branch(es) and "
                        f"{n_pressure_nodes} pressure node(s). "
                        "TransientStep.outlet_pressure_pa is silently "
                        "ignored by the OLGA emitter on multi-branch / "
                        "multi-pressure-node topologies. Use a ChainSpec "
                        "with NodeSpec.pressure_pa changed between cases "
                        "instead — see fa-tool-reference.instructions.md "
                        "TransientSpec section."
                    )
        else:
            # Steady runs don't write multi-snapshot restarts.
            if self.restart_snapshots is not None:
                raise ValueError(
                    "restart_snapshots requires a `transient` block — "
                    "steady runs only emit the default (single) restart "
                    "chunk."
                )
        for v in self.valves:
            v_horizon = max(s.time_s for s in v.schedule)
            if v_horizon > self.end_time_s:
                raise ValueError(
                    f"valve schedule horizon {v_horizon} exceeds "
                    f"end_time_s {self.end_time_s}."
                )
            # Surface bad valve locations at validation, not deep in the runner.
            try:
                self.network.resolve_location(v.location)
            except ValueError as exc:
                raise ValueError(f"valve location {v.location!r}: {exc}") from exc
            # Any branch + any section boundary is valid; the network
            # validator already rejected out-of-range pipe / section
            # values via resolve_location above.
        # Same validation pass for LEAKs — Phase-1 LEAK emission has the
        # same branches[0]-inlet/outlet restriction as valves. Labels
        # must be unique inside the case.
        seen_leak_labels: set[str] = set()
        for lk in self.leaks:
            if lk.label in seen_leak_labels:
                raise ValueError(
                    f"duplicate leak label {lk.label!r} — every LEAK "
                    "needs a unique LABEL for OLGA trend addressing."
                )
            seen_leak_labels.add(lk.label)
            lk_horizon = max(s.time_s for s in lk.schedule)
            if lk_horizon > self.end_time_s:
                raise ValueError(
                    f"leak schedule horizon {lk_horizon} exceeds "
                    f"end_time_s {self.end_time_s}."
                )
            try:
                lk_res = self.network.resolve_location(lk.location)
            except ValueError as exc:
                raise ValueError(f"leak location {lk.location!r}: {exc}") from exc
            br0 = self.network.branches[0]
            br0_last_pipe = len(br0.pipes)
            br0_last_section = br0.n_sections(br0_last_pipe)
            on_branch0 = lk_res.branch.lower() == br0.name.lower()
            at_inlet = (
                on_branch0 and lk_res.pipe_index == 1 and lk_res.section == 1
            )
            at_outlet = (
                on_branch0
                and lk_res.pipe_index == br0_last_pipe
                and lk_res.section == br0_last_section
            )
            if not (at_inlet or at_outlet):
                raise ValueError(
                    f"leak location {lk.location!r}: Phase-1 LEAK "
                    f"emission only supports the inlet or outlet section "
                    f"of branches[0] ('{br0.name}'). Got "
                    f"branch={lk_res.branch!r}, "
                    f"pipe={lk_res.pipe_index}, section={lk_res.section}. "
                    "Mid-branch leaks and leaks on branches[1:] are not "
                    "supported yet."
                )
        # Output-request locations must resolve too.
        for s in self.scalars:
            try:
                self.network.resolve_location(s.location)
            except ValueError as exc:
                raise ValueError(
                    f"scalar {s.name!r} location {s.location!r}: {exc}"
                ) from exc
        for tr in self.trends:
            try:
                self.network.resolve_location(tr.location)
            except ValueError as exc:
                raise ValueError(
                    f"trend {tr.name!r} location {tr.location!r}: {exc}"
                ) from exc
        if self.transient is not None:
            for kpi in self.transient.kpis:
                try:
                    self.network.resolve_location(kpi.location)
                except ValueError as exc:
                    raise ValueError(
                        f"transient KPI {kpi.name!r} location "
                        f"{kpi.location!r}: {exc}"
                    ) from exc
        # Chokes — labels unique, location resolves. The branch the
        # choke sits on must not also be driven by a MASSFLOW source
        # (a PID-on-choke can't regulate flow against a stiff
        # prescribed mass-flow source). The MASSFLOW check piggy-backs
        # on the controller pass below.
        seen_choke_labels: set[str] = set()
        choke_branches: dict[str, str] = {}
        for ch in self.chokes:
            if ch.label in seen_choke_labels:
                raise ValueError(
                    f"duplicate choke label {ch.label!r} — every CHOKE "
                    "needs a unique LABEL for OLGA trend addressing."
                )
            seen_choke_labels.add(ch.label)
            try:
                ch_res = self.network.resolve_location(ch.location)
            except ValueError as exc:
                raise ValueError(
                    f"choke {ch.label!r} location {ch.location!r}: {exc}"
                ) from exc
            choke_branches[ch.label] = ch_res.branch
        # Controllers — labels unique, ref-to-choke is valid,
        # measurement_location (or its choke-fallback) resolves, and
        # the controlled branch carries no MASSFLOW source.
        from fabot.olga.network_builder import MassFlowSourceSpec

        seen_controller_labels: set[str] = set()
        choke_by_label = {ch.label: ch for ch in self.chokes}
        for ctl in self.controllers:
            if ctl.label in seen_controller_labels:
                raise ValueError(
                    f"duplicate controller label {ctl.label!r}."
                )
            seen_controller_labels.add(ctl.label)
            if ctl.choke not in choke_by_label:
                raise ValueError(
                    f"controller {ctl.label!r} references choke "
                    f"{ctl.choke!r}, but no such ChokeSpec exists; "
                    f"available: {sorted(choke_by_label) or '<none>'}."
                )
            ch = choke_by_label[ctl.choke]
            meas_loc = (
                ctl.measurement_location
                if ctl.measurement_location is not None
                else ch.location
            )
            try:
                self.network.resolve_location(meas_loc)
            except ValueError as exc:
                raise ValueError(
                    f"controller {ctl.label!r} measurement_location "
                    f"{meas_loc!r}: {exc}"
                ) from exc
            if ctl.auto_start_time_s > self.end_time_s:
                raise ValueError(
                    f"controller {ctl.label!r} auto_start_time_s "
                    f"{ctl.auto_start_time_s} exceeds end_time_s "
                    f"{self.end_time_s}."
                )
            # Stiff-source guard: refuse a PID-on-choke on a branch
            # whose upstream feed is a MASSFLOW source.
            ch_branch = choke_branches[ctl.choke]
            offending: list[str] = []
            for src in self.network.sources:
                if not isinstance(src, MassFlowSourceSpec):
                    continue
                try:
                    src_res = self.network.resolve_location(src.location)
                except ValueError:
                    continue
                if src_res.branch == ch_branch:
                    offending.append(src.name)
            if offending:
                raise ValueError(
                    f"controller {ctl.label!r} drives choke "
                    f"{ctl.choke!r} on branch {ch_branch!r}, but that "
                    f"branch has MASSFLOW source(s) {offending!r}. A "
                    "PID-on-choke cannot regulate flow against a stiff "
                    "MASSFLOW source — convert the source to "
                    "PressureDrivenSourceSpec or "
                    "InflowRelationSourceSpec."
                )
        return self

    # ------------------------------------------------------------------
    # Helpers used by the (Phase-3-pending) single-branch genkey path.
    # ------------------------------------------------------------------

    def _legacy_pipes(self) -> tuple[PipeSpec, ...]:
        """Return the flat tuple of pipes for the (only) branch.

        Convenience used by the legacy single-branch helpers (KPI
        snapshot, profile reader). Multi-branch result parsing in
        :func:`run_case` walks ``self.network.branches`` directly and
        does not rely on this helper.
        """
        if len(self.network.branches) != 1:
            return tuple(
                p for b in self.network.branches for p in (
                    PipeSpec(
                        length_m=ps.length_m,
                        inner_diameter_m=ps.inner_diameter_m,
                        wall_thickness_m=ps.wall_thickness_m,
                        roughness_m=ps.roughness_m,
                        inclination_deg=ps.inclination_deg,
                        u_value_W_m2K=ps.u_value_W_m2K,
                        ambient_temperature_C=ps.ambient_temperature_C,
                    ) for ps in b.pipes
                )
            )
        return tuple(self.network.branches[0].pipes)


# ---------------------------------------------------------------------------
# Result schema
# ---------------------------------------------------------------------------


class ScalarValue(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    value: float | None
    unit: str
    location: str
    note: str | None = None


class ArrayRef(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    path: str
    columns: tuple[str, ...]
    n_rows: int
    preview: tuple[tuple[float, ...], ...]
    note: str | None = None


class BranchKpis(BaseModel):
    """Per-branch KPI block.

    The same eight KPIs as the top-level :attr:`CaseResult.kpis` block,
    but computed against a single branch only. ``arrival_pressure_pa``
    and ``arrival_temperature_C`` are the values at the **outlet
    terminal** of this branch (the last section of the last pipe).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")
    arrival_pressure_pa: float | None = None
    arrival_temperature_C: float | None = None
    total_pressure_drop_pa: float | None = None
    pressure_drop_per_km_pa: float | None = None
    max_segment_holdup: float | None = None
    mean_holdup: float | None = None
    liquid_inventory_m3: float | None = None
    total_heat_loss_W: float | None = None


class RestartArtefact(BaseModel):
    """One restart snapshot written by OLGA into this case's ``.rsw``.

    OLGA always emits an *init* chunk (right after the steady
    pre-solver, at ``start_time_s`` on the chain timeline) and a *final*
    chunk (at ``end_time_s_absolute``). Any times listed in
    ``CaseSpec.restart_snapshots`` (or the default 1-per-hour cadence on
    transient runs) appear as *user* chunks between them.

    Downstream cases reference a chunk via
    ``(parent_case_uid, snapshot_id)``; the runner translates
    ``snapshot_id`` to ``READTIME=<t_sim_s>`` on the new genkey.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")
    snapshot_id: str
    t_sim_s: float
    kind: Literal["init", "user", "final"]
    chunk_index: int


class PhysicalValidity(BaseModel):
    """Solver status plus cheap physical-readiness screening.

    ``status='ok'`` means the runner produced result artifacts. This
    verdict answers the separate question: is the result acceptable as a
    physical design point without further diagnosis?
    """

    model_config = ConfigDict(frozen=True, extra="forbid")
    verdict: Literal["ok", "warn", "fail", "unknown"] = "unknown"
    reasons: list[str] = Field(default_factory=list)


class CaseResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    name: str
    status: Literal["ok", "failed"]
    workdir: str
    duration_s: float
    error: str | None = None
    mode: Literal["steady", "transient"] = "steady"
    kpis: dict[str, float | None] = Field(default_factory=dict)
    transient_kpis: dict[str, float | None] = Field(default_factory=dict)
    scalars: dict[str, ScalarValue] = Field(default_factory=dict)
    profiles: dict[str, ArrayRef] = Field(default_factory=dict)
    trends: dict[str, ArrayRef] = Field(default_factory=dict)
    hydrate: HydrateMarginResult | None = None
    per_branch: dict[str, BranchKpis] = Field(default_factory=dict)
    # --- Restart bookkeeping --------------------------------------------
    # ``restart_file`` is the path of the .rsw produced by this run (every
    # OLGA run writes one by default). ``restart_parent`` is the parent
    # .rsw the run consumed, if any. ``start_time_s`` and
    # ``end_time_s_absolute`` describe this run's window on the global
    # chain timeline; for standalone runs they are 0 and end_time_s.
    restart_file: str | None = None
    restart_parent: str | None = None
    start_time_s: float = 0.0
    end_time_s_absolute: float | None = None
    # ``case_uid`` mirrors the spec UID onto the result so consumers
    # don't have to keep both files open. ``restart_artefacts`` enumerates
    # the chunks inside ``restart_file`` (init + user snapshots + final).
    case_uid: str | None = None
    restart_artefacts: list[RestartArtefact] = Field(default_factory=list)
    # ``warnings`` carries non-fatal advisories raised during run_case
    # (e.g. residence-time vs end_time_s mismatch on long lines). Empty
    # for runs that pass every advisory check.
    warnings: list[str] = Field(default_factory=list)
    # --- OLGA console output (verbatim) ---------------------------------
    # ``log_path`` points at the live-tee'd ``<case>.live.log`` written
    # by the OPI adapter (also tail'd by the dashboard). Agents can
    # fetch it for full context. ``olga_messages`` is the verbatim,
    # de-duplicated list of WARNING/ERROR lines opi.exe emitted —
    # passed through without classification so the LLM (not this code)
    # decides whether e.g. "WARNING The steady state preprocessor did
    # not converge." warrants a longer transient. ``olga_progress_pct``
    # is the largest "X% of simulation completed" value seen and
    # ``olga_normal_stop`` is True iff opi printed "NORMAL STOP IN
    # EXECUTION". ``dashboard_url`` is set when the FABOT_DASHBOARD_URL
    # env var is present so the agent can offer a click-through.
    log_path: str | None = None
    olga_messages: list[str] = Field(default_factory=list)
    olga_progress_pct: float | None = None
    olga_normal_stop: bool | None = None
    dashboard_url: str | None = None
    # Post-hoc numerics health check (DT history, walltime ratio,
    # mass-balance excerpts, verbatim warnings). Populated by
    # ``run_case`` after the OLGA artefacts are on disk; ``None`` on
    # failure paths where no log files were produced.
    numerics_health: NumericsHealth | None = None
    physical_validity: PhysicalValidity = Field(
        default_factory=lambda: PhysicalValidity(
            verdict="unknown", reasons=["physical validity was not evaluated"]
        )
    )


_PHYSICAL_FAIL_PATTERNS: tuple[str, ...] = (
    "steady state preprocessor did not converge",
    "did not converge",
    "reverse flow",
    "flow reversal",
    "no flow",
    "zero flow",
    "not flat",
    "mass-balance report present",
)


def _physical_validity_for(
    *,
    status: Literal["ok", "failed"],
    error: str | None,
    kpis: dict[str, float | None],
    warnings_: list[str],
    numerics_health: NumericsHealth | None,
) -> PhysicalValidity:
    fail_reasons: list[str] = []
    warn_reasons: list[str] = []

    if status != "ok":
        reason = "runner status is failed"
        if error:
            reason = f"{reason}: {error}"
        return PhysicalValidity(verdict="fail", reasons=[reason])

    if numerics_health is None:
        warn_reasons.append("numerics health was not evaluated")
    elif numerics_health.verdict == "fail":
        fail_reasons.extend(
            f"numerics fail: {r}" for r in numerics_health.reasons
        )
    elif numerics_health.verdict == "warn":
        warn_reasons.extend(
            f"numerics warn: {r}" for r in numerics_health.reasons
        )
    elif numerics_health.verdict == "unknown":
        warn_reasons.extend(
            f"numerics unknown: {r}" for r in numerics_health.reasons
        )

    for key in ("arrival_pressure_pa", "arrival_temperature_C"):
        value = kpis.get(key)
        if value is None or (isinstance(value, float) and math.isnan(value)):
            fail_reasons.append(f"KPI {key} is missing/null")

    for msg in warnings_:
        text = str(msg)
        low = text.lower()
        if any(p in low for p in _PHYSICAL_FAIL_PATTERNS):
            fail_reasons.append(f"physical warning: {text}")
        elif low.startswith("warning") or "risk:" in low:
            warn_reasons.append(text)

    if fail_reasons:
        return PhysicalValidity(verdict="fail", reasons=fail_reasons)
    if warn_reasons:
        return PhysicalValidity(verdict="warn", reasons=warn_reasons)
    return PhysicalValidity(verdict="ok", reasons=[])


# ---------------------------------------------------------------------------
# Spec → domain materialization
# ---------------------------------------------------------------------------


def _detect_pvt_label(path: Path) -> str:
    head = path.read_text(encoding="utf-8", errors="replace")[:4096]
    m = re.search(r"PVTTABLE\s+LABEL\s*=\s*[\"']([^\"']+)[\"']", head, re.IGNORECASE)
    return m.group(1) if m else "Fluid"


def _dashboard_url_for(workdir: Path) -> str | None:
    """Compute a dashboard URL for ``workdir`` if FABOT_DASHBOARD_URL is set.

    The dashboard mounts case detail pages at ``/cases/{slug}/{name}``
    where ``name`` is the workdir basename and ``slug`` is the workdir
    parent path relative to the runs root. Falls back to ``None`` when
    the env var is unset, the runs root cannot be inferred, or the
    workdir is not under it.
    """
    base = os.environ.get("FABOT_DASHBOARD_URL", "").strip()
    if not base:
        return None
    runs_root = Path(os.environ.get("FABOT_RUNS_ROOT", "runs")).resolve()
    try:
        rel = workdir.resolve().relative_to(runs_root)
    except ValueError:
        return None
    parts = rel.parts
    if not parts:
        return None
    name = parts[-1]
    slug = "/".join(parts[:-1])
    base = base.rstrip("/")
    return f"{base}/cases/{slug}/{name}" if slug else f"{base}/cases/{name}"


def _scan_workdir_log(workdir: Path) -> tuple[Path | None, LogSummary]:
    """Best-effort: locate the most recent OLGA log in ``workdir`` and
    parse it. Used by the failure path of :func:`run_case` so an OLGA
    crash still surfaces the WARNING/ERROR lines that preceded it.
    """
    candidates: list[Path] = []
    for pattern in ("*.live.log", "*.olgalog.simOut", "*.olgalog"):
        candidates.extend(workdir.glob(pattern))
    if not candidates:
        return (None, LogSummary())
    log_path = max(candidates, key=lambda p: p.stat().st_mtime)
    try:
        text = log_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return (log_path, LogSummary())
    return (log_path, parse_olga_log(text))


def _materialize(
    spec: CaseSpec,
) -> tuple[MultiBranchNetwork, Network, Fluid]:
    """Materialise the spec for the runner.

    Returns a tuple of:

    * the new :class:`MultiBranchNetwork` (consumed by the OLGA emitter
      via :class:`SteadyCase`/:class:`TransientCase`); and
    * a flat :class:`Network` (consumed by the v1 ``.tpl``/``.ppl``
      parser — Phase 12.4 will retire this in favour of multi-branch
      result parsing).

    Returns ``(MultiBranchNetwork, Network, Fluid)``. The flat
    :class:`Network` mirrors the **first** branch and is kept for the
    legacy single-branch KPI fallback path; multi-branch result parsing
    walks ``MultiBranchNetwork.branches`` directly.
    """
    # Build a flat Network from the first branch (used as a fallback by
    # the legacy KPI shape on transient runs without a `.ppl`).
    first_branch = spec.network.branches[0]
    segments = tuple(
        PipeSegment(
            name=f"PIPE-{i + 1}",
            length_m=p.length_m,
            inner_diameter_m=p.inner_diameter_m,
            wall_thickness_m=p.wall_thickness_m,
            roughness_m=p.roughness_m,
            inclination_deg=p.inclination_deg,
            u_value_W_m2K=p.u_value_W_m2K,
            ambient_temperature_C=p.ambient_temperature_C,
            section_length_m=p.section_length_m,
            discretisation=p.discretisation,
        )
        for i, p in enumerate(first_branch.pipes)
    )
    network = Network(name=spec.name, segments=segments)

    if spec.fluid is not None:
        fluid: Fluid = spec.fluid
    else:
        # Legacy ``fluid_path`` shorthand → TabFluid with auto-label.
        assert spec.fluid_path is not None  # validator guarantees one is set
        fluid = TabFluid(
            label=spec.fluid_label or _detect_pvt_label(spec.fluid_path),
            pvt_table_path=spec.fluid_path,
        )

    # The MultiBranchNetwork is the spec's own network surface,
    # converted to domain types. The schema layer's ``to_domain()``
    # already does all the heavy lifting (resolving locations,
    # mapping kinds, materialising segments and connections).
    mb_network = spec.network.to_domain()
    return mb_network, network, fluid


def _resolve_restart_write_times(spec: CaseSpec) -> tuple[float, ...]:
    """Resolve ``spec.restart_snapshots`` to absolute WRITETIME values.

    Semantics on a transient spec:

    * ``None`` → default cadence of one snapshot per simulated hour up to
      (and not exceeding) ``end_time_s``.
    * ``()`` → no extra snapshots (rely on OLGA's two default chunks).
    * non-empty tuple → honour exactly.

    All entries are offset by ``start_time_s`` so the emitter receives
    absolute simulation times (matching the chain-aware ENDTIME).
    """
    if spec.transient is None:
        return ()
    snapshots = spec.restart_snapshots
    if snapshots is None:
        end = int(spec.end_time_s)
        snapshots = tuple(float(t) for t in range(3600, end + 1, 3600))
    return tuple(float(t) + spec.start_time_s for t in snapshots)


def _build_restart_artefacts(
    spec: CaseSpec, write_times_abs: tuple[float, ...]
) -> list[RestartArtefact]:
    """Enumerate every restart chunk OLGA wrote into this case's ``.rsw``.

    OLGA always writes an *init* chunk at ``start_time_s`` and a *final*
    chunk at ``start_time_s + end_time_s``. ``write_times_abs`` lists
    user-requested intermediate snapshots (already absolute on the
    chain timeline). Snapshot IDs encode the absolute simulation time
    as ``snap-t<seconds>s`` so the value is stable across runs and
    self-describing — the chain runner can translate it directly into
    ``RESTART READTIME=<t_sim_s>`` on a downstream genkey.

    Steady runs collapse to a single ``final`` chunk at ``end_time_s``.
    """
    end_abs = spec.start_time_s + spec.end_time_s
    if spec.transient is None:
        return [
            RestartArtefact(
                snapshot_id=f"snap-t{int(round(end_abs))}s",
                t_sim_s=end_abs,
                kind="final",
                chunk_index=0,
            )
        ]
    # Merge init + user snapshots + final, dedupe by time, prefer the
    # boundary kind ("init"/"final") if a user time happens to land on a
    # boundary.
    candidates: dict[float, str] = {spec.start_time_s: "init", end_abs: "final"}
    for t in write_times_abs:
        t = float(t)
        if t <= spec.start_time_s or t >= end_abs:
            continue
        candidates.setdefault(t, "user")
    ordered = sorted(candidates.items())
    return [
        RestartArtefact(
            snapshot_id=f"snap-t{int(round(t))}s",
            t_sim_s=t,
            kind=kind,  # type: ignore[arg-type]
            chunk_index=idx,
        )
        for idx, (t, kind) in enumerate(ordered)
    ]


def _schedule_frames(spec: CaseSpec) -> tuple[BoundaryFrame, ...]:
    """Translate ``spec.transient.schedule`` into per-row BoundaryFrames.

    Each :class:`TransientStep` becomes one :class:`BoundaryFrame`
    (1:1, length invariant — see assert below). Inlet fields are
    *not* forward-filled here; the multibranch emitter does its own
    per-source forward-fill against each source's steady seed when
    it materialises the OLGA ``TIME=()`` / ``MASSFLOW=()`` arrays.
    The only field forward-filled here is :attr:`outlet_pressure_pa`,
    which is global (one PRESSURE node) and is consumed by the
    pressure-node emitter directly.

    Per-source addressing (``TransientStep.source``) is validated
    here against the network's MASSFLOW sources. The legacy
    untargeted-multi-source broadcast warning still fires when a
    non-zero rate change is left untargeted on a multi-source
    network — :class:`TransientStep.source` is the supported way to
    avoid it (ramp NT / ST / EKAM independently).
    """
    assert spec.transient is not None  # caller-checked
    from fabot.olga.network_builder import MassFlowSourceSpec

    massflow_sources = [
        s for s in spec.network.sources if isinstance(s, MassFlowSourceSpec)
    ]
    # ``src`` is only needed inside the multi-source broadcast warning
    # block below. PID-controlled networks legally run with zero
    # MASSFLOW sources (pressure-driven or inflow-relation sources
    # only) — the validator forbids pairing a controller with a
    # MASSFLOW source — so don't unconditionally index here.
    src = massflow_sources[0] if massflow_sources else None
    pressure_node = next(n for n in spec.network.nodes if n.kind == "pressure")

    transient_schedule = spec.transient.schedule

    # Validate any source-targeted step names exist as MASSFLOW sources.
    valid_names = {s.name for s in massflow_sources}
    for i, step in enumerate(transient_schedule):
        if step.source is not None and step.source not in valid_names:
            raise ValueError(
                f"TransientStep[{i}].source={step.source!r} does not match "
                f"any MASSFLOW source on the network; available: "
                f"{sorted(valid_names)}."
            )

    # Multi-source broadcast caveat — narrowed to *untargeted* steps.
    # A targeted step (source=...) only touches the named source, so it
    # is faithful regardless of how many MASSFLOW sources exist.
    if len(massflow_sources) > 1:
        has_untargeted_rate_change = any(
            (
                step.source is None
                and step.inlet_mass_flow_kg_s is not None
                and step.inlet_mass_flow_kg_s != 0.0
                and step.inlet_mass_flow_kg_s != src.mass_flow_kg_s
            )
            for step in transient_schedule
        )
        seeds = {s.mass_flow_kg_s for s in massflow_sources}
        seeds_disagree = len(seeds) > 1
        any_untargeted_inlet = any(
            step.source is None and step.inlet_mass_flow_kg_s is not None
            for step in transient_schedule
        )
        if has_untargeted_rate_change or (seeds_disagree and any_untargeted_inlet):
            warnings.warn(
                "Multi-source transient: an untargeted "
                "inlet_mass_flow_kg_s is broadcast to every MASSFLOW "
                "source uniformly. Set TransientStep.source=<name> on "
                "each ramp step to address sources independently; "
                "untargeted steps are only faithful for synchronous "
                "shut-in (mass_flow == 0). See "
                "fa-tool-reference.instructions.md TransientSpec section.",
                UserWarning,
                stacklevel=2,
            )

    seed_p = pressure_node.pressure_pa

    if transient_schedule:
        frames: list[BoundaryFrame] = []
        cur_p = seed_p
        for s in transient_schedule:
            if s.outlet_pressure_pa is not None:
                cur_p = s.outlet_pressure_pa
            frames.append(
                BoundaryFrame(
                    time_s=s.time_s,
                    inlet_mass_flow_kg_s=s.inlet_mass_flow_kg_s,
                    inlet_temperature_C=s.inlet_temperature_C,
                    inlet_gas_mass_fraction=s.inlet_gas_mass_fraction,
                    outlet_pressure_pa=cur_p,
                    source=s.source,
                )
            )
        # Defensive invariant: every schedule row must contribute one
        # frame. A length mismatch here was the symptom of the
        # Phase-12 silent-drop bug (schedule rows skipped, OLGA TIME
        # array short by N). Assert rather than warn — the OLGA
        # genkey is built from this tuple and a wrong length means
        # wrong physics.
        assert len(frames) == len(transient_schedule), (
            f"_schedule_frames: emitted {len(frames)} frames for "
            f"{len(transient_schedule)} schedule rows; should be 1:1."
        )
        return tuple(frames)

    # No source schedule → seed a flat (t=0, t=end) array. The emitter
    # will forward-fill inlet fields from each source's own seed; only
    # outlet pressure needs to travel through the frame here.
    return (
        BoundaryFrame(time_s=0.0, outlet_pressure_pa=seed_p),
        BoundaryFrame(time_s=spec.end_time_s, outlet_pressure_pa=seed_p),
    )


# ---------------------------------------------------------------------------
# Location resolution
# ---------------------------------------------------------------------------


def _resolve_location(
    loc: str, network: NetworkSpec
) -> tuple[str, str, int]:
    """Resolve a location string against ``network``.

    Returns ``(branch_name, pipe_label, section)`` where ``pipe_label``
    is the OLGA-side ``"PIPE-N"`` string scoped to the branch.
    """
    r: ResolvedLocation = network.resolve_location(loc)
    return (r.branch, r.pipe_label, r.section)


def _required_trend_points_per_branch(
    spec: CaseSpec,
) -> dict[str, tuple[tuple[str, int], ...]]:
    """Return per-branch ``(pipe_label, section)`` trend points.

    Walks every scalar / trend / transient-KPI request and groups the
    resolved locations by branch name. The OLGA emitter pulls one
    ``TRENDDATA`` line into each branch for every entry returned here
    (on top of the default first/last trend points it always emits).
    """
    grouped: dict[str, set[tuple[str, int]]] = {}
    for req in (*spec.scalars, *spec.trends):
        # Branch-scalar trends (LIQC, WATC) are emitted unconditionally
        # by the multi-branch genkey emitter on a bare per-branch
        # ``TRENDDATA VARIABLE=(...)`` line — no section TRENDDATA
        # needed, so skip them here to avoid injecting a stray point.
        if getattr(req, "variable", None) in _BRANCH_SCALAR_TREND_VARS:
            continue
        branch, pipe, section = _resolve_location(req.location, spec.network)
        grouped.setdefault(branch, set()).add((pipe, int(section)))
    if spec.transient is not None:
        for kpi in spec.transient.kpis:
            if kpi.variable in _BRANCH_SCALAR_TREND_VARS:
                continue
            branch, pipe, section = _resolve_location(kpi.location, spec.network)
            grouped.setdefault(branch, set()).add((pipe, int(section)))
    return {b: tuple(sorted(pts)) for b, pts in grouped.items()}


def _adapter_valves(spec: CaseSpec) -> tuple:
    """Translate :attr:`CaseSpec.valves` into adapter ``ValveCommand``s."""
    from fabot.olga.adapter import ValveCommand

    out: list = []
    for v in spec.valves:
        # Resolve to a concrete (branch, pipe, section). The validator
        # has already accepted the location, so this cannot raise.
        r = spec.network.resolve_location(v.location)
        # Compute a human label for the OLGA LABEL= field. Use the
        # legacy "INLET"/"OUTLET" tags when the resolved location maps
        # to those terminals on whichever branch hosts the valve, so
        # existing single-branch tests stay byte-identical. Otherwise
        # fall back to a uniqueness-preserving "MID-..." tag that
        # encodes the branch and boundary.
        host_branch = spec.network.branch(r.branch)
        last_pipe_idx = len(host_branch.pipes)
        last_section = host_branch.n_sections(last_pipe_idx)
        if r.pipe_index == 1 and r.section == 1:
            label_loc = "inlet" if r.branch == spec.network.branches[0].name \
                else f"INLET-{r.branch}"
        elif r.pipe_index == last_pipe_idx and r.section == last_section:
            label_loc = "outlet" if r.branch == spec.network.branches[0].name \
                else f"OUTLET-{r.branch}"
        else:
            label_loc = f"MID-{r.branch}-P{r.pipe_index}-S{r.section}"
        out.append(
            ValveCommand(
                location=label_loc,
                schedule=tuple((s.time_s, s.opening) for s in v.schedule),
                diameter_m=v.diameter_m,
                stroke_time_s=v.stroke_time_s,
                branch_name=r.branch,
                pipe_index=r.pipe_index,
                section_boundary=r.section,
            )
        )
    return tuple(out)


def _adapter_leaks(spec: CaseSpec) -> tuple:
    """Translate :attr:`CaseSpec.leaks` into adapter ``LeakCommand``s."""
    from fabot.olga.adapter import LeakCommand

    out: list = []
    for lk in spec.leaks:
        r = spec.network.resolve_location(lk.location)
        br = spec.network.branches[0]
        last_pipe_idx = len(br.pipes)
        last_section = br.n_sections(last_pipe_idx)
        if r.pipe_index == 1 and r.section == 1:
            terminal = "inlet"
        elif r.pipe_index == last_pipe_idx and r.section == last_section:
            terminal = "outlet"
        else:
            raise ValueError(
                f"leak location {lk.location!r} resolves to "
                f"PIPE-{r.pipe_index} section {r.section}, but Phase-1 "
                "LEAK emission only supports the inlet or outlet section "
                "of branches[0]."
            )
        out.append(
            LeakCommand(
                label=lk.label,
                location=terminal,
                schedule=tuple((s.time_s, s.opening) for s in lk.schedule),
                diameter_m=lk.diameter_m,
                backpressure_pa=lk.backpressure_pa,
                discharge_coefficient=lk.discharge_coefficient,
                stroke_time_s=lk.stroke_time_s,
            )
        )
    return tuple(out)


def _adapter_chokes(spec: CaseSpec) -> tuple:
    """Translate :attr:`CaseSpec.chokes` into adapter ``ChokeCommand``s."""
    from fabot.olga.adapter import ChokeCommand

    out: list = []
    for ch in spec.chokes:
        r = spec.network.resolve_location(ch.location)
        out.append(
            ChokeCommand(
                label=ch.label,
                branch_name=r.branch,
                pipe_index=r.pipe_index,
                section_boundary=r.section,
                cv_max=ch.cv_max,
                cv_curve=tuple((p.opening, p.cv_norm) for p in ch.cv_curve),
                phase=ch.phase,
                stroke_time_s=ch.stroke_time_s,
                initial_opening=ch.initial_opening,
            )
        )
    return tuple(out)


def _adapter_controllers(spec: CaseSpec) -> tuple:
    """Translate :attr:`CaseSpec.controllers` into ``PidControllerCommand``s.

    Resolves each controller's measurement location (falling back to
    its choke's location when ``measurement_location is None``) and
    synthesizes a stable transmitter label / NETWORKCOMPONENT tag from
    the controller label so the emitter and any downstream CONNECTION
    lines share the exact same identifier.
    """
    from fabot.olga.adapter import PidControllerCommand

    choke_by_label = {ch.label: ch for ch in spec.chokes}
    out: list = []
    for ctl in spec.controllers:
        ch = choke_by_label[ctl.choke]
        meas_loc = (
            ctl.measurement_location
            if ctl.measurement_location is not None
            else ch.location
        )
        r = spec.network.resolve_location(meas_loc)
        out.append(
            PidControllerCommand(
                label=ctl.label,
                choke_label=ctl.choke,
                transmitter_label=f"XMIT_{ctl.label}",
                tag=f"PID_{ctl.label}",
                measurement=ctl.measurement,
                meas_branch_name=r.branch,
                meas_pipe_index=r.pipe_index,
                meas_section=r.section,
                setpoint_kg_s=ctl.setpoint_kg_s,
                gain=ctl.gain,
                integral_time_s=ctl.integral_time_s,
                bias=ctl.bias,
                norm_range=ctl.norm_range,
                stroke_time_s=ctl.stroke_time_s,
                auto_start_time_s=ctl.auto_start_time_s,
            )
        )
    return tuple(out)


# ---------------------------------------------------------------------------
# Output extraction
# ---------------------------------------------------------------------------


def _find_trend_idx(
    data: TplData, variable: str, branch: str, pipe: str, section: int
) -> int | None:
    var_u = variable.upper()
    pipe_u = pipe.upper()
    branch_u = branch.upper()
    sec_str = str(int(section))
    is_branch_scalar = var_u in _BRANCH_SCALAR_TREND_VARS
    for i, v in enumerate(data.variables):
        if v.name.upper() != var_u:
            continue
        # New multi-branch .tpl: branch field populated; require match.
        # Legacy single-branch .tpl: branch field empty; fall through to
        # the location-string check.
        v_branch = (v.branch or "").upper()
        if v_branch and branch_u and v_branch != branch_u:
            continue
        if is_branch_scalar:
            # Branch-scalar variables (LIQC, WATC) carry only a BRANCH
            # tag in the .tpl catalogue — no PIPE / NR. Match on name +
            # branch and ignore any pipe/section from the request.
            return i
        loc = v.location.upper()
        if pipe_u not in loc:
            continue
        parts = [p for p in loc.split(":") if p]
        if parts and parts[-1] == sec_str:
            return i
    return None


def _scalar_value(
    data: TplData | None,
    spec: ScalarRequest,
    case: CaseSpec,
    steady: SteadyResult,
) -> ScalarValue:
    branch, pipe, section = _resolve_location(spec.location, case.network)
    unit = _SCALAR_UNITS.get(spec.variable, "")
    if data is not None:
        idx = _find_trend_idx(data, spec.variable, branch, pipe, section)
        if idx is not None:
            v = float(data.values[-1, idx])
            return ScalarValue(
                value=None if not np.isfinite(v) else v,
                unit=unit, location=spec.location,
            )
    fb = _segment_fallback(spec, pipe, steady)
    if fb is not None:
        value, note = fb
        return ScalarValue(
            value=None if (value is None or not np.isfinite(value)) else float(value),
            unit=unit, location=spec.location, note=note,
        )
    return ScalarValue(
        value=None, unit=unit, location=spec.location,
        note=f"no trend for {spec.variable} at {pipe}:{section}.",
    )


def _segment_fallback(
    spec: ScalarRequest, pipe: str, steady: SteadyResult
) -> tuple[float | None, str | None] | None:
    seg = steady.segments
    var = spec.variable
    try:
        idx = int(pipe.split("-", 1)[1]) - 1
    except (ValueError, IndexError):
        return None
    if not (0 <= idx < len(seg.segment_names)):
        return None
    note = "value taken from SegmentResults (no per-section trend in .tpl)."
    if spec.location == "outlet":
        if var == "PT":
            return float(seg.outlet_pressure_pa), note
        if var == "TM":
            return float(seg.outlet_temperature_K - 273.15), note
    if var == "PT":
        return float(seg.pressure_pa[idx]), note
    if var == "TM":
        return float(seg.temperature_K[idx] - 273.15), note
    if var == "HOL":
        return float(seg.liquid_holdup[idx]), note
    return None


def _profile_rows(
    steady: SteadyResult, variable: str
) -> tuple[tuple[str, ...], list[list[float]], str | None]:
    seg = steady.segments
    if variable == "PT":
        values = seg.pressure_pa
    elif variable == "TM":
        values = seg.temperature_K - 273.15
    elif variable == "HOL":
        values = seg.liquid_holdup
    else:
        raise ValueError(f"unsupported profile variable: {variable!r}")
    rows = [[float(i + 1), float(v)] for i, v in enumerate(values)]
    note = (
        "values are sparse: only segments with explicit TRENDDATA carry "
        "non-NaN values (defaults: first + last pipe; extras pulled from "
        "any scalar/trend locations you requested)."
    )
    return (("segment_index", variable), rows, note)


def nsegment_for(pipe) -> int:
    """Return NSEGMENT for a PipeSpec or PipeSegment.

    Single source of truth shared by the emitter and result-mapping
    helpers. Resolution precedence:

    1. ``pipe.discretisation.lsegment_m`` → ``len(lsegment_m)``.
    2. ``pipe.discretisation.nsegment``   → that integer.
    3. ``pipe.discretisation`` builder fields → call
       :func:`fabot.tools.segmentation_builder.build_lsegment` and use its length.
    4. ``pipe.section_length_m`` (default 100 m) → ``max(1, round(L/s))``.
    """
    d = getattr(pipe, "discretisation", None)
    if d is not None:
        if d.lsegment_m is not None:
            return len(d.lsegment_m)
        if d.nsegment is not None:
            return int(d.nsegment)
        # Builder mode — compute the list to count it.
        from fabot.tools.segmentation_builder import build_lsegment

        segs = build_lsegment(
            pipe.length_m,
            target_length_m=d.target_length_m,
            boundary_in_m=d.boundary_in_m,
            boundary_out_m=d.boundary_out_m,
            grading_factor=d.grading_factor,
            pin_distances_m=d.pin_distances_m,
            min_segment_m=d.min_segment_m,
        )
        return len(segs)
    s = getattr(pipe, "section_length_m", None) or 100.0
    return max(1, int(round(pipe.length_m / s)))


def lsegment_for(pipe) -> tuple[float, ...] | None:
    """Return the explicit per-segment length list for a pipe, or None.

    Returns ``None`` when the pipe is uniform (no ``Discretisation`` or
    only ``nsegment`` / ``section_length_m`` set) — in that case the
    emitter writes a scalar NSEGMENT with no LSEGMENT keyword.
    """
    d = getattr(pipe, "discretisation", None)
    if d is None:
        return None
    if d.lsegment_m is not None:
        return tuple(d.lsegment_m)
    if d.nsegment is not None:
        # Uniform — caller can derive from length_m / nsegment.
        return None
    # Builder mode.
    from fabot.tools.segmentation_builder import build_lsegment

    return build_lsegment(
        pipe.length_m,
        target_length_m=d.target_length_m,
        boundary_in_m=d.boundary_in_m,
        boundary_out_m=d.boundary_out_m,
        grading_factor=d.grading_factor,
        pin_distances_m=d.pin_distances_m,
        min_segment_m=d.min_segment_m,
    )


def _section_to_pipe(pipes) -> list[int]:
    """Return a list mapping global section index → pipe index (0-based).

    Accepts any iterable of objects exposing ``length_m`` and (optionally)
    ``section_length_m`` / ``discretisation`` — PipeSpec or PipeSegment.
    Mirrors :meth:`fabot.olga.network_builder.BranchSpec.n_sections`.
    """
    out: list[int] = []
    for i, p in enumerate(pipes):
        out.extend([i] * nsegment_for(p))
    return out


def _ppl_var_index_for_branch(
    ppl: PplData, variable: str, branch: str
) -> int | None:
    """Find the first variable matching ``variable`` on ``branch``.

    Falls back to the first variable of that name (any branch) when the
    `.ppl` does not carry branch tags (legacy single-branch parser
    output).
    """
    var_u = variable.upper()
    branch_u = (branch or "").upper()
    fallback: int | None = None
    for i, v in enumerate(ppl.variables):
        if v.name.upper() != var_u:
            continue
        v_branch = (v.branch or "").upper()
        if branch_u and v_branch == branch_u:
            return i
        if not v_branch and fallback is None:
            fallback = i
        elif fallback is None:
            fallback = i
    return fallback


def _ppl_section_values_for_branch(
    ppl: PplData, variable: str, branch: str, time_index: int
) -> np.ndarray | None:
    """Per-section values for ``variable`` on ``branch`` at ``time_index``."""
    idx = _ppl_var_index_for_branch(ppl, variable, branch)
    if idx is None:
        return None
    block = ppl.values[idx][time_index]
    var = ppl.variables[idx]
    if var.location_type == "BOUNDARY":
        return 0.5 * (block[:-1] + block[1:])
    return np.asarray(block, dtype=float)


def _profile_rows_from_ppl(
    ppl: PplData,
    variable: str,
    snapshot_times_s: tuple[float, ...] | None,
    branches,
) -> tuple[tuple[str, ...], list[list[float]], str | None]:
    """Build a per-(branch, time, section) profile CSV from a parsed `.ppl`.

    ``branches`` is an iterable of :class:`Branch` (multi-branch domain)
    instances. When ``snapshot_times_s`` is ``None`` only the final time
    step is emitted; otherwise the closest available time index is
    picked for each requested snapshot (with the actual time written
    into the row).
    """
    branch_list = list(branches)
    if snapshot_times_s is None or not snapshot_times_s:
        time_indices = [len(ppl.time_s) - 1]
    else:
        time_indices = [int(np.argmin(np.abs(ppl.time_s - t))) for t in snapshot_times_s]

    rows: list[list[float]] = []
    note: str | None = None
    for branch in branch_list:
        try:
            ppl_branch = next(
                b for b in ppl.branches if b.name.upper() == branch.name.upper()
            )
        except StopIteration:
            ppl_branch = ppl.branches[0]
        centres = ppl_branch.section_centre_m
        section_to_pipe = _section_to_pipe(branch.pipes)
        for ti in time_indices:
            vals = _ppl_section_values_for_branch(ppl, variable, branch.name, ti)
            if vals is None:
                note = f"variable {variable!r} not present in .ppl."
                continue
            n = min(len(vals), len(centres), len(section_to_pipe))
            for k in range(n):
                value = float(vals[k])
                rows.append(
                    [
                        float(ppl.time_s[ti]),
                        float(centres[k]),
                        float(section_to_pipe[k] + 1),
                        value,
                    ]
                )
    if len(branch_list) > 1:
        columns = ("time_s", "distance_m", "pipe_index", "branch", variable)
        # Re-emit rows with branch column inserted (we know rows are
        # generated branch-by-branch in branch_list order).
        rebuilt: list[list[float]] = []
        cursor = 0
        for branch in branch_list:
            try:
                ppl_branch = next(
                    b for b in ppl.branches if b.name.upper() == branch.name.upper()
                )
            except StopIteration:
                ppl_branch = ppl.branches[0]
            section_to_pipe_b = _section_to_pipe(branch.pipes)
            for ti in time_indices:
                vals = _ppl_section_values_for_branch(ppl, variable, branch.name, ti)
                if vals is None:
                    continue
                centres_b = ppl_branch.section_centre_m
                n = min(len(vals), len(centres_b), len(section_to_pipe_b))
                for k in range(n):
                    rebuilt.append(
                        [
                            float(ppl.time_s[ti]),
                            float(centres_b[k]),
                            float(section_to_pipe_b[k] + 1),
                            float(_branch_index(branch_list, branch) + 1),
                            float(vals[k]),
                        ]
                    )
        return (columns, rebuilt, note)
    columns = ("time_s", "distance_m", "pipe_index", variable)
    return (columns, rows, note)


def _branch_index(branch_list, branch) -> int:
    for i, b in enumerate(branch_list):
        if b.name.upper() == branch.name.upper():
            return i
    return 0


def _segments_from_ppl_for_branch(
    ppl: PplData, branch, time_index: int
) -> "SteadyResult":
    """Reconstruct a :class:`SteadyResult` snapshot for one branch.

    Used so the standard KPI block can be computed for both steady and
    transient runs from the same code path.
    """
    from fabot.olga.results import SegmentResults  # local import to avoid cycles

    pipes = list(branch.pipes)
    section_to_pipe = _section_to_pipe(pipes)
    n_pipes = len(pipes)
    p_C = _ppl_section_values_for_branch(ppl, "PT", branch.name, time_index)
    t_C = _ppl_section_values_for_branch(ppl, "TM", branch.name, time_index)
    h = _ppl_section_values_for_branch(ppl, "HOL", branch.name, time_index)
    pressure = np.full(n_pipes, np.nan)
    temperature = np.full(n_pipes, np.nan)
    holdup = np.full(n_pipes, np.nan)
    for i in range(n_pipes):
        for k, pi in enumerate(section_to_pipe):
            if pi == i:
                if p_C is not None:
                    pressure[i] = float(p_C[k])
                if t_C is not None:
                    temperature[i] = float(t_C[k])
                if h is not None:
                    pipe_sections = [
                        kk for kk, pj in enumerate(section_to_pipe) if pj == i
                    ]
                    holdup[i] = float(np.nanmean(h[pipe_sections]))
                break
    last_idx = len(section_to_pipe) - 1
    outlet_p = (
        float(p_C[last_idx]) if p_C is not None and last_idx < len(p_C) else float("nan")
    )
    outlet_t = (
        float(t_C[last_idx]) if t_C is not None and last_idx < len(t_C) else float("nan")
    )
    return SteadyResult(
        case_name=branch.name,
        segments=SegmentResults(
            segment_names=tuple(s.name for s in pipes),
            pressure_pa=pressure,
            temperature_K=temperature + 273.15,
            liquid_holdup=holdup,
            pressure_drop_pa=np.r_[np.diff(pressure), 0.0] * -1.0,
            temperature_drop_K=np.r_[np.diff(temperature), 0.0] * -1.0,
            outlet_pressure_pa=outlet_p,
            outlet_temperature_K=outlet_t + 273.15,
        ),
        workdir=Path("."),
        log_path=None,
        raw_outputs={},
    )


def _segments_from_ppl(
    ppl: PplData, network: Network, pipes: tuple[PipeSpec, ...], time_index: int
) -> "SteadyResult":
    """Legacy single-branch wrapper around :func:`_segments_from_ppl_for_branch`.

    Kept for the steady-result snapshot used by transient KPIs when a
    single-branch network is in play. Multi-branch result parsing in
    :func:`run_case` calls the per-branch helper directly.
    """
    from fabot.domain import Branch

    fake_branch = Branch(
        name=network.name,
        pipes=tuple(
            PipeSegment(
                name=f"PIPE-{i + 1}",
                length_m=p.length_m,
                inner_diameter_m=p.inner_diameter_m,
                wall_thickness_m=p.wall_thickness_m,
                roughness_m=p.roughness_m,
                inclination_deg=p.inclination_deg,
                u_value_W_m2K=p.u_value_W_m2K,
                ambient_temperature_C=p.ambient_temperature_C,
                section_length_m=getattr(p, "section_length_m", None),
                discretisation=getattr(p, "discretisation", None),
            )
            for i, p in enumerate(pipes)
        ),
    )
    snap = _segments_from_ppl_for_branch(ppl, fake_branch, time_index)
    # Replace case_name with the network's so existing tests that check
    # case_name still see the legacy value.
    from fabot.olga.results import SegmentResults
    return SteadyResult(
        case_name=network.name,
        segments=snap.segments,
        workdir=snap.workdir,
        log_path=None,
        raw_outputs={},
    )


def _trend_rows(
    data: TplData, spec: TrendRequest, case: CaseSpec
) -> tuple[tuple[str, ...], list[list[float]], str | None]:
    branch, pipe, section = _resolve_location(spec.location, case.network)
    idx = _find_trend_idx(data, spec.variable, branch, pipe, section)
    if idx is None:
        return (
            ("time_s", spec.variable),
            [],
            f"no trend at {branch}:{pipe}:{section}.",
        )
    rows = [[float(t), float(data.values[k, idx])] for k, t in enumerate(data.time_s)]
    return (("time_s", spec.variable), rows, None)


def _write_csv(path: Path, columns: tuple[str, ...], rows: list[list[float]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(list(columns))
        for r in rows:
            w.writerow(
                ["" if v is None or not np.isfinite(float(v)) else repr(float(v)) for v in r]
            )


def _array_ref(
    path: Path, columns: tuple[str, ...], rows: list[list[float]], note: str | None
) -> ArrayRef:
    preview = tuple(tuple(float(v) for v in r) for r in rows[:5])
    return ArrayRef(path=str(path), columns=columns, n_rows=len(rows), preview=preview, note=note)


# ---------------------------------------------------------------------------
# KPIs (always computed)
# ---------------------------------------------------------------------------


def _safe(v: float) -> float | None:
    return None if not np.isfinite(v) else float(v)


def _kpis_for_pipes(
    steady: SteadyResult, pipes
) -> dict[str, float | None]:
    """Compute the eight standard KPIs from a per-branch SteadyResult.

    ``pipes`` is the iterable of pipes that backs ``steady`` (used for
    geometry — diameter, area, length, U-value, ambient T).
    """
    seg = steady.segments
    pipe_list = list(pipes)
    total_length = sum(p.length_m for p in pipe_list)

    arrival_p = _safe(float(seg.outlet_pressure_pa))
    arrival_t = _safe(float(seg.outlet_temperature_K - 273.15))
    inlet_p = _safe(float(seg.pressure_pa[0])) if len(seg.pressure_pa) else None

    dp_total = (
        inlet_p - arrival_p if (inlet_p is not None and arrival_p is not None) else None
    )
    dp_per_km = (
        dp_total / (total_length / 1000.0)
        if (dp_total is not None and total_length > 0) else None
    )

    holdup_arr = np.asarray(seg.liquid_holdup, dtype=float)
    finite = holdup_arr[np.isfinite(holdup_arr)]
    max_h = float(finite.max()) if finite.size else None
    mean_h = float(finite.mean()) if finite.size else None

    inv = 0.0
    inv_any = False
    for i, pipe in enumerate(pipe_list):
        h = float(seg.liquid_holdup[i])
        if not np.isfinite(h):
            continue
        inv += pipe.cross_section_area_m2 * pipe.length_m * h
        inv_any = True

    q_loss = 0.0
    q_any = False
    for i, pipe in enumerate(pipe_list):
        t_K = float(seg.temperature_K[i])
        if not np.isfinite(t_K):
            continue
        dt = (t_K - 273.15) - pipe.ambient_temperature_C
        q_loss += pipe.u_value_W_m2K * math.pi * pipe.inner_diameter_m * pipe.length_m * dt
        q_any = True

    return {
        "arrival_pressure_pa": arrival_p,
        "arrival_temperature_C": arrival_t,
        "total_pressure_drop_pa": dp_total,
        "pressure_drop_per_km_pa": dp_per_km,
        "max_segment_holdup": max_h,
        "mean_holdup": mean_h,
        "liquid_inventory_m3": inv if inv_any else None,
        "total_heat_loss_W": q_loss if q_any else None,
    }


def _kpis(steady: SteadyResult, network: Network) -> dict[str, float | None]:
    """Legacy single-branch KPI computation."""
    return _kpis_for_pipes(steady, network.segments)


def _aggregate_kpis(
    per_branch: dict[str, "BranchKpis"], mb_network: MultiBranchNetwork
) -> dict[str, float | None]:
    """Aggregate per-branch KPIs into the flat top-level KPI shape.

    Single-branch case: identical to that branch's KPIs (back-compat).
    Multi-branch:
    * ``arrival_*`` and pressure-drop KPIs report the **first** branch
      (matches the legacy single-branch shape; per-outlet detail lives
      in ``per_branch``).
    * ``mean_holdup`` is length-weighted across all branches.
    * ``max_segment_holdup`` is the max over branches.
    * ``liquid_inventory_m3`` and ``total_heat_loss_W`` are summed.
    """
    if not per_branch:
        return {
            "arrival_pressure_pa": None,
            "arrival_temperature_C": None,
            "total_pressure_drop_pa": None,
            "pressure_drop_per_km_pa": None,
            "max_segment_holdup": None,
            "mean_holdup": None,
            "liquid_inventory_m3": None,
            "total_heat_loss_W": None,
        }
    first_name = mb_network.branches[0].name
    first = per_branch.get(first_name) or next(iter(per_branch.values()))

    # Length-weighted mean holdup; max over all.
    weighted_num = 0.0
    weight = 0.0
    max_h: float | None = None
    inv_sum: float | None = None
    q_sum: float | None = None
    for branch in mb_network.branches:
        bk = per_branch.get(branch.name)
        if bk is None:
            continue
        if bk.mean_holdup is not None:
            length = sum(p.length_m for p in branch.pipes)
            weighted_num += bk.mean_holdup * length
            weight += length
        if bk.max_segment_holdup is not None:
            max_h = bk.max_segment_holdup if max_h is None else max(max_h, bk.max_segment_holdup)
        if bk.liquid_inventory_m3 is not None:
            inv_sum = bk.liquid_inventory_m3 if inv_sum is None else inv_sum + bk.liquid_inventory_m3
        if bk.total_heat_loss_W is not None:
            q_sum = bk.total_heat_loss_W if q_sum is None else q_sum + bk.total_heat_loss_W

    mean_h = weighted_num / weight if weight > 0 else None
    return {
        "arrival_pressure_pa": first.arrival_pressure_pa,
        "arrival_temperature_C": first.arrival_temperature_C,
        "total_pressure_drop_pa": first.total_pressure_drop_pa,
        "pressure_drop_per_km_pa": first.pressure_drop_per_km_pa,
        "max_segment_holdup": max_h,
        "mean_holdup": mean_h,
        "liquid_inventory_m3": inv_sum,
        "total_heat_loss_W": q_sum,
    }


def _transient_kpi(
    data: TplData | None, req: TransientKpiRequest, case: CaseSpec
) -> float | None:
    """First-passage time for ``req.variable`` at ``req.location``.

    Returns linearly-interpolated time of the first sample that crosses
    ``req.threshold`` from the side specified by ``req.direction``, or
    ``None`` if the threshold is never reached. Includes a sample at t=0
    that already satisfies the predicate (returns 0.0 in that case).
    """
    if data is None:
        return None
    branch, pipe, section = _resolve_location(req.location, case.network)
    idx = _find_trend_idx(data, req.variable, branch, pipe, section)
    if idx is None:
        return None
    series = data.values[:, idx]
    times = data.time_s
    if series.size == 0:
        return None
    predicate = series < req.threshold if req.direction == "below" else series > req.threshold
    if predicate[0]:
        return float(times[0])
    for k in range(1, len(series)):
        if predicate[k]:
            # Linear interpolation between k-1 and k.
            y0, y1 = float(series[k - 1]), float(series[k])
            t0, t1 = float(times[k - 1]), float(times[k])
            if y1 == y0:
                return t1
            frac = (req.threshold - y0) / (y1 - y0)
            return t0 + frac * (t1 - t0)
    return None


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def _pre_run_advisories(spec: CaseSpec) -> list[str]:
    """Compute non-fatal advisories before launching OLGA.

    Currently emits:

    * **Residence-time vs end_time_s** — for steady cases, if the
      configured ``end_time_s`` is shorter than ``2 × t_residence``
      the post-STEADYSTATE dynamic stage probably won't have washed
      out the steady-seeding artifacts. See
      :mod:`fabot.tools.residence_estimator` for the rationale.

    Continuation runs (``restart_from`` set) skip the residence
    advisory because they re-use a settled state from a prior run
    and the user is presumably tacking on extra dynamic time on
    purpose.
    """
    out: list[str] = []
    is_transient = spec.transient is not None

    # Residence-time advisory: only relevant for cold steady starts.
    if not is_transient and spec.restart_from is None:
        try:
            from fabot.tools.residence_estimator import (
                DEFAULT_END_TIME_MULTIPLIER,
                estimate_residence_time,
            )

            est = estimate_residence_time(spec)
            if est is not None and not (
                est.t_residence_s != est.t_residence_s  # NaN
            ):
                recommended = est.recommended_end_time_s(
                    DEFAULT_END_TIME_MULTIPLIER
                )
                if spec.end_time_s < recommended:
                    out.append(
                        f"end_time_s={spec.end_time_s:.0f} s is shorter "
                        f"than the recommended {recommended:.0f} s "
                        f"(={DEFAULT_END_TIME_MULTIPLIER:g} × t_residence). "
                        f"{est.note} Risk: KPIs drawn off a transient "
                        f"still propagating through the line. Either set "
                        f"end_time_s ≥ {recommended:.0f} s, or continue "
                        f"this run from its .rsw with extra dynamic time."
                    )
        except Exception as exc:  # noqa: BLE001
            # Defensive: a defect in the estimator must never block
            # an OLGA run. Emit the failure as an advisory instead.
            out.append(
                f"residence-time advisory skipped: "
                f"{type(exc).__name__}: {exc}"
            )

    if is_transient and spec.restart_snapshots is None:
        decision_bearing = spec.hydrate_curve is not None or spec.end_time_s >= 6 * 3600
        if decision_bearing:
            out.append(
                "restart_snapshots omitted on a decision-bearing transient. "
                "The runner will write hourly restart chunks by default, but "
                "operational handoff times (cooldown checks, blowdown triggers, "
                "restart holds) should be listed explicitly so downstream "
                "chains can seed from the intended state."
            )

    return out



def run_case(spec: CaseSpec, adapter: OlgaAdapter, workdir: Path) -> CaseResult:
    """Run ``spec`` against ``adapter``; return a :class:`CaseResult`.

    Dispatch:

    * ``spec.transient is None`` → steady run via ``adapter.run_steady``.
    * ``spec.transient`` set → transient run via ``adapter.run_transient``;
      KPIs and steady-style profile rows are reconstructed from the final
      ``.ppl`` snapshot, plus any ``profile_snapshots_s`` are emitted as
      additional rows in the same profile CSVs and any
      :class:`TransientKpiRequest` entries are evaluated on the trends.

    Side files (``profile_<name>.csv``, ``trend_<name>.csv``) are written
    into ``workdir`` next to the OLGA outputs.
    """
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    # Cross-project restart guard (Phase 4A.8). Raises before any adapter
    # work; ad-hoc / scratch runs without canonical layout are no-ops.
    from fabot.olga.restart_validator import validate_restart_parent_project

    validate_restart_parent_project(spec, workdir)
    t0 = time.perf_counter()
    is_transient = spec.transient is not None
    end_time_s_absolute = spec.start_time_s + spec.end_time_s
    advisories: list[str] = list(_pre_run_advisories(spec))
    restart_write_abs: tuple[float, ...] = _resolve_restart_write_times(spec)
    try:
        mb_network, network, fluid = _materialize(spec)
        if is_transient:
            tcase = TransientCase(
                name=spec.name,
                network=mb_network,
                fluid=fluid,
                end_time_s=spec.end_time_s,
                boundary_schedule=_schedule_frames(spec),
                extra_trend_points=_required_trend_points_per_branch(spec),
                valves=_adapter_valves(spec),
                leaks=_adapter_leaks(spec),
                chokes=_adapter_chokes(spec),
                controllers=_adapter_controllers(spec),
                restart_from=spec.restart_from,
                start_time_s=spec.start_time_s,
                restart_write_times=restart_write_abs,
                dt_max_s=spec.numerics.max_dt_s,
                dt_min_s=spec.numerics.min_dt_s,
                dt_start_s=spec.numerics.dt_start_s,
                extra_fluids=tuple(spec.extra_fluids),
            )
            transient: TransientResult = adapter.run_transient(tcase, workdir=workdir)
            raw_outputs = transient.raw_outputs
            log_summary = transient.log_summary
            log_path = transient.log_path
        else:
            scase = SteadyCase(
                name=spec.name,
                network=mb_network,
                fluid=fluid,
                extra_trend_points=_required_trend_points_per_branch(spec),
                valves=_adapter_valves(spec),
                leaks=_adapter_leaks(spec),
                chokes=_adapter_chokes(spec),
                controllers=_adapter_controllers(spec),
                end_time_s=spec.end_time_s,
                dt_max_s=spec.numerics.max_dt_s,
                dt_min_s=spec.numerics.min_dt_s,
                dt_start_s=spec.numerics.dt_start_s,
                extra_fluids=tuple(spec.extra_fluids),
            )
            steady: SteadyResult = adapter.run_steady(scase, workdir=workdir)
            raw_outputs = steady.raw_outputs
            log_summary = steady.log_summary
            log_path = steady.log_path
    except Exception as exc:  # noqa: BLE001
        # Best-effort: even if the adapter raised, scan the workdir for
        # any log file opi.exe may have flushed so the agent sees the
        # WARNING/ERROR lines that preceded the crash.
        fail_log_path, fail_summary = _scan_workdir_log(workdir)
        fail_error = f"{type(exc).__name__}: {exc}"
        fail_numerics = evaluate_numerics(workdir) if fail_log_path else None
        return CaseResult(
            name=spec.name,
            status="failed",
            workdir=str(workdir),
            duration_s=time.perf_counter() - t0,
            error=fail_error,
            mode="transient" if is_transient else "steady",
            start_time_s=spec.start_time_s,
            end_time_s_absolute=end_time_s_absolute,
            restart_parent=str(spec.restart_from) if spec.restart_from else None,
            case_uid=spec.case_uid,
            warnings=advisories + list(fail_summary.messages),
            log_path=str(fail_log_path) if fail_log_path else None,
            olga_messages=list(fail_summary.messages),
            olga_progress_pct=fail_summary.final_progress_pct,
            olga_normal_stop=fail_summary.normal_stop,
            dashboard_url=_dashboard_url_for(workdir),
            numerics_health=fail_numerics,
            physical_validity=_physical_validity_for(
                status="failed",
                error=fail_error,
                kpis={},
                warnings_=advisories + list(fail_summary.messages),
                numerics_health=fail_numerics,
            ),
        )

    tpl_path = raw_outputs.get("tpl")
    ppl_path = raw_outputs.get("ppl")
    tpl_data: TplData | None = parse_tpl(tpl_path) if tpl_path is not None else None
    ppl_data: PplData | None = None
    if ppl_path is not None:
        try:
            ppl_data = parse_ppl(ppl_path)
        except (ValueError, FileNotFoundError):
            ppl_data = None

    # Build a per-branch SegmentResults snapshot (multi-branch result
    # parsing). For steady runs the legacy adapter still returns a flat
    # SteadyResult tied to the first branch; we override it from the
    # `.ppl` so the per-branch dict is populated for every branch.
    per_branch_snap: dict[str, SteadyResult] = {}
    if ppl_data is not None:
        if is_transient:
            ppl_time_idx = len(ppl_data.time_s) - 1
        else:
            ppl_time_idx = len(ppl_data.time_s) - 1
        for branch in mb_network.branches:
            try:
                per_branch_snap[branch.name] = _segments_from_ppl_for_branch(
                    ppl_data, branch, ppl_time_idx,
                )
            except Exception:  # noqa: BLE001 — defensive against odd .ppl
                continue

    # Pick the snapshot used by scalar fallbacks + the legacy KPI shape.
    # Prefer the first branch's per-ppl snapshot when present (covers
    # both steady and transient cleanly); fall back to the adapter's
    # SteadyResult for steady runs without a .ppl.
    first_branch_name = mb_network.branches[0].name
    if first_branch_name in per_branch_snap:
        seg_snapshot = per_branch_snap[first_branch_name]
    elif not is_transient:
        seg_snapshot = steady  # type: ignore[has-type]
    else:
        # Transient run with no .ppl — fall back to a NaN-padded SteadyResult
        # so KPI logic still runs and returns Nones gracefully.
        from fabot.olga.results import SegmentResults
        n = len(network)
        seg_snapshot = SteadyResult(
            case_name=network.name,
            segments=SegmentResults(
                segment_names=tuple(s.name for s in network.segments),
                pressure_pa=np.full(n, np.nan),
                temperature_K=np.full(n, np.nan),
                liquid_holdup=np.full(n, np.nan),
                pressure_drop_pa=np.zeros(n),
                temperature_drop_K=np.zeros(n),
                outlet_pressure_pa=float("nan"),
                outlet_temperature_K=float("nan"),
            ),
            workdir=workdir,
            log_path=None,
            raw_outputs={},
        )

    scalars: dict[str, ScalarValue] = {}
    for s in spec.scalars:
        scalars[s.name] = _scalar_value(tpl_data, s, spec, seg_snapshot)

    profiles: dict[str, ArrayRef] = {}
    # User writes profile_snapshots_s in case-local (0-based) time.
    # OLGA's .ppl carries ABSOLUTE chain time (every restart accumulates
    # the parent .ppl's time history), so we must offset by start_time_s
    # before looking up the closest .ppl frame. Without this offset, every
    # snapshot < (next-frame-after-start_time) collapses to the first .ppl
    # row, hiding the entire early transient.
    if is_transient and spec.transient:
        raw_snaps = spec.transient.profile_snapshots_s
        snapshot_times = (
            tuple(t + spec.start_time_s for t in raw_snaps) if raw_snaps else None
        )
    else:
        snapshot_times = None
    for p in spec.profiles:
        if ppl_data is not None:
            cols, rows, note = _profile_rows_from_ppl(
                ppl_data, p.variable, snapshot_times, mb_network.branches,
            )
        else:
            cols, rows, note = _profile_rows(seg_snapshot, p.variable)
        path = workdir / f"profile_{p.name}.csv"
        _write_csv(path, cols, rows)
        profiles[p.name] = _array_ref(path, cols, rows, note)

    trends: dict[str, ArrayRef] = {}
    for tr in spec.trends:
        if tpl_data is None:
            cols2: tuple[str, ...] = ("time_s", tr.variable)
            rows2: list[list[float]] = []
            note2: str | None = "no .tpl produced."
        else:
            cols2, rows2, note2 = _trend_rows(tpl_data, tr, spec)
        path = workdir / f"trend_{tr.name}.csv"
        _write_csv(path, cols2, rows2)
        trends[tr.name] = _array_ref(path, cols2, rows2, note2)

    transient_kpis: dict[str, float | None] = {}
    if is_transient and spec.transient is not None:
        for req in spec.transient.kpis:
            transient_kpis[req.name] = _transient_kpi(tpl_data, req, spec)

    hydrate_result: HydrateMarginResult | None = None
    if spec.hydrate_curve is not None and is_transient and ppl_data is not None:
        try:
            hydrate_result = evaluate_hydrate_margin(
                ppl_data,
                spec.hydrate_curve,
                out_csv=workdir / "hydrate_margin_grid.csv",
            )
        except (ValueError, KeyError):
            hydrate_result = None

    # Compute per-branch KPIs from the per-ppl snapshots, then aggregate.
    per_branch_kpis: dict[str, BranchKpis] = {}
    for branch in mb_network.branches:
        snap = per_branch_snap.get(branch.name)
        if snap is None:
            # No per-branch snapshot (steady fallback) — use the legacy KPIs
            # for the first branch only; leave the rest empty.
            if branch.name == first_branch_name and not is_transient:
                kpi_dict = _kpis_for_pipes(seg_snapshot, branch.pipes)
                per_branch_kpis[branch.name] = BranchKpis(**kpi_dict)
            continue
        kpi_dict = _kpis_for_pipes(snap, branch.pipes)
        per_branch_kpis[branch.name] = BranchKpis(**kpi_dict)

    if per_branch_kpis:
        kpis_top = _aggregate_kpis(per_branch_kpis, mb_network)
    else:
        kpis_top = _kpis(seg_snapshot, network)

    combined_warnings = advisories + list(log_summary.messages)
    numerics_health = evaluate_numerics(workdir)
    physical_validity = _physical_validity_for(
        status="ok",
        error=None,
        kpis=kpis_top,
        warnings_=combined_warnings,
        numerics_health=numerics_health,
    )

    return CaseResult(
        name=spec.name,
        status="ok",
        workdir=str(workdir),
        duration_s=time.perf_counter() - t0,
        mode="transient" if is_transient else "steady",
        kpis=kpis_top,
        transient_kpis=transient_kpis,
        scalars=scalars,
        profiles=profiles,
        trends=trends,
        hydrate=hydrate_result,
        per_branch=per_branch_kpis,
        restart_file=str(raw_outputs["rsw"]) if "rsw" in raw_outputs else None,
        restart_parent=str(spec.restart_from) if spec.restart_from else None,
        start_time_s=spec.start_time_s,
        end_time_s_absolute=end_time_s_absolute,
        case_uid=spec.case_uid,
        restart_artefacts=_build_restart_artefacts(spec, restart_write_abs),
        warnings=combined_warnings,
        log_path=str(log_path) if log_path else None,
        olga_messages=list(log_summary.messages),
        olga_progress_pct=log_summary.final_progress_pct,
        olga_normal_stop=log_summary.normal_stop,
        dashboard_url=_dashboard_url_for(workdir),
        numerics_health=numerics_health,
        physical_validity=physical_validity,
    )


__all__ = [
    "ArrayRef",
    "BoundaryConditions",
    "CaseResult",
    "CaseSpec",
    "PipeSpec",
    "PhysicalValidity",
    "ProfileRequest",
    "RestartArtefact",
    "ScalarRequest",
    "ScalarValue",
    "TransientKpiRequest",
    "TransientSpec",
    "TransientStep",
    "TrendRequest",
    "ValveSpec",
    "ValveStep",
    "make_single_branch_network",
    "run_case",
]
