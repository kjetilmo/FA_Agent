---
description: Recipe J — Joint sizing-vs-insulation feasibility map (discovery). Use when the user wants to understand how pipe ID and insulation U-value trade off — NOT to commit to a single design. Discovery, not optimisation.
applyTo: 'runs/**'
---

# Recipe J — Joint sizing-vs-insulation feasibility map (discovery)

**Use when** the user wants to understand how pipe ID and insulation
U-value **trade off against each other** in meeting the binding
hard constraints — *not* when they want a single recommended
design. Typical prompts: *"how does insulation substitute for pipe
size on this tieback?"*, *"if we relax insulation by one class, how
much extra ID do we need?"*, *"what's the feasible (ID, U) region
across life-of-field?"*

This recipe is **discovery, not optimization**. It produces a
*map* of the feasible region in the (ID, U) plane and a narrative
describing the substitution physics. It deliberately:

- does **not** define an objective function, design score, or
  shortlist;
- does **not** recommend a single design;
- does **not** estimate cost (CAPEX / OPEX) — the U-to-insulation-
  class mapping in [fa-heuristics](fa-heuristics.instructions.md)
  is the only economic proxy used, and only as a labelling aid on
  the U axis.

If the user asks "so which one should we pick?" after seeing the
map, **redirect to
[Recipe F](recipe-f-iterative-design.instructions.md)** with the
J-map's feasible region as the constraint envelope. J is the
explore step; F is the commit step.

## Pre-requisites

- A base `CaseSpec` JSON (geometry seed, fluid). The pipe(s) in
  the base case define the bathymetry / length / orientation; J
  varies only `inner_diameter_m` and `u_value_W_m2K` globally
  across all pipes (per-pipe variation is out of scope — see
  residual risks).
- A production profile in the `ProductionProfile` shape, OR three
  user-named life-points (early / mid / late). If neither is
  supplied, default to a single design point and say so.
- A hydrate threshold or `HydrateCurve`. Use the heuristics-pack
  default (`DEFAULT_NO_MEG_CURVE` or the 20 °C T-only screen) and
  flag it as a placeholder.
- A **ΔP cap** from the user. Discipline rule (inherited from
  [Recipe F](recipe-f-iterative-design.instructions.md)): ask once
  if missing; if the user declines to set a cap, drop the ΔP
  constraint from the map and say so explicitly in the report.
- Practical bounds on the mapped variables: available NPS / tubing
  sizes or ID min/max, feasible insulation systems / U-value range,
  inlet-pressure / MAOP constraints, lift-gas availability where it
  affects envelope feasibility, and any constructability limits. If the
  user has not supplied them, state the default screening grid as
  **exploratory only** and do not present the resulting feasible region as
  a practical design envelope.

## Decision-variable grid

Joint variables, applied **globally**:

| Variable | Default range | Default points |
|---|---|---|
| `inner_diameter_m` | 0.10 – 0.40 m (4 – 16") | 3 (log-spaced) |
| `u_value_W_m2K` | 0.5 – 10 | 3 (log-spaced) |

Default grid = 3 ID × 3 U = **9 cells per operating point**. With
the default 3 life-points that is **27 cases in wave 1** —
within the standard `> 10 cases needs confirmation` agent rule
(get acknowledgement before launching) and below the
`run_profile`/Recipe-F 30-case wave cap.

When practical bounds are supplied, snap the grid to those bounds and
to real candidate values where possible (e.g. named NPS IDs and vendor
U-values) instead of using the generic log-spaced defaults.

Workdir layout (mandatory):

```
runs/<project>/<scope>/wave-1/<life-point>/id-<value>-u-<value>/
```

so the plot script can group on `(life-point, ID, U)`
unambiguously.

## Constraints rendered on the map

Standard constraint set (each becomes one filled contour per
life-point):

1. **Arrival T ≥ hydrate threshold** (steady) — heuristics-pack
   threshold or supplied `HydrateCurve` evaluated at arrival
   pressure.
2. **Total ΔP ≤ user cap** (steady) — only if the user supplied
   one.
3. **Liquid-sweep at design rate**: `Usg ≥ Usg_min` on every pipe
   (steady) — using the heuristics-pack sweep formula. At the
   *design-rate* operating point only; turn-down sweep failure
   is an operational-viability matter, not a hard constraint
   (consistent with Recipe F discipline).
4. **Cooldown-time-to-hydrate** (transient, opt-in) — see the
   cooldown wave below.

The user may add or drop constraints in the design brief; record
the chosen set in the report.

## Wave 1 — steady screen

Run the 27-case grid through `fabot run-case` with the standard
output requests for steady arrival studies
([Recipe A](recipe-a-arrival.instructions.md) scalar /
profile / trend bundle, plus densified TM scalars per the
heuristics-pack plot protocol). The mandatory
`fabot estimate-pressure-drop` companion run from Recipe A
applies per cell.

## Adaptive frontier refinement (the "intelligence" layer)

After wave 1 completes, evaluate **per life-point per constraint**
whether the map is well-resolved in the relevant region. Three
tests; each can fire refinement points.

### Test 1 — Frontier-crossing (bracket-and-bisect, lifted to 2D)

Walk the 3×3 grid in (ID, U) order. For every adjacent pair of
cells (12 adjacencies per life-point: 6 horizontal + 6 vertical),
check whether they disagree on any hard constraint (one passes,
one fails). **Every disagreeing pair** triggers a refinement
case at the midpoint in **(log-ID, log-U) space** (linear
interpolation in log-space matches the wave-1 spacing).

This is the direct 2D analogue of the Recipe F bracket-and-bisect
rule. Skipping it on a J study is a Recipe F protocol violation
(see Recipe F's bracket-and-bisect discipline).

### Test 2 — Coverage (does the frontier fall inside the grid?)

For the **binding constraint** at each life-point — the one whose
feasible region is smallest — check the cell-feasibility pattern:

| Pattern | Action |
|---|---|
| Frontier crosses the grid (mix of feasible / infeasible cells) | Test 1 handles refinement; no extension. |
| **All feasible** (no infeasible cell) | Extend grid one step **toward smaller ID / larger U** (the cheaper region) to find where the constraint starts to bite. Add 3 cells along the new edge. |
| **All infeasible** (no feasible cell) | Extend grid one step **toward larger ID / smaller U** to find where the region opens up. Add 3 cells along the new edge. |
| Still all-infeasible after extension | Declare the brief infeasible in the explored envelope (analogue of Recipe F outcome c). Stop; present the binding constraint and the relaxation options. |

Coverage extension is performed on the **binding life-point only**;
other life-points keep the wave-1 grid unless their own coverage
test fires.

### Test 3 — Operating-region-of-interest

If the user named a candidate point in the brief (e.g. *"we're
considering ID = 0.20 m, 5-layer wet"*), the frontier must be
resolved at finer pitch around that point. If no Test-1
refinement already fires within ±half-step of the user's point,
add **one** refinement case at the half-step in each binding
direction (ID, U) — typically 1 – 2 extra cases.

## Wave 2

Carry the union of refinement points from Tests 1 – 3 (deduplicate
co-located points). Cap wave 2 at **≤ 10 cases**. If more
refinement is genuinely needed, get user approval for wave 3
(also ≤ 10 cases). Hard total cap on the **steady portion**:
**40 cases**.

After wave 2, rebuild the feasibility maps and re-run the three
tests. Stop when: every adjacency on the binding constraint is
either consistent or already bisected once, AND coverage holds at
every life-point, AND any user-supplied region-of-interest is
resolved.

### Per-wave gate (recipe-J specific)

After **each wave** (wave 1 screen, wave 2 refinement, wave 3 if
approved, and after the cooldown wave if triggered), post a
**handoff block** (see
[workflow-bootstrap → Handoff block](workflow-bootstrap.instructions.md))
with the per-life-point feasibility map summary in the *Did*
slot. Minimum domain questions:

1. *Is the feasible region clear enough to commit (and proceed
   to F if the user wants a single design), or do we need to
   densify a corner / extend the grid?*
2. *Which constraint is binding where — does that match your
   intuition for this asset, or is a contour shape suspect?
   (Hydrate-T should be diagonal; ΔP should be near-vertical.)*
3. *Should the cooldown wave fire next (steady margin thin,
   transient is likely binding), or have we learned enough from
   the steady map alone?*

**Wait for user OK before launching the next wave or the
cooldown wave**, unless the *Per-wave (F/G/H/J/K)* gate was set to
`auto` in the Step 2 plan. On `auto`, post the handoff block and
proceed per the refinement-test rules above. The wave-size > 10
hard gate (rules-hard) and the 40-steady + 5-transient cap apply
regardless of `auto`.

## Cooldown wave (deferred, opt-in)

Trigger when **either**:

- the user explicitly asked for cooldown to be on the map, **or**
- the steady map shows the binding life-point with **< 3 of 9**
  wave-1 cells feasible — the steady margin is thin, so cooldown
  is likely the binding *transient* constraint (heuristic; refine
  on first real use).

When triggered, run a [Recipe G](recipe-g-seek-steady.instructions.md)
→ cooldown chain on a small set
of (ID, U) cells **along the steady frontier of the binding
life-point only** — typically 3 – 5 cells. If cooldowns pass with
margin on the first 3 cells, do not extend to 5 (multi-stage
program learning: don't run cases the steady margin already
guarantees). The cooldown frontier is overlaid as a *separate*
contour on the binding life-point's steady map. Cap at **5 chain cases**
(≈ 10 OLGA runs counting Recipe G's seek-steady prelude).

Hard total cap on the recipe including cooldown:
**40 steady + 5 transient cells per study**. Beyond that, split
into separate J studies per life-point or per envelope.

## Realism checks

- **Per cell**: Tier 1 – 3 inherited from
  [Recipe A](recipe-a-arrival.instructions.md).
- **Cross-cell monotonicity** (defects, not findings — flag and
  diagnose before plotting):
  - Arrival T should **increase** with ID at fixed U (more thermal
    mass per unit length).
  - Arrival T should **increase** with smaller U at fixed ID
    (better insulation).
  - ΔP should **decrease** with ID at fixed U.
  - ΔP should be **near-flat** in U at fixed ID (only weak
    coupling via temperature-dependent ρ/μ).
  - The **shape** of the hydrate-T contour should be diagonal in
    the (ID, U) plane; the ΔP and sweep contours should be
    nearly **vertical** (ID-only). See heuristics-pack
    "(ID, U) substitution asymmetry". A non-diagonal hydrate
    contour or a non-vertical ΔP contour is a defect — investigate
    before publishing the map.

## Outputs

Required:

1. **Feasibility map per life-point**
   (`runs/<project>/<scope>/plots/feasibility_<life-point>.png`): one filled
   contour per constraint plus the combined feasible-region
   shading. Refinement points overplotted as markers so the
   reader can see where the grid was densified.
2. **Combined panel** (`runs/<project>/<scope>/plots/feasibility_all.png`): a
   1 × N_lifepoints panel of the per-life-point maps for direct
   visual comparison.
3. **Trade-off narrative** in `runs/<project>/<scope>/report.md`: which
   constraint binds in which corner of the (ID, U) plane, how
   steeply ID and U trade along the hydrate-T contour (e.g. *"each
   additional 1 W/m²K of U is offset by ≈ 0.02 m of ID along the
   hydrate frontier at the late-life point"*), where the
   life-points agree and disagree, and which constraint(s) the
   cooldown wave (if run) sharpens.

Optional appendices:

4. KPI heatmaps (arrival T, total ΔP, max HOL) on the (ID, U)
   grid per life-point — useful when the reader wants to read
   off thresholds the recipe didn't enumerate.
5. Substitution table along the binding frontier (e.g. *"at
   ID = 8″, U = 2.5; at ID = 10″, U = 5; at ID = 12″, U = 8"*).

## Stage `summarize.py` discipline

Before invoking the plot script, the per-stage `summarize.py` must
print one line per cell: `(case_dir, ID, U, life-point,
arrival_T, total_dp_bar, Usg_design, Usg_min, status)`. This
catches monotonicity violations, sweep failures, and missing
`result.json` files in seconds.

## Refusal patterns specific to J

Decline (do not run any case) and ask for clarification when:

- The user asks for a single recommended design out of a J study
  in progress. Redirect to
  [Recipe F](recipe-f-iterative-design.instructions.md) with the
  J map's feasible region as the constraint envelope. *Do not*
  silently switch a J study into an F outcome a — that is a
  discovery-vs-commit category error.
- The user asks for **per-pipe** U variation on the map (riser
  bare, flowline jacketed, …). v1 is single-U-per-case; capture
  as a residual risk in the report and recommend running the
  J map at the *cold-spot pipe's* U as a worst-case proxy.
- The user asks for life-of-field cooldown coverage on **every**
  cell. Out of scope for v1 — the cooldown wave is steady-frontier-
  driven by design. If the user insists, redirect to a separate
  per-life-point cooldown study chained off the J map's feasible
  region.

## Residual risks (always include in report)

1. **Per-pipe U variation** is out of scope — the map shows a
   global U value; an as-built design with bare risers + jacketed
   flowline can achieve the same arrival T at a different
   (effective) U. Use the J map as a screening tool, not a
   detailed-design output.
2. The hydrate threshold / `HydrateCurve` is typically a
   placeholder unless the user supplied measured data. State the
   provenance.
3. The U-to-insulation-class mapping on the U axis is screening-
   level (heuristics pack); a real insulation system needs vendor
   data, install tolerances, and a transient cooldown / blowdown
   study.

## Composition with other recipes

- **J → F**: when the user wants a recommended
  design after seeing the map,
  [Recipe F](recipe-f-iterative-design.instructions.md) runs with
  J's feasible region as the input constraint envelope. F's wave-1
  grid concentrates inside the J-feasible region; the J map provides
  the constraint awareness that F otherwise has to discover from
  scratch.
- **E → J** is *not* the right composition —
  [Recipe E](recipe-e-insulation.instructions.md) sweeps U at a
  fixed design; J supersedes E whenever ID is also up for grabs.
  Use E only when the ID is genuinely fixed.
- **I → J**: a profile sweep
  ([Recipe I](recipe-i-profile-sweep.instructions.md))
  that flags multiple operating-envelope corners as binding is a
  natural precursor to a J study — the J life-points then become
  exactly the I-flagged corners.
