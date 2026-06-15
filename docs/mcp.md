# MCP server

Started by the `fabot-mcp` console script (or `python -m fabot.mcp.cli`).
The server speaks stdio MCP and exposes sixteen tools, grouped by role:

- **Run cases (live OLGA):** `run_case`, `run_chain`, `run_profile`,
  `run_wave`.
- **Wave polling (no OLGA):** `wave_status`, `wave_wait`.
- **Screening / validation (no OLGA):** `identify_critical_points`,
  `validate_network`, `estimate_pressure_drop`, `check_numerics`.
- **Bathymetry:** `fetch_bathymetry`, `process_bathymetry`.
- **Data access:** `read_array`.
- **Scope / workspace:** `scope_open`, `scope_close`, `scope_status`.

## `run_case`

Run one OLGA case end-to-end. Steady by default; transient when the
`CaseSpec` carries a `transient` block. Multi-branch tree topologies
(manifolds, looped flowlines) are first-class; the result carries a
`per_branch` block of `BranchKpis` alongside the aggregate top-level
KPIs.

**Args**

| Name | Type | Notes |
|---|---|---|
| `case` | object | A [`CaseSpec`](case-spec.md) JSON dict. |
| `workdir` | string, optional | Where artifacts land. Default `./runs/<name>/`. |

**Returns** a [`CaseResult`](case-spec.md#caseresult-output) JSON dict.

```mermaid
sequenceDiagram
    participant L as LLM
    participant S as MCP server
    participant R as run_case
    participant A as OpiBatchAdapter
    participant O as opi.exe

    L->>S: tool call run_case(case)
    S->>R: validate &rarr; CaseSpec
    R->>A: SteadyCase + extra_trend_points
    A->>O: opi.exe ... case.genkey
    O-->>A: .tpl, .ppl, log
    A-->>R: SteadyResult
    R-->>S: CaseResult (KPIs + ArrayRefs)
    S-->>L: JSON
```

The runner threads the `(pipe, section)` pair from every requested
scalar/trend `location` into the `.genkey` so the matching `TRENDDATA`
lines are emitted. The defaults (PIPE-1 + last pipe at section 1) are
preserved.

## `run_chain`

Run a sequence of cases where each case after the first restarts
from the previous case's `.rsw` snapshot. Use this for steady seed
→ shut-in → cooldown → restart, blowdown → re-pressurise, or any
multi-stage transient that needs to carry state across.

**Args**

| Name | Type | Notes |
|---|---|---|
| `chain` | object | A `ChainSpec` JSON dict: `{name, cases: [CaseSpec, ...]}`. Cases 1+ must carry a `transient` block. |
| `workdir_root` | string, optional | Default `./runs/<chain.name>/`. Each case lands in `<workdir_root>/<i:02d>-<safe(case.name)>/`. |

**Returns** a `ChainResult` JSON dict:

```
{
  name, status, workdir, duration_s, chain_end_time_s,
  cases: [CaseResult, ...],
  stitched_trends:   { name: ArrayRef },   // [time_s, case_index, <var>]
  stitched_profiles: { name: ArrayRef }    // [time_s, distance_m, pipe_index, case_index, <var>]
}
```

The chain runner auto-wires `restart_from` and `start_time_s` for
cases 1+ from the previous case's `restart_file` and
`end_time_s_absolute`. User-set values override. Times in
`TransientStep.time_s` and `profile_snapshots_s` stay 0-based; the
runner offsets them when emitting the genkey. Stitched CSVs at the
chain root carry **absolute** simulation time so timelines connect
cleanly across the chain. The chain also writes `lineage.json` in each
case directory and `sequence.manifest.json` at the chain root, so the
dashboard can follow the physical restart sequence. The chain stops on
the first failed case, leaving a partial sequence manifest with the
failed row included.
## `run_profile`

Materialise and run a [production profile](profile.md) through OLGA —
one subdir per point under `<workdir>/<point-name>/` with `case.json`
+ `result.json`. Per-point failures are non-fatal: the run continues
and records the error in that row.

**Args**

| Name | Type | Notes |
|---|---|---|
| `profile` | object | A `ProductionProfile` JSON dict (same shape as `identify_critical_points`). |
| `case` | object | Base [`CaseSpec`](case-spec.md); boundary is overwritten per point. |
| `workdir` | string, optional | Root for per-point subdirs. Default `runs/<profile-name>/`. |
| `only_critical` | bool, default false | Run only the points the built-in screen selects. Requires the `mixture_*` args. |
| `mixture_density_kg_m3` | float, optional | Required when `only_critical=true`. |
| `mixture_viscosity_pa_s` | float, optional | Required when `only_critical=true`. |
| `top_k` | int | Screen cap when `only_critical=true`. |
| `service` | string, optional | Plausibility-band tag. |
| `confirm` | bool, default false | Override the 30-case hard cap. |
| `write_plots` | bool, default true | Emit four standard PNGs into `<workdir>/plots/`. |
| `max_workers` | int, default 1 | Concurrent `opi.exe` subprocesses. Raise only after confirming OLGA license headroom. |

**Returns** `{ profile_name, workdir, n_requested, n_ok, n_failed,
points: [...], aggregates: { KPI: {min, mean, max, n} } }`. Side files:
`profile_result.json`, `summary.csv`, `report.md`, `plots/*.png`. See
[Production profiles](profile.md) for the profile JSON shape.

## `identify_critical_points`

Cheap (no OLGA) screen of a production profile — returns the
critical-case shortlist with per-point reasons. Three orthogonal
flags combine and deduplicate: envelope corners (argmin/argmax over
flow, GMF, water cut), heuristic flags (`Usg < Usg_min`, `Um < 1 m/s`,
estimator `ΔP/km` outside the service band), and user `critical: true`
tags.

**Args**

| Name | Type | Notes |
|---|---|---|
| `profile` | object | A `ProductionProfile` JSON dict. |
| `case` | object | Base [`CaseSpec`](case-spec.md); only first-pipe `inner_diameter_m` and network length are used. |
| `mixture_density_kg_m3` | float | Bulk density for the cheap Darcy–Weisbach pre-estimate. |
| `mixture_viscosity_pa_s` | float | Bulk viscosity for the same. |
| `top_k` | int | Cap on shortlist size; `0` disables. |
| `service` | string, optional | Plausibility-band tag (`single_phase_oil` / `single_phase_gas` / `multiphase_oil_dom` / `multiphase_gas_dom`); auto-detected from base-case GMF when omitted. |

**Returns** `{ profile_name, selected: [name, ...], reasons: {name:
[reason, ...]}, screened_metrics: {name: {Usg_m_s, Usl_m_s, Um_m_s,
Usg_min_sweep_m_s, estimator_dp_total_pa, estimator_dp_per_km_kpa}},
top_k_applied }`.

## `run_wave`

Run an explicit list of `CaseSpec`s under one wave dir — the library
replacement for hand-written per-study wave wrappers. Writes
`wave.manifest.json` before any case starts, then per-case
`case.json` + `result.json` + `lineage.json`.

**Args**

| Name | Type | Notes |
|---|---|---|
| `wave` | object | A `WaveSpec`: `{name, cases: [{name, case}, ...]}` — each entry carries a sub-dir name and the full `CaseSpec`. |
| `workdir` | string | Wave root dir. Each case lands in `<workdir>/<safe(name)>/`. Under a canonical `runs/<project>/<scope>/<wave>/` layout the manifest carries project/scope. |
| `max_workers` | int, default 1 | Concurrent `opi.exe` subprocesses. Raise only after confirming OLGA license headroom. |

**Returns** `{ wave_name, workdir, n_total, n_ok, n_failed, ...per-case
rows }`. Launch async for 2+ cases and poll with `wave_status` /
`wave_wait` — never re-launch a running wave.

## `wave_status`

Read the `wave.manifest.json` written by `run_profile` / `run_chain` /
`run_wave` and report per-case status plus aggregate counts. Read-only
— never re-launches OLGA, so it is safe to poll repeatedly while a wave
is still running.

**Args**

| Name | Type | Notes |
|---|---|---|
| `workdir` | string | Wave root dir (the one holding `wave.manifest.json`). |

**Returns** `{ name, kind, workdir, started_at, pid, queued, running,
done, failed, n_total, n_queued, n_running, n_done, n_failed, all_done
}`, where `kind` is `profile` or `chain`. The `queued`/`running`/`done`/`failed`
lists hold per-case snapshots (name, case_dir, status, timestamps,
top-level KPIs when available, `numerics_verdict`, first 5
`olga_messages`).

## `wave_wait`

Block until a wave makes progress, finishes, or times out — the
anti-zoning-out long-poll wrapper around `wave_status`. Safe against an
in-flight async wave; never signals OLGA. Use it instead of ending a
turn with "I'll check later".

**Args**

| Name | Type | Notes |
|---|---|---|
| `workdir` | string | Wave root dir. |
| `until` | string, default `next-case` | `next-case` returns when any case becomes terminal vs. the entry baseline; `all-done` waits until every planned case is terminal. |
| `timeout_s` | float, default 90 | Wall-clock cap. `0` for a single non-blocking snapshot. |
| `poll_interval_s` | float, default 2 | Seconds between manifest reads. |

**Returns** `{ reason, elapsed_s, new_terminal: [...], status:
<WaveStatus> }`, where `reason` is `progress`, `all_done`, or
`timeout`.

## `check_numerics`

Post-hoc numerics-health check on a finished OLGA case dir. Reads the
`.out` / `.olgalog` / `.live.log` artefacts already on disk and returns
a `NumericsHealth` report — does not invoke OLGA. Intended for the
pilot-then-wave workflow: run one representative case, check the
verdict + raw context, then expand the wave.

**Args**

| Name | Type | Notes |
|---|---|---|
| `case_dir` | string | A case dir produced by `run_case` / `run_profile` / `run_chain`. |

**Returns** `{ verdict, reasons: [...], n_time_steps,
n_time_step_cuts, min/max/avg_time_step_s, total_simulated_time_s,
total_execution_time_s, walltime_per_simsec, time_step_excerpt,
timing_excerpt, mass_error_excerpts, olga_messages, log_paths }`,
where `verdict` is `ok`, `warn`, `fail`, or `unknown`.
## `read_array`

Read rows from a CSV side file referenced by an `ArrayRef`.

**Args**

| Name | Type | Notes |
|---|---|---|
| `path` | string | `ArrayRef.path` from a previous `run_case` result. |
| `start` | int, default 0 | First row to return (0-indexed; header excluded). |
| `count` | int, default 200, max 5000 | How many rows. |

**Returns** `{ path, columns, n_rows, start, count, rows }`.

The whole CSV is always available on disk; this tool just gives the
LLM a paged window without forcing it to read the file directly.

## `fetch_bathymetry`

Fetch a seabed elevation profile along a polyline of
(longitude, latitude) waypoints from an open-source bathymetry
backend. The output chains directly into `process_bathymetry`.

**Args**

| Name | Type | Notes |
|---|---|---|
| `waypoints` | list[object] | `{longitude_deg, latitude_deg}` in WGS-84 decimal degrees. Min 2 points; a 2-point list is a great-circle route. |
| `spacing_m` | float, default 100 | Along-route sample spacing. Endpoints anchored exactly. |
| `backend` | string, default `emodnet+opentopodata` | Also `emodnet`, `opentopodata`, `local-raster`. |
| `dataset` | string, default `gebco2020` | `opentopodata` only (also `etopo1`, `mapzen`, `aster30m`). |
| `raster_path` | string | Required for `local-raster` (GeoTIFF / NetCDF via rasterio). |
| `rate_limit_s` | float, default 1.0 | `opentopodata` only. |
| `timeout_s` | float, default 30 | `opentopodata` only. |
| `band` | int, default 1 | `local-raster` only. |

**Sign convention:** sea-floor depths come back as **negative**
elevations (matches GEBCO and the `process_bathymetry` fixtures);
on-land points are positive; out-of-bounds / null cells are NaN and
counted in `meta.n_nan`.

**Returns** `{ process_bathymetry_input: {distance_m, elevation_m},
meta: {source, requested_spacing_m, n_samples, n_nan, total_length_m,
min_elevation_m, max_elevation_m, bbox_lon_deg, bbox_lat_deg,
waypoints} }`. Pass `process_bathymetry_input` straight into
`process_bathymetry`.

## `process_bathymetry`

Turn a raw seabed survey into as-built `PipeSpec`s ready for `run_case`.

**Args**

| Name | Type | Notes |
|---|---|---|
| `distance_m` | list[float] | Strictly increasing horizontal distances [m]. |
| `elevation_m` | list[float] | Same length as `distance_m`. |
| `inner_diameter_m` | float, default 0.2032 | 8" by default. |
| `wall_thickness_m` | float, default 0.012 | |
| `roughness_m` | float, default 5e-5 | |
| `u_value_W_m2K` | float, default 2.5 | |
| `ambient_temperature_C` | float, default 4.0 | |
| `smoothing_window_m` | float, default 100 | Rolling-mean window. |
| `segment_target_length_m` | float, default 200 | Resample target spacing. |

**Returns** `{ pipes, n_segments, total_length_m, max_inclination_deg,
min_elevation_m, max_elevation_m, smoothed_preview, as_built_preview }`.
Previews are the first 5 (distance, elevation) pairs.

The LLM is responsible for *supplying* the raw bathymetry. A worked
example of synthesising one (long sine + short-scale random hills /
troughs) and feeding it through this tool lives in
`scripts/synthetic_tieback.py`.

To form a tieback with a riser, append a vertical `PipeSpec`
(`inclination_deg=90`) to the returned `pipes` before calling
`run_case`.

## `estimate_pressure_drop`

Per-branch single-phase Darcy–Weisbach pressure-drop estimate for
the same `CaseSpec` payload sent to `run_case`. Use it as a sanity
bound on the OLGA `total_pressure_drop_pa` KPI.

**Args**

| Name | Type | Notes |
|---|---|---|
| `case` | object | A [`CaseSpec`](case-spec.md) JSON dict. |
| `mixture_density_kg_m3` | float, > 0 | Bulk density. Light oil ≈ 800, water ≈ 1000, gas ≈ 50–100. |
| `mixture_viscosity_pa_s` | float, > 0 | Bulk dynamic viscosity. Oil/water ≈ 1e-3, gas ≈ 1.5e-5. |

**Returns** `{ dp_friction_pa, dp_hydrostatic_pa, dp_total_pa,
per_segment: [...], per_branch: { name: BranchEstimate }, assumptions: {...} }`.
Each `BranchEstimate` carries `dp_friction_pa`, `dp_hydrostatic_pa`,
`dp_total_pa`, `inlet_mass_flow_kg_s` (sum of MASSFLOW sources on
that branch, signed), `skipped_sources` (PRESSUREDRIVEN /
INFLOWRELATION names that the estimator can't evaluate), and the
per-segment breakdown.

**Method**

* Friction factor: Swamee–Jain for Re ≥ 4000, `64/Re` for Re < 2300,
  linear blend across the transition.
* Per-segment friction ΔP: $f \cdot (L/D) \cdot \tfrac{1}{2} \rho v^2$.
* Per-segment hydrostatic head: $\rho \cdot g \cdot L \cdot \sin(\theta)$.
* Single-phase, incompressible — mass flow held constant per branch,
  density and viscosity held constant along the line.
* In-line negative MASSFLOW sources reduce the local mass flow on
  downstream segments of the same branch.
* Junction pressure-balance is **not** attempted — each branch is
  integrated from its own MASSFLOW sources only. Trunk branches
  downstream of a junction therefore report zero inlet flow in this
  estimator (OLGA does the actual mixing). Top-level `dp_total_pa`
  reports the **largest** branch ΔP.
* Fittings, bends, acceleration losses are ignored.

**Not** a replacement for OLGA. Two-phase or compressible behaviour
can move the true ΔP by a factor of a few. Flag the OLGA result if it
differs from `dp_total_pa` by more than ~3×, or sits on the wrong side
of the hydrostatic component when there is significant elevation
change.

## `validate_network`

Cheap (no OLGA) validation of a `CaseSpec.network` block. Runs every
NetworkSpec / BranchSpec / NodeSpec / ConnectionSpec / source
validator and returns a structured ok/error report.

Use this **before** `run_case` while drafting a multi-branch topology
— catches mis-typed locations, dangling endpoints, duplicated names,
cyclic graphs, etc., in milliseconds rather than after a full OLGA run.

**Args**

| Name | Type | Notes |
|---|---|---|
| `case` | object | The same [`CaseSpec`](case-spec.md) JSON dict sent to `run_case`. |

**Returns** `{ ok: bool, errors: [str, ...], summary: { n_branches,
n_pipes, n_nodes, n_connections, n_sources, branch_names,
source_kinds, total_length_m } }`. When `ok` is `false`, `summary`
is omitted and `errors[0]` carries the validation message.

## `scope_open` / `scope_close` / `scope_status`

Manage a study scope under `runs/<project>/<scope>/`. These wrap the
`fabot.workspace` scope helpers and keep `scope.json` (and a
`project.json` when absent) in sync.

`scope_open` atomically writes `scope.json` and creates `project.json`
if absent. Idempotent for an already-open scope; refuses to reopen a
closed/aborted scope unless `reopen=true`.

| Name | Type | Notes |
|---|---|---|
| `project` | string | Required. |
| `scope` | string | Required. |
| `recipe` | string, optional | Recipe letter (A–K). |
| `goal` | string, optional | One-line study goal. |
| `description` | string, optional | Project description (applied only when `project.json` is freshly created). |
| `reopen` | bool, default false | Allow reopening a closed/aborted scope. |
| `runs_root` | string, optional | Defaults to `runs/`. |

`scope_close` stamps `closed_at` and an optional `summary` into
`scope.json`. `outcome` is `closed` (default) or `aborted`.

| Name | Type | Notes |
|---|---|---|
| `project`, `scope` | string | Required. |
| `summary` | string, optional | Closing summary. |
| `outcome` | string, default `closed` | `closed` or `aborted`. |
| `runs_root` | string, optional | |

`scope_status` reads the `ScopeManifest` at
`runs/<project>/<scope>/scope.json` and raises if none exists.

All three return the `ScopeManifest` as a dict.

## What the server does NOT do

- No case templates / factories / parameter sweeps.
- No central database or case template store. Persistence is the local
  OLGA artifact tree: `case.json`, `result.json`, CSV side files,
  wave / sequence manifests, and lineage sidecars under `workdir`.
  If you want a study-of-record, the LLM should keep its own log of
  the `case` payloads and `result.workdir` paths.
