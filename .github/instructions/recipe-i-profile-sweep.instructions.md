---
description: Recipe I — Production-profile sweep (life-of-field operating envelope). Use when the user supplies a production profile and wants either critical-case shortlists or full envelope statistics.
applyTo: 'runs/**'
---

# Recipe I — Production-profile sweep (life-of-field operating envelope)

**Use when** the user supplies a production profile (named operating
points covering plateau / decline / late-life, quarterly forecasts,
or any list of operating-envelope corners) and wants either (a) the
shortlist of points that warrant detailed simulation, or (b) the
high-level operating-envelope statistics across the whole profile.

This recipe is the canonical entry point any time the request
mentions "production profile", "life of field", "operating envelope",
"per-quarter rates", or similar — *before* reaching for
[Recipe D](recipe-d-sweep.instructions.md)
(which only sweeps one variable).

## Pre-requisites

- A profile JSON in the `ProductionProfile` shape (see
  [fa-tool-reference](fa-tool-reference.instructions.md)).
  Single-source shorthand uses the flat `inlet_mass_flow_kg_s` etc.
  fields; multi-source / multi-outlet manifolds use per-name
  override dicts (`sources: {wellA: {...}, wellB: {...}}`,
  `outlet_pressures: {host: ...}`).
- A base `CaseSpec` JSON for the geometry / fluid / output requests.
  **Must** carry the standard `p_in`/`p_out`/`t_in`/`t_out` scalars
  and at least one `TrendRequest` (KPI sparsity caveat + empty-trends
  defect — both apply per point; see
  [rules-hard](rules-hard.instructions.md)).
- Bulk ρ and μ from [fa-heuristics](fa-heuristics.instructions.md)
  for the cheap pre-screen.

## Procedure

1. **Ingest + screen first.** Always run `identify-critical` before
   any OLGA work. The screen costs nothing and it is what justifies
   `--only-critical` to the user. Quote the selected list and the
   reason tags in the *Simulation Plan*.
2. **Decide the run scope.** Two valid shapes:

   - **Critical-only run** (default for profiles ≥ 5 points): run
     `run-profile --only-critical`. Cheaper, targets the corners and
     the heuristic-flagged points.
   - **Full run** (default for profiles ≤ 4 points): run
     `run-profile` without `--only-critical`. Use when the user
     explicitly wants every-point statistics and the count fits the
     budget.

3. **Confirmation thresholds compose**:

   - The standard "> 10 cases" agent rule still applies — get
     acknowledgement before launching even though the screen has
     pruned the list.
   - The `run-profile` hard cap is **30**. Pass `--confirm` only
     after the user has explicitly approved the wall-clock cost.
   - For profiles that would generate > 30 cases even after the
     screen, refuse and ask the user to either raise the cap with
     `--confirm` or split the profile into eras.

4. **Per-point realism checks** are inherited from
   [Recipe A](recipe-a-arrival.instructions.md)
   (apply to every run that came back `status="ok"`):
   - ΔP/km in the plausible band for the service.
   - OLGA-vs-estimate ratio in 0.33 – 3.0.
   - `arrival_temperature_C` between ambient and inlet.
   - Hydrate-temperature screen on the arrival point.

5. **Cross-point realism checks** (only meaningful at the profile
   level):
   - **Aggregate KPI smoothness**: `arrival_pressure_bar` should
     vary smoothly across `time_label` (when present). Sharp jumps
     between adjacent points usually signal a flow-regime crossing
     (the bathtub minimum from the heuristics pack falls between
     two points). Flag in the report and recommend a Recipe D
     sweep on `inlet_mass_flow_kg_s` to bracket the minimum.
   - **Failure clustering**: if more than one point came back
     `status="failed"` and they cluster at one envelope corner
     (e.g. all the lowest-flow points), flag the line as
     **mis-sized for turn-down** and recommend a low-velocity
     gating analysis (heuristics pack) before continuing.
   - **Aggregate vs critical-only**: when both are run on the same
     profile, the aggregate min/max/mean from the critical-only
     run should bracket the full-run aggregates. If they don't,
     the screen missed the binding corner — flag and re-screen
     with `--top-k 0`.

## Outputs unique to this recipe

The CLI / MCP layer already writes the standard side files
(`profile_result.json`, `summary.csv`, `report.md`,
`plots/*.png`). The agent's job is to **lead** the report with the
items the user actually asked for:

- **For "what's critical?"**: lead with the critical-case table
  and reasons; cite the screened metrics inline.
- **For "high-level statistics"**: lead with the aggregates table
  (min / mean / max per KPI) and the four standard plots; the
  per-point KPI table is a supporting appendix.
- **Always** carry forward the assumptions block (ρ, μ, fluid
  label, base-case ID) so the realism caveats are explicit.

## Composition with other recipes

- A profile sweep is a frequent **predecessor** to
  [Recipe D](recipe-d-sweep.instructions.md): the
  screen identifies the operating-envelope corner where the line
  is mis-sized; D then sweeps `inlet_mass_flow_kg_s` (or
  GMF) around that corner to find the bathtub minimum.
- A profile sweep is a frequent **successor** to
  [Recipe B](recipe-b-bathymetry-sizing.instructions.md)
  (bathymetry-driven sizing) and
  [Recipe F](recipe-f-iterative-design.instructions.md)
  (iterative design): once a candidate design is chosen, I walks
  the life-of-field envelope to confirm the design holds across
  the whole profile, not just the design point.
- For transient envelope studies (cooldown / blowdown across the
  life of field), the profile selects the operating points; each
  selected point then becomes the steady-seed for a
  [Recipe G](recipe-g-seek-steady.instructions.md) →
  [Recipe H](recipe-h-blowdown.instructions.md) chain.
  **One profile sweep does not auto-trigger the
  transient chain** — that needs a separate Simulation Plan because
  the case count multiplies.

## Refusal patterns specific to I

Decline and ask for clarification if:

- The profile mixes fluid eras (different black-oil tables for
  different water cuts). v1 uses one `fluid_path` per profile run;
  recommend splitting into one profile per fluid era.
- The user requests profile-level *optimisation* (find a design
  that meets a constraint at every point). That is
  [Recipe F](recipe-f-iterative-design.instructions.md)
  with the binding constraint applied at every envelope point;
  redirect to F with the profile points as the
  envelope-corner inputs.
