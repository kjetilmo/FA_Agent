"""Abstract OLGA adapter interface."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path

from fabot.domain import Fluid, MultiBranchNetwork
from fabot.olga.results import SteadyResult, TransientResult


@dataclass(frozen=True)
class ValveCommand:
    """A section-boundary valve attached to one section boundary of a branch.

    The case builder turns this into a single ``VALVE ... MODEL=HYDROVALVE``
    line inside the FLOWPATH block of the matching branch.

    Two addressing modes:

    1. **Legacy** — ``location`` is ``"inlet"`` or ``"outlet"`` and
       ``branch_name`` / ``pipe_index`` / ``section_boundary`` are all
       ``None``. The emitter resolves "inlet" → first branch, PIPE-1
       boundary 1 and "outlet" → first branch, last pipe last boundary.
       This is the path covered by single-branch back-compat tests.
    2. **Resolved** — ``branch_name`` (case-sensitive), ``pipe_index``
       (1-based) and ``section_boundary`` (1..N+1 where N is the pipe's
       NSEGMENT) are all set. ``location`` carries a human label used
       only to build the OLGA ``LABEL=`` value (typically "inlet",
       "outlet", or "MID-{branch}-P{n}-S{b}"). This path is used by
       :func:`fabot.olga.case_runner._adapter_valves` so any branch + any section
       boundary can host a valve.
    """

    location: str  # human label for OLGA LABEL= (e.g. "inlet", "outlet").
    schedule: tuple[tuple[float, float], ...]   # ((t, opening), ...)
    diameter_m: float | None = None
    stroke_time_s: float = 1.0
    branch_name: str | None = None
    pipe_index: int | None = None
    section_boundary: int | None = None


@dataclass(frozen=True)
class LeakCommand:
    """A LEAK orifice attached to one section of the flowpath.

    Renders as a single ``LEAK ...`` line inside the FLOWPATH block
    (OLGA `LEAK` keyword — see ``.github/instructions/fa-olga-reference.instructions.md``).
    Phase-1 emission only honours ``location in ("inlet", "outlet")``.
    """

    label: str
    location: str  # "inlet" | "outlet"
    schedule: tuple[tuple[float, float], ...]   # ((t, opening), ...)
    diameter_m: float
    backpressure_pa: float
    discharge_coefficient: float = 1.0
    stroke_time_s: float = 1.0


@dataclass(frozen=True)
class ChokeCommand:
    """A CV-curve choke attached to one section boundary of a branch.

    Renders as a top-level ``TABLE LABEL="CV_<label>", XVARIABLE=OPEN,
    YVARIABLE=CV, POINT=(o, cv_max*cv_norm, ...)`` plus a ``VALVE
    LABEL="<label>", MODEL=HYDROVALVE, PIPE="PIPE-N",
    SECTIONBOUNDARY=B, OPENING=<initial_opening>, TABLE="CV_<label>",
    PHASE=<phase>`` line inside the FLOWPATH block of the host branch.

    The label is user-provided (see :class:`fabot.olga.case_runner.ChokeSpec`)
    and is used verbatim as the OLGA ``LABEL=``; the case-runner
    validator already enforces uniqueness across the case.

    ``cv_curve`` is the normalised ``((opening, cv_norm), ...)`` table
    with ``opening in [0, 1]`` and ``cv_norm in [0, 1]``. The emitter
    multiplies ``cv_norm`` by ``cv_max`` to produce the absolute CV
    values in OLGA's default flow-coefficient unit (USGPM at 1 psi
    water-equivalent).
    """

    label: str
    branch_name: str
    pipe_index: int
    section_boundary: int
    cv_max: float
    cv_curve: tuple[tuple[float, float], ...]
    phase: str  # "LIQUID" | "GAS"
    stroke_time_s: float = 5.0
    initial_opening: float = 1.0


@dataclass(frozen=True)
class PidControllerCommand:
    """A PID controller wired to a :class:`ChokeCommand` via a TRANSMITTER.

    Renders as three keyword blocks:

    * ``TRANSMITTER LABEL="<transmitter_label>", VARIABLE=<measurement>,
      PIPE="PIPE-N", SECTION=k`` inside the FLOWPATH block of
      ``meas_branch_name``.
    * Top-level ``NETWORKCOMPONENT TYPE=PIDCONTROLLER, TAG=<tag>``
      block carrying the PID gains, bias, norm range, stroke time, and
      a two-row ``MODE=(MANUAL, AUTOMATIC)`` schedule that flips at
      ``auto_start_time_s`` (steady runs collapse to MANUAL).
    * Two top-level ``CONNECTION TERMINALS = (...)`` lines wiring
      transmitter → controller → choke.

    The case-runner validator has already enforced that
    ``choke_label`` matches an existing :class:`ChokeCommand.label` and
    that the host branch carries no MASSFLOW source.
    """

    label: str
    choke_label: str
    transmitter_label: str
    tag: str
    measurement: str  # "GT" | "GG" | "GLT"
    meas_branch_name: str
    meas_pipe_index: int
    meas_section: int
    setpoint_kg_s: float
    gain: float
    integral_time_s: float
    bias: float
    norm_range: float
    stroke_time_s: float
    auto_start_time_s: float


@dataclass(frozen=True)
class SteadyCase:
    """Inputs needed for a single steady-state OLGA run.

    The network carries everything the emitter needs: pipe geometry,
    inlet sources (with their static rates / IPRs), and the outlet
    pressure node(s). ``extra_trend_points`` lets the caller request
    additional ``TRENDDATA`` lines beyond the builder's defaults
    (PIPE-1 + last-pipe at section 1) and is keyed per branch:
    ``{branch_name: ((pipe_label, section), ...)}``.
    """

    name: str
    network: MultiBranchNetwork
    fluid: Fluid
    options: dict[str, str] = field(default_factory=dict)
    extra_trend_points: dict[str, tuple[tuple[str, int], ...]] = field(
        default_factory=dict
    )
    valves: tuple[ValveCommand, ...] = ()
    leaks: tuple[LeakCommand, ...] = ()
    chokes: tuple[ChokeCommand, ...] = ()
    controllers: tuple[PidControllerCommand, ...] = ()
    # Post-STEADYSTATE integration horizon. OLGA still runs a short
    # dynamic stage after the steady pre-solver; ``end_time_s`` sets
    # ``INTEGRATION ENDTIME`` for that stage. Default 600 s preserves
    # the legacy hard-coded value.
    end_time_s: float = 600.0
    # Integration knobs. ``dt_max_s=None`` keeps the legacy 5.0 s default
    # for steady cases; the other two map directly onto OLGA MINDT/DTSTART.
    dt_max_s: float | None = None
    dt_min_s: float = 0.001
    dt_start_s: float = 0.01
    extra_fluids: tuple = ()
    """Secondary :class:`BlackOilFluid` feeds emitted alongside
    ``fluid``. Sources whose ``feed_label`` names one of these inject
    that feed instead of the primary (typical use: gas-lift gas or MEG
    into a multi-source network)."""


@dataclass(frozen=True)
class BoundaryFrame:
    """One row of a transient boundary schedule.

    ``None`` fields mean *hold the previous value*; the multibranch
    emitter forward-fills per-source before writing the OLGA TIME=(...)
    arrays.

    ``source`` mirrors :attr:`fabot.olga.case_runner.TransientStep.source`:
    ``None`` means the row is global (broadcasts to every MASSFLOW
    source for inlet fields, and is the only carrier of
    ``outlet_pressure_pa``); a string names a specific MASSFLOW source
    whose inlet fields are the only ones this row affects.
    """

    time_s: float
    inlet_mass_flow_kg_s: float | None = None
    inlet_temperature_C: float | None = None
    inlet_gas_mass_fraction: float | None = None
    outlet_pressure_pa: float | None = None
    source: str | None = None


@dataclass(frozen=True)
class TransientCase:
    """Inputs needed for a transient OLGA run.

    The network carries the steady seed (each MASSFLOW source's
    ``mass_flow_kg_s`` / ``temperature_C`` / ``gas_mass_fraction``
    becomes the schedule's t=0 default; the outlet PRESSURE node carries
    the steady outlet pressure). ``boundary_schedule`` then overrides
    those values over time. Forward-fill semantics: any unset
    BoundaryFrame field inherits from the previous frame, with the very
    first frame falling back to the network's static state.

    Restart support:

    * ``restart_from`` — absolute path to a parent ``.rsw`` to read at the
      start of the run. The case builder copies the file next to the
      genkey and emits ``RESTART READFILE=ON, FILE=...``.
    * ``start_time_s`` — the absolute simulation time at which this run
      begins on the global chain timeline. The builder offsets every
      schedule ``time_s`` by this value (so users author schedules
      relative to the start of *this* run) and sets
      ``INTEGRATION ENDTIME = start_time_s + end_time_s``.
    """

    name: str
    network: MultiBranchNetwork
    fluid: Fluid
    end_time_s: float
    boundary_schedule: tuple[BoundaryFrame, ...] = ()
    extra_trend_points: dict[str, tuple[tuple[str, int], ...]] = field(
        default_factory=dict
    )
    valves: tuple[ValveCommand, ...] = ()
    leaks: tuple[LeakCommand, ...] = ()
    chokes: tuple[ChokeCommand, ...] = ()
    controllers: tuple[PidControllerCommand, ...] = ()
    options: dict[str, str] = field(default_factory=dict)
    restart_from: Path | None = None
    start_time_s: float = 0.0
    restart_write_times: tuple[float, ...] = ()
    """Absolute simulation times (s) for extra ``.rsw`` snapshots. Empty
    keeps OLGA's default two chunks (init + final)."""
    # Integration knobs. ``dt_max_s=None`` keeps the legacy
    # ``max(1.0, end_time_s/200)`` default for transient cases.
    dt_max_s: float | None = None
    dt_min_s: float = 0.001
    dt_start_s: float = 0.01
    extra_fluids: tuple = ()
    """Secondary :class:`BlackOilFluid` feeds emitted alongside
    ``fluid``. See :class:`SteadyCase.extra_fluids`."""


class OlgaAdapter(ABC):
    """Abstract OLGA back-end. Concrete implementations live next door."""

    @abstractmethod
    def run_steady(self, case: SteadyCase, *, workdir: Path) -> SteadyResult:
        """Execute a steady-state run and return the parsed result."""

    @abstractmethod
    def run_transient(self, case: TransientCase, *, workdir: Path) -> TransientResult:
        """Execute a transient run and return the parsed result."""
