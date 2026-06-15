---
description: Recipe K — Restart from a depressurised / cooled state, adaptive multi-wave. Use when the user wants to bring a depressurised, cooled line back to design rate while keeping the pressure–temperature path outside the hydrate-stable region. Investigates restart-against-host vs restart-against-flare as a consequence of the hydrate-margin map, not as a fixed up-front bracket.
applyTo: 'runs/**'
---

# Recipe K — Restart from a depressurised / cooled state

**Use when** the line is at a cooled, depressurised state (typically
after a controlled blowdown — see
[Recipe H](recipe-h-blowdown.instructions.md) — or after an extended
shut-in cooldown — see [Recipe G](recipe-g-seek-steady.instructions.md))
and the user wants the agent to **find a startup procedure** that
brings the line back to design rate without re-entering the
hydrate-stable region. Typical prompts: *"how do I restart this
line after a flare blowdown without making hydrates?"*, *"what is
the slowest acceptable ramp from turn-down to design after a 12-h
shut-in?"*, *"do we need to restart against flare or can we go
straight against the host backpressure?"*.

The startup procedure has three knobs the agent treats as design
variables — **low-rate hold duration**, **low-rate hold value**,
and **ramp duration** — and one categorical decision —
**restart against host pressure or against flare pressure** (with
the option of a flare-then-handover-to-host chain). The relationship
between these knobs and hydrate margin is not deterministic in
advance: the agent must **observe the P–T paths from one wave,
re-plan the next**. This recipe is **multi-wave + adaptive** by
construction (Recipe F-shaped wave budget + Recipe H-shaped
per-wave hydrate-margin verdicts) — it is **not** a fixed
3-case bracket.

## Pre-requisites

1. A cooled, (partially) depressurised `.rsw`. Typical sources:
   - A completed [Recipe H](recipe-h-blowdown.instructions.md) chain
     end-state (`.rsw` from the blowdown case).
   - A completed [Recipe G](recipe-g-seek-steady.instructions.md)
     extended-cooldown chain end-state.
   - A user-supplied cooled `.rsw` with declared initial state
     `(p_init_pa, T_init_C, liquid_inventory_m3)`. The metadata
     is mandatory — the realism checks below need it for the
     mass-balance closure and the P-T path origin marker.
   The upstream cooldown / blowdown case should have explicit
   `restart_snapshots` at the state being handed to Recipe K; if it only
   used the hourly default, verify the recorded `.rsw` timestamp before
   treating it as the intended cooled state.
2. A `HydrateCurve` for the fluid — same rule as
   [Recipe H](recipe-h-blowdown.instructions.md). Use a measured
   curve where available; otherwise the heuristics-pack
   `fabot.tools.hydrate_evaluator.DEFAULT_NO_MEG_CURVE` placeholder, **flagged
   loudly in the report**. MEG dosing is captured by the curve
   choice (the project basis records the dosing assumption per
   the basis-required-items rule in
   [fa-recipes](fa-recipes.instructions.md)) — it is **not** a
   recipe knob.
3. Numeric inputs:
   - `mflow_design_kg_s` — the steady design rate.
   - `mflow_low_min_kg_s` — the operator's turn-down floor (the
     lowest stable rate the choke / wells will hold).
   - `p_host_bara` — normal-operation host backpressure.
   - `p_flare_bara` — flare-network backpressure (typically 2 –
     5 bara on subsea systems).
4. The cooldown / blowdown that produced the seed `.rsw` **must**
   have respected the
   [Recipe G "downstream cooldown / shut-in case requirements"](recipe-g-seek-steady.instructions.md)
   (outlet ESDV closing on shut-in). If the seed `.rsw` came from
   a chain that skipped the outlet ESDV, refuse — see *Refusal
   patterns* below — because the trunk pressure is fictitiously
   pinned at host pressure and every restart calculation
   downstream of it will be wrong.

## Templates

- Chain builder: copy
  [scripts/build_chains_blowdown_template.py](../../scripts/build_chains_blowdown_template.py)
  into the scope dir as `build_chains.py` and adapt — the
  `ChainSpec` shape (seed `.rsw` → transient case with schedule)
  is identical, only the schedule shape changes from a blowdown
  step to a hold-then-ramp. A dedicated
  `build_chains_restart_template.py` can land later once the
  recipe has been exercised on a real study; not in scope for
  this recipe pack.
- Plots: copy
  [scripts/plot_blowdown_bracket_template.py](../../scripts/plot_blowdown_bracket_template.py)
  into the scope dir as `plot.py` — the P-T path map and margin
  heatmap are the same visuals.

## Case structure (one transient case per restart candidate)

Each restart candidate is one transient case (the cooled `.rsw` is
the restart seed):

- `restart_from`: the cooled-state `.rsw` (Recipe H/G end-state or
  user-supplied).
- `boundary`: same as the seeding chain, **except** for
  `NodeSpec.pressure_pa` on the outlet node, which carries the
  candidate backpressure (`p_host_pa` or `p_flare_pa`). On
  multi-branch / multi-pressure-node topologies this **must** be
  expressed as a `NodeSpec` change between cases in a `ChainSpec`
  — `transient.outlet_pressure_pa` is silently ignored on those
  topologies. See the staged-outlet-pressure chain idiom in
  [fa-tool-reference](fa-tool-reference.instructions.md)
  (`TransientSpec` section).
- `transient.schedule`:

  ```
  [
    (0,                                  mflow=0,            t=t_amb_C),
    (t_hold_s,                           mflow=mflow_low,    t=t_design_C),
    (t_hold_s + ramp_duration_s,         mflow=mflow_design, t=t_design_C),
  ]
  ```

  The low-rate hold runs from `t = 0` to `t = t_hold_s`; the linear
  ramp from `mflow_low` to `mflow_design` runs from `t_hold_s` to
  `t_hold_s + ramp_duration_s`. Set `t = t_design_C` from the
  hold step onward — even at low rate, the wells are producing at
  reservoir temperature.
- `end_time_s = t_hold_s + ramp_duration_s + 7200` — 2 h post-ramp
  to confirm the line settles at design rate with stable margin.
- `valves`: if a `ValveSpec` exists from the seeding chain (e.g.
  the outlet ESDV from the cooldown), keep its schedule with a
  re-open step at `t = 0` of the restart case (the ESDV must
  re-open before flow can leave the line). Schedule shape on the
  outlet ESDV: `[(0, 1.0)]` — open from the start of the restart
  case. The cooldown's prior closure persists across the chain
  via the `.rsw`, but the schedule must explicitly drive it back
  open.
- `hydrate_curve`: the curve from the pre-requisites — populates
  hydrate-margin KPIs in the result automatically.
- **Per-source addressing on multi-source networks**: if the
  network has > 1 MASSFLOW source, every ramp step **must** set
  `TransientStep.source="<name>"` so the schedule targets exactly
  one source. The single restarting source carries the
  hold/ramp; sources that should stay shut-in are addressed by
  setting their `MassFlowSourceSpec.mass_flow_kg_s = 0` in the
  basis (so their seed is zero and no schedule row is needed).
  Sources that should ride through at a non-zero rate get an
  explicit `(time_s=0, inlet_mass_flow_kg_s=<rate>, source=...)`
  declaration row plus any subsequent steps you want to apply to
  them. Untargeted ramp steps on a multi-source network are
  refused at Step 0 (see *Refusal patterns* below) because the
  v1 broadcast collapses every source onto the same schedule.
- `profile_snapshots_s`: dense around the warming front and the
  ramp window:
  `[0, t_hold_s/2, t_hold_s, t_hold_s + ramp/4, t_hold_s + ramp/2,
  t_hold_s + 3*ramp/4, t_hold_s + ramp_duration_s,
  t_hold_s + ramp_duration_s + 1800, end_time_s]`.
- `restart_snapshots`: explicitly include hold-end, ramp-quarter points,
  ramp-end, +30 min stable, and `end_time_s` for every restart candidate.
  These are the states a flare-to-host handover or follow-up restart wave
  may consume; do not rely on the hourly default.
- **Numerics overrides** (mandatory for this recipe):
  - `numerics.dt_start_s = 1.0` (same rationale as
    [Recipe G](recipe-g-seek-steady.instructions.md): restart
    from a near-equilibrium state, no need to spend the first
    ~50 OLGA steps re-warming up at 0.01 s).
  - `numerics.max_dt_s = 1.0 s` during the ramp window — the JT
    cooling response on the first warm slug hitting the cold
    spot has characteristic times under 1 s, and the recipe's
    hydrate verdict depends on resolving it.
  - On the cold-spot pipe(s), `section_length_m = 25 m` — same
    rule as Recipe H, for the same reason (breach contour
    location matters for the report's deliverable).
  - State all three overrides in the report alongside the
    `min_margin_C` table.

## Adaptive multi-wave procedure (the heart of the recipe)

The procedure is **iterative and adaptive**: the agent observes
the P–T paths from one wave, then re-plans the next. The agent
does not pre-commit to all wave shapes in Step 2; it only
commits to **wave 1** + a **wave budget cap**.

### Wave 1 — orientation against host backpressure

Start with the cheaper / preferred answer (host restart) and three
candidates spanning the operationally-credible range of the two
primary knobs:

| Case | t_hold_s | mflow_low | ramp_duration_s | Backpressure |
|---|---|---|---|---|
| K-1.1 fast | 0 (no hold) | n/a | `ramp_fast` (15 min default) | host |
| K-1.2 medium | 1800 (30 min) | `mflow_low_min × 1.5` | `ramp_med` (60 min default) | host |
| K-1.3 slow | 7200 (2 h) | `mflow_low_min` | `ramp_slow` (180 min default) | host |

Wave 1 sits at 3 cases — well inside the 10-case wave threshold.

For each case read `result.hydrate.min_margin_C` and apply the
Recipe H verdict bands (re-stated here so the rule travels with
the recipe):

- `min_margin_C ≥ +3 °C` — pass.
- `0 °C ≤ min_margin_C < +3 °C` — conditional.
- `min_margin_C < 0 °C` — fail (line entered the hydrate-stable
  region).

### Wave 2+ — adaptive re-plan

Three named decision branches, picked by reading the wave-1 table:

1. **All wave-1 cases pass** (`min_margin ≥ +3 °C` everywhere). The
   line is comfortable on host backpressure across the credible
   knob range. Recommend the **slowest passing candidate** (most
   operational margin) as the procedure; run **one refinement
   case** at a knob setting between K-1.2 and K-1.3 to confirm
   the margin trend is monotone. Done in ≤ 2 waves.

2. **Wave-1 mixed** (slow passes, fast fails). The boundary lies
   between two knob settings. Wave 2 brackets the boundary with
   3 cases between the slowest failing and fastest passing case
   — bisect on the *binding* knob (typically `ramp_duration_s`
   or `t_hold_s`; if both differ across the bracketing pair, fix
   one at the passing case's value and bisect on the other).
   Done in ≤ 3 waves. Final recommendation is the *fastest*
   passing case in the bracket (production wants minimum
   downtime; pick the latest-passing knob, like Recipe H picks
   the latest-passing trigger time).

3. **All wave-1 cases fail** — host restart is infeasible across
   the credible knob range. Switch to **flare backpressure**
  (express as a `NodeSpec.pressure_pa` change inside a
  `ChainSpec` per the staged-outlet-pressure chain idiom in
  [fa-tool-reference](fa-tool-reference.instructions.md), or keep the
  host isolated and use `LeakSpec` when the flare orifice / rate cap is
  part of the restart procedure);
   re-run the orientation wave (3 cases at flare backpressure
   with the same hold/ramp grid as Wave 1). After flare-wave:
   - If any flare case passes — recommend flare restart, optionally
     followed by a **flare-then-handover-to-host chain**: low-P
     restart → warm-up hold (1 – 2 h) → outlet-P step to host
     pressure (express as another `NodeSpec` change between two
     cases in the chain). Use a third wave to validate the
     handover step's margin.
   - If no flare case passes — the line cannot be restarted from
     this cooled state without either MEG injection (curve
     change, upstream of the recipe) or a longer warming step
     (e.g. external heating). Stop and escalate to the user;
     do not invent mitigations.

### Wave budget

Default cap **4 waves**, cumulative cap **30 cases** (per
[rules-hard](rules-hard.instructions.md) the hard ceiling is
50). The cap is negotiated with the user up front in Step 2 (same
mechanism as Recipe F). Each individual wave still respects the
**> 10 cases hard gate** — restart waves are typically 3 – 5 cases
so this rarely binds.

### Per-wave gate (recipe-K specific)

After every wave, post a **handoff block** (canonical format in
[workflow-bootstrap → Handoff block](workflow-bootstrap.instructions.md))
with the candidate vs `min_margin_C` table in the *Did* slot, plus
the proposed shape of the next wave (or the final recommendation
if stopping). Minimum domain questions:

1. *Is the candidate that gave the best margin operationally
   feasible? (e.g. is a 4-hour low-rate hold acceptable
   production-time downside, or do we need to bracket
   shorter holds even if margin is tighter?)*
2. *Should the next wave widen the bracket on a different knob
   (e.g. the low-rate hold value rather than ramp duration), or
   refine the current one?*
3. *If switching to flare backpressure: does the operator have a
   flare line available for this restart scenario, or are we at
   an early "stop" because host restart is the only option and
   it failed?*
4. *Any of the realism flags below (slug arrival at the warming
   front, inventory imbalance, choke chugging, JT cooling at
   host crossover) a real concern at the candidate, or expected
   for this regime?*

**Wait for user OK before launching the next wave or finalising
the recommendation**, unless the *Per-wave (F/G/H/J/K)* gate was
set to `auto` in the Step 2 plan. On `auto`, post the handoff
block and proceed per the decision-branch rule above.

## Realism checks specific to restart

Beyond the standard Tier 1 – 3 checks per case:

- **Margin check (Tier 0)** — `min_margin_C ≥ 0 °C` over the
  **entire** run (not just steady state). The active warming
  front is the danger zone — the steady end-state can be safe
  while a transient mid-line P-T excursion crosses into
  hydrate-stable territory. Negative anywhere in the trace = fail.
- **Pressure-build tracking** — inlet PT should rise monotonically
  as `mflow` ramps. Non-monotonic ⇒ choking / slug interaction
  with the warming front; flag and recommend either a slower ramp
  or a multi-step ramp.
- **Slug arrival at the warming front** — HOL at outlet should
  rise smoothly during the ramp. Spikes > 0.4 over a 60 s window
  ⇒ terrain slug sweep-out as the line warms (cold liquid
  inventory being pushed by the warmer arriving fluid). Flag in
  the report; not a fail unless the slug coincides with a margin
  excursion.
- **JT cooling at host crossover** (only on the
  flare-then-handover branch) — TM at the outlet section during
  the outlet-P step from flare to host must not dip below
  ambient. Same rule as Recipe H. A dip indicates JT cooling on
  the choke / valve internals as the differential reverses.
- **Mass-balance over the warming window** — `(initial liquid
  inventory_m3) − (final liquid inventory_m3) + ∫ outlet liquid
  flow during ramp` should close within 5 %.
- **Restart-from-bad-cooldown sanity** — if the seed `.rsw` came
  from a cooldown chain that violated the host-isolation realism
  check (Tier 0 in
  [Recipe G](recipe-g-seek-steady.instructions.md)), every
  downstream restart calculation is wrong. Flag at Step 0 and
  refuse to proceed until the cooldown chain is re-run with the
  outlet ESDV.

## Output requests per case

- Trends: PT and TM at inlet, outlet, and ≥ 2 mid-line stations
  (need them to draw the warming-front P-T path); HOL at outlet
  (slug-arrival detection); PT and TM also as scalars at inlet
  and outlet.
- Profiles: PT, TM, HOL — populated densely from
  `profile_snapshots_s`.
- `TransientKpiRequest`s for documentation:
  - First PT crossing of `P_hyd(T_ambient)` at the cold spot —
    the post-restart hydrate boundary (the design hydrate-margin
    KPI is automatic from `result.hydrate.min_margin_C`).
  - Time to reach `mflow_design` — derivable from the schedule
    but useful in `result.json` for cross-case comparison.

## Deliverables

1. **P-T path map** — cold-spot section state plotted over the
   hydrate curve, one path per restart candidate, markers at
   t = {0 (cooled state), hold-end, mid-ramp, ramp-end, +30 min
   stable, end}. The canonical visual proof.
2. **Margin map heatmap** (time × distance, `margin_C`
   colour-coded) per candidate. The breach contour at margin = 0
   should be **absent** on the recommended candidate.
3. **Inlet-pressure-and-rate twin plot** vs time (P_inlet on
   left, mass-flow on right) — shows the line pressurising as
   the ramp progresses; non-monotonic P_inlet is the early
   warning of choking / slug interaction.
4. **Backpressure recommendation** with one-line operational
   note (e.g. *"Restart against host at 90 bara is feasible
   with a 30-min low-rate hold at 8 kg/s followed by a 90-min
   linear ramp to 65 kg/s; expected min margin +4.6 °C at
   t = 22 min, cold spot at 4870 m. Flare restart is a
   fall-back if the turn-down floor drops below 5 kg/s."*).

## Composition

Recipe K is rarely a standalone scope — it is the **last stage**
of a chain that started with cooldown / blowdown:

- Hydrate-driven blowdown follow-up (most common):
  `[Recipe G seek-steady] → cooldown → [Recipe H blowdown] →
  [Recipe K restart]`.
- Extended cold restart after operational shut-in:
  `[Recipe G seek-steady] → extended-cooldown → [Recipe K
  restart]`.

For very short studies the seek-steady prelude can be skipped
when the steady solver gives a smooth handoff (same caveat as
Recipe G's own *when to skip* note).

When the recommendation is a flare-then-handover-to-host
procedure, K **authors the chain itself** (`[restart @ flare] →
[warm-up hold @ flare] → [restart @ host via NodeSpec change]`).
The per-wave handoff block surfaces the proposed chain shape
before it runs, so a separate gate per leg is not needed.

## Refusal patterns specific to K

Decline and ask for clarification when:

- No cooled `.rsw` is supplied **and** no chain prefix is run
  that would produce one — refuse with *"run Recipe G or H first,
  or supply a cooled `.rsw` with declared (P, T, inventory)"*.
- The seed `.rsw` came from a cooldown chain that violated the
  Recipe G host-isolation Tier 0 check (flat trunk pressure
  pinned at host pressure post-shut-in). Re-run the cooldown
  with the outlet ESDV before any restart wave.
- The network has > 1 MASSFLOW source **and** the user wants an
  *untargeted* schedule (no `TransientStep.source` per ramp step).
  Every K case is a non-zero rate ramp by construction; an
  untargeted schedule would broadcast the ramp to every source
  uniformly. The supported answer is per-source addressing
  (`source="<name>"` on each ramp step) — see the *Per-source
  addressing on multi-source networks* paragraph below and the
  `TransientSpec` multi-source section in
  [fa-tool-reference](fa-tool-reference.instructions.md).
  Refuse the *untargeted* form at Step 0; per-source-addressed
  schedules are first-class.
- No `HydrateCurve` is supplied **and** the heuristics-pack
  default is judged inappropriate for the fluid (heavy crude
  with measured WAT > default's hydrate T at line P, etc.).
- The user requests closed-loop / controller-driven ramp control
  on the choke during restart. v1 only supports pre-scheduled
  ramps; closed-loop needs the OLGA `CONTROLLER` block which is
  not in the case builder. Out of scope (same as Recipe H).
- The user asks K to *also* size MEG dosing. MEG is captured
  upstream by the supplied `HydrateCurve` choice (a different
  curve = a different MEG assumption); sizing the MEG injection
  itself is out of scope.
