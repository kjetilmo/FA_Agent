---
description: Recipe E — Insulation sensitivity. Use when the user asks how much insulation a line needs to hit a thermal target, or how arrival T / heat loss responds to upgrading insulation class.
applyTo: 'runs/**'
---

# Recipe E — Insulation sensitivity

**Use when** the user asks how much insulation a line needs to hit a
thermal target (arrival T floor, hydrate margin, WAT margin), or how
arrival T / heat loss responds to upgrading insulation class.

**Inputs:**
- An existing design `case.json` (geometry, fluid, boundary). Reuse
  it; do not re-design the line in this recipe.
- A target on arrival T (e.g. ≥ 25 °C for hydrate, ≥ WAT + 5 °C for
  wax) or `total_heat_loss_W`. If unspecified, default to the
  hydrate threshold from
  [fa-heuristics](fa-heuristics.instructions.md).
- Optional: low-flow turn-down fraction (default 0.5 × design).

**Sweep grid (10 cases at default settings):**
- U values: `[0.5, 1.5, 2.5, 5.0, 10.0]` W/m²K applied **globally**
  to every pipe in the spec (per-pipe U sweeps are out of scope for
  v1 — say so in the report).
- Inlet mass flows: design point, plus a low-flow case at
  `0.5 × inlet_mass_flow_kg_s`. Insulation is most stressed at
  turn-down; reporting only the design point hides risk.
- 5 U × 2 flow = 10 cases. Workdirs:
  `runs/<project>/<scope>/u-<value>-flow-<design|low>/`. Confirmation
  threshold (10 cases) is exactly met — no extra approval needed,
  but state the expected runtime to the user before launching.

**Output requests per case:**
- Scalars: PT at `inlet` and `outlet`; densified TM scalars at every
  ~500 m (per the agent's plot protocol); HOL densified to the same
  stations.
- Profiles: PT, TM, HOL.
- No trends needed beyond defaults.

**Skip the perturbation pair.** The U-sweep itself is a sensitivity;
adding flow perturbations on top would push the case count over the
ceiling without new information.

**KPIs to inspect:** `arrival_temperature_C`, `total_heat_loss_W`,
`mean_holdup`, and (cross-check) `total_pressure_drop_pa` (should be
weakly U-dependent — only via density changes from temperature).

**Realism checks:**
- Tier 1: `arrival_temperature_C` must be **monotonically decreasing**
  in U at fixed flow, and **monotonically increasing** in flow at
  fixed U. Either non-monotonicity is a defect — flag and stop.
- Tier 1 (sanity): `total_heat_loss_W` should scale roughly linearly
  with U at constant ambient ΔT (heuristics pack note).
- Tier 3: regime classification per pipe should be stable across the
  sweep; flag if any U/flow combination crosses into stratified-smooth
  or sweep-failure (heuristics pack tables).
- Tier 4: **skipped** by default for this recipe (see above).

**New outputs unique to this recipe:**
1. `plots/arrival_t_vs_u.png` — arrival T vs U, one line per flow
   case, horizontal markers for hydrate and WAT thresholds.
2. `plots/heat_loss_vs_u.png` — `total_heat_loss_W` vs U, one line
   per flow case.
3. **U_max table** in the report: largest U at which arrival T still
   meets each threshold (hydrate 25 °C, WAT placeholder 30 °C, user
   target). Read by linear interpolation between bracketing points;
   if the threshold is not crossed inside `[0.5, 10]`, state that
   explicitly rather than extrapolating.
4. **Insulation-class mapping** from the heuristics pack U-vs-system
   table, applied to U_max. State that this is a screening-level
   recommendation; a real insulation design needs vendor data,
   install tolerances, and a transient cooldown study (out of
   scope; see refusal patterns in
   [fa-recipes](fa-recipes.instructions.md)).

**Future expansions (note in the report's residual-risks section):**
- Per-pipe U sweep (riser bare, flowline jacketed, etc.).
- Steady cooldown time estimate `m·c_p·ΔT / Q` once `c_p` is
  available from the PVT layer.
- Transient cooldown after shutdown — use
  [Recipe G](recipe-g-seek-steady.instructions.md) plus a cooldown
  case, or chain into [Recipe H](recipe-h-blowdown.instructions.md).
