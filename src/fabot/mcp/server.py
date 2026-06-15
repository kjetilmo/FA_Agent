"""MCP server exposing the FA Bot tools.

Sixteen tools, grouped by role:

* **Run cases (live OLGA):** ``run_case`` (single case), ``run_chain``
  (``.rsw`` restart sequence), ``run_profile`` (production profile),
  ``run_wave`` (explicit list of cases).
* **Wave polling (no OLGA):** ``wave_status`` (read wave manifest),
  ``wave_wait`` (long-poll an in-flight async wave).
* **Screening / validation (no OLGA):** ``identify_critical_points``
  (profile screen), ``validate_network`` (topology validation),
  ``estimate_pressure_drop`` (Darcy–Weisbach sanity bound),
  ``check_numerics`` (post-hoc numerics health on a finished case).
* **Bathymetry:** ``fetch_bathymetry`` (seabed elevation along a
  waypoint route), ``process_bathymetry`` (smooth + resample into
  as-built ``PipeSpec``s).
* **Data access:** ``read_array`` (page a profile/trend CSV side file).
* **Scope / workspace:** ``scope_open``, ``scope_close``,
  ``scope_status``.

``run_case`` accepts a flat :class:`fabot.olga.case_runner.CaseSpec` JSON
dict, runs it via the live OLGA :class:`OpiBatchAdapter`, and returns a
:class:`fabot.olga.case_runner.CaseResult` (KPIs + scalars inline;
profiles and trends as CSV side files referenced by :class:`ArrayRef`).
``read_array`` reads rows from one of those CSV side files so the LLM can
fetch the underlying numbers on demand.

Cloud-execution guards live in :class:`fabot.olga.OpiBatchAdapter` and
are unaffected by this layer.
"""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP

import numpy as np

from fabot.tools.bathymetry_smoother import (
    RawBathymetry,
    process_bathymetry as _process_bathymetry,
)
from fabot.tools.bathymetry_fetcher import (
    Waypoint,
    build_sampler as _build_sampler,
    fetch_bathymetry as _fetch_bathymetry,
)
from fabot.olga.case_runner import CaseSpec, run_case
from fabot.olga.chain_runner import ChainSpec, run_chain
from fabot.tools.convergence_checker import evaluate_numerics
from fabot.olga.wave_runner import wave_status, wave_wait
from fabot.olga.opi_adapter import OpiBatchAdapter
from fabot.olga.toolchain import Toolchain
from fabot.tools.profile_builder import (
    DEFAULT_SCREEN_TOP_K,
    RUN_PROFILE_HARD_CAP,
    ProductionProfile,
    identify_critical,
    plot_profile,
    run_profile,
    write_profile_report,
    write_summary_csv,
)
from fabot.tools.pressure_drop_validator import darcy_weisbach_estimate
from fabot.olga.wave_orchestrator import WaveSpec, run_wave
from fabot.workspace import (
    ScopeStateError,
    close_scope,
    open_scope,
    scope_status,
)

_DEFAULT_RUNS_ROOT = Path("runs")


def _safe_segment(label: str) -> str:
    return "".join(c if c.isalnum() or c in "-_." else "_" for c in label)


def _adapter() -> OpiBatchAdapter:
    """Build the live OLGA adapter. Fails loudly if OLGA isn't installed."""
    return OpiBatchAdapter(toolchain=Toolchain.discover())


def build_server() -> FastMCP:
    """Construct the MCP server with every FA Bot tool registered."""

    server = FastMCP(
        name="fabot",
        instructions=(
            "FA Bot v2 — OLGA flow-assurance study driver.\n"
            "Run tools (live OLGA): `run_case` (single CaseSpec — "
            "network with branches/nodes/sources, fluid path, requested "
            "outputs), `run_chain` (.rsw restart sequence), "
            "`run_profile` (production profile), `run_wave` (explicit "
            "case list). Each returns KPIs + scalars inline plus paths "
            "to CSV side files for any requested profiles/trends; use "
            "`read_array` to fetch the rows behind those references. "
            "Poll async waves with `wave_status` / `wave_wait` (never "
            "re-launch a running wave). No-OLGA helpers: "
            "`identify_critical_points` and `validate_network` screen a "
            "profile / topology, `estimate_pressure_drop` is a "
            "single-phase Darcy–Weisbach sanity bound, `check_numerics` "
            "reports numerics health on a finished case. "
            "`fetch_bathymetry` + `process_bathymetry` turn a seabed "
            "route into as-built pipes. `scope_open` / `scope_close` / "
            "`scope_status` manage the study scope under runs/."
        ),
    )

    @server.tool(
        name="run_case",
        description=(
            "Run one OLGA case (steady by default, transient when a "
            "`transient` block is supplied).\n\n"
            "INPUT — `case` is a CaseSpec JSON object with these top-level "
            "keys:\n"
            "  * `name` (str, optional)\n"
            "  * `network` (NetworkSpec, required) — multi-branch topology "
            "with these sub-keys:\n"
            "      - `branches` (list, >=1): each `{name, pipes: "
            "[PipeSpec...]}` ordered inlet → outlet. PipeSpec: `length_m`, "
            "`inner_diameter_m`, `wall_thickness_m`, `roughness_m`, "
            "`inclination_deg`, `u_value_W_m2K`, `ambient_temperature_C`. "
            "Pipes inside a branch are PIPE-1..PIPE-N.\n"
            "      - `nodes` (list, >=1): each `{name, kind: "
            "pressure|closed|junction, ...}`. PRESSURE nodes carry "
            "`pressure_pa` (and optional `temperature_C`).\n"
            "      - `connections`: which node sits at which "
            "(branch, terminal) endpoint.\n"
            "      - `sources` (list): MASSFLOW (signed `mass_flow_kg_s`), "
            "PRESSUREDRIVEN, or INFLOWRELATION sources placed at any "
            "`BRANCH-<name>:PIPE-<n>[:section]` location. Each source is "
            "the inlet boundary; the PRESSURE node is the outlet.\n"
            "    Multi-branch tree topologies (manifolds, looped tiebacks) "
            "run end-to-end; results carry a `per_branch` block of "
            "BranchKpis alongside the aggregate top-level KPIs.\n"
            "  * Fluid — exactly one of:\n"
            "      - `fluid_path` (str) — absolute path to an OLGA `.tab` "
            "PVT table (the v1 path; emits `FLOWMODEL=OLGAHD` + "
            "`FILES PVTFILE=…`). `fluid_label` (str, optional) is "
            "auto-detected from the .tab when omitted.\n"
            "      - `fluid` (object) — parametric blackoil fluid "
            "(`OPTIONS COMPOSITIONAL=BLACKOIL`). Schema: "
            "`{kind: 'blackoil', label, regime: 'oil'|'gas_condensate', "
            "oil_specific_gravity, gas_specific_gravity, gor_Sm3_Sm3, "
            "co2_mole_fraction?, n2_mole_fraction?, "
            "water_specific_gravity?, water_cut?}`. Use this for "
            "screening when no measured `.tab` is available — ready-made "
            "presets are exposed at `fabot.fluids.presets`: "
            "`light_gas_condensate()`, `medium_blackoil()`, `heavy_oil()`. "
            "Note: blackoil mode interprets the source mass flow via the "
            "feed's GOR + standard densities and ignores any "
            "`inlet_gas_mass_fraction` you set (the recombined feed sets "
            "the phase split).\n"
            "      - `extra_fluids` (list[blackoil], optional) — "
            "secondary feeds emitted into the same `BLACKOILFEED` "
            "library. Use for gas-lift gas, MEG, or any side stream. "
            "Each `SourceSpec` may set `feed_label` to one of the "
            "available feed labels (primary or extras); unset ⇒ the "
            "primary feed. Every feed label must be unique. Only "
            "valid alongside `fluid` (not `fluid_path`).\n"
            "  * `end_time_s` (float, default 600).\n"
            "  * `scalars`, `profiles`, `trends` (each a list, default []) "
            "— what to extract. Locations: `inlet`, `outlet`, `PIPE-N`, "
            "`PIPE-N:section`, or fully-qualified "
            "`BRANCH-<name>:PIPE-<n>[:section]`. Variables: scalars/trends "
            "accept PT, TM, HOL, QLT, QG, GT, GG, GL; profiles accept PT, "
            "TM, HOL.\n"
            "  * `transient` (optional) — switches the run into transient "
            "mode. Fields:\n"
            "      - `schedule` (list[TransientStep], required, >=1; first "
            "row must have `time_s=0`). Each step: `time_s`, optional "
            "`inlet_mass_flow_kg_s`, `inlet_temperature_C`, "
            "`inlet_gas_mass_fraction`, `outlet_pressure_pa`. Unset fields "
            "forward-fill from the previous step (or the steady source / "
            "PRESSURE node values). Use this one shape to express ramp-"
            "down/up, shut-in (set mass flow to ~0), blowdown (drop outlet "
            "P), and restart (ramp mass flow + T back up). NB: OLGA "
            "2025.1.x does not support time-varying GASFRACTION on the "
            "SOURCE block; the first-row value is held constant and any "
            "later `inlet_gas_mass_fraction` entries are ignored — flag "
            "this in any report if it matters.\n"
            "      - `kpis` (list[TransientKpiRequest], default []) — "
            "first-passage extractor. Each entry: `name`, `variable`, "
            "`location`, `threshold`, `direction` ('below' or 'above'). "
            "Returns the (linearly interpolated) time of first crossing, "
            "or None if never. Use for cooldown time, depressurisation "
            "time, etc.\n"
            "      - `profile_snapshots_s` (list[float], default []) — "
            "times at which to extract a profile snapshot. When empty, "
            "only the final time step is materialised.\n\n"
            "OUTPUT — a CaseResult JSON object with `status` (ok|failed), "
            "`mode` (steady|transient), `workdir`, `duration_s`, `error`, "
            "`kpis` (always populated at the final time step: arrival "
            "pressure/temperature, total dP, dP/km, max/mean holdup, "
            "liquid inventory, heat loss), `transient_kpis` (one entry per "
            "TransientKpiRequest, in transient mode), `scalars`, "
            "`profiles`, `trends`. Profile/trend data is written to CSV "
            "side files; the returned ArrayRef carries `path`, `columns`, "
            "`n_rows`, `preview`, `note`. In transient mode the profile "
            "CSV columns are (time_s, distance_m, pipe_index, <var>); in "
            "steady mode (segment_index, <var>). Use `read_array` to fetch "
            "the rows behind a reference.\n\n"
            "Optional `workdir` argument overrides where artifacts land "
            "(default: ./runs/<name>/)."
        ),
    )
    def run_case_tool(case: dict[str, Any], workdir: str | None = None) -> dict[str, Any]:
        spec = CaseSpec.model_validate(case)
        if workdir is None:
            wd = _DEFAULT_RUNS_ROOT / _safe_segment(spec.name)
        else:
            wd = Path(workdir)
        result = run_case(spec, _adapter(), wd)
        return result.model_dump(mode="json")

    @server.tool(
        name="wave_status",
        description=(
            "Read the wave.manifest.json written by `run_profile` / "
            "`run_chain` at ``workdir`` and report per-case status "
            "plus aggregate counts. Designed for polling a wave that "
            "was launched in async mode \u2014 calling this never "
            "re-launches OLGA, so it is safe to invoke repeatedly while "
            "the wave is still running.\n\n"
            "Args:\n"
            "  * `workdir` (str, required) \u2014 wave root dir (the "
            "one that holds wave.manifest.json).\n\n"
            "Returns a dict with:\n"
            "  * `name`, `kind` (`profile` | `chain`), `workdir`, "
            "`started_at`, `pid`.\n"
            "  * `queued`, `running`, `done`, `failed` \u2014 lists of "
            "per-case snapshots (name, case_dir, status, timestamps, "
            "top-level kpis when available, numerics_verdict, first 5 "
            "olga_messages).\n"
            "  * `n_total`, `n_queued`, `n_running`, `n_done`, "
            "`n_failed`, `all_done`.\n\n"
            "Use the streaming pattern: launch the wave async, then "
            "loop `wave_status` \u2192 analyse newly-`done` cases \u2192 "
            "continue, until `all_done` is true."
        ),
    )
    def wave_status_tool(workdir: str) -> dict[str, Any]:
        wd = Path(workdir)
        if not wd.is_dir():
            raise FileNotFoundError(f"workdir not found: {workdir}")
        return wave_status(wd).model_dump(mode="json")

    @server.tool(
        name="wave_wait",
        description=(
            "Block until a wave at ``workdir`` makes progress, "
            "finishes, or times out. Read-only long-poll wrapper around "
            "`wave_status` \u2014 the FA agent's anti-zoning-out "
            "primitive. Safe to call against an in-flight async wave; "
            "never sends signals to OLGA.\n\n"
            "Use this instead of ending a turn with 'I'll check later': "
            "the call returns as soon as something new is worth "
            "reporting, so the next agent turn is driven by OLGA "
            "progress rather than by the user.\n\n"
            "Args:\n"
            "  * `workdir` (str, required) \u2014 wave root dir (the "
            "one that holds wave.manifest.json).\n"
            "  * `until` (str, optional) \u2014 `next-case` (default) "
            "returns when any case transitions into ok/failed vs. the "
            "entry baseline; `all-done` waits until every planned "
            "case is terminal.\n"
            "  * `timeout_s` (float, optional) \u2014 wall-clock cap. "
            "Default 90 s. Use 0 for a single non-blocking snapshot.\n"
            "  * `poll_interval_s` (float, optional) \u2014 seconds "
            "between manifest reads. Default 2 s.\n\n"
            "Returns a dict with `reason` (`progress` | `all_done` | "
            "`timeout`), `elapsed_s`, `new_terminal` (cases finished "
            "during the wait), and `status` (the full `WaveStatus` "
            "snapshot)."
        ),
    )
    def wave_wait_tool(
        workdir: str,
        until: str = "next-case",
        timeout_s: float = 90.0,
        poll_interval_s: float = 2.0,
    ) -> dict[str, Any]:
        wd = Path(workdir)
        if not wd.is_dir():
            raise FileNotFoundError(f"workdir not found: {workdir}")
        if until not in ("next-case", "all-done"):
            raise ValueError(
                f"until must be 'next-case' or 'all-done'; got {until!r}"
            )
        result = wave_wait(
            wd,
            until=until,  # type: ignore[arg-type]
            timeout_s=timeout_s,
            poll_interval_s=poll_interval_s,
        )
        return result.model_dump(mode="json")

    @server.tool(
        name="check_numerics",
        description=(
            "Post-hoc numerics health check on a finished OLGA case dir. "
            "Reads .out / .olgalog / .live.log artefacts already on disk "
            "and returns a NumericsHealth report. Does not invoke OLGA.\n\n"
            "Intended for the pilot-then-wave workflow: run one "
            "representative case, call this tool, look at the verdict + "
            "raw context, and only then expand the wave.\n\n"
            "Args:\n"
            "  * `case_dir` (str, required) \u2014 path to a case dir "
            "produced by `run_case` / `run_profile` / `run_chain`.\n\n"
            "Returns a dict with:\n"
            "  * `verdict` \u2014 one of `ok` | `warn` | `fail` | "
            "`unknown`.\n"
            "  * `reasons` \u2014 short bullets quoting each trigger.\n"
            "  * Parsed scalars: `n_time_steps`, `n_time_step_cuts`, "
            "`min/max/avg_time_step_s`, `total_simulated_time_s`, "
            "`total_execution_time_s`, `walltime_per_simsec`.\n"
            "  * Verbatim excerpts: `time_step_excerpt`, "
            "`timing_excerpt`, `mass_error_excerpts` (list, empty when "
            "healthy), `olga_messages` (deduplicated WARNING/ERROR "
            "lines).\n"
            "  * `log_paths` \u2014 which files were read."
        ),
    )
    def check_numerics_tool(case_dir: str) -> dict[str, Any]:
        p = Path(case_dir)
        if not p.is_dir():
            raise FileNotFoundError(f"case dir not found: {case_dir}")
        return evaluate_numerics(p).model_dump(mode="json")

    @server.tool(
        name="read_array",
        description=(
            "Read rows from a profile/trend CSV side file produced by "
            "`run_case`.\n\n"
            "Args:\n"
            "  * `path` — value of `ArrayRef.path` from a CaseResult.\n"
            "  * `start` (int, default 0) — first row to return "
            "(0-indexed, header excluded).\n"
            "  * `count` (int, default 200, max 5000) — how many rows.\n\n"
            "Returns: { path, columns, n_rows, start, count, rows }."
        ),
    )
    def read_array_tool(path: str, start: int = 0, count: int = 200) -> dict[str, Any]:
        p = Path(path)
        if not p.exists():
            raise FileNotFoundError(f"array file not found: {path}")
        if start < 0:
            raise ValueError("start must be >= 0.")
        count = max(0, min(int(count), 5000))
        with p.open("r", encoding="utf-8", newline="") as fh:
            reader = csv.reader(fh)
            header = next(reader, [])
            rows: list[list[float | None]] = []
            total = 0
            for i, row in enumerate(reader):
                total += 1
                if i < start or len(rows) >= count:
                    continue
                rows.append([_to_float(v) for v in row])
        return {
            "path": str(p),
            "columns": header,
            "n_rows": total,
            "start": start,
            "count": len(rows),
            "rows": rows,
        }

    @server.tool(
        name="process_bathymetry",
        description=(
            "Turn a raw seabed survey into as-built PipeSpecs ready for "
            "`run_case`.\n\n"
            "Pipeline: rolling-mean smoothing over a horizontal window "
            "-> resample onto evenly-spaced horizontal nodes -> emit "
            "one PipeSpec per segment (length = slant length, "
            "inclination = atan2(dz,dx) in degrees).\n\n"
            "Args:\n"
            "  * `distance_m` (list[float], required) — strictly "
            "increasing horizontal distances [m]. Should be evenly "
            "spaced so the smoothing window has a well-defined size.\n"
            "  * `elevation_m` (list[float], required) — same length as "
            "`distance_m`.\n"
            "  * `inner_diameter_m` (default 0.2032 = 8\").\n"
            "  * `wall_thickness_m` (default 0.012).\n"
            "  * `roughness_m` (default 5e-5).\n"
            "  * `u_value_W_m2K` (default 2.5).\n"
            "  * `ambient_temperature_C` (default 4.0).\n"
            "  * `smoothing_window_m` (default 100).\n"
            "  * `segment_target_length_m` (default 200).\n\n"
            "Returns: { pipes: [PipeSpec...], n_segments, total_length_m, "
            "max_inclination_deg, min_elevation_m, max_elevation_m, "
            "smoothed_preview, as_built_preview }. Previews are the "
            "first 5 (distance_m, elevation_m) pairs of each profile so "
            "the LLM can sanity-check the processing without round-"
            "tripping the full arrays.\n\n"
            "To form a tieback with a riser, append your own vertical "
            "PipeSpec (inclination_deg=90) to the returned `pipes` "
            "before calling `run_case`."
        ),
    )
    def process_bathymetry_tool(
        distance_m: list[float],
        elevation_m: list[float],
        inner_diameter_m: float = 0.2032,
        wall_thickness_m: float = 0.012,
        roughness_m: float = 5e-5,
        u_value_W_m2K: float = 2.5,
        ambient_temperature_C: float = 4.0,
        smoothing_window_m: float = 100.0,
        segment_target_length_m: float = 200.0,
    ) -> dict[str, Any]:
        raw = RawBathymetry(
            distance_m=np.asarray(distance_m, dtype=float),
            elevation_m=np.asarray(elevation_m, dtype=float),
        )
        result = _process_bathymetry(
            raw,
            inner_diameter_m=inner_diameter_m,
            wall_thickness_m=wall_thickness_m,
            roughness_m=roughness_m,
            u_value_W_m2K=u_value_W_m2K,
            ambient_temperature_C=ambient_temperature_C,
            smoothing_window_m=smoothing_window_m,
            segment_target_length_m=segment_target_length_m,
        )
        return {
            "pipes": [p.model_dump(mode="json") for p in result.pipes],
            "n_segments": len(result.pipes),
            "total_length_m": float(sum(p.length_m for p in result.pipes)),
            "max_inclination_deg": float(
                max(abs(p.inclination_deg) for p in result.pipes)
            ),
            "min_elevation_m": float(result.smoothed.elevation_m.min()),
            "max_elevation_m": float(result.smoothed.elevation_m.max()),
            "smoothed_preview": _profile_preview(result.smoothed),
            "as_built_preview": _profile_preview(result.as_built_nodes),
        }

    @server.tool(
        name="fetch_bathymetry",
        description=(
            "Fetch a seabed elevation profile along a polyline of "
            "(longitude, latitude) waypoints from an open-source "
            "bathymetry backend. The output chains directly into "
            "`process_bathymetry` — pass `process_bathymetry_input` "
            "as the {distance_m, elevation_m} arguments.\n\n"
            "BACKENDS:\n"
            "  * `emodnet+opentopodata` (default) — EMODnet REST "
            "(https://rest.emodnet-bathymetry.eu/) primary, "
            "OpenTopoData GEBCO global fallback. Best general-purpose "
            "choice: high-resolution composite where EMODnet has it, "
            "GEBCO global elsewhere. EMODnet is per-point HTTP — long "
            "routes are slow.\n"
            "  * `emodnet` — bare EMODnet REST. NaN outside scope.\n"
            "  * `opentopodata` — public REST API "
            "(https://www.opentopodata.org/). Default dataset "
            "`gebco2020` (~450 m global). Other supported datasets "
            "include `etopo1`, `mapzen`, `aster30m`. Honours the "
            "public 100 locations / request and 1 request / second "
            "limits; one retry on transient 5xx / network errors.\n"
            "  * `local-raster` — sample a local GEBCO / ETOPO "
            "GeoTIFF or NetCDF via rasterio (optional dependency, "
            "lazy-imported). Requires `raster_path`. CRS is "
            "auto-detected and reprojected from EPSG:4326 if needed.\n\n"
            "ARGS:\n"
            "  * `waypoints` (required) — list of "
            "{longitude_deg, latitude_deg} dicts in WGS-84 decimal "
            "degrees. Min 2 points; a 2-point list is a straight "
            "great-circle route.\n"
            "  * `spacing_m` (default 100) — along-route sample "
            "spacing for densification. Endpoints are anchored "
            "exactly; the last interval may be shorter.\n"
            "  * `backend` (default 'emodnet+opentopodata').\n"
            "  * `dataset` (default 'gebco2020', opentopodata only).\n"
            "  * `raster_path` (required for 'local-raster').\n"
            "  * `rate_limit_s` (default 1.0, opentopodata only).\n"
            "  * `timeout_s` (default 30, opentopodata only).\n"
            "  * `band` (default 1, local-raster only).\n\n"
            "SIGN CONVENTION: sea-floor depths are returned as "
            "**negative** elevations (matches GEBCO and the existing "
            "`process_bathymetry` fixtures). On-land points come back "
            "positive. Out-of-bounds / null cells are reported as NaN "
            "and counted in `meta.n_nan`.\n\n"
            "RETURNS: {process_bathymetry_input: {distance_m, "
            "elevation_m}, meta: {source, requested_spacing_m, "
            "n_samples, n_nan, total_length_m, min_elevation_m, "
            "max_elevation_m, bbox_lon_deg, bbox_lat_deg, waypoints}}."
        ),
    )
    def fetch_bathymetry_tool(
        waypoints: list[dict[str, float]],
        spacing_m: float = 100.0,
        backend: str = "emodnet+opentopodata",
        dataset: str | None = None,
        raster_path: str | None = None,
        rate_limit_s: float | None = None,
        timeout_s: float | None = None,
        band: int | None = None,
    ) -> dict[str, Any]:
        if not isinstance(waypoints, list) or len(waypoints) < 2:
            raise ValueError(
                "waypoints must be a list of at least 2 "
                "{longitude_deg, latitude_deg} objects."
            )
        wp = [
            Waypoint(
                longitude_deg=float(w["longitude_deg"]),
                latitude_deg=float(w["latitude_deg"]),
            )
            for w in waypoints
        ]
        sampler = _build_sampler(
            backend,
            dataset=dataset,
            raster_path=raster_path,
            rate_limit_s=rate_limit_s,
            timeout_s=timeout_s,
            band=band,
        )
        result = _fetch_bathymetry(wp, sampler, spacing_m=spacing_m)
        return {
            "process_bathymetry_input": result.to_process_input(),
            "meta": result.meta(),
        }

    @server.tool(
        name="estimate_pressure_drop",
        description=(
            "Single-phase Darcy–Weisbach pressure-drop estimate for the "
            "same CaseSpec sent to `run_case`. Use this to sanity-check "
            "OLGA results — flag the OLGA `total_pressure_drop_pa` if it "
            "differs from `dp_total_pa` by more than ~3x, or if it falls "
            "on the wrong side of the hydrostatic component when the line "
            "has significant elevation change.\n\n"
            "ASSUMPTIONS (caller-supplied, single-phase incompressible):\n"
            "  * `mixture_density_kg_m3` — bulk density [kg/m³]. Pick a "
            "representative value: light oil ≈ 800, water ≈ 1000, gas at "
            "line pressure ≈ 50–100, multiphase mixtures somewhere "
            "between. Document the choice in any report.\n"
            "  * `mixture_viscosity_pa_s` — bulk dynamic viscosity "
            "[Pa·s]. Light oil ≈ 1e-3, water ≈ 1e-3, gas ≈ 1.5e-5.\n\n"
            "Friction: Swamee–Jain for Re ≥ 4000, 64/Re for Re < 2300, "
            "linear blend across the transition. Hydrostatic head per "
            "segment: ρ·g·L·sin(inclination_deg). Fittings, bends, and "
            "acceleration losses are ignored.\n\n"
            "NOT a replacement for OLGA — only a sanity bound. Two-phase "
            "or compressible behaviour can swing the true ΔP by a factor "
            "of a few in either direction.\n\n"
            "Args:\n"
            "  * `case` — CaseSpec dict (same shape as `run_case`).\n"
            "  * `mixture_density_kg_m3` (float, > 0).\n"
            "  * `mixture_viscosity_pa_s` (float, > 0).\n\n"
            "Returns: { dp_friction_pa, dp_hydrostatic_pa, dp_total_pa, "
            "per_segment: [{ pipe_index, length_m, inner_diameter_m, "
            "velocity_m_s, reynolds, friction_factor, dp_friction_pa, "
            "dp_hydrostatic_pa }, ...], assumptions: {...} }."
        ),
    )
    def estimate_pressure_drop_tool(
        case: dict[str, Any],
        mixture_density_kg_m3: float,
        mixture_viscosity_pa_s: float,
    ) -> dict[str, Any]:
        spec = CaseSpec.model_validate(case)
        estimate = darcy_weisbach_estimate(
            spec,
            mixture_density_kg_m3=mixture_density_kg_m3,
            mixture_viscosity_pa_s=mixture_viscosity_pa_s,
        )
        return estimate.model_dump(mode="json")

    @server.tool(
        name="run_chain",
        description=(
            "Run a sequence of OLGA cases that share a global "
            "simulation timeline. Each case after the first restarts "
            "from the previous case's `.rsw` (OLGA writes one at the "
            "end of every run by default). Use this for multi-stage "
            "scenarios that don't fit one monolithic schedule: e.g. "
            "steady seed → shut-in cooldown → restart, or design-rate "
            "steady → blowdown → re-pressurise.\n\n"
            "INPUT — `chain` is a JSON object:\n"
            "  * `name` (str, optional) — chain label.\n"
            "  * `cases` (list[CaseSpec], required, >=1) — same shape "
            "as the `run_case` input. The first case may be steady or "
            "transient; every subsequent case MUST carry a "
            "`transient` block (restart only continues a transient "
            "state).\n\n"
            "TIME CONVENTION — IMPORTANT: each case's "
            "`transient.schedule[*].time_s` and "
            "`transient.profile_snapshots_s` are interpreted "
            "**relative to that run** (t=0 = start of this case). The "
            "chain runner sets each case's `start_time_s` to the "
            "previous case's `end_time_s_absolute` automatically, and "
            "the genkey builder offsets every TIME=(...) array by "
            "that amount before sending the genkey to OLGA. The "
            "per-case trend/profile CSVs come back with **absolute** "
            "simulation time on the chain timeline. Don't pre-offset "
            "your schedules — author them as if each case starts at "
            "0.\n\n"
            "AUTO-WIRING — for case `i` (i >= 1) the runner sets "
            "`restart_from = chain[i-1].restart_file` and "
            "`start_time_s = chain[i-1].end_time_s_absolute` UNLESS "
            "the user has already populated those fields explicitly. "
            "An explicit setting always wins.\n\n"
            "OUTPUT — a ChainResult JSON object with `status` "
            "(ok|failed), `workdir`, `duration_s`, `chain_end_time_s`, "
            "`cases` (one CaseResult per case actually executed; the "
            "chain stops on the first failure), and "
            "`stitched_trends` / `stitched_profiles`. Each stitched "
            "entry is an ArrayRef pointing at "
            "`<workdir>/stitched_trend_<name>.csv` (or "
            "`stitched_profile_<name>.csv`) with absolute time and a "
            "`case_index` column. Only trend/profile names that "
            "appear in **every** case are stitched; the rest stay "
            "available as per-case CSVs on each `cases[i]`.\n\n"
            "LINEAGE — the runner also writes `lineage.json` in each "
            "case subdir and `sequence.manifest.json` at the chain "
            "root. These sidecars record the parent restart file, "
            "absolute time window, topology signature, and status for "
            "dashboard physical-timeline views. Partial chains keep "
            "the manifest up to the failed row.\n\n"
            "Optional `workdir_root` argument overrides where "
            "artifacts land (default: ./runs/<chain-name>/). Per-case "
            "subdirs are named `<i:02d>-<case-name>/`."
        ),
    )
    def run_chain_tool(
        chain: dict[str, Any], workdir_root: str | None = None
    ) -> dict[str, Any]:
        spec = ChainSpec.model_validate(chain)
        if workdir_root is None:
            wd_root = _DEFAULT_RUNS_ROOT / _safe_segment(spec.name)
        else:
            wd_root = Path(workdir_root)
        result = run_chain(spec, _adapter(), wd_root)
        return result.model_dump(mode="json")

    @server.tool(
        name="identify_critical_points",
        description=(
            "Screen a production profile (no OLGA, very cheap) and "
            "return the critical-case shortlist with per-point "
            "reasons.\n\n"
            "INPUT shape:\n"
            "  * `profile` \u2014 a ProductionProfile JSON object: "
            "`{name, points: [{name, inlet_mass_flow_kg_s, "
            "inlet_temperature_C, inlet_gas_mass_fraction, "
            "outlet_pressure_pa, critical?, time_label?, water_cut?, "
            "q_oil_kg_s?, q_water_kg_s?, q_gas_kg_s?, oil_bbl_d?, "
            "water_bbl_d?, notes?}, ...], notes?, constants?}`. The "
            "top-level `constants` block is flattened into each point "
            "as defaults during ingestion (so the existing "
            "production_profile.json shape is supported as-is).\n"
            "  * `case` \u2014 the base CaseSpec dict (same shape as "
            "`run_case`). Only its first pipe's `inner_diameter_m` and "
            "the network length are used by the screen.\n"
            "  * `mixture_density_kg_m3`, `mixture_viscosity_pa_s` \u2014 "
            "bulk fluid properties for the cheap Darcy\u2013Weisbach "
            "pre-estimate (heuristics-pack defaults; document the "
            "choice).\n"
            f"  * `top_k` (int, default {DEFAULT_SCREEN_TOP_K}) \u2014 "
            "cap on the shortlist size; pass 0 to disable.\n"
            "  * `service` (str, optional) \u2014 plausibility-band tag "
            "(`single_phase_oil` / `single_phase_gas` / "
            "`multiphase_oil_dom` / `multiphase_gas_dom`); auto-detected "
            "from the base case GMF when omitted.\n\n"
            "SCREENS \u2014 three orthogonal flags combine and "
            "deduplicate:\n"
            "  1. **Envelope corners**: argmin/argmax over flow, GMF, "
            "and water cut (if present).\n"
            "  2. **Heuristic flags**: `Usg < Usg_min` (sweep failure), "
            "`Um < 1 m/s` (low-velocity gating), estimator "
            "`\u0394P/km` outside the service band.\n"
            "  3. **User tags**: any point with `critical: true`.\n\n"
            "RETURNS: { profile_name, selected: [name, \u2026], reasons: "
            "{name: [reason, \u2026]}, screened_metrics: {name: {Usg_m_s, "
            "Usl_m_s, Um_m_s, Usg_min_sweep_m_s, estimator_dp_total_pa, "
            "estimator_dp_per_km_kpa}}, top_k_applied }."
        ),
    )
    def identify_critical_tool(
        profile: dict[str, Any],
        case: dict[str, Any],
        mixture_density_kg_m3: float,
        mixture_viscosity_pa_s: float,
        top_k: int = DEFAULT_SCREEN_TOP_K,
        service: str | None = None,
    ) -> dict[str, Any]:
        prof = ProductionProfile.model_validate(profile)
        report = identify_critical(
            prof,
            case,
            mixture_density_kg_m3=mixture_density_kg_m3,
            mixture_viscosity_pa_s=mixture_viscosity_pa_s,
            top_k=None if top_k <= 0 else top_k,
            service=service,
        )
        return {
            "profile_name": prof.name,
            "selected": list(report.selected),
            "reasons": {n: list(rs) for n, rs in report.reasons.items()},
            "screened_metrics": report.screened_metrics,
            "top_k_applied": report.top_k_applied,
        }

    @server.tool(
        name="run_profile",
        description=(
            "Materialise and run a production profile through OLGA. "
            "One subdir per point under `<workdir>/<point-name>/` "
            "with `case.json` + `result.json` (Playbook F flat "
            "layout). Per-point failures are non-fatal \u2014 the run "
            "continues and reports the error in that row.\n\n"
            f"HARD CAP \u2014 at most {RUN_PROFILE_HARD_CAP} cases per "
            "call; pass `confirm=True` to override after the user has "
            "acknowledged the OLGA wall-clock cost. The standard \u2018>10 "
            "cases needs confirmation\u2019 agent rule still applies on "
            "top.\n\n"
            "INPUT:\n"
            "  * `profile` \u2014 ProductionProfile JSON (same shape as "
            "`identify_critical_points`).\n"
            "  * `case` \u2014 base CaseSpec dict; boundary is "
            "overwritten per point.\n"
            "  * `workdir` (str, optional) \u2014 root for per-point "
            "subdirs. Default: `runs/<profile-name>/`.\n"
            "  * `only_critical` (bool, default False) \u2014 run only "
            "the points selected by the built-in screen (uses the "
            "`mixture_density_kg_m3`, `mixture_viscosity_pa_s`, `top_k`, "
            "and `service` arguments).\n"
            "  * `mixture_density_kg_m3`, `mixture_viscosity_pa_s` "
            "(float, optional) \u2014 required when `only_critical=True`.\n"
            f"  * `top_k` (int, default {DEFAULT_SCREEN_TOP_K}) \u2014 "
            "screen cap when `only_critical=True`.\n"
            "  * `service` (str, optional) \u2014 plausibility-band tag.\n"
            "  * `confirm` (bool, default False) \u2014 override the hard "
            "cap.\n"
            "  * `write_plots` (bool, default True) — emit four "
            "standard PNGs into `<workdir>/plots/`.\n"
            "  * `max_workers` (int, default 1) — number of OLGA "
            "cases to run concurrently. Raise only after confirming "
            "OLGA license headroom for concurrent opi.exe sessions.\n\n"
            "RETURNS: { profile_name, workdir, n_requested, n_ok, "
            "n_failed, points: [{name, status, case_dir, error, "
            "arrival_pressure_bar, arrival_temperature_C, total_dp_bar, "
            "dp_per_km_kpa, heat_loss_kW, liquid_inventory_m3, "
            "mean_holdup, max_segment_holdup}, \u2026], aggregates: "
            "{KPI: {min, mean, max, n}, \u2026} }. Side files written: "
            "`profile_result.json`, `summary.csv`, `report.md`, "
            "`plots/*.png`."
        ),
    )
    def run_profile_tool(
        profile: dict[str, Any],
        case: dict[str, Any],
        workdir: str | None = None,
        only_critical: bool = False,
        mixture_density_kg_m3: float | None = None,
        mixture_viscosity_pa_s: float | None = None,
        top_k: int = DEFAULT_SCREEN_TOP_K,
        service: str | None = None,
        confirm: bool = False,
        write_plots: bool = True,
        max_workers: int = 1,
    ) -> dict[str, Any]:
        prof = ProductionProfile.model_validate(profile)
        if workdir is None:
            wd = _DEFAULT_RUNS_ROOT / _safe_segment(prof.name)
        else:
            wd = Path(workdir)
        selected_names: list[str] | None = None
        critical_report = None
        assumptions: dict[str, float] | None = None
        if only_critical:
            if mixture_density_kg_m3 is None or mixture_viscosity_pa_s is None:
                raise ValueError(
                    "only_critical=True requires mixture_density_kg_m3 "
                    "and mixture_viscosity_pa_s."
                )
            critical_report = identify_critical(
                prof,
                case,
                mixture_density_kg_m3=mixture_density_kg_m3,
                mixture_viscosity_pa_s=mixture_viscosity_pa_s,
                top_k=None if top_k <= 0 else top_k,
                service=service,
            )
            selected_names = list(critical_report.selected)
            assumptions = {
                "mixture_density_kg_m3": mixture_density_kg_m3,
                "mixture_viscosity_pa_s": mixture_viscosity_pa_s,
            }
        result = run_profile(
            prof,
            case,
            _adapter(),
            wd,
            point_names=selected_names,
            confirm=confirm,
            max_workers=max_workers,
        )
        out_payload = result.to_dict()
        (wd / "profile_result.json").write_text(
            __import__("json").dumps(out_payload, indent=2), encoding="utf-8"
        )
        write_summary_csv(result, wd / "summary.csv")
        write_profile_report(
            result, prof, critical_report, wd / "report.md",
            assumptions=assumptions,
        )
        if write_plots:
            try:
                plot_profile(result, prof, wd / "plots")
            except Exception:  # noqa: BLE001 — plotting is best-effort
                pass
        return out_payload

    @server.tool(
        name="validate_network",
        description=(
            "Cheap (no OLGA) validation of a CaseSpec's `network` block. "
            "Runs every NetworkSpec / BranchSpec / NodeSpec / ConnectionSpec "
            "/ source validator and returns a structured ok/error report.\n\n"
            "Use this BEFORE `run_case` while drafting a multi-branch "
            "topology — catches mis-typed locations, dangling endpoints, "
            "duplicated names, cyclic graphs, etc., in milliseconds rather "
            "than after a full OLGA run.\n\n"
            "INPUT:\n"
            "  * `case` — same CaseSpec dict sent to `run_case`.\n\n"
            "RETURNS: { ok: bool, errors: [str, ...], summary: { "
            "n_branches, n_pipes, n_nodes, n_connections, n_sources, "
            "branch_names, source_kinds, total_length_m } }. When `ok` is "
            "False, `errors` lists each validation error verbatim and "
            "`summary` is omitted."
        ),
    )
    def validate_network_tool(case: dict[str, Any]) -> dict[str, Any]:
        try:
            spec = CaseSpec.model_validate(case)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "errors": [str(exc)]}
        net = spec.network
        return {
            "ok": True,
            "errors": [],
            "summary": {
                "n_branches": len(net.branches),
                "n_pipes": sum(len(b.pipes) for b in net.branches),
                "n_nodes": len(net.nodes),
                "n_connections": len(net.connections),
                "n_sources": len(net.sources),
                "branch_names": [b.name for b in net.branches],
                "source_kinds": [s.kind for s in net.sources],
                "total_length_m": float(
                    sum(p.length_m for b in net.branches for p in b.pipes)
                ),
            },
        }

    @server.tool(
        name="run_wave",
        description=(
            "Run an explicit list of CaseSpecs under one wave dir. "
            "Library replacement for hand-written per-study wave "
            "wrappers. Writes wave.manifest.json before any case "
            "starts, then per-case case.json + result.json + "
            "lineage.json. Returns a WaveResult summary.\n\n"
            "INPUT — `wave` is a WaveSpec dict:\n"
            "  * `name` (str, required) — wave label.\n"
            "  * `cases` (list[{name, case}], required) — each entry "
            "carries a sub-dir name and the full CaseSpec payload.\n\n"
            "Args:\n"
            "  * `wave` (dict, required) — the WaveSpec.\n"
            "  * `workdir` (str, required) — wave root dir. Each case "
            "lands in <workdir>/<safe(name)>/. When this sits under a "
            "canonical runs/<project>/<scope>/<wave>/ layout the "
            "manifest carries project/scope; otherwise None.\n"
            "  * `max_workers` (int, default 1) — concurrent opi.exe "
            "subprocesses. Raise only after confirming OLGA license "
            "headroom.\n\n"
            "Returns a dict with `wave_name`, `workdir`, `n_total`, "
            "`n_ok`, `n_failed`, and per-case rows."
        ),
    )
    def run_wave_tool(
        wave: dict[str, Any],
        workdir: str,
        max_workers: int = 1,
    ) -> dict[str, Any]:
        spec = WaveSpec.model_validate(wave)
        wd = Path(workdir)
        result = run_wave(spec, _adapter(), wd, max_workers=max_workers)
        return result.model_dump(mode="json")

    @server.tool(
        name="scope_open",
        description=(
            "Open (or reopen) a study scope. Atomically writes "
            "scope.json under runs/<project>/<scope>/ and creates "
            "project.json if absent. Idempotent for already-open "
            "scopes; refuses to reopen closed/aborted scopes unless "
            "`reopen=True`.\n\n"
            "Args:\n"
            "  * `project` (str, required)\n"
            "  * `scope` (str, required)\n"
            "  * `recipe` (str, optional) — recipe letter (A-K)\n"
            "  * `goal` (str, optional) — one-line study goal\n"
            "  * `description` (str, optional) — project description "
            "(applied only when project.json is freshly created)\n"
            "  * `reopen` (bool, default False)\n"
            "  * `runs_root` (str, optional) — defaults to 'runs/'.\n\n"
            "Returns the ScopeManifest as a dict."
        ),
    )
    def scope_open_tool(
        project: str,
        scope: str,
        recipe: str | None = None,
        goal: str | None = None,
        description: str | None = None,
        reopen: bool = False,
        runs_root: str | None = None,
    ) -> dict[str, Any]:
        rr = Path(runs_root) if runs_root else _DEFAULT_RUNS_ROOT
        try:
            manifest = open_scope(
                rr,
                project=project,
                scope=scope,
                recipe=recipe,
                goal=goal,
                description=description,
                reopen=reopen,
            )
        except ScopeStateError as exc:
            raise ValueError(str(exc)) from exc
        return manifest.model_dump(mode="json")

    @server.tool(
        name="scope_close",
        description=(
            "Close a study scope. Stamps closed_at and (optionally) a "
            "summary into scope.json. Outcome may be 'closed' "
            "(default) or 'aborted'.\n\n"
            "Args:\n"
            "  * `project` (str, required)\n"
            "  * `scope` (str, required)\n"
            "  * `summary` (str, optional) — closing summary\n"
            "  * `outcome` (str, default 'closed') — 'closed' | "
            "'aborted'\n"
            "  * `runs_root` (str, optional)\n\n"
            "Returns the closed ScopeManifest as a dict."
        ),
    )
    def scope_close_tool(
        project: str,
        scope: str,
        summary: str | None = None,
        outcome: str = "closed",
        runs_root: str | None = None,
    ) -> dict[str, Any]:
        rr = Path(runs_root) if runs_root else _DEFAULT_RUNS_ROOT
        if outcome not in ("closed", "aborted"):
            raise ValueError(
                f"outcome must be 'closed' or 'aborted'; got {outcome!r}"
            )
        try:
            manifest = close_scope(
                rr,
                project=project,
                scope=scope,
                summary=summary,
                outcome=outcome,  # type: ignore[arg-type]
            )
        except ScopeStateError as exc:
            raise ValueError(str(exc)) from exc
        return manifest.model_dump(mode="json")

    @server.tool(
        name="scope_status",
        description=(
            "Read the ScopeManifest at runs/<project>/<scope>/"
            "scope.json. Raises FileNotFoundError if no scope.json "
            "exists."
        ),
    )
    def scope_status_tool(
        project: str,
        scope: str,
        runs_root: str | None = None,
    ) -> dict[str, Any]:
        rr = Path(runs_root) if runs_root else _DEFAULT_RUNS_ROOT
        manifest = scope_status(rr, project=project, scope=scope)
        if manifest is None:
            raise FileNotFoundError(
                f"no scope.json for {project}/{scope} under {rr}"
            )
        return manifest.model_dump(mode="json")

    return server


def _profile_preview(profile: Any) -> list[list[float]]:
    return [
        [float(d), float(z)]
        for d, z in zip(profile.distance_m[:5], profile.elevation_m[:5], strict=False)
    ]


def _to_float(s: str) -> float | None:
    if s == "" or s is None:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def main() -> None:
    """Run the MCP server over stdio."""
    build_server().run()


if __name__ == "__main__":
    main()
