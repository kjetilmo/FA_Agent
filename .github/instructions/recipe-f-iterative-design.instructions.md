---
description: Recipe F — Iterative design optimisation. Use when the user wants the agent to FIND a design (pipe ID, insulation U, or a small joint set) that meets stated criteria, rather than evaluate a fixed design. Multi-wave by design.
applyTo: 'runs/**'
---

# Recipe F — Iterative design optimisation

**Use when** the user wants the agent to **find** a design (pipe ID,
insulation U, or a small set of joint variables) that meets one or
more stated criteria, rather than evaluate a fixed design. Typical
prompts: *"size this tieback for arrival ≥ 25 °C and ΔP ≤ 30 bar at
turn-down"*, *"pick an insulation that keeps the line above the
hydrate curve at all rates"*, *"find the smallest ID that still
sweeps liquid at 5 kg/s on this seabed"*.

This recipe is **multi-wave** by design and uses the other
recipes ([A](recipe-a-arrival.instructions.md),
[B](recipe-b-bathymetry-sizing.instructions.md),
[D](recipe-d-sweep.instructions.md),
[E](recipe-e-insulation.instructions.md))
as building blocks. The wave budget is negotiated with the user
in Step 0; each subsequent wave still pauses at the **per-wave
gate** (handoff block + recipe-F domain questions, see Step 3
below) unless that gate was pre-authorised as `auto` in the Step
2 plan. The wave-size > 10 hard gate (rules-hard) overrides any
pre-authorisation and applies per individual wave.

## Step 0 — Define the optimisation problem (one round-trip with the user)

Before any case is run, post a *Design brief* with:

1. **Decision variables** (1 – 3, no more in v1). Examples:
   `inner_diameter_m`, `u_value_W_m2K`, `inlet_mass_flow_kg_s`.
   Multi-pipe per-segment variation is **out of scope** — variables
   are applied globally to all pipes in the spec.

   **Practical bounds are mandatory before wave 1.** The brief must
   state either user-approved ranges or a named practical basis for each
   decision variable: available NPS / tubing sizes, minimum bend radius /
   wall-thickness family, feasible insulation systems / U-values, lift-gas
   availability, choke turn-down floor, MAOP / inlet-pressure cap, and any
   constructability constraints that make a mathematical point impossible.
   Do not launch an optimisation over unconstrained defaults and then call
   the numerical winner a design recommendation.

   When the user wants to *explore* the joint (ID, U) trade-off
   rather than commit to a single design, route to
   **[Recipe J](recipe-j-feasibility-map.instructions.md)**
   (feasibility-map discovery) instead. F is the commit step; J is
   the explore step. A common pattern is J → F: J maps the feasible
   region, then F runs with that region as the constraint envelope.
2. **Two-tier constraint split**:

   - **Hard constraints** (must hold at every envelope point;
   non-negotiable): e.g. `arrival_T ≥ hydrate_threshold`,
   `ΔP_total ≤ user_cap`, `max_HOL ≤ 0.85`.
   - **Operational-viability criteria** (soft; the agent forms a
   verdict from these but does not auto-fail on them):
   terrain-slugging risk (max HOL trend across the envelope),
   arrival-T margin above hydrate, turn-down robustness. These are
   *factors that decide between viable candidates*, not pass/fail
   gates.

   The agent classifies each user-supplied criterion into one of
   the two tiers in the design brief and asks the user to
   reclassify any they disagree with. Default classification when
   the user has not stated otherwise:
   - `arrival_T ≥ hydrate_threshold`, `ΔP_total ≤ cap`,
     `max_HOL ≤ 0.85` → **hard**.
   - **`Usg ≥ Usg_min` at the design operating point** → **hard**
     (the heuristics-pack "low-velocity gating rule" is
     non-negotiable on the design rate; demoting a design-rate
     sweep failure to a residual risk is a protocol violation).
   - `Usg ≥ Usg_min` at turn-down, bathtub margin (`Um ≥ 1.3·Um_min`
     at turn-down), slug-frequency proxies, arrival-T margin above
     hydrate, ΔP/km bands → **operational viability**. Turn-down
     sweep failure is genuinely a slug-catcher / minimum-rate
     conversation; design-rate sweep failure is a sizing failure.

   **ΔP cap discipline**: the user must supply `ΔP_total ≤ cap`,
   or explicitly state "no cap, minimise". "Inferring a reasonable
   ΔP from vibes" is a protocol violation — ask once before wave 1.
   When the cap is missing and the user is unreachable, refuse the
   sizing recommendation (outcome c with "no binding ΔP constraint
   supplied" as the relaxation question).
3. **Objective**: **minimise pressure-loss cost within operational
   viability**. The primary proxy is `ΔP_total` at the design
   operating point (lower = lower lifetime back-pressure / higher
   well productivity). Secondary tie-breakers, in order:
   1. Smaller ID (lower CAPEX) at equal ΔP.
   2. Looser U (cheaper insulation class) at equal ΔP and ID.
   3. Larger margin on operational-viability criteria.

   Weights are stated explicitly in the brief; defaults: 0.6 ΔP,
   0.25 ID, 0.15 (1 - U/U_max). Operational-viability margins do
   *not* enter the score directly — they are used to rank
   *qualitatively* among candidates within ~10 % of the leader on
   the score.
4. **Wave budget**. Default cap: **3 waves of ≤ 10 cases each = 30
   cases total**. The user must approve the cap before wave 1
   starts. Each wave individually still respects the agent-wide
   "> 10 cases needs confirmation" rule (so a wave is at most 10
   cases without a re-prompt; the user has already approved up to
   30 cumulatively in this brief).
5. **Outcomes the agent is allowed to declare** (any one ends the
   loop):

   a. **Single recommendation** — one design dominates: meets all
      hard constraints with ≥ 20 % margin on the binding one,
      and is at least 15 % better on the score than every other
      feasible candidate. Issue the design with full justification.
      **When uncertain between a and b, default to b.** Outcome a
      is the rare case (a clear, large-margin winner), not the
      default — two designs within ~5 % of each other on the score
      is outcome b every time.

   b. **Design shortlist** (2 – 3 candidates) — multiple feasible
      designs are within ~15 % on the score and differ on
      operational-viability criteria in ways the agent cannot
      resolve from steady-state data alone. Carry **all** of them
      forward through subsequent insulation specification
      ([Recipe E](recipe-e-insulation.instructions.md))
      and into the transient-study queue
      ([Recipe G](recipe-g-seek-steady.instructions.md), not yet
      implemented — list in residual risks). The final
      report ranks them with the qualitative trade-off articulated
      per criterion, and recommends which deserves the transient
      study first. **This is a first-class outcome, not a failure.**

   c. **Infeasible** — no candidate in the explored space meets
      all hard constraints, and the bracketing data show the
      feasible region is empty given the brief as written. Stop;
      present the binding constraints and the relaxation options.
      Do not invent a relaxation — ask the user.

   d. **User interrupt** — the user calls the search early; report
      what is known so far in the appropriate outcome shape above.

   e. **Wave budget exhausted without convergence** — issue the
      best-known design as a *provisional* shortlist (treat as
      outcome b) with a clear statement that more waves are
      needed and a proposed continuation.

If the user accepts the brief, proceed. If they amend it, restate
and proceed.

## Step 1 — Wave 1: coarse screen

Pick a **log-spaced** grid spanning the plausible range of each
decision variable. Defaults when the user has not specified ranges:

| Variable | Default range | Default points |
|---|---|---|
| `inner_diameter_m` | 0.10 – 0.40 m (4 – 16") | 5 (log-spaced) |
| `u_value_W_m2K` | 0.5 – 10 | 5 (log-spaced) |
| `inlet_mass_flow_kg_s` | user-supplied envelope | 2 (low + design) |

Total wave size = grid points × envelope points; cap at 10. If the
full grid would exceed 10, drop to 3 points per decision variable
or hold the envelope at design-only and recover the turn-down
sensitivity in a later wave.

Workdir naming: `runs/<project>/<scope>/wave-1/<case-name>/` where
`<case-name>` encodes the swept variable values
(e.g. `id-0.15-u-2.5-flow-design`).

**Mandatory estimator column**: every wave-1 case carries an
`estimate-pressure-drop` ratio column (OLGA ΔP / estimator ΔP)
computed with the heuristics-pack bulk ρ/μ. The ratio's drift
across the ID grid is one of the cleanest diagnostics of the
friction-vs-gravity split — a flat ratio across IDs means
friction dominates; a ratio that grows with ID means the line is
going gravity-dominated. Report the column even when every case
falls inside 0.33 – 3.0.

**Multiphase + elevation-change addendum**: when the line is
multiphase **and** the bathymetry has any inclined / undulating
segments, include the user's *minimum* envelope flow as a wave-1
operating point on the largest candidate ID. The intent is to
detect early whether the chosen ID family puts the turn-down case
on the **left branch of the ΔP-vs-velocity bathtub** (heuristics
pack). Symptoms in the wave-1 table:

- ΔP at minimum flow > ΔP at design flow on the same ID, **or**
- `mean_holdup` at minimum flow > 0.5 while design-flow holdup is
  < 0.3.

If either fires, **do not proceed to Wave 2 with that ID**; the
sizing problem is in the bathtub regime and a `dp_vs_velocity`
sweep at the candidate ID(s) becomes the wave-2 task before any
further refinement.

## Step 2 — Evaluate the wave

Apply Tier 1 – 3 realism checks per case, then build a **feasibility
table** with one row per case and one column per hard constraint
(green = met, red = violated, with margin in %). The objective
column ranks feasible cases.

If **any** case is feasible, identify the *current best* (best
objective score among feasible cases) and the *binding constraints*
(the constraints that are within 10 % of violation).

If **no** case is feasible, identify the constraint(s) violated by
the largest margin and the case that came closest. The next wave
must move *toward* that case.

**Adjacent-grid bracket-and-bisect trigger** (mandatory check): walk
the grid in monotone order of the swept variable. **If two adjacent
grid points disagree on any hard constraint** (one passes, one
fails), wave 2 *must* run a bracket-and-bisect refinement between
them (3 – 5 new points). Do not jump to a recommendation that picks
the "better of the two adjacent" — the real answer typically sits
between, and the wave-1 grid simply skipped over it. This is a
protocol-level rule, not a heuristic; failing to refine in this
case is the single most common defect in Recipe F application.

## Step 3 — Wave digest + per-wave gate

Post a **handoff block** (canonical format in
[workflow-bootstrap → Handoff block](workflow-bootstrap.instructions.md))
with the wave digest in the *Did* slot:

```
Wave N digest (project/scope):
- Cases run: N (workdirs runs/<project>/<scope>/wave-N/...)
- Feasibility: M / N met all hard constraints
- Current best: <case-name> — <objective score>
- Binding constraint(s): <list with margin %>
- Next wave plan: <one sentence>
- Stopping check: <continue | stop — reason>
```

Minimum domain questions for this gate (recipe-F specific):

1. *Is the current best design close enough to commit, or do you
   want me to keep refining? (Reminder: outcome a needs ≥ 20 %
   margin on the binding constraint AND ≥ 15 % score advantage
   over the runner-up — otherwise default to outcome b.)*
2. *Should I narrow the next wave on ID, U, or both? Any
   variable you want to fix at the current best to free up the
   wave budget?*
3. *Any binding constraint you'd like me to re-examine — wrong
   threshold, wrong location, missing operating point?*

**Wait for user OK before launching the next wave**, unless the
*Per-wave (F/G/H/J/K)* gate was set to `auto` in the Step 2 plan.
On `auto`, post the handoff block and proceed. The wave-size > 10
hard gate (rules-hard) is **not** affected by `auto` — any
individual wave > 10 cases still requires explicit confirmation.

## Step 4 — Wave 2+: refine

Refine *only* the variables the binding constraints are sensitive
to. Strategies, in order of preference:

1. **Bracket-and-bisect** when the constraint is monotone in the
   variable: pick the two adjacent grid points that bracket the
   constraint boundary (one feasible, one not) and bisect the
   interval. 3 – 5 new points typically suffice.
2. **Refine around the optimum** when all candidates are feasible
   but the objective is still improving toward the edge of the
   range: extend the range one step further and add 2 – 3 points
   in the new region.
3. **Add a missing operating point** when the binding constraint
   only fails at an envelope corner not yet probed (e.g.
   turn-down). Re-run only the current best at the new operating
   points; do not re-explore the design grid.

Subsequent waves narrow further. Stop the moment a stopping
criterion fires.

## Step 5 — Final report

Use the standard report template, plus a new section. The shape of
the section depends on which Step-0 outcome was reached.

### Outcome a (single recommendation)

```markdown
## Design optimisation log

| Wave | Cases | Best candidate | Score | Binding constraint | Outcome |
|---|---|---|---|---|---|

### Final recommendation (single design)

- Selected design: <values>
- Justification: <one paragraph citing the binding hard constraint
  and the score margin to the runner-up>
- Margin on each hard constraint: <table>
- Operational-viability scorecard: <table of soft criteria with
  margin and a one-line judgement each>
- Sensitivity around the recommendation: <one sentence per variable>
```

### Outcome b (design shortlist) — the common case

```markdown
## Design optimisation log

| Wave | Cases | Notes |
|---|---|---|

### Design shortlist (N candidates carried forward)

| Candidate | ID [m] | U [W/m²K] | ΔP @ design [bar] | Score | Strengths | Weaknesses |
|---|---|---|---|---|---|---|

### Trade-off articulation

One paragraph per *non-trivial* operational-viability criterion that
distinguishes the candidates: bathtub margin, sweep, slug risk, U
class realism, ΔP cost. Be explicit about which candidate wins on
which criterion and why steady-state data cannot resolve the choice.

### Recommended carry-forward

- All N candidates proceed to insulation specification (Recipe E
  on each, sharing the same U grid).
- Transient priority order: <ranked list with one-line reason each>.
  The first-priority candidate gets the transient study budget;
  others are held until that result is in.
- Decision gate: <one sentence on what data from the next stage
  would collapse the shortlist to a single design>.
```

### Outcome c (infeasible)

```markdown
## Design optimisation log

| Wave | Cases | Constraint conflict | Closest case |
|---|---|---|---|

### Infeasibility statement

- Brief as written has no feasible design in the explored space.
- Constraint conflict: <which two or more constraints push the
  variable in opposite directions, with the bracketing values that
  prove the feasible region is empty>.
- Relaxation options (presented to user, not chosen by the agent):
  <numbered list>.
```

The recommendation — single, shortlist, or infeasibility — must be
*explainable*: every accepted value or trade-off traceable to the
wave that produced it, and every rejected alternative traceable to
the constraint or score that bounded it.

## Realism checks

- **Per-case**: Tier 1 – 3 from the standard protocol on every
  case, every wave. No skipping.
- **Per-wave**: monotonicity check across the swept variable —
  for monotone-expected KPIs (arrival T monotone in U, ΔP monotone
  in ID, etc.). A violation is a defect, not a finding; flag and
  diagnose before continuing.
- **Convergence**: the *current best objective* must improve (or
  stay within 10 %) wave-on-wave. A worsening best between waves
  indicates the search jumped past the optimum — fall back to
  bracket-and-bisect on the previous wave's best.

## Hard limits specific to this recipe

- **Total cases per study**: 30 by default; ≤ 50 with explicit
  user approval; never more than 50 without re-running the design
  brief.
- **Decision-variable count**: max 3. Beyond that needs a proper
  optimisation framework (out of scope; see plan.md Phase 8).
- **No refinement of more than one variable at a time per wave.**
  If two variables both bind, fix the one with the steeper
  sensitivity first, then sweep the other.
- **The agent does not invent constraints.** Every hard constraint
  in the brief must come from the user,
  [fa-heuristics](fa-heuristics.instructions.md) (hydrate, WAT,
  sweep velocity, max HOL), or the recipe
  default for the requested study type.

## Common pitfalls (the discipline checklist)

Recorded after observed protocol violations. Re-read this list
*before* writing the recommendation section of any Recipe F
report.

1. **Adjacent-grid bracket trigger missed.** Two wave-1 grid points
   disagree on a hard constraint and the report jumped to a
   recommendation anyway. Fix: re-read the wave-1 feasibility
   table; if any hard-constraint column flips between adjacent
   rows, run wave 2.
2. **Hard constraint silently demoted to "residual risk".** A
   design-point sweep failure (`Usg < Usg_min` at design rate),
   a `max_HOL > 0.85`, or a ΔP > cap is a binding failure — not a
   caveat to mitigate at the host. Fix: re-read every constraint
   table in your own report before writing the conclusion. If any
   row says fail at the design point, the conclusion must be
   outcome c (infeasible), bump throughput per the gating rule,
   or trigger another wave — never silently accept.
3. **Outcome a declared without the dominance test.** Required
   margin is ≥ 20 % on the binding hard constraint AND ≥ 15 %
   better score than the runner-up. Two designs within 3 bar of
   each other on a 9 bar score is outcome b. Fix: when uncertain
   between a and b, default to b.
4. **No design brief, no ΔP cap.** Inheriting a stale `case.json`
   from a prior study is fine for the geometry seed, but the brief
   (decision variables, hard constraints, ΔP cap, envelope corners)
   still has to be elicited / restated before wave 1. Skipping it
   turns the recommendation into a guess.
5. **Verification re-run framed as a sizing study.** A study
   labelled "verify the new feature on a known case" must report
   the verification (timings, KPI parity, no result drift) and
   *not* contain a sizing verdict. Either commit to the full
   Recipe F protocol (waves, brief, constraint cap) or defer the
   sizing recommendation to a separate study. Hybrid reports
   inherit none of the discipline but emit a sizing claim a reader
   will treat as design-of-record.
