---
description: Recipe H — Controlled blowdown to flare (hydrate-driven). Use when a cooldown shows the line crosses the hydrate envelope before MEG/restart can respond. Output is a recommended trigger time and stroke time.
applyTo: 'runs/**'
---

# Recipe H — Controlled blowdown to flare (hydrate-driven)

**Use when** a cooldown study has shown the line crosses the hydrate
envelope before any conventional MEG / restart response can be
mounted, and the protection plan is to **depressurise the line to
flare** before that crossing happens. The output of this recipe
is a recommended trigger time (and stroke time) for the blowdown
valve, plus a P-T path map proving the line clears the
hydrate curve with margin.

## Pre-requisites

1. A completed cooldown study
   ([Recipe G](recipe-g-seek-steady.instructions.md) chain, or
   standalone shut-in transient like `runs/cooldown-shortlist/`)
   on the selected design.
2. A `HydrateCurve` for the fluid. Use a measured curve when
   available; otherwise use `fabot.tools.hydrate_evaluator.DEFAULT_NO_MEG_CURVE`
   from [fa-heuristics](fa-heuristics.instructions.md)
   and **flag it loudly in the report** as a placeholder.
3. From the cooldown's hydrate-margin post-processing
   (`CaseResult.hydrate`): the cold-spot `time_to_first_breach_s`
   — call it `t_breach`. This is the deadline; the blowdown must
   complete before it.

## Templates

- Chain builder: copy
  [scripts/build_chains_blowdown_template.py](../../scripts/build_chains_blowdown_template.py)
  into the scope dir as `build_chains.py`. It writes one 4-case
  chain (seed → relax → cool → blow) per (ID, trigger) pair and
  uses `LeakSpec` as the preferred flare-blowdown idiom.
- Plots: copy
  [scripts/plot_blowdown_bracket_template.py](../../scripts/plot_blowdown_bracket_template.py)
  into the scope dir as `plot.py`. Reads `stitched_*.csv` from
  every chain dir directly — no per-case-walk workaround.

## Case structure (single transient case per blowdown trigger time)

The line is the same as the cooldown case (which **must** include
the outlet ESDV per
[Recipe G](recipe-g-seek-steady.instructions.md)'s "Downstream
cooldown / shut-in case requirements"), plus the blowdown machinery
on top. Preferred construction:

- Keep the host-isolation `ValveSpec` closed; do not re-open the host
  outlet as the depressurisation path.
- Keep the outlet `NodeSpec.pressure_pa` at the isolated line pressure
  for this blowdown case. The host pressure node is not the flare.
- Add one `LeakSpec` at the flare tap (v1 endpoint support: usually
  `location="outlet"`) with `backpressure_pa=p_flare`, an
  orifice-equivalent `diameter_m`, and schedule
  `[(0 s, 0.0), (stroke_time_s, 1.0)]` at the local blowdown-case time.
- `transient.schedule` keeps source mass flow at zero throughout the
  blowdown case.

Screening fallback: on simple single-branch cases where flare-rate /
orifice geometry is not part of the question, a staged outlet-pressure
case (`NodeSpec.pressure_pa = p_flare` at blowdown start) may be used,
but label it as a pressure-boundary screening approximation, not a
design-grade flare model.
- `end_time_s = t_blowdown_s + 7200` (2 h post-blowdown for
  re-equilibration).
- `hydrate_curve`: set to the curve from the pre-requisites — this
  enables the hydrate-margin KPIs in the result automatically.
- `profile_snapshots_s`: dense around the blowdown window. In the
  recommended `run-chain` shape, the cooldown case ends at the chosen
  trigger time and the blowdown case has its own local time origin, so
  use `[0, 30, 300, 1800, end_time_s]` (plus any case-specific choke /
  stroke markers). In a standalone all-in-one transient, include
  `[0, 60, t_blowdown-600, t_blowdown-60, t_blowdown,
  t_blowdown+30, t_blowdown+300, t_blowdown+1800, end_time_s]`.
- `restart_snapshots`: explicitly include the same decision times that
  a restart or continuation may consume: blowdown-start, blowdown+5 min,
  blowdown+30 min, end. Do not rely on the hourly default for Recipe K
  handoff states.
- **Numerics overrides** (mandatory for this recipe):
  - `numerics.max_dt_s = stroke_time_s / 5` so the valve closing
    curve is captured. For the default `stroke_time_s = 30 s` that
    means `max_dt_s = 6 s` — but during the active blowdown window
    pin tighter (`max_dt_s = 0.5 s`) because JT cooling and
    choked flow have characteristic times under 1 s.
  - On the cold-spot pipe(s) only, set `section_length_m = 25 m` so
    the breach contour location resolves cleanly. 100 m sections
    smear the breach by a half-section width — enough to shift the
    recommended trigger by minutes. Do **not** refine the whole
    line; refine only the pipe(s) carrying the cold spot.
  - State both overrides in the report alongside the
    `min_margin_C` table.

## Trigger-time selection (the design knob — small bracket)

Run a 3-case wave at trigger times `t_blowdown ∈ {0.5, 0.7, 0.9} ·
t_breach`. Within the 10-case wave threshold; no extra approval
needed.

For each case, read `result.hydrate.min_margin_C`:

- `min_margin_C ≥ +3 °C`: pass — operationally comfortable.
- `0 °C ≤ min_margin_C < +3 °C`: conditional — recommend earlier
  trigger. Add one refinement case at `0.85 · t_breach`.
- `min_margin_C < 0 °C`: fail — the trigger is too late. Add one
  refinement case at `0.4 · t_breach`.

The recommended trigger is the *latest* trigger time that still
gives `min_margin_C ≥ +3 °C`, rounded **down** to the nearest 15
minutes. Operational practice favours the latest safe trigger
because earlier blowdown wastes pressure (re-pressurisation is
costly and slow).

### Per-wave gate (recipe-H specific)

After the initial 3-case bracket completes (and again after any
refinement case), post a **handoff block** (see
[workflow-bootstrap → Handoff block](workflow-bootstrap.instructions.md))
with the trigger-time vs `min_margin_C` table in the *Did* slot.
Minimum domain questions:

1. *Is the bracket converging on a defensible trigger time, or
   do we need a finer sweep around `<best>` before recommending?*
2. *Is the +3 °C margin floor right for this asset, or does
   operations want wider margin (e.g. +5 °C) given uncertainty
   in the supplied / placeholder hydrate curve?*
3. *Any of the realism flags (JT cooling, liquid carry-over,
   stroke-time sensitivity) a real concern at the candidate
   trigger, or expected for this regime?*

**Wait for user OK before adding refinement cases or finalising
the trigger recommendation**, unless the *Per-wave (F/G/H/J/K)*
gate was set to `auto` in the Step 2 plan. On `auto`, post the
handoff block and proceed per the bracket-refinement rule above.

## Realism checks specific to blowdown

Beyond the standard Tier 1–3 checks per case:

- **Margin check (Tier 0)**: `min_margin_C ≥ 0 °C` everywhere,
  every time. The whole point of the recipe. A negative result
  on the candidate trigger is the binding failure mode.
- **Depressurisation tracking**: with `LeakSpec`, trunk pressure at the
  flare tap should fall smoothly toward the flare back-pressure and the
  inferred withdrawal rate should peak during the opening stroke. With
  the staged-pressure fallback, `p_out_t` should track the pressure
  schedule within 5 %. Larger drift indicates a choking solver state —
  flag.
- **JT cooling**: TM at the outlet section during the blowdown
  step should drop below the steady-cooldown trajectory (gas
  expansion cooling). Flag if it dips below ambient (typically
  4 °C subsea) — could indicate ice on the choke / valve internals.
- **Liquid carry-over**: HOL at the outlet section averaged over
  the first 60 s of the blowdown. > 0.3 ⇒ the flare KO drum is
  undersized and the blowdown is too aggressive — recommend a
  slower stroke or a multi-step pressure schedule.
- **Mass balance**: `(initial liquid inventory_m3) − (final
  liquid inventory_m3) + ∫ outlet liquid flow during blowdown`.
  Closure within 5 %; larger gap means the integration window
  missed the carry-over peak.
- **Stroke-time sensitivity**: re-run the recommended trigger with
  stroke time scaled by ±50 %. `min_margin_C` should change
  smoothly. Non-monotonic ⇒ chugging at the choke; recommend a
  controller study (out of scope for v1, mention in residual
  risks).

## Output requests per case

- Trends: PT and TM at every monitored station (inlet + ~3
  intermediate + outlet); HOL at outlet; PT and TM also as
  scalars at inlet and outlet.
- Profiles: PT, TM, HOL — populated densely from the
  `profile_snapshots_s`.
- `TransientKpiRequest`s for documentation (not the binding
  metric): TM crossings of `T_hyd(P_flare)` at the cold spot —
  this is the post-blowdown hydrate boundary.

## Deliverables

1. **P-T path map** — cold-spot section state plotted
   over the hydrate curve, one path per trigger candidate,
   markers at t = {0, shut-in, blowdown-start, blowdown+5 min,
   end}. The canonical visual proof.
2. **Margin map heatmap** (time × distance, `margin_C` colour-coded)
   per candidate. Breach contour at margin = 0 should be **absent**
   on the recommended trigger.
3. **Pressure-and-margin twin plot** at the cold spot vs time
   (P on left axis, margin on right) — shows the margin recovering
   as P drops.
4. **Trigger-time recommendation** with one-line operational note
   (e.g. *"Trigger blowdown at t = 7 h after shut-in; valve full
   stroke 30 s; expected min margin +4.2 °C at t = 7.6 h, cold spot
   at 4870 m"*).

## Composition

Recipe H is typically the **third stage** of a chain:
`[Recipe G seek-steady] → [cooldown_case] → [blowdown_case]`.
For very short studies, the seek-steady prelude can be skipped if
the standalone steady solver gives a smooth handoff (see Recipe
G's own caveat on when to skip).

A natural successor is **restart-after-blowdown** — a depressurised
line re-warmed by hot fluid arriving. That is a separate recipe
(not yet specified) and is NOT in scope for H. List it as a
residual risk if the operator response plan requires restart from
the blown-down state.

## Refusal pattern specific to H

Decline and ask for clarification if:

- No `HydrateCurve` is supplied **and** the heuristics-pack default
  is judged inappropriate for the fluid (e.g. heavy crude with a
  measured WAT > the default's hydrate T at line P).
- `t_breach` from the cooldown is `null` (no breach within the
  cooldown horizon). The line is already hydrate-safe at line
  pressure — blowdown is unnecessary, recommend re-running the
  cooldown to a longer horizon if the no-touch margin is in
  question.
- The user requests closed-loop / controller-driven blowdown
  triggers. v1 only supports pre-scheduled triggers; closed-loop
  needs the OLGA `CONTROLLER` block which is not in the case
  builder. Out of scope.
- The user requests a separate flare-network branch (parallel
  topology). Out of scope; the single-FLOWPATH model with
  time-varying outlet P captures the relevant blowdown physics.
