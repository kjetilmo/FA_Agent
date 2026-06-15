# Production profiles

A *production profile* describes a field's life as a list of named
operating points — plateau / midlife / latelife, quarterly forecasts,
shut-in / restart pairs, etc. Single-source / single-outlet profiles
map onto the four flat fields (`inlet_mass_flow_kg_s`,
`inlet_temperature_C`, `inlet_gas_mass_fraction`,
`outlet_pressure_pa`). Multi-source / multi-outlet manifolds use
per-name override dicts on each point (see
[Multi-source profiles](#multi-source-profiles) below).

The `fabot.tools.profile_builder` module provides three operations on a profile:

1. **Ingest** — `ProductionProfile.from_json(path)` loads a JSON file
   and flattens any top-level `constants` block into each point as
   defaults. The shape used by
   `examples/Tieback20km/production_profile.json` is supported as-is.
2. **Screen** — `identify_critical(...)` runs three orthogonal cheap
   screens (no OLGA) and returns a deduplicated shortlist of points
   that warrant detailed simulation.
3. **Run** — `run_profile(...)` materialises one `CaseSpec` per
   selected point, runs each through the supplied `OlgaAdapter`, and
   returns a `ProfileResult` with per-point KPIs and aggregate stats.
   Hard-capped at 30 cases per call without `confirm=True`.

Both steps are wrapped by the CLI (`fabot identify-critical`,
`fabot run-profile`) and the MCP server
(`identify_critical_points`, `run_profile`).

## Profile JSON shape

```json
{
  "name": "demo",
  "constants": {
    "outlet_pressure_pa": 2500000.0,
    "inlet_temperature_C": 75.0
  },
  "points": [
    {
      "name": "plateau",
      "inlet_mass_flow_kg_s": 53.97,
      "inlet_gas_mass_fraction": 0.130,
      "water_cut": 0.00,
      "time_label": 0.0,
      "critical": false
    },
    {
      "name": "midlife",
      "inlet_mass_flow_kg_s": 55.27,
      "inlet_gas_mass_fraction": 0.064,
      "water_cut": 0.50,
      "time_label": 5.0
    }
  ]
}
```

Required fields per point (after `constants` is flattened in):
`name`, `inlet_mass_flow_kg_s`, `inlet_temperature_C`,
`inlet_gas_mass_fraction`, `outlet_pressure_pa`. Optional reporting
metadata: `critical` (user tag), `time_label` (numeric — used as the
plot x-axis when present on every point), `water_cut`, the
informational rate breakdown (`q_oil_kg_s`, `q_water_kg_s`,
`q_gas_kg_s`, `oil_bbl_d`, `water_bbl_d`), and `notes`. The schema
is `extra="forbid"`; ingestion strips `_comment` and any other
top-level `_*` keys.

## Critical-case screens

Three screens combine and deduplicate per point:

| Screen | Reason tags | Source |
|---|---|---|
| **Envelope corners** | `min_flow`, `max_flow`, `min_gmf`, `max_gmf`, `min_water_cut`, `max_water_cut` | argmin/argmax over the profile |
| **Heuristic flags** | `low_sweep_velocity`, `low_mixture_velocity`, `dp_per_km_below_band`, `dp_per_km_above_band` | fa-heuristics pack |
| **User tags** | `user_tagged` | `point.critical = true` |

The heuristic screen uses the **first pipe's diameter** from the base
case (matches single-ID profile sweeps), the heuristics-pack
sweep-velocity formula, and the single-phase Darcy–Weisbach estimator
with caller-supplied bulk ρ and μ. The plausibility band for ΔP/km is
auto-detected from the base case GMF (`gas_dom` if GMF > 0.7, else
`oil_dom`); override with `--service`.

The CLI / MCP layer applies a default cap of **K = 20** points
(sorted by reason count, ties broken by profile order). Pass
`--top-k 0` to disable the cap.

## Run-all

`fabot run-profile <profile.json> <case.json> --workdir runs/<slug>/`
materialises and runs every point. Each lands in
`<workdir>/<point-name>/{case.json,result.json}` (Playbook F flat
layout — `fabot.reporting.result_collector.walk_cases` post-processes it
unchanged). Per-case failures are non-fatal: the run continues and
the failing point's row carries `status="failed"` and the error
message.

Side files written at the workdir root:

- `profile_result.json` — full `ProfileResult` payload.
- `summary.csv` — one row per point, all KPIs flat.
- `report.md` — markdown summary (critical-case table, per-point
  KPIs, operating-envelope aggregates).
- `plots/{arrival_p,arrival_t,dp_per_km,mean_holdup}_vs_point.png`
  — four standard plots; x-axis is `time_label` when present on
  every selected point, otherwise the categorical point name.
  Critical-flagged points are coloured separately.

The hard cap is **30 cases per call**; pass `--confirm` (CLI) or
`confirm=True` (MCP) to override after the user has acknowledged the
OLGA wall-clock cost.

## Limitations

- **One `fluid_path` per profile run** — real life-of-field studies
  may want different PVT per point (water-cut-dependent black-oil
  tables, etc.). Workaround: run separate profiles per fluid era.
- **`top_k` ranks by reason count only** — there is no weighting by
  reason severity. A point flagged for `low_sweep_velocity` ranks
  the same as one flagged for `min_water_cut`. Consider this when
  the screen is heavily envelope-corner-dominated.

## Multi-source profiles

For a manifold (multiple MASSFLOW sources) or a multi-outlet
topology, replace the flat `inlet_*` / `outlet_pressure_pa` fields
with two override dicts on each point:

```json
{
  "name": "midlife_manifold",
  "sources": {
    "wellA": {"mass_flow_kg_s": 5.0, "gas_mass_fraction": 0.5},
    "wellB": {"mass_flow_kg_s": 3.0}
  },
  "outlet_pressures": {"host": 4000000.0}
}
```

Keys in `sources` are source names from the base `CaseSpec`; values
are any subset of the source-spec fields (`mass_flow_kg_s`,
`temperature_C`, `gas_mass_fraction`, `reservoir_pressure_pa`, ...).
Keys in `outlet_pressures` are PRESSURE-node names; values are
pressures in Pa. Sources / nodes not mentioned are left untouched.
An unknown name raises a clear validation error.

The two override dicts are independent — you can set just one of
them and let the other side fall through to the flat-field shorthand,
as long as the base case still satisfies the single-source / single-
outlet shorthand condition for that side.
