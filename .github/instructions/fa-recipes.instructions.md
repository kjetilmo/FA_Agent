---
description: Index for the FA Expert per-study recipes (split per recipe). Holds project-basis-reuse rules, scope-name mapping, and the cross-recipe refusal patterns. Each recipe lives in its own pack.
applyTo: 'runs/**'
---

# Flow-assurance study recipes — index

Each recipe is a reusable shape the agent picks from when drafting a
*Simulation Plan*. Pick the smallest recipe that answers the
question — do not chain them speculatively.

All recipes assume the **Step 0 fence handshake** has already
established and the user has approved a `runs/<project>/<scope>/`
directory as the write scope (see
[workflow-bootstrap](workflow-bootstrap.instructions.md)). Every
artifact named below lands inside that fence.

## Recipe catalogue

| Recipe | Scope dir | Pack |
|---|---|---|
| A — Steady arrival study | `arrival/` (or merge into another scope) | [recipe-a-arrival](recipe-a-arrival.instructions.md) |
| B — Bathymetry-driven sizing | `sizing/` | [recipe-b-bathymetry-sizing](recipe-b-bathymetry-sizing.instructions.md) |
| C — Hydrate / wax screening | `screening/` | [recipe-c-hydrate-screening](recipe-c-hydrate-screening.instructions.md) |
| D — Sensitivity sweep | `sweep-<var>/` | [recipe-d-sweep](recipe-d-sweep.instructions.md) |
| E — Insulation sensitivity | `insulation/` | [recipe-e-insulation](recipe-e-insulation.instructions.md) |
| F — Iterative design optimisation | `sizing/` | [recipe-f-iterative-design](recipe-f-iterative-design.instructions.md) |
| G — Iterative steady-state seeding | `seek-steady/` (usually a sub-stage, not standalone) | [recipe-g-seek-steady](recipe-g-seek-steady.instructions.md) |
| H — Controlled blowdown | `blowdown/` | [recipe-h-blowdown](recipe-h-blowdown.instructions.md) |
| I — Production-profile sweep | `profile-sweep/` | [recipe-i-profile-sweep](recipe-i-profile-sweep.instructions.md) |
| J — Joint sizing-vs-insulation feasibility map | `feasibility-map/` | [recipe-j-feasibility-map](recipe-j-feasibility-map.instructions.md) |
| K — Restart from depressurised / cooled state (adaptive) | `restart/` | [recipe-k-restart](recipe-k-restart.instructions.md) |

Names are conventions, not checks. Use a custom scope slug when the
study cuts across multiple recipes (e.g. `transient/` for a
G → cooldown → H chain captured as one scope).

## Project basis re-use

The first scope under a new project triggers the **Step 0a project
bootstrap** (in
[workflow-bootstrap](workflow-bootstrap.instructions.md)): it
creates `runs/<project>/basis/` holding the canonical
`base-case.json` (geometry, topology, fluid path), bathymetry /
production-profile inputs (when applicable), and a snapshot of the
PVT `.tab`. Subsequent scopes under the same project **re-use**
that basis as the seed for every `case.json` — copy the relevant
fields out of `basis/base-case.json` rather than re-authoring
geometry / fluid from scratch. The basis is read-only for scope
authors; if a scope needs different fluid / topology / dimensions,
that is a new project, not an edit.

### Required basis items (load-bearing)

Every project basis **must** capture the following — refuse to
run any scope until they are stated explicitly. The agent does
not infer these from defaults.

1. **Geometry** — bathymetry / route / pipe lengths and inclinations.
2. **Pipe inner diameter and wall thickness** (or NPS + sizing rule).
3. **Pipe coating / insulation system**, with the resulting
   `u_value_W_m2K` applied to every pipe segment. State **both**
   the coating system label *and* the U-value — never one without
   the other. Use the heuristics-pack U-vs-system table
   ([fa-heuristics](fa-heuristics.instructions.md)) to map
   between the two. Capture in `basis/coating.md` (or an
   equivalent named file). Common defaults for screening when the
   user has not specified — flag the assumption loudly:

   - Lean-gas tieback, no insulation: 3LPP / FBE → **U ≈ 50 W/m²K**.
   - Wet-tree oil tieback, basic thermal: GSPU → **U ≈ 5 W/m²K**.
   - Long deepwater oil with cooldown requirement: PIP →
     **U ≈ 1 W/m²K**.
4. **Fluid model** — measured `.tab` path, or screening preset with
   GOR / ρ values stated.
5. **Boundary conditions** — inlet T, outlet pressure node, ambient T.
6. **Hydrate-curve provenance** — measured PVTsim curve, or
   `DEFAULT_NO_MEG_CURVE` placeholder, with MEG dosing assumption.

If the basis was bootstrapped before this rule existed and any
required item is missing or implicit, treat the basis as a draft:
add the missing file (e.g. `basis/coating.md`) before running the
next scope, and call out the basis update in the scope report.

## Standard workflow assumed by every recipe

1. Restate the question, list unknowns, declare assumptions
   ([workflow-bootstrap](workflow-bootstrap.instructions.md)
   Step 1 / 2).
2. Build the `CaseSpec`(s) and write each to
   `runs/<project>/<scope>/<case-name>/case.json`
   (Step 3 in [workflow-execute](workflow-execute.instructions.md)).
3. Run `fabot run-case` (one subprocess per case). For any wave of
   ≥ 2 cases, launch the wrapper script with `mode=async` per
   [rules-hard](rules-hard.instructions.md).
4. Run `fabot estimate-pressure-drop` with documented ρ/μ from the
   heuristics pack, outputting `estimate.json` next to `result.json`.
   Mandatory in Recipe A and the wave-1 of Recipe F; optional
   elsewhere but cheap (no OLGA).
5. Apply realism checks (see each recipe + the cross-cutting
   protocol in
   [workflow-execute](workflow-execute.instructions.md)).
6. If "heavy" rigour is requested, run the perturbation pair (±5 %
   inlet mass flow) and tabulate sensitivity (Step 8).
7. **Per-stage plot at the end of each stage's `summarize.py`**
   (use `scripts/plot_stage_template.py` as the copy-target).
   End-of-program `plot.py` is optional cross-stage glue only —
   never the only place plots are rendered. The intent is that
   each stage's diagnostic plot is visible before the next stage
   starts, so anomalies are caught early.
8. Write `runs/<project>/<scope>/report.md`
   ([workflow-report](workflow-report.instructions.md)).

CLI invocation patterns are listed in
[fa-tool-reference](fa-tool-reference.instructions.md). The MCP
server exposes the same operations under different names; the
workflow is identical either way.

## Cross-recipe refusal patterns

Decline (do not run any subcommand) and ask for clarification when:

- The user requests a variable code outside the supported list
  (PT / TM / HOL / QLT / QG / GT / GG / GL). Cite
  [fa-tool-reference](fa-tool-reference.instructions.md).
- The user requests cloud execution or any of `/k`, `/cloud`,
  `/token`. Cite the cloud guard in
  [src/fabot/olga/opi_adapter.py](../../src/fabot/olga/opi_adapter.py)
  and [rules-hard](rules-hard.instructions.md).
- The user supplies a `fluid_path` that does not exist locally.
- The user asks for an automated optimization loop — out of scope
  for this agent; refer to [docs/plan.md §Phase 8](../../docs/plan.md).
- The user requests a **non-zero untargeted rate ramp on a
  multi-source case** (e.g. one well tripping while another stays
  online, expressed without `TransientStep.source`). v1's
  transient driver broadcasts an *untargeted* schedule's
  `inlet_mass_flow_kg_s` to *every* MASSFLOW source — the case
  cannot be expressed faithfully that way. The supported answer
  is per-source addressing: set `TransientStep.source="<name>"`
  on every step that targets a single source. Untargeted shut-in
  (`mass_flow = 0`) remains safe because the broadcast value is
  zero for every source. See the multi-source caveat in
  [fa-tool-reference](fa-tool-reference.instructions.md)
  `TransientSpec` section.

Per-recipe refusal patterns live inside each recipe pack
(e.g. Recipe H requires a `HydrateCurve`; Recipe J refuses to
collapse into a single recommendation). Surface those at Step 2
(plan drafting), not after launching cases.

## Transient-runs note

Transient runs (shut-in, blowdown, restart, rate ramps) **are
supported** through the `transient` block on `CaseSpec` — see the
`TransientSpec` section in
[fa-tool-reference](fa-tool-reference.instructions.md).
For restart-from-depressurised studies specifically, use
[Recipe K](recipe-k-restart.instructions.md) — it is the dedicated
recipe for that question. For other transient shapes that do not
have their own recipe yet, follow
[Recipe A](recipe-a-arrival.instructions.md)'s structure with the
schedule attached and add `TransientKpiRequest`s for cooldown /
depressurisation times.

**Multi-stage transients** (e.g. steady seed → shut-in → cooldown →
restart) should be expressed as a `ChainSpec` and run with
`fabot run-chain` (MCP: `run_chain`). The chain runner auto-wires
`.rsw` restart files and `start_time_s` between cases, so each
case's `TransientStep.time_s` and `profile_snapshots_s` stay
0-based. Stitched trend / profile CSVs at the chain root carry
absolute simulation time across the whole sequence — use them
when reporting timelines that span multiple cases.
