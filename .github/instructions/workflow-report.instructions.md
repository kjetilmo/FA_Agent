---
description: FA Expert workflow — reporting phase. Step 9 plots, Step 10 scope report, Step 11 project hub update, Step 11a project lessons learned, Step 11b report/dashboard housekeeping, Step 12 self-report usage. Includes profile-plot protocol, plot catalogue, inline-figures rule, report markdown template, lessons-learned maintenance, relevance curation, and the published-report rollback protocol.
applyTo: 'runs/**'
---

# Workflow — report (Steps 9–12)

Reporting and audit phase of the FA Expert study loop. Comes after
[workflow-execute](workflow-execute.instructions.md). Hard rules
apply throughout — see [rules-hard](rules-hard.instructions.md).

Every project carries a project-level lessons file at
`runs/<project>/lessons-learned.md`. It is reusable project memory,
not the design-of-record report. Create it at project bootstrap and
review it during every report closeout.

## Step 9 — Render profile plots

Generate PT and TM profile PNGs (and HOL when relevant) per case
using the plotting protocol below. Save under
`runs/<project>/<scope>/plots/` and link them from the report.

## Step 10 — Write the report

Write `runs/<project>/<scope>/report.md` using the template below.

### Pre-report draft-review gate

Before the report counts as published — and before Step 11 (the
project hub append) is executed — post the draft to chat in a
**handoff block** (see
[workflow-bootstrap → Handoff block](workflow-bootstrap.instructions.md)).
The *Did* slot links to the on-disk
`runs/<project>/<scope>/report.md` and to the inline plots. The
*Did* slot may be a condensed digest (TL;DR, headline finding
table, conclusions list); the user reads the full file on disk.

Minimum domain questions for this gate:

1. *Does the headline finding wording match what you'd say to
   the project? Tone, hedging, units?*
2. *Is the recommendation phrased so the binding constraint /
   trade-off is unmistakable?*
3. *Is the "residual risks" / "open items" list complete given
   what you know about this asset that I don't?*
4. *Which reusable lessons, mistakes, workflow improvements, or
  follow-up ideas from this scope should be preserved in
  `lessons-learned.md` rather than buried in the scope report?*

**Wait for user OK before Step 11 (project hub append)**, unless
the *Step 10 pre-report* gate was set to `auto` in the Step 2
plan. On `auto`, post the handoff block and proceed straight to
Step 11. The hub append is the *publication* moment — once the
TOC entry lands in `runs/<project>/report.md`, downstream readers
will treat the scope report as final, so the gate sits before the
hub edit, not after.

If the user requests substantive changes, edit `report.md` in
place and re-post the handoff block. The draft-review gate fires
again on every revision pass.

## Step 11 — Update the project hub

Append (or update) a one-paragraph entry for this scope in
`runs/<project>/report.md` under its TOC: scope name → relative
link `[<scope>](<scope>/report.md)`, plus a ≤ 3-sentence abstract
pulled from the scope report's TL;DR. The hub *links*, never
transcludes — keep each scope self-contained. The headline-finding
cell in the hub's scope index **must match** the same cell in the
scope report's own key-info table (top of the report, see
template). If you update one, update the other in the same edit.

Keep a visible link to `lessons-learned.md` near the top of the
project hub. If the hub predates the lessons file, add the link
while updating the scope entry.

## Step 11a — Update project lessons learned

Before closing the scope, review and maintain
`runs/<project>/lessons-learned.md`. This is a workflow-owned
project-level write allowed by the scope fence. If the file is
missing, create it from
`scripts/project_template/lessons-learned.md` and then edit the
placeholder text for the project.

The lessons file captures reusable learning across scopes and future
projects. Add or update entries when the scope revealed:

- a mistake, corrected assumption, invalid run, or modelling trap;
- an engineering pattern worth reusing elsewhere;
- a workflow/process improvement for future FA studies;
- a tool, dashboard, schema, recipe, or reporting idea worth
  considering later.

### Implementation-visibility tags

When a lesson should later influence fabot source code, tests, docs,
dashboard behavior, templates, or instruction packs, make that visible
to future Copilot coding-agent turns:

- Put it under **Execution Lessons**, **Reusable Ideas /
  Improvements**, or **Open Follow-Ups** unless it is primarily an
  engineering conclusion.
- Include one or more tags such as `code`, `instruction`, `schema`,
  `dashboard`, `runner`, `template`, `docs`, or `workflow`.
- Link the source report/artifact and state the reusable action in a
  `Reuse:` line or a clear imperative sentence.
- Carry a `Status:` line. Use `active` for unresolved lessons,
  `implemented <date> - <artifact>` when a code / doc / instruction
  change has landed, or `addressed <date> - <reason>` when the lesson
  was handled by an operational rule or explicit decision.

The coding agent surfaces these candidates with
`fabot lessons-index --focus implementation` before non-trivial source
or instruction edits. When it promotes a generated lesson into the
repository, it updates the lesson's `Status:` line so the same item
does not keep reappearing as unresolved backlog. Routine design
conclusions should stay in the scope report and should not be tagged
as implementation work.

Do **not** duplicate routine scope conclusions. A good lesson says
what happened, why it matters, where the evidence lives, and what a
future project should do differently. Link the source scope report or
artifact path. Preserve existing entries; update duplicates in place
or mark them superseded with a date rather than deleting the audit
trail.

Every scope close must include a deliberate lessons verdict:
`appended`, `updated`, or `no new reusable lessons identified`.
Carry that verdict into Step 11b and the final handoff / fence-closed
reply.

## Step 11b — Report/dashboard housekeeping

Before closing the fence, review the project as a reader will see it
in the dashboard and in the project hub. This step keeps stale runs
and stale reports out of the default view without deleting audit
history.

1. Run the read-only audit:

  ```powershell
  & 'C:\ProgramData\Anaconda3\python.exe' -m fabot.cli relevance-audit --project <project>
  ```

  Fix audit issues with `fabot relevance-set`, not by hand-editing
  `relevance.json`. Hidden records must have a reason; `superseded`
  records must identify `--superseded-by`.
2. Review `/reports`, `/results`, and the tree structure as displayed
  in the dashboard if it is already running. Do not start or restart
  the dashboard for this step. If the dashboard is unavailable,
  review the same structure from the report index files and the
  audit output.
3. Tag obsolete scope or wave material. Use wave-level sidecars for
  exploratory waves that a later wave replaces. Use scope-level
  sidecars only when the entire scope is no longer an active / useful
  reader target. Relevance affects reports and results together.
4. Keep `runs/<project>/report.md` readable without dynamic filters:
  active/reference scopes belong in the current scope index;
  superseded, outdated, invalidated, or archived scopes belong in an
  archive/superseded section with state, reason, and replacement link
  where applicable. Do not delete old links unless they point to files
  that no longer exist.
5. In the final handoff, include a housekeeping verdict: dashboard
  reviewed / unavailable, relevance audit status, and any sidecars
  written.

End the chat reply that announces the report with the line:
*"Fence closed: `runs/<project>/<scope>/`. Project hub updated:
`runs/<project>/report.md`. Lessons reviewed/updated:
`runs/<project>/lessons-learned.md`. Dashboard/relevance housekeeping
reviewed: <verdict>. Next scope request will trigger a new Step 0
handshake (re-using the project basis)."* This is the explicit signal
to the user that the current scope has ended.

## Step 12 — Self-report tool & rule usage

Immediately before emitting the fence-closed line, call:

```powershell
& 'C:\ProgramData\Anaconda3\python.exe' -m fabot.cli log-usage `
  --project <project> --scope <scope> --recipe <code-or-blank> `
  --rules   "rules-hard,workflow-bootstrap,workflow-execute,workflow-report,fa-recipes:<code>,fa-heuristics:<tag>,..." `
  --tools   "run-case,run-chain,estimate-pressure-drop,..."
```

Lists are comma-separated, no spaces inside an item. The record
appends to `runs/_telemetry/usage.jsonl` (created on demand). This
write is **pre-authorised** for every scope — it falls outside the
fence by design so the workspace can aggregate usage stats across
projects.

- `--rules`: every instruction-pack tag the agent actually consulted
  while running this scope. Use bare pack stem
  (`workflow-execute`) when you used the pack broadly, or
  `pack:section` (`fa-recipes:H`, `fa-heuristics:hydrate`) when only
  one part mattered. Be honest — this is the whole point. Omit
  packs that were loaded by `applyTo` but didn't shape any
  decision.
- `--tools`: every fabot CLI subcommand or MCP tool that produced
  output you used. `run-case`, `run-chain`, `run-profile`,
  `estimate-pressure-drop`, `validate-network`,
  `process-bathymetry`, `fetch-bathymetry`, `identify-critical`,
  `read-array`, `continue-case`, `check-numerics`, `wave-status`,
  `relevance-status`, `relevance-set`, `relevance-audit`.
  Helper scripts under `scripts/` don't count — they're project
  tooling, not the fabot tool surface.
- `--recipe`: the recipe code from `fa-recipes` (A–J) or omit when
  the work didn't follow a single recipe.
- Add `--notes "..."` only if there's a one-line lesson worth
  preserving (e.g. *"Recipe E was overkill for a 2-case study"*).
  When a lessons-learned entry was added, this note should summarize
  the same reusable lesson in one line.

If `log-usage` fails for any reason, log the failure in chat and
continue — usage telemetry is best-effort and must not block the
fence-closed signal.

## Profile-plot protocol

Profile plots are mandatory in every report. The mechanism: write a
self-contained Python script `runs/<project>/<scope>/plot.py` and
invoke it with the workspace interpreter. The script may import
from `fabot` (specifically `fabot.tools.ppl_reader.parse_ppl`) plus
`matplotlib`, `pandas`, `numpy`, `pathlib`, `json`, and the standard
library — no other imports, no network access, no file writes
outside `runs/<project>/<scope>/`. Auto-approve covers this exact
pattern.

Reusable plot helpers live in
[scripts/plot_stage_template.py](../../scripts/plot_stage_template.py).
Import the ones you need; copy and edit if a study needs local
tweaks. The standalone topology renderer is
[src/fabot/tools/topology_plotter.py](../../src/fabot/tools/topology_plotter.py); the
project bootstrap (Step 0a) calls it once.

Invocation:

```powershell
& 'C:\ProgramData\Anaconda3\python.exe' runs/<project>/<scope>/plot.py
```

### Plot catalogue

The figures the agent is expected to produce per scope. Every plot
written under `plots/` must be **embedded inline** in the report
next to the table or paragraph that interprets it (see "Inline
figures rule" below). Do not leave any plot un-cited at the bottom
of the report.

| Plot | Source | Filename | Helper |
|---|---|---|---|
| Pressure profile (PT vs distance, all cases) | `.ppl` | `plots/pressure_profile.png` | local `plot.py` |
| Temperature profile (TM vs distance) | `.ppl` | `plots/temperature_profile.png` | local `plot.py` |
| Holdup profile (HOL vs distance) | `.ppl` | `plots/holdup_profile.png` | local `plot.py` |
| HOL with bathymetry overlay (bathymetry-driven studies) | `.ppl` + `basis/bathymetry.json` | `plots/hol_with_bathymetry.png` | local `plot.py` |
| Per-case thumbnail (3-panel PT / TM / HOL mini, ~ 400 × 240 px, 80 dpi) | `.ppl` | `plots/case-<case-name>.png` | `per_case_thumbnail` |
| Bathtub ΔP-vs-flow (Recipe F sizing) | per-flow KPIs | `plots/dp_vs_id.png` | `dp_vs_id` |
| Gravity-vs-friction stacked bar (one bar per case) | `result.json` + `estimate.json` | `plots/gravity_vs_friction.png` | `gravity_vs_friction_bar` |
| Per-case flow-regime donut + strip (length-weighted, OLGA `ID` per section) | `.ppl` | `plots/regime/regime-<case-name>.png` | `regime_donut_strip` |
| Usl-Usg map with bands and `Usg_min` (deprecated; use only when a slug-tracking study has not been triggered and a screening overview is explicitly requested) | scalars / boundary | `plots/regime_map.png` | `regime_map` |
| Arrival T vs U (Recipe E) | scalars across grid | `plots/arrival_t_vs_u.png` | `arrival_t_vs_u` |
| Cooldown trend (TM cold-spot vs time) | trend CSVs across chain | `plots/cooldown_trend.png` | `cooldown_trend` |
| P-T path on the hydrate curve | hydrate-margin CSV side files / trends | `plots/hydrate_trajectory.png` | `hydrate_trajectory` |
| Feasibility map per life-point (Recipe J) | per-cell feasibility | `plots/feasibility_<life>.png` | `plot_feasibility_map_template.py` |

### Project-level visuals (Step 0a, written once at project bootstrap)

- **Topology diagram** (mandatory). Render with
  `src/fabot/tools/topology_plotter.py basis/base-case.json --out plots/topology.png`.
  Output: `runs/<project>/plots/topology.png` (canonical embed)
  plus a sibling `plots/topology.html` interactive viewer
  (Cytoscape.js — drag nodes, *Save layout* to download
  `topology.layout.json`, drop next to the PNG and rerun the
  script to bake the dragged positions). Embed the PNG in
  `runs/<project>/README.md` and `runs/<project>/report.md`.
- **Bathymetry profile** (mandatory when `basis/bathymetry.json`
  exists). Use `bathymetry_plot` from the helper module. Output:
  `runs/<project>/plots/bathymetry.png`. Embed in
  `runs/<project>/README.md`.

The script must:

1. Parse profile data from the OLGA `.ppl` file in each case workdir
   using `fabot.tools.ppl_reader.parse_ppl`. The `result.json`
   profile CSVs are still TRENDDATA-sparse and **must not** be used
   for plotting. The `.ppl` reader returns all section centres at
   once (typically 50 sections / 5 km), with PT/TM/HOL on
   `branch.section_centre_m`. The x-axis is kilometres (cumulative
   distance along the line, inlet at 0).
2. Generate every applicable plot from the catalogue above. Save
   under `plots/` next to the report.
3. Lines (no markers) are fine now that profiles are dense. Title
   each figure with the scope name. Legend = case name.
4. Drop NaN rows before plotting. The `.ppl` is dense by
   construction; NaN should be rare. If `parse_ppl` returns nothing
   for a variable, fall back to the `result.json` scalar stations
   and render as markers + a "(sparse)" legend tag.
5. Exit non-zero on any error so the agent notices.

### Inline figures rule

Every report section that cites a numerical KPI **must** be followed
by the figure that visualises it (when one exists in the catalogue).
The agent should **not** leave any generated plot uncited at the
bottom of the report. Concretely:

- Pressure / temperature / holdup profile figures embed under the
  **KPIs** table (or in a per-section narrative when the scope has
  multiple operating regimes).
- Per-case thumbnail embeds in the right-most column of the
  **KPIs** table when the scope has ≤ 8 cases. For more cases, put
  thumbnails under `plots/thumbnails/` and link to that directory in
  the appendix instead of one row per case.
- Bathtub ΔP-vs-flow embeds directly under the bathtub paragraph in
  sizing-scope reports.
- Gravity-vs-friction stacked bar and per-case regime donut + strip
  embed under the **Flow regime, sweep, and gravity-vs-friction**
  table. The Usl/Usg map is deprecated for routine reporting — only
  emit it when slug tracking has not been triggered AND a screening
  overview is explicitly requested.
- Arrival T vs U embeds under the U-vs-target paragraph in
  insulation reports.
- Cooldown trend embeds under the cooldown KPI table.
- P-T path on the hydrate curve embeds under the hydrate-margin
  table in cooldown / blowdown reports.

Per-case thumbnail row pattern in the KPIs table:

```markdown
| <case> | <arrival P> | <arrival T> | … | ![](plots/case-<case>.png) |
```

Scalar densification at intermediate `PIPE-N` locations is **no
longer required for plotting** — `parse_ppl` covers every section.
Keep intermediate scalars only when you need their numeric values
in `result.json` for the report (e.g. midpoint pressure check), or
defensively when working a case where the `.ppl` may be missing.

## Report template

Write `runs/<project>/<scope>/report.md` in this layout. The "Inline
figures rule" above governs where each generated plot goes — embed
figures in the section that interprets them, not in a single dump
at the end.

```markdown
# <Study title>

[← Program report](../report.md) · siblings: [<sibling-scope-1>](../<sibling-scope-1>/report.md) · [<sibling-scope-2>](../<sibling-scope-2>/report.md) · basis: [base-case.json](../basis/base-case.json) · lessons: [lessons-learned.md](../lessons-learned.md)

| Project | Scope | Recipe | Status | Headline finding |
|---|---|---|---|---|
| <project> | <scope> | <recipe code + brief, e.g. "F (3 waves, 17 cases)"> | <not started \| in progress \| complete> | <one line, mirror the row in the program-level scope index> |

- Study type: <recipe name(s)>
- Generated: <ISO timestamp>
- MCP server: fabot

## Question and assumptions

- Question: <one sentence>
- Assumptions:
  - Fluid: <label or class, e.g. "live oil ρ=750 μ=1e-3">
  - Bulk ρ for estimator: <value> kg/m³ (source: heuristics pack)
  - Bulk μ for estimator: <value> Pa·s (source: heuristics pack)
  - Other: <list>

## Simulation plan

<Bulleted list of cases run, with workdir path and key inputs.>

## Cases

| Case | Workdir | Status | Physical verdict | Inputs |
|---|---|---|---|---|

## KPIs

| Case | Arrival P [bar] | Arrival T [°C] | ΔP total [bar] | ΔP/km [kPa/km] | max HOL | Liquid inv. [m³] | Heat loss [kW] | Profile |
|---|---|---|---|---|---|---|---|---|
| <case> | … | … | … | … | … | … | … | ![](plots/case-<case>.png) |

<!-- Combined profile figures embed directly under the KPI table. -->
![Pressure profile](plots/pressure_profile.png)

![Temperature profile](plots/temperature_profile.png)

<!-- Include the holdup figure only when at least one case had a
multi-point HOL profile. -->
![Holdup profile](plots/holdup_profile.png)

## Estimator cross-check

| Case | OLGA ΔP [bar] | Estimate ΔP [bar] | Ratio | Verdict |
|---|---|---|---|---|

## Flow regime, sweep, and gravity-vs-friction

| Case | Pipe | Usl [m/s] | Usg [m/s] | Um [m/s] | Regime | Usg_min [m/s] | Sweep OK? | f_grav | Sizing band |
|---|---|---|---|---|---|---|---|---|---|

![Gravity-vs-friction split](plots/gravity_vs_friction.png)

<!-- Per-case regime donut + strip (length-weighted from OLGA's
per-section ID variable). Embed the recommended / headline cases
inline here; list the rest under a "Per-case flow-regime donuts
(appendix)" section. Stratified flow over significant length on
a horizontal flowline is an operational finding (corrosion,
water-on-bottom) even when the steady KPIs pass — flag it. -->

![Regime donut + strip — recommended case](plots/regime/regime-<case-name>.png)

<!-- Insert here whatever scope-specific figure interprets the
flow regime — bathtub for sizing, P-T path for
cooldown/blowdown, arrival-T-vs-U for insulation. Embed the
figure in the sub-section that discusses it, not under a single
"Plots" heading. -->

## Stability (±5 % flow)

| KPI | -5 % | base | +5 % | Monotonic? | Verdict |
|---|---|---|---|---|---|

## Realism verdict per case

- <Case>: <pass / conditional / suspect>, with one-line justification,
  including `physical_validity.verdict` and any reasons.

## Conclusions and recommendations

<Numbered list. Be specific. State residual risks.>

## Appendix — artifact paths

- <Case>: workdir, profile CSVs, trend CSVs (relative paths).
```

If the user explicitly asks for an inline summary instead of a file,
write the file anyway and also paste a condensed version into the
chat reply.

## Published-report rollback protocol

When a published report's load-bearing inputs are invalidated (a
code defect in the runner, a corrected fluid table, a discovered
bug in the case builder, etc.) — do **not** delete or rewrite the
original. Roll back transparently.

### Steps

1. **Diagnose the bug class.** Verify on a unit test (preferable)
   or a hand-verification script. Capture the bug and its fix in
   [fa-internals.instructions.md](fa-internals.instructions.md)
   under "Fixed-defect log".
2. **Rerun the affected scope** under a sibling directory (e.g.
   `runs/<project>/<scope>-rerun/` or `sizing-rerun/`). Reuse the
   same case names so a join key exists. Keep the original
   artifacts untouched.
3. **Build a delta** — automated diff per case between the buggy
   and corrected run, joined on case name. Emit:
   - `delta.csv` (machine-readable, all KPIs)
   - `DELTA_REPORT.md` (human-readable, per-scope tables with
     before / after / Δ columns)
4. **Surface the delta to the user before retracting anything.**
   The user decides scope and tone of the retraction. Do not
   silently rewrite a published report.
5. **Prepend a retraction banner** to each affected `report.md`
   in place. The banner must:
   - State the bug in one sentence and link to the corrected
     artifacts.
   - Say what survives ("ΔP-based sizing unchanged") and what does
     not ("every T_arr / heat-loss / hydrate claim").
   - Carry a per-case delta table for that scope.
   - End with `---` so the surviving body below is visually framed
     as "context, with caveats applied".
   - Use blockquote (`> `) prefix on every line so the banner
     stands out from the body even after rendering.
6. **Idempotence.** The banner-prepending script must check for
   `# ⚠ RETRACTION` already present and skip if so. Re-running it
   must be safe.
7. **Retract upstream too.** Any sibling report (project hub,
   discretization-bench, dashboards) that consumed the invalidated
   numbers gets its own banner — same pattern.

### Anti-patterns

- **Don't delete the original.** The audit trail matters more than
  the wrong number — anyone reading the corrected run needs to
  know what changed and why.
- **Don't replace numbers in place** in the body of the report.
  Edit the banner; let the body show the original numbers.
  Otherwise a reader can't see the size of the error.
- **Don't skip the delta surface to the user.** The agent does not
  get to decide unilaterally that "ΔP looks similar so it's fine
  to write retraction notes". The human signs off on the
  retraction scope.
