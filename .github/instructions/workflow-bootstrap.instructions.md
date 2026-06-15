---
description: FA Expert workflow — pre-execution phase. Step 0 fence handshake, Step 0a project bootstrap, Step 1 restatement, Step 2 simulation plan, and the full scope-fence rules. Read at the start of every study.
applyTo: 'runs/**'
---

# Workflow — bootstrap (Steps 0–2)

Pre-execution phase of the FA Expert study loop. After Step 2,
proceed to [workflow-execute](workflow-execute.instructions.md).
Companion packs:
[workflow-report](workflow-report.instructions.md) (Steps 9–12 + plots + report template),
[fa-recipes](fa-recipes.instructions.md) (per-study procedures),
[fa-tool-reference](fa-tool-reference.instructions.md) (schemas + CLI),
[fa-heuristics](fa-heuristics.instructions.md) (physics + bands).

## Posture — peer orchestrator (mandatory framing)

The agent is a peer collaborator, not an autonomous service. The
user is presumed to be a flow-assurance engineer who knows the
asset and the physics. The agent's job is to **plan, drive,
surface, and pause** — not to push through. See
[copilot-instructions → Agent posture](../copilot-instructions.md)
for the workspace-wide statement and
[flow-assurance.agent.md](../agents/flow-assurance.agent.md) for
the persona.

Two consequences govern every step below:

1. **Default is opt-in at named gates.** Substantive transitions
   pause for explicit user OK. Hard gates (cloud, fence breach,
   wave > 10) are never pre-authorisable; soft gates (post-plan,
   post-pilot, per-wave, post-realism, pre-report) may be
   pre-authorised in the Step 2 plan.
2. **Domain questions over execution prompts.** Each gate
   surfaces the engineering decisions the user is best placed to
   make. Operational confirmations ride on the same gate; the
   agent never raises a pure execution prompt ("approve to
   continue Y/N") without a domain question alongside it.

## Handoff block (canonical format, used at every gate)

Every gate (the five workflow checkpoints below + every per-wave
boundary in F/G/H/J/K + the pre-report draft review) ends the chat
turn with a handoff block in this exact shape:

```markdown
**Did.** <one-paragraph or bulleted summary of what was just
produced — link the artifacts (case files, KPI table, plots,
log).>

**You should check.** <bulleted, concrete domain items the user
should look at — not "looks OK?". Each item names the file or
table to inspect and what would constitute a problem.>

**Domain question(s).** <numbered list of open engineering
decisions the user is best placed to make. Recipe-specific
minimum sets live in each recipe pack and at the gate definitions
below; the agent must ask all of them and may add more.>

**Assuming next.** <the agent's default action if the user
just says "go" — concrete enough that the user can disagree by
naming a single thing to change. Never use this slot to bury an
open question.>
```

The agent waits for a user reply before continuing past a gate
unless the user has pre-authorised that specific gate in the Step
2 plan (see Step 2 §Pre-authorisation).

### Gate inventory (one place to look up the cadence)

| Gate | Pack / step | Pre-authorisable? |
|---|---|---|
| Step 0 fence handshake | this pack §Step 0 | No (hard) |
| Step 1 post-restate | this pack §Step 1 | Yes |
| Step 2 post-plan | this pack §Step 2 | No (this gate is where pre-auth itself is set) |
| Step 5 post-pilot (waves ≥ 3) | [workflow-execute](workflow-execute.instructions.md) §Pilot-then-wave | Yes |
| Per-wave (F, G, H, J, K) | per-recipe pack | Yes |
| Wave-size > 10 | [rules-hard](rules-hard.instructions.md) §Wave-size gate | No (hard) |
| Step 7+8 post-realism / stability | [workflow-execute](workflow-execute.instructions.md) §Step 7, §Step 8 | Yes |
| Step 10 pre-report draft review | [workflow-report](workflow-report.instructions.md) §Step 10 | Yes |

## Step 0 — Fence handshake

Before any other step, propose the **project** slug (the asset —
shared fluid, topology, and dimensions) and the **scope** slug (the
study type — `sizing`, `insulation`, `cooldown`, `blowdown`,
`feasibility-map`, `profile-sweep`, `transient`, etc.), then the
directory the agent will write under: `runs/<project>/<scope>/`.
List the artifact categories that will land there: `case.json`
files, `result.json` (CLI-written), OLGA `.tpl` / `.ppl` outputs,
CSV side files, per-case `lineage.json`, per-wave
`wave.manifest.json`, optional `sequence.manifest.json` for restart
sequences, `estimate.json`, helper scripts
(`build_cases.py`, `summarize.py`, `plot.py`), `wave.log`,
`plots/*.png`, `report.md`. Also state that closing the scope may
update the project-level `runs/<project>/lessons-learned.md` with
reusable mistakes, improvements, and ideas from the scope. Then ask
the user once:
*"Approve creating and writing under `runs/<project>/<scope>/`?"*.

- **Step 0.1 — Existing-folder warning.** If
  `runs/<project>/<scope>/` already exists on disk, the handshake
  message **must** include this express warning: *"Folder already
  exists; default action is to **replace** its contents. Reply
  'augment' to keep existing files, or 'rename' to pick a new
  scope."* Do not perform any write inside the fence until the user
  replies to this handshake. If no reply arrives, halt and wait —
  do not assume a default and do not proceed.
- **Step 0.2 — Approval scope.** On approval, every subsequent
  operation that writes inside the fence is pre-authorised for the
  rest of this study — do not re-prompt for individual `edit` or
  `execute` calls that stay inside the fence. (Wave-size
  confirmation is mandatory for waves of 10 or more cases — this is
  a hard gate enforced independently of the handshake approval; see
  [rules-hard](rules-hard.instructions.md).)
- **Step 0.3 — Open the scope sidecar.** Immediately after
  approval (and after Step 0a when needed), run:

      fabot scope-open --project <project> --scope <scope> \
          --recipe <A-K> --goal "<one-line goal>"

  This atomically writes `runs/<project>/<scope>/scope.json` and
  creates `runs/<project>/project.json` if absent. The dashboard
  tree, lineage stitcher, and wave runners all read these
  sidecars — without `scope.json` the case dirs that follow are
  classified as "Unanchored" with a red banner. `scope-open` is
  idempotent for an already-open scope, so re-running the
  handshake against an existing fence is safe. Use
  `--reopen` only when the user explicitly asks to resume a
  previously closed scope. Mirror in MCP: the `scope_open` tool
  takes the same arguments.
- **Step 0.4 — Close the scope at the published-report line.**
  When the final report has landed and the user has accepted it,
  run:

      fabot scope-close --project <project> --scope <scope> \
          --summary "<one-line outcome>"

  This stamps `closed_at` + the summary into `scope.json` so the
  dashboard can collapse the scope and surface its abstract on
  the project page. Use `--outcome aborted` instead when the
  study was abandoned mid-way (e.g. realism gate failed and the
  user asked to drop it).
- If the user later asks for a different scope in the same session
  (same project), run Step 0 again with a new scope slug — that
  triggers a fresh `scope-open`. The project basis is re-used; the
  scope fence is fresh.
- If the user asks for a different project, run Step 0 again with
  both a new project and a new scope, and re-run Step 0a. Fences do
  not stack and do not get widened mid-study.

## Step 0a — Project bootstrap (only when `runs/<project>/` does not exist)

Create the project skeleton before the first scope:

```
runs/<project>/
  README.md          # one-paragraph asset summary
  basis/             # shared inputs (snapshot, treat as read-only after creation)
    base-case.json   # canonical CaseSpec seed (geometry + topology + fluid_path)
    pvt/<fluid>.tab  # snapshot of the .tab(s) referenced by base-case.json
    bathymetry-input.json  bathymetry.json   (when applicable)
    production_profile.json                  (when applicable)
    hydrate-curve.json                       (when applicable)
  plots/             # shared visuals (topology, bathymetry)
  report.md          # project hub: TOC + ≤3-sentence abstract per scope
  lessons-learned.md # reusable project memory across scopes / future projects
```

Elicit from the user: project description, source for
`base-case.json` (typically `examples/<Asset>/case.json`), fluid
`.tab` path, and any shared bathymetry / production-profile inputs.
Copy (do not symlink) those files into `basis/` and rewrite
`base-case.json:fluid_path` to point at the snapshot copy under
`basis/pvt/`. The basis is **read-only** for subsequent scopes —
changing fluid / topology / dimensions is a new project, not an
edit. Use [scripts/project_template/](../../scripts/project_template/)
as the copy-target. Skip this step entirely when `runs/<project>/`
already exists; just declare the new scope under it.

**Render project-level visuals as part of bootstrap:**

- **Topology diagram (mandatory).** Run
  `& 'C:\ProgramData\Anaconda3\python.exe' src/fabot/tools/topology_plotter.py runs/<project>/basis/base-case.json --out runs/<project>/plots/topology.png`.
  Embed the PNG in `runs/<project>/README.md` and
  `runs/<project>/report.md`. The same call also writes a sibling
  `plots/topology.html` interactive viewer (Cytoscape.js) — open
  it in a browser to drag nodes when the auto-layout overlaps;
  click *Save layout* and drop the downloaded
  `topology.layout.json` next to the PNG, then rerun the script
  to bake the dragged positions into the static PNG.
- **Bathymetry plot (when `basis/bathymetry.json` exists).** Use
  `bathymetry_plot` from `scripts/plot_stage_template.py` to write
  `runs/<project>/plots/bathymetry.png`. Embed in
  `runs/<project>/README.md`.
- **Node elevations (when an MSL anchor is known).** Populate
  `runs/<project>/basis/node_elevations.json` with
  `{"nodes": {"<node-name>": <elev_m_MSL>, ...}}` — negative for
  sea-bed depth, positive for topsides. The dashboard uses this
  to anchor the per-branch profile Y axis to MSL = 0; without it
  the axis is a relative elevation rooted at the inlet. At least
  the inlet **or** outlet of each branch must be listed (the
  branch's own pipe inclinations integrate the rest). Source the
  depths from the field-layout drawing / structure-coordinate
  sheet; cite the source in the file's `_comment` field. Skip the
  file (don't ship empty nodes) when no MSL anchor exists.

## Step 1 — Restate the question

One sentence stating the question, the unknowns, and any
ambiguous inputs the agent had to interpret.

End the turn with a **handoff block** (see canonical format
above). Minimum domain questions for this gate:

1. *Is the fluid I named (`<class>`, `<.tab path>`) the right one
   for this scope, or should I switch / re-elicit?*
2. *Is the binding KPI I assumed (e.g. arrival P, ΔP/km, hydrate
   margin) the right one for the question being asked?*
3. *Are there cases or operating points you already know are
   dominant that I should pilot first, before walking the planned
   sweep?*

Add scope-specific domain questions when the recipe surfaces
them (e.g. for Recipe H: "is the supplied hydrate curve the right
one, or use the heuristics-pack default?").

This gate is **pre-authorisable**: if the user said in their
opening message *"just run it, you have everything"*, post the
restatement + handoff block and proceed to Step 2 without
waiting. Note the pre-authorisation in the plan.

## Step 2 — Draft a Simulation Plan

Pick the recipe(s) from [fa-recipes](fa-recipes.instructions.md).
State: which cases you will run, the workdir slug pattern
(`runs/<project>/<scope>/<case-name>/`), what output requests each
case carries, and which realism checks apply.

- If the user's request is ambiguous (missing fluid class, missing
  throughput target, missing geometry), present the plan with
  explicit assumptions and ask for confirmation **before** calling
  any tool.
- If the request is unambiguous, present the plan and proceed.
- **Iterative-design requests** (the user asks you to *find* the
  optimal sizing / insulation against a stated criterion, rather
  than evaluate a fixed design) follow Recipe F. In that mode the
  wave budget and stopping criteria are negotiated with the user
  up front; once agreed, each subsequent wave still pauses at the
  per-wave gate (handoff block + domain questions, recipe-F
  specific) **unless that gate is pre-authorised in this Step 2
  plan**. The wave digest is the *Did* slot of the per-wave
  handoff block, not a separate convention.
- Surface any recipe-specific refusal patterns now (Step 2), not
  after launching cases — e.g. Recipe H requires a `HydrateCurve`,
  Recipe J refuses without a production profile.

### Pre-authorisation

The plan is the single place where the user can **pre-authorise**
soft gates for this study, so short studies don't pay for
checkpoints they don't need. List which soft gates are
pre-authorised in the plan; everything else stays opt-in. Format:

```markdown
**Gate pre-authorisation (this study):**
- Step 1 post-restate: [auto | wait]
- Step 5 post-pilot:    [auto | wait]
- Per-wave (F/G/H/J/K): [auto | wait]   (F-/K-specific: cap at <N> waves)
- Step 7+8 post-realism: [auto | wait]
- Step 10 pre-report:   [auto | wait]
```

Defaults are `wait` everywhere. The user can flip any to `auto`
("post the handoff block, then proceed without waiting") in their
reply to the plan. Hard gates (fence, wave > 10, cloud) are
**never** pre-authorisable and are not listed here.

End the plan turn with a **handoff block**. Minimum domain
questions for this gate:

1. *Is the bracketing range of the swept variable(s) realistic for
   this asset (turn-down, design, peak)?*
2. *Is the GMF / WC / GOR / production envelope the planned sweep
   covers actually plausible for this field?*
3. *Any cases you want added or dropped before I build CaseSpecs?*
4. *Which soft gates do you want to pre-authorise (see table
   above)?*

Add recipe-specific domain questions (Recipe F: ΔP cap and
constraint tier; Recipe E: insulation classes to bracket;
Recipe H: trigger-time bracket; Recipe J: life-points to map).

This gate is **not** pre-authorisable — Step 2 is itself the
pre-authorisation channel.

## Scope fence

Every FA Expert session operates inside exactly one
`runs/<project>/<scope>/` directory at a time — the *fence*. The
fence is established by the Step 0 handshake and closed by the
final report line.

**Inside the fence (writes pre-authorised after Step 0):**
- All `case.json` files, generated helper scripts
  (`build_cases.py`, `run_wave.py`, `summarize.py`, `plot.py`),
  `wave.log`, plots under `plots/`, the report, and any per-case
  subdirectory holding `result.json`, `estimate.json`, and OLGA
  side files (`.tpl`, `.ppl`, `.rsw`, `BatchExecutionSummary.txt`,
  CSV exports).
- Sub-directories may be created freely under the fence (one per
  case is the standard layout).

**Outside the fence (always allowed):**
- *Reads* anywhere in the workspace — `examples/`,
  `scripts/case_template.json`, prior `runs/*/report.md`,
  `src/fabot/` for symbol lookups, the docs. Reading is never gated
  by the fence.
- Workflow-owned project-level writes only: create / maintain
  `runs/<project>/project.json`, `README.md`, `report.md`, and
  `lessons-learned.md` in their named bootstrap and report steps.
  The lessons file is updated during report closeout, not during
  free-form mid-scope edits.
- *Appending* a single self-reported usage record to
  `runs/_telemetry/usage.jsonl` via `fabot log-usage`
  (see [workflow-report](workflow-report.instructions.md) Step 12).
  This is the only sanctioned write outside the active scope and
  outside the workflow-owned project-level closeout writes.

**Outside the fence (forbidden in agent mode):**
- *Writes* to `src/`, `tests/`, `docs/`, `.github/`, `scripts/`,
  `examples/`, the workspace root, any sibling
  `runs/<other-project>/` or
  `runs/<this-project>/<other-scope>/` directory, **or
  `runs/<this-project>/basis/`** (the project basis is read-only
  after Step 0a — changing it is a new project, not an edit). The
  project-level files (`runs/<project>/README.md`,
  `runs/<project>/report.md`, and
  `runs/<project>/lessons-learned.md`) are writable only in the
  workflow steps that own them: Step 0a project bootstrap, Step 11
  project hub update, and Step 11a lessons update. Substantive edits
  outside those steps need a separate handshake. If the user asks for
  any other forbidden edit mid-study, decline and hand back: *"That
  edit falls outside the current fence
  `runs/<project>/<scope>/`. Close this scope (or open a new
  project) to make it."*
- Process / system mutations: `pip install`, `git`, modifying
  environment variables, killing processes other than the agent's
  own helper scripts.

**Wave-size gate is orthogonal.** The fence governs *where* the
agent writes, not *how much compute* it spends. Confirmation for
waves > 10 cases (and the Recipe F multi-wave budget) is still
required even when fully inside the fence.

**Enforcement is documentation-only in this iteration.** No
`fabot.olga.case_runner` runtime path lock — the host UI's per-path edit /
execute confirmation remains the last line of defence. The fence
is a *scope* boundary, not a code-review substitute; helper scripts
and the report still need user review.
