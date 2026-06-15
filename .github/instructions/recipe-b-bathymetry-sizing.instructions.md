---
description: Recipe B — Bathymetry-driven sizing. Use when the user supplies a seabed survey and wants pipe ID and/or insulation chosen for a target arrival pressure.
applyTo: 'runs/**'
---

# Recipe B — Bathymetry-driven sizing

**Use when** the user supplies a seabed survey and wants pipe ID
and/or insulation chosen for a target arrival pressure.

**Steps:**
1. Run `fabot process-bathymetry` with the supplied `distance_m` and
   `elevation_m` (in the input JSON). Use defaults unless the user
   specifies otherwise.
2. Append a riser `PipeSpec` (e.g. `length_m=<water_depth>`,
   `inclination_deg=90`) to the returned `pipes` list when assembling
   `case.json`, if the user is studying a host arrival.
3. Build `case.json` with the resulting `pipes` and the user's
   boundary conditions; run `fabot run-case`.
4. If arrival P misses the target, **do not iterate silently** —
   report the result and propose the next ID step (e.g. next nominal
   pipe size). Re-run only at the user's confirmation, or if the
   user explicitly asked for an automatic sweep (then chain
   [Recipe D](recipe-d-sweep.instructions.md) on `inner_diameter_m`).

**Realism checks:**
- `max_inclination_deg` from `fabot process-bathymetry` matches what
  the user expects (flag if > 30°, that usually means a survey-units
  problem).
- All checks from [Recipe A](recipe-a-arrival.instructions.md).
- If a riser was appended, hydrostatic component of the
  `fabot estimate-pressure-drop` output should equal `ρ·g·water_depth`
  to within a few percent.
