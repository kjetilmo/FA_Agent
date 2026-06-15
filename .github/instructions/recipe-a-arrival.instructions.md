---
description: Recipe A — Steady arrival study. Use when the user asks for arrival pressure / temperature, line ΔP, or whether a given throughput is feasible against a fixed outlet.
applyTo: 'runs/**'
---

# Recipe A — Steady arrival study

**Use when** the user asks for arrival pressure / temperature, line ΔP,
or whether a given throughput is feasible against a fixed outlet.

**Inputs the user must (or you must assume) supply:**
- Pipe geometry (length, ID, inclination, ambient T) or a
  bathymetry survey (then chain Recipe B first).
- **Pipe coating / insulation system** — both the system label
  (e.g. *3LPP anti-corrosion only*, *single-layer GSPU 50 mm*,
  *PIP with aerogel*) and the resulting `u_value_W_m2K`. Required
  basis item per the project basis re-use rules in
  [fa-recipes](fa-recipes.instructions.md). Refuse to
  run a sizing case off an unstated U.
- Fluid `.tab` path and fluid class (oil / gas / multiphase).
- `inlet_mass_flow_kg_s`, `inlet_temperature_C`, `outlet_pressure_pa`.
- `inlet_gas_mass_fraction` if multiphase.

**Output requests (minimum):**
- `scalars`: PT and TM at `inlet` and `outlet` (4 scalars).
- `profiles`: PT, TM, HOL (let defaults plus the scalars populate
  intermediate sections).
- `trends`: PT at `inlet`, PT at `outlet`.

**KPIs to inspect:** all of them. Focus on `arrival_pressure_pa`,
`pressure_drop_per_km_pa`, `arrival_temperature_C`.

**Reporting requirement (load-bearing for sizing studies):** every
KPI table that compares ID candidates **must** carry a `U` column
(W/m²K) and the coating system label in the assumptions block.
U-value is design context — sizing verdicts read off a table without
U are ambiguous (the same arrival-T number means different things
for U = 5 vs U = 50, even though inlet pressure barely shifts).
The assumptions block also names the coating system the U was
chosen to represent.

**Realism checks:**
- ΔP/km in the plausible band for the service ([fa-heuristics](fa-heuristics.instructions.md)).
- **Mandatory**: run `fabot estimate-pressure-drop` with bulk ρ/μ
  from the heuristics pack on every case and report the
  OLGA-vs-estimate ratio in the KPI table. Ratio in 0.33 – 3.0
  passes; outside the band is a flag, not an automatic failure
  (see the heuristics pack regime-aware expectations table).
  Cost: zero (no OLGA). This check is non-optional — if it is
  missing from the report the report is incomplete.
- `arrival_temperature_C` between ambient and inlet temperature.
- Hydrate-temperature screen on the arrival point.
