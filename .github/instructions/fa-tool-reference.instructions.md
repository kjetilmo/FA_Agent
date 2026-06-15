---
description: FA Bot MCP/CLI tool reference — `CaseSpec` schemas, variables, locations, KPIs, hard limits.
applyTo: 'runs/**'
---

# FA Bot tool reference

The `fabot` tools are available through two surfaces with identical
schemas:

- **CLI** (current default): invoke as
  `& 'C:\ProgramData\Anaconda3\python.exe' -m fabot.cli <subcommand> ...`
  from the workspace root. Subcommands consume JSON files and emit
  JSON. This is what the Flow Assurance Expert agent uses today.
- **MCP server** (when policy allows): the same operations exposed
  as MCP tools by `fabot-mcp`. Tool names are noted next to each
  CLI subcommand below.

Schemas are validated by Pydantic with `extra="forbid"` — unknown
fields raise. SI units throughout.

## `run-case` (MCP: `run_case`)

Run one OLGA case — steady by default; transient when the `CaseSpec`
carries a `transient` block.

CLI:

```powershell
& 'C:\ProgramData\Anaconda3\python.exe' -m fabot.cli run-case `
    runs/<project>/<scope>/<case>/case.json --workdir runs/<project>/<scope>/<case>/
```

Writes `runs/<project>/<scope>/<case>/result.json` (the same `CaseResult`
payload the MCP tool returns). Exit code 0 on success, 1 on a failed
OLGA run, 2 on a CLI/validation error.

License checkout failures are queued inside the live adapter: when
`opi.exe` returns recognizable OLGA / FLEX license-unavailable text, the
adapter waits 30 s and retries the same local run, up to 30 attempts.
Cloud execution switches remain rejected; unrelated non-zero OLGA exits
still fail the case.

### Input — `case` (CaseSpec dict)

| Field | Type | Notes |
|---|---|---|
| `name` | str | Default `"case"`. Used as artifact dir name. |
| `network` | NetworkSpec | Required. Multi-branch topology (branches + nodes + connections + sources). See below. |
| `fluid_path` | str \| null | Absolute path to an OLGA `.tab` PVT table. **Mutually exclusive with `fluid`** — set exactly one. Legacy / measured-PVT path. |
| `fluid` | BlackOilFluid \| null | Parametric blackoil fluid (no `.tab` needed). **Mutually exclusive with `fluid_path`**. Schema below. Use `fabot.fluids.presets.{light_gas_condensate, medium_blackoil, heavy_oil}` for ready-made screening fluids. |
| `fluid_label` | str \| null | Auto-detected from the `.tab` if omitted. Ignored when `fluid` is set. |
| `end_time_s` | float | Default 600, > 0. Must be ≥ schedule horizon when transient. |
| `scalars` | list[ScalarRequest] | Default `[]`. |
| `profiles` | list[ProfileRequest] | Default `[]`. |
| `trends` | list[TrendRequest] | Default `[]`. |
| `valves` | list[ValveSpec] | Default `[]`. Section-boundary HYDROVALVEs inside the flowpath. See below. |
| `leaks` | list[LeakSpec] | Default `[]`. Section-bounded OLGA LEAK boundaries, primarily flare-blowdown orifices. See below. |
| `transient` | TransientSpec \| null | Default null (steady). See below. |
| `numerics` | IntegrationSpec | Default `IntegrationSpec()` — today's hard-coded MAXDT/MINDT/DTSTART. See below. |
| `hydrate_curve` | HydrateCurve \| null | Optional hydrate-formation boundary. When set on a transient run with a parsable `.ppl`, the post-processor attaches a `HydrateMarginResult` to the result and writes a `(time, distance, margin_C)` CSV side file. Ignored on steady runs. See below. |
| `restart_from` | str \| null | Path to a `.rsw` file from a previous run. Requires `transient` to be set. Existence and `.rsw` suffix are checked at validation. |
| `start_time_s` | float, ≥ 0 | Default `0.0`. Absolute simulation time at which **this** run begins. All times in `transient.schedule` and `transient.profile_snapshots_s` are interpreted **relative to `start_time_s`** (so the user always writes 0-based schedules). The genkey emits `ENDTIME = start_time_s + end_time_s`. When `restart_from` is set, OLGA's restore-all policy means STARTTIME is omitted from the genkey and OLGA picks up from the .rsw's recorded time — the chain runner sets `start_time_s` to that value so KPI windows and stitched CSVs line up. |
| `restart_snapshots` | list[float] \| null | Relative WRITETIME points for restart `.rsw` snapshots in transient cases. `null` keeps the hourly + final default; decision-bearing cooldown / blowdown / restart studies should set explicit handoff times. |

Optional second arg `workdir` (str) overrides where artifacts land
(default `./runs/<name>/`). Always set this to
`runs/<project>/<scope>/<case-name>/`.

### `PipeSpec`

| Field | Default | Constraint |
|---|---|---|
| `length_m` | — | > 0 |
| `inner_diameter_m` | — | > 0 |
| `wall_thickness_m` | 0.012 | > 0, < ID |
| `roughness_m` | 5e-5 | ≥ 0 |
| `inclination_deg` | 0.0 | -90 ≤ x ≤ 90 |
| `u_value_W_m2K` | 5.0 | ≥ 0 |
| `ambient_temperature_C` | 4.0 | — |
| `section_length_m` | null | > 0 when set. `null` ⇒ default 100 m rule. NSEGMENT is computed as `max(1, round(length_m / section_length_m))`, so a single short pipe always gets at least one section. Override only when refining the spatial grid in a specific region (cold-spot for hydrate margin, valve / sourcing pipe for slug capture). |

### `IntegrationSpec` (optional, on `CaseSpec.numerics`)

Numerical-integration knobs that flow into the OLGA `INTEGRATION`
line. Defaults reproduce today's behaviour byte-for-byte; override
only when a study calls for it (see the heuristics pack “Numerics
tuning” table for guidance).

| Field | Default | Constraint | Notes |
|---|---|---|---|
| `max_dt_s` | null | > 0 when set | OLGA `MAXDT` [s]. `null` ⇒ runner auto-default: **5.0 s** for steady cases, **`max(1.0, end_time_s / 200)`** for transient cases. Pin tighter for stiff transients. |
| `min_dt_s` | 0.001 | > 0 | OLGA `MINDT` [s]. Lower bound on the adaptive step. |
| `dt_start_s` | 0.01 | > 0 | OLGA `DTSTART` [s]. First-step size; raise (e.g. 1.0 s) when restarting from a converged steady seed to skip the warm-up. |

Ordering check: `min_dt_s ≤ dt_start_s ≤ max_dt_s` (when `max_dt_s`
is set).

### `BlackOilFluid` (parametric, alternative to `fluid_path`)

Native OLGA blackoil PVT — no measured `.tab` needed. The runner
emits `OPTIONS COMPOSITIONAL=BLACKOIL` and a `BLACKOILCOMPONENT` /
`BLACKOILFEED` library; SOURCE blocks emit `FEEDNAME / PHASE /
FEEDSTDFLOW` and the outlet PRESSURE node emits `FEEDNAME /
FEEDVOLFRACTION` (the `.tab` keyword grammar is not used). Blackoil
pressure-driven and tabular IPR sources render as `RESERVOIRCONTACT`
and must also carry `FEEDNAME="<feed>"` plus `FEEDVOLFRACTION=1`.

| Field | Default | Constraint | Notes |
|---|---|---|---|
| `kind` | `"blackoil"` | literal | Discriminator. |
| `label` | — | non-empty | Feed label echoed into BLACKOILFEED and `BRANCH FLUID=`. |
| `regime` | — | `"oil"` \| `"gas_condensate"` | Drives SOURCE PHASE. |
| `oil_specific_gravity` | — | > 0 | ρ_oil_SC = γ_oil · 999.014 kg/m³. |
| `gas_specific_gravity` | — | > 0 | ρ_gas_SC = γ_gas · 1.2256 kg/m³. |
| `gor_Sm3_Sm3` | — | ≥ 0 (`>0` for `gas_condensate`) | Producing GOR; CGR = 1/GOR for `gas_condensate`. |
| `co2_mole_fraction` | 0.0 | [0, 1) | Optional non-HC gas. |
| `n2_mole_fraction` | 0.0 | [0, 1) | Optional non-HC gas. |
| `water_specific_gravity` | 1.0 | > 0 | Brine density ratio. |
| `water_cut` | 0.0 | [0, 1) | When > 0 emits a third BLACKOILCOMPONENT and `WATERCUT` on the feed. |

Three presets are exposed in `fabot.fluids.presets`:
`light_gas_condensate()`, `medium_blackoil()`, `heavy_oil()`. All
accept keyword overrides.

`gas_mass_fraction` on each MASSFLOW source is **ignored** under
blackoil — the phase split is set by GOR + standard densities. The
runner converts the user's `mass_flow_kg_s` to FEEDSTDFLOW
(Sm³/s) using `BlackOilFluid.feed_std_flow_Sm3_s`.

Limitations vs. measured `.tab`:

- Two- or three-component blackoil only — no compositional tracking.
- Gas-cap, retrograde-condensate dew curves are approximated by GOR
  + γ values; for retrograde studies use a measured `.tab`.
- Heavy-oil non-Newtonian rheology not captured.
- Hydrate curve still must be supplied separately via
  `CaseSpec.hydrate_curve`.

### `BoundaryConditions` (deprecated)

Removed in Phase 12. Boundary state now comes from sources (each
MASSFLOW source carries its own mass flow + temperature + GMF) and
from PRESSURE nodes (each carries its own pressure + temperature).
A single-source / single-pressure-node case maps 1:1 onto the old
four-field `BoundaryConditions` shape.

### `NetworkSpec`

Multi-branch topology. All v1 single-train cases must be expressed
as a one-branch network (one `BranchSpec`, one `closed` node at the
inlet, one `pressure` node at the outlet, and one `massflow` source).

| Field | Type | Notes |
|---|---|---|
| `branches` | list[BranchSpec], len ≥ 1 | Each branch carries its own ordered tuple of `PipeSpec`s. Pipe indices reset per branch. |
| `nodes` | list[NodeSpec], len ≥ 1 | At least one `pressure` node is required. |
| `connections` | list[ConnectionSpec] | One per (node, branch terminal) pairing. Every branch terminal must be referenced by exactly one connection. |
| `sources` | list[SourceSpec] | MASSFLOW (signed mass flow), PRESSUREDRIVEN (linear IPR), or INFLOWRELATION (tabulated IPR). |

`BranchSpec`: `{name: str, pipes: list[PipeSpec]}`.

`NodeSpec`: `{name: str, kind: "pressure"|"closed"|"junction", ...}`.
Pressure nodes carry `pressure_pa: float` and optional
`temperature_C` and `gas_mass_fraction`.

`ConnectionSpec`: `{node: str, endpoints: list[EndpointRef]}`.
`EndpointRef`: `{branch: str, terminal: "inlet"|"outlet"}`. A junction
node collects two or more endpoints; a pressure / closed node typically
collects one.

`SourceSpec` discriminated on `kind`. All kinds carry `name`,
`location` (`BRANCH-<name>:PIPE-<n>[:section]`), `temperature_C`,
`gas_mass_fraction` (default 0.5), optional `schedule`.

- `kind="massflow"`: `mass_flow_kg_s` (signed; negative = withdrawal).
- `kind="pressuredriven"`: `reservoir_pressure_pa`,
  `productivity_index_kg_s_per_pa` (linear IPR).
- `kind="inflowrelation"`: `pressure_pa: tuple[float,...]`,
  `mass_flow_kg_s: tuple[float,...]` (tabulated IPR).

**Location grammar**: `BRANCH-<name>:PIPE-<n>[:section]`. Bare
`inlet`/`outlet` shorthand only resolves when there is exactly one
branch / one source / one pressure node — error otherwise.

### `TransientSpec` (optional)

Only required when running in transient mode. The steady `boundary`
seeds the initial state; the schedule overrides values over time.

| Field | Type | Notes |
|---|---|---|
| `schedule` | list[TransientStep], len ≥ 1 | First row must have `time_s=0`. Strictly time-increasing. |
| `kpis` | list[TransientKpiRequest] | Default `[]`. First-passage extractors. |
| `profile_snapshots_s` | list[float] | Default `[]`. Times to extract per-section profile snapshots; empty = final step only. |

`TransientStep`:

| Field | Type | Notes |
|---|---|---|
| `time_s` | float, ≥ 0 | Required. |
| `source` | str \| null | Optional MASSFLOW source name. `null` (default) = broadcast to every source (legacy behaviour). When set, the inlet fields apply only to the named source — use this to ramp / shut in / restart sources independently. Mutually exclusive with `outlet_pressure_pa` on the same step. |
| `inlet_mass_flow_kg_s` | float \| null, ≥ 0 | Optional; null = forward-fill from previous row (per-source: each source forward-fills against its own steady seed). |
| `inlet_temperature_C` | float \| null | Optional; per-source forward-fill. |
| `inlet_gas_mass_fraction` | float \| null, 0..1 | **OLGA 2025.1.x limitation**: only the first row's value is used; SOURCE GASFRACTION cannot vary in time. Flag if the user asks for a GMF transient. |
| `outlet_pressure_pa` | float \| null, > 0 | Optional; forward-fill. Only valid on rows with `source=None` (global scope). When the schedule contains a varying outlet P, the outlet NODE switches to a `TIME=()` / `PRESSURE=()` array. |

`TransientKpiRequest`:

| Field | Notes |
|---|---|
| `name` | Result key under `transient_kpis`. |
| `variable` | Trend variable code (PT/TM/HOL/QLT/QG/GT/GG/GL/LIQC/WATC). |
| `location` | `inlet` / `outlet` / `PIPE-N` / `PIPE-N:section`. **Must be one of the requested `trends` or `scalars`**, otherwise the trend column is missing and the KPI returns `null`. |
| `threshold` | Numerical threshold. |
| `direction` | `"below"` (cross-from-above) or `"above"` (cross-from-below). Default `"below"`. |

Returns the linearly-interpolated time of first crossing, or `null`
if the threshold is never reached. A sample at `t=0` that already
satisfies the predicate returns `0.0`.

#### Transient idioms

| Use case | Schedule shape |
|---|---|
| Rate ramp down to half | `[(0,), (300, mflow=mflow/2), (end_time,)]` |
| Shut-in / cooldown | `[(0,), (300, mflow=0)]` — set `end_time_s` to the cooldown horizon. |
| Blowdown | Prefer `LeakSpec` opening to flare back-pressure; staged `outlet_p` / `NodeSpec.pressure_pa` drops are screening fallbacks. |
| Restart from cold | `[(0, mflow=0, t=t_amb), (600, mflow=mflow_design, t=t_design)]`. |

#### Multi-source mass-flow (per-source addressing)

`TransientStep` carries an optional `source: str | None` field that
selects which MASSFLOW source the row's inlet fields apply to.

- **`source=None` (default — broadcast)**. The row's inlet fields
  apply to every MASSFLOW source uniformly. On a single-source
  network this is the right answer; on a multi-source network it
  collapses every source onto the same schedule and is only
  faithful for synchronous shut-in (`mass_flow = 0`). The case
  builder emits a `UserWarning` when an untargeted non-zero rate
  change appears on a multi-source network — treat as a planning
  error.
- **`source="<name>"` (targeted)**. The row's inlet fields apply
  only to the named MASSFLOW source. Use this to ramp / shut in /
  restart sources independently — e.g. *ramp EKAM down first,
  then ST_well, then NT_well* on a 3-source manifold:

  ```python
  schedule = [
      TransientStep(time_s=0, inlet_mass_flow_kg_s=25, source="EKAM"),
      TransientStep(time_s=0, inlet_mass_flow_kg_s=8,  source="NT"),
      TransientStep(time_s=0, inlet_mass_flow_kg_s=7,  source="ST"),
      TransientStep(time_s=600,  inlet_mass_flow_kg_s=0, source="EKAM"),
      TransientStep(time_s=1800, inlet_mass_flow_kg_s=0, source="ST"),
      TransientStep(time_s=3000, inlet_mass_flow_kg_s=0, source="NT"),
  ]
  ```

  Each source's SOURCE block gets its own filtered TIME / MASSFLOW /
  TEMPERATURE arrays; sources not targeted in a row stay at their
  current per-source forward-filled value.

**Refusal trigger**: an untargeted non-zero rate change on a
network with > 1 MASSFLOW source. Refuse at Step 0 and ask the
user to either set `source=` per ramp step or reduce the network
to a single source. See the cross-recipe refusal pattern in
[fa-recipes.instructions.md](fa-recipes.instructions.md).

**Validator constraints**:

- A targeted step (`source="X"`) cannot also set
  `outlet_pressure_pa` — outlet pressure is global. Put pressure
  changes on a separate row with `source=None`.
- `source` must name a MASSFLOW source that actually exists on
  the network; the case builder raises with the available names
  if it does not.

#### Staged outlet-pressure changes (chain idiom)

For controlled flare blowdown, prefer `LeakSpec`: it models a local
orifice withdrawing inventory against flare back-pressure and keeps the
host pressure node physically separate from the depressurisation path.
Use staged outlet-pressure changes only for screening cases where the
flare orifice / rate cap is not part of the question.

`TransientStep.outlet_pressure_pa` only reaches the outlet NODE on
**single-pressure-node, single-branch** topologies (the legacy
back-compat path). On any multi-branch / multi-pressure-node
topology, the field is silently ignored.

The official idiom for a staged outlet-pressure change (e.g.
"line at 80 bara during cooldown, then drop to 5 bara for
blowdown") is to **change `NodeSpec.pressure_pa` between cases in
a `ChainSpec`**:

- The chain validator checks node identity by `(name, kind)` only,
  so `pressure_pa` may differ across cases without breaking the
  topology contract.
- Case N inherits restart state from case N-1 via `restart_from`;
  the new pressure value takes effect at the start of case N.
- Worked example: the ManifoldTwoWell blowdown bracket in
  `runs/manifold-two-well-program/stage4-blowdown/build_chains.py`
  — three-case chain `[seed @ 80 bara → cooldown @ 80 bara →
  blowdown @ 5 bara]`.

This idiom replaces an unsupported `outlet_pressure_pa` step in a
single transient on multi-branch cases.

### `ValveSpec` (optional, list)

A `ValveSpec` renders as an OLGA `HYDROVALVE` keyword **inside the
flowpath block**, sitting on a section boundary. The valve is a
section-boundary device, **not** a separate network component — so
the connection topology is unchanged.

| Field | Type | Notes |
|---|---|---|
| `location` | `"inlet"` \| `"outlet"` | Which end of the line. `inlet` → PIPE-1 sectionboundary 1; `outlet` → last PIPE, last sectionboundary. v1 supports endpoints only. |
| `diameter_m` | float \| null, > 0 | Internal valve bore. Defaults to the local pipe ID at the chosen boundary if omitted. |
| `stroke_time_s` | float, > 0 | Time for one full stroke (open ↔ closed). Default 1.0 s. |
| `schedule` | list[ValveStep], len ≥ 1 | First row must have `time_s = 0`. Strictly time-increasing. |

`ValveStep`:

| Field | Type | Notes |
|---|---|---|
| `time_s` | float, ≥ 0 | Schedule time, relative-to-this-run (offset by `start_time_s` in the genkey). |
| `opening` | float, 0..1 | 0 = fully closed, 1 = fully open. |

#### Valve idioms

| Use case | Schedule shape |
|---|---|
| Shut-in (close once at t = 60 s) | `[(0, 1.0), (60, 0.0)]` (with stroke 30 s gives 60–90 s closure). |
| Host isolation before cooldown | `[(0, 1.0), (60, 0.0)]`; pair with a `LeakSpec` in the later blowdown case if depressurising to flare. |
| Choke modulation | `[(0, 1.0), (t1, 0.5), (t2, 0.2)]` step-down. |

The valve must be in `STEADYSTATE`-safe state at `t = 0` (typically
`opening = 1.0`) so the steady seeding can compute around it. The
schedule horizon (largest `time_s`) must be ≤ `end_time_s`.

### `LeakSpec` (optional, list)

A `LeakSpec` renders as an OLGA `LEAK` keyword inside the first branch's
flowpath. It is a section-bounded withdrawal point, not a network node.
Use it for controlled blowdown to flare when the orifice, back-pressure,
or stroke time affects the engineering conclusion.

| Field | Type | Notes |
|---|---|---|
| `label` | str | Default `LEAK-1`. Echoed into OLGA. |
| `location` | `"inlet"` \| `"outlet"` | Phase-1 support is endpoints of `branches[0]` only. |
| `diameter_m` | float, > 0 | Orifice-equivalent diameter. Required. |
| `backpressure_pa` | float, > 0 | Constant downstream / flare pressure. |
| `discharge_coefficient` | float, (0, 1] | Default 1.0. |
| `stroke_time_s` | float, > 0 | Time for one full opening stroke. Default 1.0 s. |
| `schedule` | list[LeakStep], len ≥ 1 | First row must have `time_s = 0`. Strictly time-increasing. |

`LeakStep` mirrors `ValveStep`: `time_s` plus `opening` in `[0, 1]`.
Typical blowdown case: keep the host outlet valve closed from the
cooldown seed, keep the pressure node at isolated line pressure, and add
`LeakSpec(location="outlet", backpressure_pa=p_flare, schedule=[(0,0),
(stroke,1)])`. Pin transient `max_dt_s` to roughly `stroke_time_s / 5`
or tighter during active blowdown.

### `HydrateCurve` (optional, on `CaseSpec.hydrate_curve`)

A `HydrateCurve` is a monotone (T, P) interpolation table that
defines the hydrate-formation boundary for the fluid (with or without
inhibitor). When attached to a transient case, the post-processor
walks every (section × time) cell of the `.ppl` and reports the
minimum margin and first breach time.

| Field | Type | Notes |
|---|---|---|
| `name` | str | Identifier echoed into the result. |
| `points` | list[(T_C, P_bara)], len ≥ 4 | T strictly ascending, P strictly ascending; T ∈ [-30, 50] °C, P ∈ [1, 500] bara. |
| `source` | str | Provenance, e.g. `"PVTsim 4.0"`, `"user-supplied"`, `"heuristics-pack-default"`. |

A heuristics-pack default curve `DEFAULT_NO_MEG_CURVE` is exposed
as `fabot.tools.hydrate_evaluator.DEFAULT_NO_MEG_CURVE` for screening when a measured
curve is not available — flag in any report that uses it.

When set, `CaseResult.hydrate` carries a `HydrateMarginResult`:

| Field | Notes |
|---|---|
| `curve_name` | Echo. |
| `min_margin_C` | Minimum (T - T_hyd(P)) over space × time. Negative ⇒ inside envelope. |
| `time_at_min_margin_s` | Time of minimum. |
| `distance_at_min_margin_m` | Section centre of minimum. |
| `time_to_first_breach_s` | First time **any** section has margin ≤ `breach_threshold_C` (default 0). `null` if never breached. |
| `distance_at_first_breach_m` | Where it broke through. |
| `fraction_unsafe` | Fraction of (time × section) cells with margin ≤ threshold. |
| `margin_grid_path` | CSV side file: `(time_s, distance_m, margin_C)`. |

The post-processor is single-threshold and pre-computed at the end of
the run; it does **not** alter the OLGA `.tpl` / `.ppl` artifacts.

### Output requests

`ScalarRequest`, `ProfileRequest`, `TrendRequest` all carry a `name`
(unique key in the result dict) and a `variable`. Scalars and trends also
carry a `location` string.

#### Variable codes

| Code | Meaning | Unit | Allowed in |
|---|---|---|---|
| `PT` | Pressure | Pa | scalar, profile, trend |
| `TM` | Temperature | °C | scalar, profile, trend |
| `HOL` | Liquid holdup | – | scalar, profile, trend |
| `QLT` | Liquid volumetric flow | m³/s | scalar, trend |
| `QG`  | Gas volumetric flow | m³/s | scalar, trend |
| `GT`  | Total mass flow | kg/s | scalar, trend |
| `GG`  | Gas mass flow | kg/s | scalar, trend |
| `GL`  | Liquid mass flow | kg/s | scalar, trend |
| `LIQC` | Total liquid content in branch | m³ | trend (branch-scalar) |
| `WATC` | Total water content in branch | m³ | trend (branch-scalar) |

Profiles only support `PT`, `TM`, `HOL`. Any other code is rejected.

**Branch-scalar trends (`LIQC`, `WATC`).** OLGA reports one value per
branch per time step (no PIPE / SECTION qualifier). The multi-branch
emitter **always** writes a bare `TRENDDATA VARIABLE=(LIQC, WATC)`
line on every flowpath, so these series are present in every `.tpl`
without an explicit request. To materialise them as CSV side files,
add a `TrendRequest` per branch — only the resolved branch in
`location` matters; the pipe / section parts are ignored at lookup
time. A single `"inlet"` (single-branch network) or one
`"BRANCH-<name>:PIPE-1"` per branch (multi-branch) is sufficient.

Use `LIQC` as the unambiguous *steady-state attainment* diagnostic on
long buried lines (Recipe G relaxation, cooldown / restart studies):
outlet PT/TM/HOL traces can look flat for hours while bulk inventory
is still drifting. Acceptance threshold: **≤ 1 % branch-mean LIQC
drift over the relaxation window** for downstream work; tighten to
0.1 % when a downstream KPI depends on initial inventory closure
(mass-balance checks in Recipes H / K). `WATC` flags water
redistribution / accumulation in low spots — useful in three-phase
studies where outlet GMF alone hides liquid-water hold-up.

#### Location syntax

| Form | Resolves to |
|---|---|
| `"inlet"` | PIPE-1, section 1 |
| `"outlet"` | last PIPE, last section |
| `"PIPE-N"` | PIPE-N, section 1 |
| `"PIPE-N:section"` | PIPE-N, given section index |

Section count per pipe: `NSEGMENT = max(1, round(length_m / 100))`.

### Output — `CaseResult` dict

```
{
  name, status: "ok" | "failed", workdir, duration_s, error,
  mode: "steady" | "transient",
  start_time_s: 0.0,                             // absolute time at which this run started
  end_time_s_absolute: float | null,             // start_time_s + end_time_s (null on failure)
  restart_file: str | null,                      // path to the .rsw this run produced (any successful run)
  restart_parent: str | null,                    // path to the .rsw this run was seeded from (null if standalone)
  physical_validity: { verdict, reasons },       // solver-ok is not necessarily physically usable
  kpis: { ... },                                 // always present on ok; final-step values
  transient_kpis: { name: float | null },        // populated in transient mode
  scalars: { name: { value, unit, location, note } },
  profiles: { name: ArrayRef },
  trends:   { name: ArrayRef },
  hydrate:  HydrateMarginResult | null            // populated when hydrate_curve set + transient + .ppl available
}
```

`ArrayRef = { path, columns, n_rows, preview, note }`. Use `read_array`
to fetch full rows when `preview` (first 5) is not enough. In **steady**
mode profile CSVs have columns `(segment_index, <var>)`; in **transient**
mode they have `(time_s, distance_m, pipe_index, <var>)`, with one row
per (snapshot_time × section).

`physical_validity.verdict` is `ok`, `warn`, `fail`, or `unknown`.
Treat `status="ok"` plus `physical_validity.verdict="fail"` as a case
that produced artifacts but is not design-grade; diagnose before using it
as a restart seed, KPI basis, or sizing recommendation. Warnings are
surfaced in `reasons` and should be carried into the realism gate.

### KPIs (always populated on `status="ok"`)

- `arrival_pressure_pa`
- `arrival_temperature_C`
- `total_pressure_drop_pa`
- `pressure_drop_per_km_pa`
- `max_segment_holdup`
- `mean_holdup`
- `liquid_inventory_m3`
- `total_heat_loss_W`

Any KPI may be `null` if the underlying segment data was unavailable.

On a multi-branch case `CaseResult.per_branch` carries one
`BranchKpis` block per branch (same eight fields). The top-level
KPIs above are aggregates: arrival / ΔP fields are taken from the
first branch as a back-compat proxy; `liquid_inventory_m3` and
`total_heat_loss_W` are summed across branches; `mean_holdup` is
length-weighted; `max_segment_holdup` is the max across branches.
For multi-outlet topologies, lead reports with `per_branch` rather
than the aggregate.

### `numerics_health` (always populated when OLGA produced a log)

`CaseResult.numerics_health` carries the same payload returned by the
standalone `check-numerics` tool — see that section below for the full
shape. Use it for inline numerics sanity-checks without a separate
tool call. `None` only on early-failure paths where no log files
made it to disk.

## `validate-network` (MCP: `validate_network`)

Cheap (no OLGA) validation of a `CaseSpec.network`. Use before
any `run-case` while drafting a multi-branch topology — catches
mis-typed locations, dangling endpoints, duplicate names, cycles.

CLI:

```powershell
& 'C:\ProgramData\Anaconda3\python.exe' -m fabot.cli validate-network `
    runs/<project>/<scope>/<case>/case.json --out -
```

Returns `{ ok: bool, errors: [str, ...], summary: { n_branches,
n_pipes, n_nodes, n_connections, n_sources, branch_names,
source_kinds, total_length_m } }`. When `ok` is false, `summary`
is omitted and `errors[0]` carries the Pydantic validation message.

## `run-chain` (MCP: `run_chain`)

Run a sequence of cases where each case (after the first) restarts
from the previous case's `.rsw`. Use this for shut-in → cooldown →
restart, blowdown → re-pressurise, or any multi-stage transient
where the system state must carry across.

CLI:

```powershell
& 'C:\ProgramData\Anaconda3\python.exe' -m fabot.cli run-chain `
    runs/<project>/<scope>/chain.json --workdir-root runs/<project>/<scope>/ `
    --out runs/<project>/<scope>/chain_result.json
```

### Input — `chain` (ChainSpec dict)

| Field | Type | Notes |
|---|---|---|
| `name` | str | Default `"chain"`. Used as the chain root dir name when `workdir_root` is omitted. |
| `cases` | list[CaseSpec], len ≥ 1 | Ordered. Case 0 may be steady or transient; cases 1+ **must** carry a `transient` block (validation rejects otherwise). |

Each case lands in its own subdir under the chain workdir:
`<workdir_root>/<i:02d>-<safe(case.name)>/`. Per-case artifacts
(`case.json`, `result.json`, OLGA files, CSV side files) are written
exactly as for a standalone `run-case`.

### Time convention (important)

- Every `TransientStep.time_s` and every entry in `profile_snapshots_s`
  is written by the user as **0-based, relative to the start of that
  case**. The runner offsets by `start_time_s` when building the
  genkey.
- The chain runner auto-wires `start_time_s` and `restart_from` for
  cases 1+: the *N*-th case starts at the previous case's
  `end_time_s_absolute`, restarting from the previous case's
  `restart_file`. Explicitly user-set values are preserved. Before
  wiring, the runner verifies that the parent result sidecar, lineage
  sidecar when present, and physical `<case>.rsw` all agree; a mismatch
  fails the child with `restart continuity: ...` before OLGA is invoked.
- Stitched outputs use **absolute** simulation time so the timelines
  connect cleanly across the chain.

### Output — `ChainResult` dict

```
{
  name,
  status: \"ok\" | \"failed\",
  workdir,                          // chain root
  duration_s,
  chain_end_time_s,                 // absolute end time of the last case
  cases: [ CaseResult, ... ],       // one per case actually run; on failure, ends at the failing case
  stitched_trends:   { name: ArrayRef },   // header [time_s, case_index, <var>]
  stitched_profiles: { name: ArrayRef }    // header [time_s, distance_m, pipe_index, case_index, <var>]
}
```

The chain stops on the first failed case; preceding cases stay on
disk and in `cases`. Steady-shape profiles (those with the
`segment_index` schema) are excluded from `stitched_profiles` because
they have no time axis.

## `check-numerics` (MCP: `check_numerics`)

Post-hoc numerics health check on a finished OLGA case dir. Reads
the `.out` / `.olgalog` / `.live.log` artefacts already on disk
and emits a `NumericsHealth` verdict — does **not** invoke OLGA, so
it is safe and cheap to call repeatedly.

Use it as the gate in the **pilot-then-wave** workflow (see
`fa-workflow.instructions.md` Step 5): run one representative case,
call this tool, look at the verdict + raw context, and only then
expand the wave.

CLI:

```powershell
& 'C:\ProgramData\Anaconda3\python.exe' -m fabot.cli check-numerics `
    runs/<project>/<scope>/<case>/ --out auto
```

| Arg | Default | Notes |
|---|---|---|
| `case_dir` | — | Path to a case dir produced by `run-case` / `run-profile` / `run-chain`. |
| `--out` | `auto` | `auto` writes `<case_dir>/numerics.json`. `-` streams to stdout. |

Returns a `NumericsHealth` dict:

| Field | Type | Notes |
|---|---|---|
| `verdict` | `"ok" \| "warn" \| "fail" \| "unknown"` | Coarse hint. `unknown` means no log files were found. |
| `reasons` | `list[str]` | Short bullets quoting each verdict trigger. |
| `n_time_steps`, `n_time_step_cuts` | int? | From the OLGA `RUN TIME STEP AGAIN` line. |
| `min_time_step_s`, `max_time_step_s`, `avg_time_step_s` | float? | DT bounds. |
| `total_simulated_time_s`, `total_execution_time_s`, `simulation_time_s` | float? | OLGA timing. |
| `walltime_per_simsec` | float? | `total_execution_time_s / total_simulated_time_s`. > 1 means slower than real time. |
| `time_step_excerpt`, `timing_excerpt` | str? | **Verbatim** end-of-run blocks from `.out`, header included. |
| `mass_error_excerpts` | `list[str]` | Verbatim non-empty `Mass error information:` blocks. Empty for healthy runs. |
| `olga_messages` | `list[str]` | Verbatim deduplicated WARNING / ERROR lines. |
| `log_paths` | `list[str]` | Files that were read. |
| `final_progress_pct`, `normal_stop` | — | Same fields as `LogSummary`. |

The verbatim excerpts are deliberate: the agent sees OLGA's actual
wording (`"Applied last: 610.1435"`, `"Note: this might be affected
by total system load"`, etc.) alongside the parsed scalars, and can
reason about edge cases the parser does not model.

Default verdict thresholds: step cuts ≥ 5 % of total steps → `warn`;
walltime/simsec > 1 → `warn`; final progress < 95 % → `fail`;
abnormal-stop banner or any non-empty mass-error block → `fail`.

## `wave-status` (MCP: `wave_status`)

Read the `wave.manifest.json` written by `run-profile` / `run-chain`
and report per-case status (queued / running / ok / failed) plus
aggregate counts. **Read-only** — never re-launches OLGA, safe to
call repeatedly while the wave is still computing.

This is the polling primitive for the streaming workflow described
in `fa-workflow.instructions.md` Step 5: launch the wave async,
loop `wave-status → analyse newly-done cases → write the report
section`, until `all_done` is true.

CLI:

```powershell
& 'C:\ProgramData\Anaconda3\python.exe' -m fabot.cli wave-status `
    runs/<project>/<scope>/ --out -
```

| Arg | Default | Notes |
|---|---|---|
| `workdir` | — | Wave root dir (the one that holds `wave.manifest.json`). |
| `--out` | `-` | `-` streams to stdout; a file path writes there. |

Returns a `WaveStatus` dict:

| Field | Type | Notes |
|---|---|---|
| `name`, `kind` | str | `kind` is `"profile"` or `"chain"`. |
| `workdir`, `started_at`, `pid` | — | Manifest metadata. |
| `queued`, `running`, `done`, `failed` | `list[CaseSnapshot]` | Per-case rows. |
| `n_total`, `n_queued`, `n_running`, `n_done`, `n_failed` | int | Aggregates. |
| `all_done` | bool | True iff every case is in a terminal state. |

Each `CaseSnapshot` carries: `name`, `case_dir`, `status`,
`started_at`, `finished_at`, `duration_s`, `error`, `kpis`
(top-level), `numerics_verdict` (cheap copy of
`numerics_health.verdict`), `physical_verdict` (cheap copy of
`physical_validity.verdict`), and `olga_messages` (first 5 verbatim
WARNING/ERROR lines). Call `check-numerics` or read the case's
`result.json` directly for the full payload.

Errors: `FileNotFoundError` if `wave.manifest.json` is missing in
`workdir` (the wave was never started, or the manifest was deleted).

## `wave-wait` (MCP: `wave_wait`)

Long-poll wrapper around `wave-status`. Blocks until the wave makes
progress, finishes, or the timeout elapses. **Read-only** — never
sends signals to OLGA, safe against an in-flight async wave. This
is the agent's anti-zoning-out primitive: instead of ending a turn
with "I'll check later", call this so the next turn is driven by
OLGA progress (see [rules-hard → OLGA wave orchestration](rules-hard.instructions.md)
and [workflow-execute → Never end the turn idle](workflow-execute.instructions.md)).

CLI:

```powershell
& 'C:\ProgramData\Anaconda3\python.exe' -m fabot.cli wave-wait `
    runs/<project>/<scope>/ --until next-case --timeout 90 --out -
```

| Arg | Default | Notes |
|---|---|---|
| `workdir` | — | Wave root dir (must hold `wave.manifest.json`). |
| `--until` | `next-case` | `next-case` returns when any case transitions into ok/failed vs. the entry baseline; `all-done` waits until every planned case is terminal. |
| `--timeout` | `90` | Wall-clock cap in seconds. Use `0` for a single non-blocking snapshot. |
| `--poll-interval` | `2` | Seconds between manifest reads. |
| `--out` | `-` | `-` streams to stdout; a file path writes there. |

Returns a `WaveWaitResult` dict:

| Field | Type | Notes |
|---|---|---|
| `reason` | str | `"progress"` (a case finished — `next-case` only), `"all_done"`, or `"timeout"`. |
| `elapsed_s` | float | Wall-clock seconds spent waiting. |
| `new_terminal` | int | Cases that transitioned into ok/failed during the wait (vs. baseline on entry). |
| `status` | `WaveStatus` | Final snapshot, same shape as `wave-status`. |

Errors: same as `wave-status` (`FileNotFoundError` if the manifest
is missing), plus `ValueError` for negative `timeout_s` or
non-positive `poll_interval_s`.

## `read-array` (MCP: `read_array`)

Paged read of a profile/trend CSV side file.

CLI:

```powershell
& 'C:\ProgramData\Anaconda3\python.exe' -m fabot.cli read-array `
    <csv-path> --start 0 --count 200 --out -
```

| Arg | Default | Notes |
|---|---|---|
| `path` | — | The `ArrayRef.path` from a `CaseResult`. |
| `start` | 0 | First row, 0-indexed (header excluded). |
| `count` | 200 | Rows to return. Hard cap 5000. |

Returns `{ path, columns, n_rows, start, count, rows }`.

## `process-bathymetry` (MCP: `process_bathymetry`)

Smooth + resample a raw seabed survey into as-built `PipeSpec` items.

CLI:

```powershell
& 'C:\ProgramData\Anaconda3\python.exe' -m fabot.cli process-bathymetry `
    runs/<project>/<scope>/bathymetry-input.json --out runs/<project>/<scope>/bathymetry.json
```

The input JSON must contain `distance_m` and `elevation_m` arrays;
optional pipeline / processing kwargs (same names as the table
below) may sit alongside them in the same object.

| Arg | Default |
|---|---|
| `distance_m` (list[float], strictly increasing) | — |
| `elevation_m` (list[float], same length) | — |
| `inner_diameter_m` | 0.2032 (8") |
| `wall_thickness_m` | 0.012 |
| `roughness_m` | 5e-5 |
| `u_value_W_m2K` | 2.5 |
| `ambient_temperature_C` | 4.0 |
| `smoothing_window_m` | 100 |
| `segment_target_length_m` | 200 |

Returns `pipes`, `n_segments`, `total_length_m`, `max_inclination_deg`,
`min_elevation_m`, `max_elevation_m`, `smoothed_preview`,
`as_built_preview`. Append a riser yourself (e.g. `inclination_deg=90`)
before calling `run_case`.

## `fetch-bathymetry` (MCP: `fetch_bathymetry`)

Sample seabed elevation along a polyline of (longitude, latitude)
waypoints from an open-source backend, and return a payload that
chains directly into `process-bathymetry`. Use this when the user
only knows route endpoints / waypoints and not a measured survey.

CLI:

```powershell
& 'C:\ProgramData\Anaconda3\python.exe' -m fabot.cli fetch-bathymetry `
    runs/<project>/<scope>/waypoints.json --out runs/<project>/<scope>/fetched.json
```

### Input

| Field | Default | Notes |
|---|---|---|
| `waypoints` (list[{longitude_deg, latitude_deg}]) | — | WGS-84 decimal degrees. Min 2 points; 2 = straight great-circle. |
| `spacing_m` | 100 | Along-route sample spacing. Endpoints anchored exactly; last interval may be shorter. |
| `backend` | `"emodnet+opentopodata"` | One of `"emodnet+opentopodata"`, `"emodnet"`, `"opentopodata"`, `"local-raster"`. |
| `dataset` | `"gebco2020"` | OpenTopoData dataset. Other supported: `etopo1`, `mapzen`, `aster30m`. |
| `raster_path` | — | Required for `local-raster`. Absolute path to a GeoTIFF / NetCDF. |
| `rate_limit_s` | 0.2 (emodnet) / 1.0 (opentopodata) | Inter-request sleep on the HTTP backends. |
| `timeout_s` | 30 | HTTP timeout. |
| `band` | 1 | LocalRaster band index. |

### Backends

- **`emodnet+opentopodata`** (default) — composite. EMODnet REST
  (https://rest.emodnet-bathymetry.eu/) primary; OpenTopoData / GEBCO
  global secondary fills cells where EMODnet returns out-of-scope
  (empty body). Best general-purpose choice for European waters
  with global fallback. EMODnet is per-point HTTP (no batch), so
  long routes are noticeably slower than bare OpenTopoData — budget
  ≈ `n_samples × rate_limit_s` for the EMODnet leg.
- **`emodnet`** — bare EMODnet REST. NaN cells outside the EMODnet
  scope. Use when you want to know explicitly which samples lack
  HR coverage instead of silently falling back.
- **`opentopodata`** — public REST API
  (https://www.opentopodata.org/). Default dataset `gebco2020`
  (~450 m global). Other supported datasets include `etopo1`,
  `mapzen`, `aster30m`. Honours 100 locations / request and 1
  request / second public limits. One retry on transient 5xx /
  network errors. Zero install (uses stdlib `urllib`).
- **`local-raster`** — sample a local GEBCO / ETOPO raster via
  `rasterio` (optional dependency, lazy-imported). CRS is
  auto-detected and reprojected from EPSG:4326 if needed. Use this
  for offline / study-grade work. Download GEBCO 2024 from
  https://www.gebco.net/.

### Sign convention

Sea-floor depths are returned as **negative** elevations (matches
GEBCO and the existing `process-bathymetry` test fixtures). On-land
points come back positive. Out-of-bounds / null cells are reported
as `NaN` and counted in `meta.n_nan` with a `UserWarning`.

### Output

```
{
  process_bathymetry_input: { distance_m: [...], elevation_m: [...] },
  meta: {
    source,                 // e.g. "opentopodata:gebco2020"
    requested_spacing_m,
    n_samples, n_nan,
    total_length_m,
    min_elevation_m, max_elevation_m,
    bbox_lon_deg, bbox_lat_deg,
    waypoints
  }
}
```

### Chaining

The canonical pipeline is `fetch-bathymetry → process-bathymetry →
run-case`:

```powershell
# 1. Sample seabed along the route.
& 'C:\ProgramData\Anaconda3\python.exe' -m fabot.cli fetch-bathymetry `
    runs/<project>/<scope>/waypoints.json --out runs/<project>/<scope>/fetched.json

# 2. Strip meta and pass the chainable subset to process-bathymetry.
$chain = (Get-Content runs/<project>/<scope>/fetched.json | ConvertFrom-Json).process_bathymetry_input
$chain | ConvertTo-Json -Depth 4 | Set-Content runs/<project>/<scope>/bathymetry-input.json
& 'C:\ProgramData\Anaconda3\python.exe' -m fabot.cli process-bathymetry `
    runs/<project>/<scope>/bathymetry-input.json --out runs/<project>/<scope>/bathymetry.json

# 3. Drop the resulting `pipes` (and any riser you append) into a CaseSpec
#    and `run-case` as usual.
```

### Hard limits

- Min 2 waypoints. Coincident consecutive waypoints are skipped.
- Lon/lat only (EPSG:4326). Reproject UTM / projected inputs upstream.
- OpenTopoData public host: 100 pts / batch, 1 req / s. For larger
  jobs run a self-hosted OpenTopoData instance and override
  `rate_limit_s = 0`.
- `local-raster` requires `pip install rasterio` — not a hard
  fabot dependency.

## `estimate-pressure-drop` (MCP: `estimate_pressure_drop`)

Single-phase Darcy–Weisbach ΔP estimator. Pure-Python, OLGA-independent.

CLI:

```powershell
& 'C:\ProgramData\Anaconda3\python.exe' -m fabot.cli estimate-pressure-drop `
    runs/<project>/<scope>/<case>/case.json --rho <kg/m3> --mu <Pa.s> `
    --out runs/<project>/<scope>/<case>/estimate.json
```

| Arg | Notes |
|---|---|
| `case` | Same CaseSpec dict sent to `run_case`. |
| `mixture_density_kg_m3` | > 0. See heuristics pack for defaults. |
| `mixture_viscosity_pa_s` | > 0. See heuristics pack for defaults. |

Returns:

```
{
  dp_friction_pa, dp_hydrostatic_pa, dp_total_pa,
  per_segment: [
    { pipe_index, length_m, inner_diameter_m, velocity_m_s,
      reynolds, friction_factor, dp_friction_pa, dp_hydrostatic_pa }
  ],
  assumptions: { mixture_density_kg_m3, mixture_viscosity_pa_s,
                 total_mass_flow_kg_s, gravity_m_s2 }
}
```

Friction: Swamee–Jain for Re ≥ 4000, 64/Re for Re < 2300, linear blend in
between. Hydrostatic: `ρ·g·L·sin(inclination_deg)`. Fittings, bends, and
acceleration losses are ignored.

## `identify-critical` (MCP: `identify_critical_points`)

Cheap (no OLGA) screen of a production profile. Picks an
`extra="forbid"` shortlist of operating points worth simulating in
detail using three orthogonal screens combined and deduplicated.

CLI:

```powershell
& 'C:\ProgramData\Anaconda3\python.exe' -m fabot.cli identify-critical `
    runs/<project>/<scope>/profile.json runs/<project>/<scope>/base-case.json `
    --rho <kg/m3> --mu <Pa.s> [--top-k 20] [--service multiphase_oil_dom] `
    --out runs/<project>/<scope>/critical.json
```

### Input

| Field | Notes |
|---|---|
| `profile` | `ProductionProfile` JSON: `{name, points: [...], notes?, constants?}`. Each point: `name`, `inlet_mass_flow_kg_s`, `inlet_temperature_C`, `inlet_gas_mass_fraction`, `outlet_pressure_pa`, optional `critical`, `time_label` (numeric), `water_cut`, `q_oil_kg_s`/`q_water_kg_s`/`q_gas_kg_s`, `oil_bbl_d`/`water_bbl_d`, `notes`. Top-level `constants` are flattened into each point as defaults during ingestion. `_*` keys are stripped. |
| `case` | Base `CaseSpec` dict — only the first pipe's `inner_diameter_m` and the network total length are used. |
| `mixture_density_kg_m3`, `mixture_viscosity_pa_s` | Bulk fluid properties for the cheap Darcy–Weisbach pre-estimate. |
| `top_k` | Default **20**. Pass `0` to disable. |
| `service` | `single_phase_oil` / `single_phase_gas` / `multiphase_oil_dom` / `multiphase_gas_dom`. Auto-detected from base-case GMF when omitted. |

### Screens

| Screen | Reason tags |
|---|---|
| Envelope corners | `min_flow`, `max_flow`, `min_gmf`, `max_gmf`, `min_water_cut`, `max_water_cut` |
| Heuristic flags (heuristics pack) | `low_sweep_velocity` (`Usg < Usg_min`), `low_mixture_velocity` (`Um < 1 m/s`), `dp_per_km_below_band`, `dp_per_km_above_band` |
| User tag | `user_tagged` (`point.critical == true`) |

### Output

```
{
  profile_name,
  selected: [name, ...],          // ranked: more reasons first
  reasons: { name: [reason, ...] },
  screened_metrics: { name: { Usg_m_s, Usl_m_s, Um_m_s,
                              Usg_min_sweep_m_s,
                              estimator_dp_total_pa,
                              estimator_dp_per_km_kpa } },
  top_k_applied                   // null when no cap was hit
}
```

## `run-profile` (MCP: `run_profile`)

Materialise + run every selected operating point through OLGA. One
subdir per point under `<workdir>/<point-name>/{case.json,result.json}`
(matches Recipe F flat layout — `walk_cases` post-processes it
unchanged). **Per-point failures are non-fatal** — the run continues
and the failing point's row carries `status="failed"`.

CLI:

```powershell
& 'C:\ProgramData\Anaconda3\python.exe' -m fabot.cli run-profile `
    runs/<project>/<scope>/profile.json runs/<project>/<scope>/base-case.json `
    --workdir runs/<project>/<scope>/ [--only-critical --rho <kg/m3> --mu <Pa.s>] `
    [--top-k 20] [--service ...] [--confirm] [--no-plots] [--workers N]
```

### Input

| Field | Notes |
|---|---|
| `profile` | `ProductionProfile` JSON (same shape as `identify_critical_points`). |
| `case` | Base `CaseSpec` dict; `boundary` is overwritten per point. Must include the standard `p_in`/`p_out`/`t_in`/`t_out` scalars (KPI-sparsity caveat) and at least one `TrendRequest`. |
| `workdir` | Default `runs/<profile-name>/`. |
| `only_critical` | When true, runs only the points the built-in screen selects. Requires `mixture_density_kg_m3` + `mixture_viscosity_pa_s`. |
| `mixture_density_kg_m3`, `mixture_viscosity_pa_s` | Required when `only_critical=true`. |
| `top_k` | Screen cap when `only_critical=true`. Default **20**. |
| `service` | Plausibility-band tag (see above). |
| `confirm` | Override the **30-case hard cap**. The standard "> 10 cases needs human confirmation" rule still applies on top — get acknowledgement first. |
| `write_plots` | Default true. CLI uses `--no-plots` to disable. |
| `max_workers` | Default **1** (sequential — current behaviour). When > 1, dispatches the per-point loop through a `ThreadPoolExecutor` so up to `max_workers` `opi.exe` processes run concurrently. Each point still has its own workdir, so subprocess outputs do not collide. **Result order is preserved** to match the selection order, regardless of completion order. OLGA shares a network license — confirm license headroom before raising. CLI flag: `--workers N`. |

### Output

```
{
  profile_name, workdir,
  n_requested, n_ok, n_failed,
  points: [
    { name, status: "ok"|"failed", case_dir, error,
      arrival_pressure_bar, arrival_temperature_C,
      total_dp_bar, dp_per_km_kpa,
      heat_loss_kW, liquid_inventory_m3,
      mean_holdup, max_segment_holdup }
  ],
  aggregates: { <kpi>: { min, mean, max, n }, ... }   // ok rows only
}
```

Side files at the workdir root:

- `profile_result.json` — full payload above.
- `summary.csv` — one row per point, all KPIs flat.
- `report.md` — markdown summary (critical-case table, per-point KPI
  table, operating-envelope aggregates).
- `plots/{arrival_p,arrival_t,dp_per_km,mean_holdup}_vs_point.png` —
  x-axis is `time_label` when present on every selected point,
  otherwise the categorical point name. Critical-flagged points are
  coloured separately.

### Hard limits

- ≤ **30 cases per call** without `confirm=True`.
- Single inlet only — no multi-`SOURCE` topology in v1.
- One `fluid_path` per profile run — different PVT per point is out
  of scope. Workaround: split into multiple profiles per fluid era.

## `lessons-index` (CLI only)

Read-only scanner for generated project lessons under
`runs/**/lessons-learned.md`. This is for Copilot coding-agent turns,
not OLGA execution: use it before source, dashboard, docs, templates,
or instruction-pack work so implementation-relevant lessons from prior
FA studies are visible at the right time.

CLI:

```powershell
& 'C:\ProgramData\Anaconda3\python.exe' -m fabot.cli lessons-index `
    --focus implementation
```

Options:

| Flag | Notes |
|---|---|
| `--runs-root` | Root to scan. Default `runs/`. |
| `--focus implementation` | Default. Returns snippets from implementation-oriented sections or snippets matching code/tooling/docs/instruction keywords. |
| `--focus all` | Return every markdown block from every lessons file. Use only when the implementation filter hides needed context. |
| `--max-chars` | Maximum characters per snippet. Default 1200. |
| `--max-snippets-per-file` | Maximum snippets per lessons file. Default 20. |
| `--out` | Output path. Default stdout. |

Output shape:

```json
{
  "runs_root": ".../runs",
  "focus": "implementation",
  "n_documents": 2,
  "documents": [
    {
      "project": "two-well-sine-tieback",
      "location": "two-well-sine-tieback",
      "path": "runs/two-well-sine-tieback/lessons-learned.md",
      "title": "Lessons Learned",
      "n_snippets": 6,
      "truncated_snippets": 0,
      "snippets": [
        {
          "section": "Execution Lessons",
          "heading": "Explicit restart wiring is safer than relying on chain auto-wiring",
          "start_line": 55,
          "text": "...",
          "matched_keywords": ["runner"]
        }
      ]
    }
  ]
}
```

Treat the output as a pointer to the source lesson file, not as an
automatic requirement. Read the cited lesson and its evidence before
promoting it into code, tests, docs, or instructions.

## Hard limits

- `extra="forbid"` everywhere — never invent fields.
- Pipes must be listed inlet → outlet. Internal labels are positional.
- `boundary.outlet_pressure_pa > 0`; the inlet pressure is computed by
  OLGA, not user-supplied.
- `inlet_mass_flow_kg_s > 0`; `0 ≤ inlet_gas_mass_fraction ≤ 1`.
- No transient runs are exposed via MCP. Do not request transient outputs.
- Cloud execution is hard-blocked. Never ask for `/k`, `/cloud`, `/token`.
- `fluid_path` must exist on the local machine and be an absolute path.
- Profile arrays are sparse: only segments that carry an explicit
  `TRENDDATA` line in the genkey are populated. Default trend points are
  PIPE-1 section 1 and the last PIPE section 1. To force values at other
  sections, add a `ScalarRequest` at that location. The set of
  *addressable* sections per pipe is `max(1, round(length_m /
  section_length_m))` — refining `PipeSpec.section_length_m` increases
  both the resolution of the OLGA solution and the number of stations
  that can be requested.

## Common failure modes

- `status="failed"` with `error` set ⇒ inspect the workdir for OLGA
  log + `BatchExecutionSummary.txt`. Do not retry blindly.
- Empty `preview` on a profile ArrayRef ⇒ all values were NaN; add
  scalar requests at the desired sections and re-run.
- KPIs all `null` despite `status="ok"` ⇒ `.tpl` parsing returned no
  segment data; check the trend list and the case `end_time_s`.
