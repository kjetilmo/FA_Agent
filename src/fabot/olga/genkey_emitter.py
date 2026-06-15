"""OLGA genkey emitter for :class:`MultiBranchNetwork` (Phase 12.3).

This is the **only** genkey emitter in v2 — :mod:`fabot.olga.genkey_builder`
is now a thin facade that delegates here. Both steady and transient runs
go through :func:`render_multibranch_genkey`.

Grammar verified by spike (May 5 2026) against three OLGA-shipped
samples; see ``.github/instructions/fa-olga-reference.instructions.md`` for the
keyword reference and ``runs/spike-emit-verify/`` for an end-to-end
test of the multi-branch output. Live `opi.exe` accepts the emitted
genkey and runs to NORMAL STOP.

Design choices:

* Inlet MASSFLOW boundaries are emitted as ``SOURCE`` keywords inside
  the hosting FLOWPATH (not promoted to ``NODE TYPE=MASSFLOW``). This
  matches the legacy emitter's working idiom and unifies steady and
  transient: a transient SOURCE accepts ``TIME=()/MASSFLOW=()`` arrays
  while ``NODE TYPE=MASSFLOW`` does not in OLGA 2025.1.x.
* PRESSUREDRIVEN sources emit a ``LINEAR`` library object plus a
  ``POSITION`` and ``RESERVOIRCONTACT`` inside the FLOWPATH.
* INFLOWRELATION sources emit a ``TABLE`` + ``TABULAR`` library object;
  the table is converted from absolute (P, q) to (DELTAP, q) with
  ``P_res = max(pressure_pa_table)``.
* Junction nodes use ``TYPE=INTERNAL`` (OLGA's spelling — not
  ``JUNCTION``).
* The outlet PRESSURE node carries ``GASFRACTION``,
  ``TOTALWATERFRACTION``, ``FLUID`` for back-flow boundary
  composition, mirroring the legacy emitter exactly.
"""

from __future__ import annotations

from dataclasses import dataclass

from fabot.domain import (
    Branch,
    Fluid,
    MultiBranchNetwork,
    Node,
    PipeSegment,
    SourceKind,
    SourceState,
)
from fabot.domain.fluid import BlackOilFluid, TabFluid
from fabot.olga.adapter import (
    BoundaryFrame,
    ChokeCommand,
    LeakCommand,
    PidControllerCommand,
    ValveCommand,
)


_DEFAULT_TREND_VARS = ("PT", "TM", "HOL", "QLT", "QG", "GT", "GG", "GL")
_DEFAULT_PROFILE_VARS = ("PT", "TM", "HOL", "QLT", "QG", "ID")
# Branch-scalar trend variables — emitted on a bare per-branch
# ``TRENDDATA VARIABLE=(...)`` line (no PIPE / SECTION qualifier).
# OLGA writes one value per branch per time step. Always-on so every
# case carries inventory time series for free; fabot.olga.case_runner treats them
# as branch-level trends and resolves requests by branch only.
_DEFAULT_BRANCH_SCALAR_VARS = ("LIQC", "WATC")

_NODE_KIND_TO_OLGA = {
    "pressure": "PRESSURE",
    "closed": "CLOSED",
    "junction": "INTERNAL",
}


@dataclass(frozen=True)
class MultiBranchRenderOptions:
    """Render-time knobs.

    All fields except ``end_time_s`` have working defaults that match
    the legacy emitter byte-for-byte for single-branch steady cases.
    """

    end_time_s: float = 600.0
    dt_max_s: float = 5.0
    dt_min_s: float = 0.001
    dt_start_s: float = 0.01
    extra_trend_points: dict[str, tuple[tuple[str, int], ...]] | None = None
    """Per-branch extra TREND points: ``{branch_name: ((pipe_label, sec), ...)}``."""
    valves: tuple[ValveCommand, ...] = ()
    """Section-boundary HYDROVALVE commands, addressed by ``"inlet"`` / ``"outlet"``."""
    leaks: tuple[LeakCommand, ...] = ()
    """Section-bounded LEAK commands, addressed by ``"inlet"`` / ``"outlet"``."""
    chokes: tuple[ChokeCommand, ...] = ()
    """CV-curve chokes: top-level TABLE + a VALVE-with-TABLE inside the FLOWPATH."""
    controllers: tuple[PidControllerCommand, ...] = ()
    """PID controllers: per-branch TRANSMITTER + top-level PIDCONTROLLER + CONNECTION."""
    restart_filename: str | None = None
    """Local ``.rsw`` filename (relative to the genkey workdir) for chain restart."""
    start_time_s: float = 0.0
    """Absolute simulation time at which this run begins (chain-aware)."""
    schedule: tuple[BoundaryFrame, ...] | None = None
    """Transient boundary schedule. ``None`` → steady single-row from network sources."""
    restart_write_times: tuple[float, ...] = ()
    """Absolute simulation times (s) at which to write extra ``.rsw`` snapshots.

    Empty tuple ⇒ rely on OLGA's two default chunks (init + final). Non-empty ⇒
    emit ``RESTART WRITE=APPEND, WRITETIME=(t1,t2,...) s``. Only valid for
    transient runs (``schedule`` is not ``None``)."""
    case_name: str = "case"
    extra_fluids: tuple[BlackOilFluid, ...] = ()
    """Secondary BLACKOILFEED entries emitted into the fluid library
    alongside the primary fluid. Sources whose ``feed_label`` names one
    of these inject that feed instead of the primary (typical use:
    gas-lift gas or MEG into a multi-source network). Only meaningful
    when the primary fluid is a :class:`BlackOilFluid`; ignored otherwise."""


def _flowpath_tag(branch_name: str) -> str:
    return f"FP_{branch_name.upper()}"


def _node_tag(node_name: str) -> str:
    return f"NODE_{node_name.upper()}"


def _ipr_lib_tag(source_name: str) -> str:
    return f"IPR_{source_name.upper()}"


def _ipr_pos_tag(source_name: str) -> str:
    return f"POS_{source_name.upper()}"


def _ipr_contact_tag(source_name: str) -> str:
    return f"RC_{source_name.upper()}"


def _ipr_table_tag(source_name: str) -> str:
    return f"TBL_{source_name.upper()}"


def render_multibranch_genkey(
    network: MultiBranchNetwork,
    fluid: Fluid,
    *,
    options: MultiBranchRenderOptions | None = None,
) -> str:
    """Render an OLGA genkey for a :class:`MultiBranchNetwork`.

    When ``options.schedule`` is ``None`` (default) emits a steady-state
    case (``OPTIONS STEADYSTATE=ON``) with single-row SOURCE keywords
    pulled directly from each MASSFLOW network source. When a schedule
    is supplied, emits a transient case with time-varying SOURCE arrays
    on each MASSFLOW source and time-varying outlet pressure if any
    frame in the schedule overrides it.
    """
    opt = options or MultiBranchRenderOptions()
    extra_trends = opt.extra_trend_points or {}
    is_steady = opt.schedule is None
    end_absolute = opt.start_time_s + opt.end_time_s

    lines: list[str] = []
    lines.append("!" * 80)
    lines.append(
        f"! Generated by fabot.olga.genkey_emitter — case: {opt.case_name}"
    )
    lines.append("!" * 80)
    if is_steady:
        if isinstance(fluid, BlackOilFluid):
            lines.append(
                "OPTIONS COMPOSITIONAL=BLACKOIL, FLOWMODEL=OLGAHD, STEADYSTATE=ON"
            )
        else:
            lines.append("OPTIONS FLOWMODEL=OLGAHD, STEADYSTATE=ON")
    else:
        if isinstance(fluid, BlackOilFluid):
            lines.append("OPTIONS COMPOSITIONAL=BLACKOIL, FLOWMODEL=OLGAHD")
        else:
            lines.append("OPTIONS FLOWMODEL=OLGAHD")
    lines.append(
        f'CASE AUTHOR="fabot", PROJECT="FA Bot v2", TITLE="{opt.case_name}"'
    )
    if isinstance(fluid, TabFluid):
        lines.append(f"FILES PVTFILE=./{fluid.pvt_table_path.name}")
    if opt.restart_filename is not None:
        # OLGA RESTOREALL pulls STARTTIME from the .rsw, so we omit it
        # from the genkey. ENDTIME stays absolute on the global timeline.
        lines.append(
            f"INTEGRATION ENDTIME={end_absolute} s, MAXDT={opt.dt_max_s} s, "
            f"MINDT={opt.dt_min_s} s, DTSTART={opt.dt_start_s} s"
        )
        lines.append(f'RESTART READFILE=ON, FILE="./{opt.restart_filename}"')
    else:
        lines.append(
            f"INTEGRATION ENDTIME={end_absolute} s, MAXDT={opt.dt_max_s} s, "
            f"MINDT={opt.dt_min_s} s, STARTTIME={opt.start_time_s} s, "
            f"DTSTART={opt.dt_start_s} s"
        )
        lines.append("RESTART READFILE=OFF")
    if not is_steady and opt.restart_write_times:
        times_str = ", ".join(str(float(t)) for t in opt.restart_write_times)
        lines.append(f"RESTART WRITE=APPEND, WRITETIME=({times_str}) s")
    lines.append("OUTPUT DTOUT=1 h")
    lines.append("PROFILE DTPLOT=1 M")
    lines.append("TREND DTPLOT=10 s")
    lines.append("")

    lines.extend(_wall_and_materials_block())
    lines.append("")

    if isinstance(fluid, BlackOilFluid):
        all_blackoil_feeds: tuple[BlackOilFluid, ...] = (fluid, *opt.extra_fluids)
        # Label uniqueness is enforced at CaseSpec validation; double-
        # check here so the rendered genkey never duplicates a label
        # silently when the emitter is called outside the CaseSpec path.
        labels_seen: set[str] = set()
        for f in all_blackoil_feeds:
            if f.label in labels_seen:
                raise ValueError(
                    f"duplicate BLACKOILFEED label {f.label!r} — every "
                    "blackoil feed (primary + extras) must have a unique "
                    "label."
                )
            labels_seen.add(f.label)
        for f in all_blackoil_feeds:
            lines.extend(_blackoil_library_block(f))
        lines.append("")
    else:
        if opt.extra_fluids:
            raise ValueError(
                "extra_fluids is only supported when the primary fluid is "
                "a BlackOilFluid (TabFluid / .tab mode uses a single PVT "
                "table; OLGA-HD has no feed library)."
            )
        all_blackoil_feeds = ()

    feeds_by_label: dict[str, BlackOilFluid] = {
        f.label: f for f in all_blackoil_feeds
    }

    ipr_lines = _ipr_library_block(list(network.sources))
    if ipr_lines:
        lines.extend(ipr_lines)
        lines.append("")

    # CV-curve library: one TABLE per choke. Emitted before the
    # flowpath loop so VALVE...TABLE="CV_<label>" references resolve
    # at parse time. See SeparatorSubModel spike sample.
    if opt.chokes:
        lines.extend(_cv_table_library_block(opt.chokes))
        lines.append("")

    # One FLOWPATH per branch.
    for bidx, branch in enumerate(network.branches):
        # Route each ValveCommand / LeakCommand to the matching branch.
        # Resolved commands carry ``branch_name``; legacy commands
        # ("inlet"/"outlet" string only) target branches[0].
        branch_valves = tuple(
            v for v in opt.valves
            if (v.branch_name == branch.name)
            or (v.branch_name is None and bidx == 0)
        )
        branch_leaks = tuple(
            lk for lk in opt.leaks if bidx == 0
        )  # LEAK addressing is still legacy-only.
        branch_chokes = tuple(
            ch for ch in opt.chokes if ch.branch_name == branch.name
        )
        # Each controller emits one TRANSMITTER inside the branch that
        # hosts its measurement location (which may differ from the
        # choke's host branch in cross-branch wiring — uncommon, but
        # supported).
        branch_transmitters = tuple(
            ctl for ctl in opt.controllers
            if ctl.meas_branch_name == branch.name
        )
        lines.extend(
            _flowpath_block(
                branch=branch,
                fluid=fluid,
                in_branch_sources=[
                    s for s in network.sources
                    if s.location.branch_name == branch.name
                ],
                extra_trend_points=tuple(extra_trends.get(branch.name, ())),
                schedule=opt.schedule,
                valves=branch_valves,
                leaks=branch_leaks,
                chokes=branch_chokes,
                transmitters=branch_transmitters,
                start_time_s=opt.start_time_s,
                feeds_by_label=feeds_by_label,
            )
        )
        lines.append("")

    # One NODE block per node.
    for node in network.nodes:
        lines.extend(
            _node_block(
                node=node, fluid=fluid, schedule=opt.schedule,
                start_time_s=opt.start_time_s,
            )
        )
        lines.append("")

    # PID controller NETWORKCOMPONENTs.
    for ctl in opt.controllers:
        lines.extend(_pid_controller_block(ctl, is_steady=is_steady))
        lines.append("")

    lines.extend(_connection_block(network))
    if opt.controllers:
        lines.extend(_controller_connection_block(opt.controllers, opt.chokes))
    lines.append("")
    lines.append("ENDCASE")
    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Block helpers
# ---------------------------------------------------------------------------


def _wall_and_materials_block() -> list[str]:
    return [
        'WALL LABEL="WALL-1", THICKNESS=(0.009, 0.02) m, '
        'MATERIAL=("STEEL", "INSUL")',
        'MATERIAL LABEL="STEEL", CAPACITY=500 J/kg-C, '
        "CONDUCTIVITY=50 W/m-C, DENSITY=7850 kg/m3",
        'MATERIAL LABEL="INSUL", CAPACITY=880 J/kg-C, '
        "CONDUCTIVITY=1 W/m-C, DENSITY=2500 kg/m3",
    ]


def _blackoil_library_block(fluid: BlackOilFluid) -> list[str]:
    """Emit BLACKOILCOMPONENT + BLACKOILFEED for a parametric blackoil fluid.

    Component labels are derived from the feed label and follow the
    pattern documented in ``.github/instructions/fa-olga-reference.instructions.md``.
    Water component is only emitted when ``water_cut > 0``.
    """
    oil_lbl = f"{fluid.label}-Oil"
    gas_lbl = f"{fluid.label}-Gas"
    wat_lbl = f"{fluid.label}-Water"
    lines: list[str] = []
    lines.append(
        f'BLACKOILCOMPONENT LABEL="{oil_lbl}", TYPE=OIL, '
        f"OILSPECIFICGRAVITY={fluid.oil_specific_gravity}"
    )
    gas_extras: list[str] = []
    if fluid.co2_mole_fraction > 0.0:
        gas_extras.append(f"CO2MOLEFRACTION={fluid.co2_mole_fraction} -")
    if fluid.n2_mole_fraction > 0.0:
        gas_extras.append(f"N2MOLEFRACTION={fluid.n2_mole_fraction} -")
    gas_extra_str = (", " + ", ".join(gas_extras)) if gas_extras else ""
    lines.append(
        f'BLACKOILCOMPONENT LABEL="{gas_lbl}", TYPE=GAS, '
        f"GASSPECIFICGRAVITY={fluid.gas_specific_gravity}{gas_extra_str}"
    )
    feed_extras: list[str] = []
    if fluid.water_cut > 0.0:
        lines.append(
            f'BLACKOILCOMPONENT LABEL="{wat_lbl}", TYPE=WATER, '
            f"WATERSPECIFICGRAVITY={fluid.water_specific_gravity}"
        )
        feed_extras.append(f'WATERCOMPONENT="{wat_lbl}"')
        feed_extras.append(f"WATERCUT={fluid.water_cut} -")
    feed_extra_str = (", " + ", ".join(feed_extras)) if feed_extras else ""
    lines.append(
        f'BLACKOILFEED LABEL="{fluid.label}", '
        f'OILCOMPONENT="{oil_lbl}", GASCOMPONENT="{gas_lbl}", '
        f"GOR={fluid.gor_Sm3_Sm3} Sm3/Sm3{feed_extra_str}"
    )
    return lines


def _resolve_blackoil_feed(
    src: SourceState,
    fluid: Fluid,
    feeds_by_label: dict[str, BlackOilFluid] | None,
) -> BlackOilFluid | None:
    """Return the :class:`BlackOilFluid` a source should inject, or ``None``.

    Returns ``None`` when the primary case fluid is not a
    :class:`BlackOilFluid` (``.tab`` mode has no feed library and the
    emitter must not append ``FEEDNAME`` keywords). Otherwise resolves
    ``src.feed_label`` against the primary fluid plus the per-case
    extras dict; raises :class:`ValueError` for an unknown label, just
    as the MASSFLOW path has always done.
    """
    if not isinstance(fluid, BlackOilFluid):
        return None
    if src.feed_label is None or src.feed_label == fluid.label:
        return fluid
    if feeds_by_label is None or src.feed_label not in feeds_by_label:
        raise ValueError(
            f"source {src.name!r}: feed_label={src.feed_label!r} "
            "is not present in the case's blackoil feed library "
            "(primary + extra_fluids)."
        )
    return feeds_by_label[src.feed_label]


def _ipr_library_block(sources: list[SourceState]) -> list[str]:
    lines: list[str] = []
    for src in sources:
        if src.kind is SourceKind.PRESSUREDRIVEN:
            tag = _ipr_lib_tag(src.name)
            pi = src.productivity_index_kg_s_per_pa
            lines.append(
                f'LINEAR LABEL="{tag}", MODELOPTION=MASS, '
                f"A=0 kg/s, B={pi} kg/s-Pa"
            )
        elif src.kind is SourceKind.INFLOWRELATION:
            tbl = _ipr_table_tag(src.name)
            ipr = _ipr_lib_tag(src.name)
            p_res = max(src.pressure_pa_table)
            pairs: list[str] = []
            for p_abs, q in zip(
                src.pressure_pa_table, src.mass_flow_kg_s_table, strict=True
            ):
                dp_bar = (p_res - p_abs) / 1.0e5
                pairs.append(f"{dp_bar}")
                pairs.append(f"{q}")
            lines.append(
                f'TABLE LABEL="{tbl}", POINT=({", ".join(pairs)}), '
                "XVARIABLE=DELTAP bar, YVARIABLE=FLOW kg/s"
            )
            lines.append(f'TABULAR LABEL="{ipr}", TABLE="{tbl}"')
    return lines


def _flowpath_block(
    *,
    branch: Branch,
    fluid: Fluid,
    in_branch_sources: list[SourceState],
    extra_trend_points: tuple[tuple[str, int], ...],
    schedule: tuple[BoundaryFrame, ...] | None,
    valves: tuple[ValveCommand, ...],
    leaks: tuple[LeakCommand, ...] = (),
    chokes: tuple[ChokeCommand, ...] = (),
    transmitters: tuple[PidControllerCommand, ...] = (),
    start_time_s: float,
    feeds_by_label: dict[str, BlackOilFluid] | None = None,
) -> list[str]:
    tag = _flowpath_tag(branch.name)
    lines = [
        f"NETWORKCOMPONENT TYPE=FLOWPATH, TAG={tag}",
        f" PARAMETERS LABEL={branch.name}",
        f" BRANCH FLUID={fluid.label}",
        f' GEOMETRY LABEL="GEOM_{branch.name}"',
    ]
    for i, pipe in enumerate(branch.pipes, start=1):
        lines.append(_pipe_line(pipe, index=i))
    for i, pipe in enumerate(branch.pipes, start=1):
        lines.append(
            f' HEATTRANSFER LABEL="HT_{branch.name}_{i}", PIPE="PIPE-{i}", '
            f"TAMBIENT={pipe.ambient_temperature_C} C, "
            f"HAMBIENT={pipe.u_value_W_m2K} W/m2-C"
        )

    for src in in_branch_sources:
        if src.kind is SourceKind.MASSFLOW:
            lines.append(
                _source_line_massflow(
                    src=src, schedule=schedule, start_time_s=start_time_s,
                    fluid=fluid, feeds_by_label=feeds_by_label,
                )
            )
        elif src.kind in (SourceKind.PRESSUREDRIVEN, SourceKind.INFLOWRELATION):
            pos = _ipr_pos_tag(src.name)
            contact = _ipr_contact_tag(src.name)
            ipr = _ipr_lib_tag(src.name)
            lines.append(
                f' POSITION LABEL="{pos}", '
                f'PIPE="PIPE-{src.location.pipe_index}", '
                f"SECTION={src.location.section}"
            )
            if src.kind is SourceKind.PRESSUREDRIVEN:
                p_res = src.reservoir_pressure_pa
            else:
                p_res = max(src.pressure_pa_table)
            # OLGA blackoil rejects RESERVOIRCONTACT lines without a
            # feed reference — append FEEDNAME / FEEDVOLFRACTION when
            # the case is blackoil; .tab cases keep the legacy shape.
            contact_feed = _resolve_blackoil_feed(src, fluid, feeds_by_label)
            feed_suffix = (
                f', FEEDNAME="{contact_feed.label}", FEEDVOLFRACTION=1 -'
                if contact_feed is not None
                else ""
            )
            lines.append(
                f' RESERVOIRCONTACT LABEL="{contact}", '
                f'PRODIPR="{ipr}", INJIPR="{ipr}", '
                f'POSITION="{pos}", '
                f"PRESSURE={p_res} Pa, "
                f"TEMPERATURE={src.temperature_C} C"
                f"{feed_suffix}"
            )

    # Section-boundary valves. Two addressing modes:
    #   - resolved: branch_name + pipe_index + section_boundary all set
    #     (any branch, any boundary — used by `fabot.olga.case_runner`).
    #   - legacy: location in {"inlet","outlet"} only (single-branch
    #     fixtures); the caller must have already filtered by branch.
    for v in valves:
        if v.branch_name is not None and v.pipe_index is not None \
                and v.section_boundary is not None:
            pipe_idx = v.pipe_index
            boundary = v.section_boundary
            adjacent = branch.pipes[pipe_idx - 1]
            adjacent_d_m = adjacent.inner_diameter_m
            label_loc = v.location.upper()
        else:
            if v.location not in ("inlet", "outlet"):
                continue
            if v.location == "inlet":
                pipe_idx = 1
                boundary = 1
                adjacent_d_m = branch.pipes[0].inner_diameter_m
            else:
                pipe_idx = len(branch.pipes)
                last = branch.pipes[-1]
                s = getattr(last, "section_length_m", None) or 100.0
                boundary = max(1, int(round(last.length_m / s)))
                adjacent_d_m = last.inner_diameter_m
            label_loc = v.location.upper()
        d_m = v.diameter_m if v.diameter_m is not None else adjacent_d_m
        t_list = ", ".join(f"{t + start_time_s}" for t, _ in v.schedule)
        o_list = ", ".join(f"{o}" for _, o in v.schedule)
        label = f"VALVE_{label_loc}"
        lines.append(
            f' VALVE LABEL="{label}", MODEL=HYDROVALVE, '
            f'PIPE="PIPE-{pipe_idx}", SECTIONBOUNDARY={boundary}, '
            f"STROKETIME={v.stroke_time_s} s, "
            f"EQUILIBRIUMMODEL=EQUILIBRIUM, "
            f"DIAMETER={d_m} m, "
            f"TIME=({t_list}) s, OPENING=({o_list}) -"
        )

    # Section-bounded LEAKs (Phase-1 limit: only "inlet" / "outlet" of
    # this branch). The OLGA `LEAK` keyword uses ``SECTION=N`` (interior
    # section number), unlike HYDROVALVE which uses SECTIONBOUNDARY.
    # See ``.github/instructions/fa-olga-reference.instructions.md`` for the syntax study.
    for lk in leaks:
        if lk.location not in ("inlet", "outlet"):
            continue
        if lk.location == "inlet":
            pipe_idx = 1
            section = 1
        else:
            pipe_idx = len(branch.pipes)
            from fabot.olga.case_runner import nsegment_for

            section = nsegment_for(branch.pipes[-1])
        t_list = ", ".join(f"{t + start_time_s}" for t, _ in lk.schedule)
        o_list = ", ".join(f"{o}" for _, o in lk.schedule)
        lines.append(
            f' LEAK LABEL="{lk.label}", '
            f'PIPE="PIPE-{pipe_idx}", SECTION={section}, '
            f"BACKPRESSURE={lk.backpressure_pa} Pa, "
            f"CD={lk.discharge_coefficient}, "
            f"DIAMETER={lk.diameter_m} m, "
            f"STROKETIME={lk.stroke_time_s} s, "
            f"TIME=({t_list}) s, VALVEOPENING=({o_list}) -"
        )

    # CV-curve chokes: VALVE referencing a top-level TABLE library
    # object (emitted in render_multibranch_genkey before the flowpath
    # loop). Pattern verified against the SeparatorSubModel OPG sample.
    for ch in chokes:
        lines.append(
            f' VALVE LABEL="{ch.label}", '
            f'PIPE="PIPE-{ch.pipe_index}", '
            f"SECTIONBOUNDARY={ch.section_boundary}, "
            f"OPENING={ch.initial_opening}, "
            f'TABLE="CV_{ch.label}", '
            f"PHASE={ch.phase}"
        )

    # Transmitters feed PID controllers; one per controller whose
    # measurement location lives on this branch.
    for ctl in transmitters:
        lines.append(
            f' TRANSMITTER LABEL="{ctl.transmitter_label}", '
            f"VARIABLE={ctl.measurement}, "
            f'PIPE="PIPE-{ctl.meas_pipe_index}", '
            f"SECTION={ctl.meas_section}"
        )

    trend_vars = ", ".join(_DEFAULT_TREND_VARS)
    profile_vars = ", ".join(_DEFAULT_PROFILE_VARS)
    branch_scalar_vars = ", ".join(_DEFAULT_BRANCH_SCALAR_VARS)
    last_pipe = f"PIPE-{len(branch.pipes)}"
    default_points = (("PIPE-1", 1), (last_pipe, 1))
    seen: set[tuple[str, int]] = set()
    for pipe_label, section in (*default_points, *extra_trend_points):
        key = (pipe_label, int(section))
        if key in seen:
            continue
        seen.add(key)
        lines.append(
            f' TRENDDATA VARIABLE=({trend_vars}), '
            f'PIPE="{key[0]}", SECTION={key[1]}'
        )
    # Branch-scalar trends (LIQC, WATC) — one row per branch per time
    # step. No PIPE / SECTION qualifier.
    lines.append(f" TRENDDATA VARIABLE=({branch_scalar_vars})")
    lines.append(f" PROFILEDATA VARIABLE=({profile_vars})")
    lines.append("ENDNETWORKCOMPONENT")
    return lines


def _source_line_massflow(
    *,
    src: SourceState,
    schedule: tuple[BoundaryFrame, ...] | None,
    start_time_s: float,
    fluid: Fluid,
    feeds_by_label: dict[str, BlackOilFluid] | None = None,
) -> str:
    """Emit one ``SOURCE`` keyword for a MASSFLOW source.

    For steady runs (``schedule is None``) emits a single-row TIME=(0)
    array carrying the source's static state.

    For transient runs the schedule is filtered per-source and
    forward-filled against this source's own seed:

    - Frames with ``source is None`` apply to *every* MASSFLOW source
      (legacy broadcast — only faithful for synchronous shut-in on
      multi-source networks; ``fabot.olga.case_runner._schedule_frames`` warns).
    - Frames with ``source == src.name`` apply only to this source.
    - Frames addressed at *another* source are skipped here, so each
      source ends up with its own TIME / MASSFLOW / TEMPERATURE arrays.

    For ``BlackOilFluid`` the SOURCE switches keyword shape to
    ``FEEDNAME / PHASE / FEEDSTDFLOW`` (OLGA blackoil rejects bare
    ``MASSFLOW`` + ``GASFRACTION``); the user's mass flow is converted
    via :meth:`BlackOilFluid.feed_std_flow_Sm3_s` and the per-row
    ``gas_mass_fraction`` is ignored (the recombined feed sets the
    phase split via GOR).
    """
    pipe_idx = src.location.pipe_index
    section = src.location.section
    if schedule is None:
        time_list = "0"
        mflow_values = [src.mass_flow_kg_s]
        tmp_list = f"{src.temperature_C}"
        gas_list = f"{src.gas_mass_fraction}"
    else:
        # Per-source filter: this source's targeted frames + global frames.
        relevant = tuple(
            f for f in schedule if f.source is None or f.source == src.name
        )
        if not relevant:
            # Schedule exists but never touches this source; fall back to
            # a single-row TIME=(0) at the source's steady seed.
            time_list = "0"
            mflow_values = [src.mass_flow_kg_s]
            tmp_list = f"{src.temperature_C}"
            gas_list = f"{src.gas_mass_fraction}"
        else:
            time_list = ", ".join(f"{f.time_s + start_time_s}" for f in relevant)
            cur_m = src.mass_flow_kg_s
            cur_t = src.temperature_C
            cur_g = src.gas_mass_fraction
            mflow_values = []
            tmp_values: list[float] = []
            gas_values: list[float] = []
            for f in relevant:
                if f.inlet_mass_flow_kg_s is not None:
                    cur_m = f.inlet_mass_flow_kg_s
                if f.inlet_temperature_C is not None:
                    cur_t = f.inlet_temperature_C
                if f.inlet_gas_mass_fraction is not None:
                    cur_g = f.inlet_gas_mass_fraction
                mflow_values.append(cur_m)
                tmp_values.append(cur_t)
                gas_values.append(cur_g)
            tmp_list = ", ".join(f"{v}" for v in tmp_values)
            # OLGA 2025.1.x silently ignores variation in GASFRACTION on a
            # SOURCE block; emit constant-array (first value) for consistency.
            gas_const = gas_values[0]
            gas_list = ", ".join(f"{gas_const}" for _ in gas_values)

    source_fluid = _resolve_blackoil_feed(src, fluid, feeds_by_label)
    if source_fluid is not None:
        # Blackoil: emit FEEDSTDFLOW (Sm³/s of the regime's reference phase).
        assert isinstance(source_fluid, BlackOilFluid)  # narrowed by helper
        phase = "OIL" if source_fluid.regime == "oil" else "GAS"
        feed_values = [source_fluid.feed_std_flow_Sm3_s(m) for m in mflow_values]
        feed_list = ", ".join(f"{v}" for v in feed_values)
        return (
            f' SOURCE LABEL="SRC_{src.name}", '
            f'PIPE="PIPE-{pipe_idx}", SECTION={section}, '
            f"TIME=({time_list}) s, "
            f'FEEDNAME="{source_fluid.label}", PHASE={phase}, '
            f"FEEDSTDFLOW=({feed_list}) Sm3/s, "
            f"TEMPERATURE=({tmp_list}) C"
        )

    # OLGA-HD (.tab) path — historical MASSFLOW / GASFRACTION shape.
    mflow_list = ", ".join(f"{v}" for v in mflow_values)
    return (
        f' SOURCE LABEL="SRC_{src.name}", '
        f'PIPE="PIPE-{pipe_idx}", SECTION={section}, '
        f"TIME=({time_list}) s, "
        f"MASSFLOW=({mflow_list}) kg/s, "
        f"TEMPERATURE=({tmp_list}) C, "
        f"GASFRACTION=({gas_list}) -"
    )


def _pipe_line(pipe: PipeSegment, *, index: int) -> str:
    from fabot.olga.case_runner import lsegment_for, nsegment_for

    nseg = nsegment_for(pipe)
    lsegs = lsegment_for(pipe)
    head = (
        f' PIPE LABEL="PIPE-{index}", WALL="WALL-1", '
        f"NSEGMENT={nseg}, "
        f"LENGTH={pipe.length_m} m, "
    )
    if lsegs is not None:
        lseg_list = ", ".join(f"{v}" for v in lsegs)
        head += f"LSEGMENT=({lseg_list}) m, "
    return (
        head
        + f"ELEVATION={pipe.elevation_change_m} m, "
        f"DIAMETER={pipe.inner_diameter_m} m, "
        f"ROUGHNESS={pipe.roughness_m} m"
    )


def _node_block(
    *,
    node: Node,
    fluid: Fluid,
    schedule: tuple[BoundaryFrame, ...] | None,
    start_time_s: float,
) -> list[str]:
    tag = _node_tag(node.name)
    lines = [f"NETWORKCOMPONENT TYPE=NODE, TAG={tag}"]
    if node.kind == "pressure":
        lines.append(
            _pressure_node_line(
                node=node, fluid=fluid, schedule=schedule, start_time_s=start_time_s,
            )
        )
    elif node.kind == "closed":
        lines.append(f" PARAMETERS LABEL={node.name}, TYPE=CLOSED")
    elif node.kind == "junction":
        lines.append(
            f" PARAMETERS LABEL={node.name}, TYPE=INTERNAL, FLUID={fluid.label}"
        )
    else:  # pragma: no cover — Node validator covers every case.
        raise ValueError(f"unknown node kind: {node.kind!r}")
    lines.append("ENDNETWORKCOMPONENT")
    return lines


def _pressure_node_line(
    *,
    node: Node,
    fluid: Fluid,
    schedule: tuple[BoundaryFrame, ...] | None,
    start_time_s: float,
) -> str:
    """Render one ``NODE TYPE=PRESSURE`` parameter line.

    When the schedule contains time-varying outlet pressure, emit
    parallel arrays of equal length (OLGA verification requires this).
    Mirrors the legacy emitter byte-for-byte for the static case.

    Under :class:`BlackOilFluid`, the GASFRACTION / TOTALWATERFRACTION /
    FLUID composition keys are replaced by ``FEEDNAME / FEEDVOLFRACTION``
    (OLGA blackoil rejects the ``.tab`` composition keys here — see
    ``.github/instructions/fa-olga-reference.instructions.md``).
    """
    p_pa = node.pressure_pa
    t_C = node.temperature_C
    gmf = node.gas_mass_fraction if node.gas_mass_fraction is not None else 1.0
    is_blackoil = isinstance(fluid, BlackOilFluid)
    # Outlet pressure changes only ride on global (source=None) frames;
    # per-source frames have outlet_pressure_pa=None by validator, so
    # filter them out to keep the PRESSURE array compact.
    global_schedule = (
        tuple(f for f in schedule if f.source is None)
        if schedule is not None
        else None
    )
    has_varying = global_schedule is not None and any(
        f.outlet_pressure_pa is not None
        and f.outlet_pressure_pa != global_schedule[0].outlet_pressure_pa
        for f in global_schedule[1:]
    )
    if has_varying:
        assert global_schedule is not None  # narrowed by has_varying
        n = len(global_schedule)
        time_list = ", ".join(
            f"{f.time_s + start_time_s}" for f in global_schedule
        )
        p_list = ", ".join(
            f"{f.outlet_pressure_pa if f.outlet_pressure_pa is not None else p_pa}"
            for f in global_schedule
        )
        t_list = ", ".join([f"{t_C}"] * n)
        if is_blackoil:
            fv_list = ", ".join(["1"] * n)
            return (
                f" PARAMETERS LABEL={node.name}, TYPE=PRESSURE, "
                f"TIME=({time_list}) s, PRESSURE=({p_list}) Pa, "
                f"TEMPERATURE=({t_list}) C, "
                f'FEEDNAME="{fluid.label}", FEEDVOLFRACTION=({fv_list}) -'
            )
        gf_list = ", ".join([f"{gmf}"] * n)
        wf_list = ", ".join(["0"] * n)
        return (
            f" PARAMETERS LABEL={node.name}, TYPE=PRESSURE, "
            f"TIME=({time_list}) s, PRESSURE=({p_list}) Pa, "
            f"TEMPERATURE=({t_list}) C, "
            f"GASFRACTION=({gf_list}) -, TOTALWATERFRACTION=({wf_list}) -, "
            f"FLUID={fluid.label}"
        )
    if is_blackoil:
        return (
            f" PARAMETERS LABEL={node.name}, TYPE=PRESSURE, "
            f"PRESSURE={p_pa} Pa, TEMPERATURE={t_C} C, "
            f'FEEDNAME="{fluid.label}", FEEDVOLFRACTION=1 -'
        )
    return (
        f" PARAMETERS LABEL={node.name}, TYPE=PRESSURE, "
        f"PRESSURE={p_pa} Pa, TEMPERATURE={t_C} C, "
        f"GASFRACTION={gmf} -, TOTALWATERFRACTION=0 -, FLUID={fluid.label}"
    )


def _connection_block(network: MultiBranchNetwork) -> list[str]:
    """Emit one CONNECTION line per (branch, terminal) endpoint.

    ``FLOWTERM_<k>`` is numbered 1..N within each node, in the order
    endpoints appear on the connection's ``endpoints`` tuple.
    """
    lines: list[str] = []
    for c in network.connections:
        node_tag = _node_tag(c.node)
        for k, ep in enumerate(c.endpoints, start=1):
            fp_tag = _flowpath_tag(ep.branch)
            term = ep.terminal.upper()
            lines.append(
                f"CONNECTION TERMINALS = ({fp_tag} {term}, {node_tag} FLOWTERM_{k})"
            )
    return lines


def _cv_table_library_block(
    chokes: tuple[ChokeCommand, ...],
) -> list[str]:
    """Emit one ``TABLE LABEL="CV_<label>"`` per choke.

    Each row is ``(opening, cv_max*cv_norm)``; ``XVARIABLE=OPEN,
    YVARIABLE=CV`` declares the lookup direction so OLGA maps the
    valve's current OPENING signal to a CV value. Pattern verified
    against the SeparatorSubModel OPG sample.
    """
    lines: list[str] = []
    for ch in chokes:
        flat: list[str] = []
        for opening, cv_norm in ch.cv_curve:
            flat.append(f"{opening}")
            flat.append(f"{ch.cv_max * cv_norm}")
        point_str = ", ".join(flat)
        lines.append(
            f'TABLE LABEL="CV_{ch.label}", POINT=({point_str}), '
            f"XVARIABLE=OPEN, YVARIABLE=CV"
        )
    return lines


def _pid_controller_block(
    ctl: PidControllerCommand, *, is_steady: bool,
) -> list[str]:
    """Emit a single PIDCONTROLLER NETWORKCOMPONENT.

    Steady runs collapse the MODE schedule to a single ``MANUAL`` row
    (the controller is inert and holds its output at ``BIAS``). Transient
    runs emit a two-row TIME=(0, auto_start_time_s) schedule that flips
    from ``MANUAL`` to ``AUTOMATIC`` at ``auto_start_time_s`` — when
    ``auto_start_time_s == 0`` both rows are at t=0 and OLGA goes
    straight to AUTOMATIC.

    Grammar (PARAMETERS line) verified against
    ``tmp/opi-spike/PID-Controller.genkey``.
    """
    lines: list[str] = [
        f"NETWORKCOMPONENT TYPE=PIDCONTROLLER, TAG={ctl.tag}",
    ]
    if is_steady:
        params = (
            f' PARAMETERS LABEL="{ctl.label}", '
            f"AMPLIFICATION={ctl.gain}, "
            f"BIAS={ctl.bias}, "
            f"INTEGRALCONST={ctl.integral_time_s} s, "
            f"NORMRANGE={ctl.norm_range}, "
            f"STROKETIME={ctl.stroke_time_s} s, "
            f"SETPOINT={ctl.setpoint_kg_s}, "
            f"MANUALOUTPUT={ctl.bias}, MODE=MANUAL"
        )
    else:
        # Two-row TIME schedule lets MODE flip at auto_start_time_s.
        # SETPOINT is held flat at the user's setpoint across both rows.
        # MANUALOUTPUT pins the controller output during the MANUAL phase;
        # without it OLGA warns the controller will be interpreted as
        # FREEZE and the output is undefined. Using the bias matches the
        # AUTOMATIC neutral output so the handoff at t=auto_start is
        # bumpless.
        params = (
            f' PARAMETERS LABEL="{ctl.label}", '
            f"AMPLIFICATION={ctl.gain}, "
            f"BIAS={ctl.bias}, "
            f"INTEGRALCONST={ctl.integral_time_s} s, "
            f"NORMRANGE={ctl.norm_range}, "
            f"STROKETIME={ctl.stroke_time_s} s, "
            f"TIME=(0, {ctl.auto_start_time_s}) s, "
            f"SETPOINT=({ctl.setpoint_kg_s}, {ctl.setpoint_kg_s}), "
            f"MANUALOUTPUT=({ctl.bias}, {ctl.bias}), "
            f"MODE=(MANUAL, AUTOMATIC)"
        )
    lines.append(params)
    lines.append(
        " TRENDDATA VARIABLE=(CONTR, ERRVAR, INTGVAR, MEASVAR, SETPVAR)"
    )
    lines.append("ENDNETWORKCOMPONENT")
    return lines


def _controller_connection_block(
    controllers: tuple[PidControllerCommand, ...],
    chokes: tuple[ChokeCommand, ...],
) -> list[str]:
    """Emit the two CONNECTION lines wiring each controller in / out.

    For each controller:

    * ``(FP_<meas_branch> <transmitter_label>@OUTSIG_1, <pid_tag> MEASRD)``
      — transmitter output → controller measurement input.
    * ``(<pid_tag> CONTR_1, FP_<choke_branch> <choke_label>@VALVESIG)``
      — controller output → choke valve signal input.

    Grammar verified against ``tmp/opi-spike/PID-Controller.genkey``.
    """
    by_label = {ch.label: ch for ch in chokes}
    lines: list[str] = []
    for ctl in controllers:
        ch = by_label[ctl.choke_label]
        meas_fp = _flowpath_tag(ctl.meas_branch_name)
        choke_fp = _flowpath_tag(ch.branch_name)
        lines.append(
            f"CONNECTION TERMINALS = ({meas_fp} "
            f"{ctl.transmitter_label}@OUTSIG_1, {ctl.tag} MEASRD)"
        )
        lines.append(
            f"CONNECTION TERMINALS = ({ctl.tag} CONTR_1, "
            f"{choke_fp} {ctl.choke_label}@VALVESIG)"
        )
    return lines


__all__ = [
    "MultiBranchRenderOptions",
    "render_multibranch_genkey",
]
