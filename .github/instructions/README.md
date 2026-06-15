# `.github/instructions/` — pack map

This directory holds the agent-facing instruction packs. **Read this
file before adding new content** — it explains *what goes where* so
the structure doesn't drift.

The packs are deliberately scoped via `applyTo` so they don't bleed
into general-purpose chat. This README itself has no `applyTo` —
it's not loaded into agent context, only read by humans (and by
agents editing the packs).

## The two-axis split

| | fabot surface (our schemas / CLI) | OLGA surface (engine grammar) |
|---|---|---|
| **Run studies** (FA agent) | `fa-tool-reference` — `CaseSpec`, variables, KPIs, CLI subcommands | `fa-heuristics` — bulk ρ/μ defaults, plausibility bands, regime tables, NPS-vs-ID, U-value mapping |
| **Build / debug fabot** (developer) | `fa-internals` — case-discovery layout, sequence protocols, fixed-defect log | `fa-olga-reference` — NODE / SOURCE / IPR / blackoil / LEAK / RESTART keyword grammar |

Three further packs sit on the *process* axis — they describe how
the agent operates rather than what it computes. The original single
`fa-workflow` pack was split into phase-scoped files to keep each
one short:

- `rules-hard` — short, eager (`applyTo: '**'`) MUST/NEVER list:
  cloud-exec ban, async-wave contract, schema must-haves, fence
  rules, wave-size gate, terminal-shape rules, refusal triggers.
- `workflow-bootstrap` — Steps 0–2 (fence handshake, project
  bootstrap, restatement, simulation plan) + scope-fence rules.
- `workflow-execute` — Steps 3–8 (CaseSpec, dashboard, run-case +
  pilot-then-wave + streaming, estimator, realism, stability) +
  realism check protocol + study-design pitfalls + helper-script
  set.
- `workflow-report` — Steps 9–12 (plots, report, project hub,
  project lessons learned, log-usage) + profile-plot protocol + plot
  catalogue + inline-figures rule + report template + rollback
  protocol.
- `fa-workflow` — thin index file pointing to the four packs above
  (kept so legacy cross-links resolve).
- `fa-recipes` — thin index pointing to one pack per recipe.
  Holds the cross-recipe project-basis-reuse rules, scope-name
  mapping, and refusal patterns. Per-recipe content lives in
  `recipe-a-arrival` … `recipe-j-feasibility-map`.

## Per-pack scope

### `fa-tool-reference.instructions.md`
**Audience**: FA agent. **applyTo**: `runs/**`.

The fabot public API surface. Pydantic schemas (`CaseSpec`,
`PipeSpec`, `BranchSpec`, `NodeSpec`, `SourceSpec`, `ValveSpec`,
`TransientSpec`, `HydrateCurve`, `BlackOilFluid`). Variable codes
(PT / TM / HOL / QLT / QG / GT / GG / GL). Location grammar
(`PIPE-N:section`). KPI dictionary. CLI subcommands and their JSON
shapes. Hard limits (30-case profile cap, `extra="forbid"`, no
cloud). Schema-construction rules that come from real defects
(`p_in/p_out/t_in/t_out` scalars, at least one TrendRequest, GMF
broadcast caveat).

**Out of scope**: the *physics* OLGA models (→ heuristics); how the
genkey is rendered (→ olga-reference).

### `fa-heuristics.instructions.md`
**Audience**: FA agent. **applyTo**: `runs/**`.

Domain physics + acceptance bands. Bulk ρ/μ defaults per service,
plausible ΔP/km bands, hydrate / wax thresholds, holdup-vs-inclination
expectations, sweep-velocity formula, gravity-vs-friction split,
bathtub minimum, regime-aware OLGA-vs-estimator ratio bands. Input-
side sanity rules (NPS vs flow ID, end-time-vs-residence). U-value
mapping to real-world insulation systems.

**Out of scope**: schemas (→ tool-reference); how to *run* a
particular study (→ recipes); how the agent governs itself
(→ workflow).

### `fa-recipes.instructions.md` (index)
**Audience**: FA agent. **applyTo**: `runs/**`.

Index over the per-recipe packs plus cross-recipe content:
project-basis-reuse rules and required basis items, default
scope-name mapping, the standard 8-step workflow assumed by every
recipe, cross-recipe refusal patterns, and the transient-runs
note.

**Out of scope**: per-recipe procedure (→ `recipe-<x>-<topic>`).

### `recipe-<x>-<topic>.instructions.md` (one per recipe)
**Audience**: FA agent. **applyTo**: `runs/**`.

One pack per recipe (A–J). Each carries: when to use, required
inputs, output requests, recipe-specific realism checks,
deliverables, recipe-local refusal patterns, and composition
notes (which recipes naturally chain into / out of this one).
Kept short and self-contained so the agent can read just the one
recipe in scope.

**Out of scope**: cross-cutting realism tiers and report shape
(→ workflow-execute / workflow-report); the underlying physics
constants (→ heuristics).

### `rules-hard.instructions.md`
**Audience**: FA agent + every session. **applyTo**: `**`.

The only eager-loaded instructions pack. Short, scannable
MUST/NEVER list — cloud-exec ban, async-wave contract,
schema must-haves, fence boundaries, wave-size gate,
terminal-shape rules, refusal triggers. Keep it short — when in
doubt, the rationale belongs in a phase pack and only the rule
belongs here.

**Out of scope**: anything that is not a hard rule. Step-by-step
procedure (→ workflow-bootstrap / -execute / -report); recipe
selection (→ recipes); physics (→ heuristics); schemas
(→ tool-reference).

### `workflow-bootstrap.instructions.md`
**Audience**: FA agent. **applyTo**: `runs/**`.

Pre-execution phase: Step 0 fence handshake, Step 0.1 existing-
folder warning, Step 0.2 approval scope, Step 0a project
bootstrap, Step 1 restatement, Step 2 simulation plan + iterative-
design multi-wave authorisation. Full scope-fence rules.

**Out of scope**: how to run the cases (→ workflow-execute); how
to report (→ workflow-report).

### `workflow-execute.instructions.md`
**Audience**: FA agent. **applyTo**: `runs/**`.

Execution + per-case evaluation: Step 3 CaseSpec, Step 4 dashboard
pre-flight, Step 5 single-case + wave + pilot-then-wave +
streaming + diagnosing failures, Step 6 estimator, Step 7 realism
lookup, Step 8 stability pair. Realism check protocol (Tiers 1–4).
Study-design pitfalls (1–6). Helper-script set per study.

**Out of scope**: plot rendering and report shape
(→ workflow-report); recipe specifics (→ recipes).

### `workflow-report.instructions.md`
**Audience**: FA agent. **applyTo**: `runs/**`.

Reporting + audit: Step 9 plots, Step 10 scope report, Step 11
project hub append, Step 11a project lessons learned, Step 12
self-report log-usage. Profile-plot protocol + plot catalogue +
project-level visuals + inline-figures rule. Report markdown
template. Published-report rollback protocol.

**Out of scope**: per-recipe figure choices (→ recipes); physics
bands (→ heuristics).

### `fa-workflow.instructions.md` (index)
**Audience**: FA agent. **applyTo**: `runs/**`.

Thin index that maps phases → packs and lists where cross-cutting
topics moved during the split. Kept so existing cross-links to
`fa-workflow.instructions.md` keep resolving. New content does not
go here — pick a phase pack.

### `fa-olga-reference.instructions.md`
**Audience**: developers + agents editing `src/fabot/olga/`.
**applyTo**: `src/fabot/olga/**`.

What OLGA's genkey actually accepts. NETWORKCOMPONENT envelope.
NODE types and inlet-source-promotion rule. CONNECTION /
FLOWTERM grammar. Linear and tabular IPR. Blackoil keyword family
(BLACKOILCOMPONENT, BLACKOILFEED, FEEDSTDFLOW conversion).
HYDROVALVE vs LEAK section / sectionboundary distinction. RESTART
read / write semantics and STARTTIME interaction.

**Out of scope**: fabot's own schemas (→ tool-reference); fabot
runtime conventions (→ internals).

### `fa-internals.instructions.md`
**Audience**: developers + agents editing `src/fabot/`.
**applyTo**: `src/fabot/**`.

Library facts that aren't part of the public schema. Case-discovery
on-disk layout (every wrapper must persist `case.json` +
`result.json`). MultiBranchNetwork sequence protocol. Fixed-defect
log (one paragraph per resolved defect: symptom → cause → fix →
regression test). Open-defect tracker.

**Out of scope**: OLGA grammar (→ olga-reference); public schemas
(→ tool-reference); operational rules for the FA agent
(→ workflow / recipes / heuristics).

## "Where does this go?" decision flow

When you have new content to add, walk this list top-to-bottom and
stop at the first match:

1. **A new OLGA keyword you've discovered fabot needs to emit?**
   → `fa-olga-reference`.
2. **A new fabot schema field, CLI flag, or KPI?** →
   `fa-tool-reference`.
3. **A new physical default, plausibility band, or input-side sanity
   rule?** → `fa-heuristics`.
4. **A new study type, with its own inputs / outputs / deliverables?**
   → new `recipe-<x>-<topic>.instructions.md` pack + add a row to
   the catalogue table in `fa-recipes`.
5. **A change to *how* the agent runs studies?** Pick the phase:
   - Pre-execution rule (handshake, plan, scope-fence) → `workflow-bootstrap`.
   - Execution / evaluation rule (run-case, realism, pitfalls) → `workflow-execute`.
   - Plot / report / rollback rule → `workflow-report`.
   - A short MUST/NEVER that should be in every session → `rules-hard`.
6. **A fabot library fact, internal contract, or post-mortem on a
   resolved defect?** → `fa-internals` (under "Fixed-defect log" or
   the relevant section).
7. **Environment / interpreter / terminal / OLGA install path?** →
   not here — `.github/copilot-instructions.md`.
8. **Asset narrative for one specific dataset?** → not here — the
   relevant `examples/<asset>/README.md` or
   `runs/<project>/README.md`.

## Conventions

- **Naming**: `fa-<topic>.instructions.md`. The `fa-` prefix makes
  pack files trivially greppable; the `.instructions.md` suffix is
  required by the agent-customization loader.
- **`applyTo` scoping**: targeted patterns only (`runs/**`,
  `src/fabot/**`, `src/fabot/olga/**`). The one exception is
  `rules-hard.instructions.md` which uses `'**'` deliberately —
  hard rules MUST be in context for every session, and the file is
  kept short (≤ ~80 lines) for that reason.
- **One topic, one home**. If you find yourself duplicating a
  paragraph across packs, leave the authoritative version in one
  place and replace the duplicate with a link.
- **Memory is for in-flight session notes**, not reference. If
  something graduates from "I noticed this once" to "the agent
  needs to know this every time", it moves out of `/memories/repo/`
  into one of these packs.
