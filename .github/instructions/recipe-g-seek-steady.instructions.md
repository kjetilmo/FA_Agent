---
description: Recipe G — Iterative steady-state seeding (transient relaxation). Use when a subsequent transient study needs a true steady-state initial condition. Includes mandatory cooldown / shut-in case construction (outlet ESDV).
applyTo: 'runs/**'
---

# Recipe G — Iterative steady-state seeding (transient relaxation)

**Use when** a subsequent transient study (cooldown, blowdown, ramp,
restart) needs a *true* steady-state initial condition. The OLGA
steady-state preprocessor often converges to a slightly different
equilibrium than the transient solver — starting a cooldown from
that mismatched state pollutes the early seconds with a spurious
transient as the line settles, and can shift a reported cooldown
time by minutes. This recipe drives the line to transient steady
state by relaxation, then hands the converged `.rsw` to the next
study.

**Use it whenever** the downstream study's KPIs depend on the early
transient (cooldown-time-to-hydrate, depressurisation timing,
slug-arrival timing on a rate change). Skip it for downstream
studies that only care about long-time asymptotic behaviour.

## Inputs

- A `CaseSpec` with the steady operating point (`pipes`, `fluid_path`,
  `boundary`) at which steady state is sought.
- Output requests: at minimum `trends` for `PT` and `TM` at `outlet`
  (these drive the convergence test). Add `HOL` at `outlet` for
  multiphase lines. **Add a `LIQC` trend per branch** on lines longer
  than ~5 km and on any cooldown / restart precursor — outlet
  PT/TM/HOL can read flat for hours while bulk inventory is still
  drifting on long buried lines (see
  [fa-tool-reference → Branch-scalar trends](fa-tool-reference.instructions.md)).
  Location is a syntactic anchor only (LIQC is summed across the
  whole branch); a single `"BRANCH-<name>:PIPE-1"` per branch is
  enough.

## Procedure (chain of constant-boundary transients)

1. **Build a relaxation `ChainSpec`** with the same `boundary` for
   every case (no schedule changes). Each case is a transient run
   with a single `TransientStep(time_s=0)` carrying the steady
   boundary values — i.e. the schedule does nothing, the run just
  integrates forward. Set `restart_snapshots` explicitly on every
  relaxation segment to include the segment end time; do not rely on
  the hourly default when the downstream case will consume the `.rsw`.
2. **Segment durations**: start at `t_seg = 1800 s` (30 min). On
   each non-converged segment, double the duration up to a cap of
   `7200 s` (2 h). Total relaxation time cap: `8 h` (≈ 4 segments
   max). Document the cap in the report; if hit, flag the line as
   "did not relax" and stop — do not invent the result.
3. **Run the chain** with `fabot run-chain`. The chain runner
   auto-wires `restart_from` between segments so each segment picks
   up where the previous left off.
   - **Numerics tip**: set `numerics.dt_start_s = 1.0` on every
     relaxation case. They restart from a near-equilibrium state, so
     the default 0.01 s wastes the first ~50 OLGA steps re-warming
     up. Leave `max_dt_s` and `min_dt_s` at defaults — the long
     relaxation horizons are friendly to the 5.0 s / `end/200`
     auto-MAXDT.
4. **Convergence check after each segment** (trend-tail flatness):
   - Pull the per-case trend CSVs (`trend_p_out.csv`, `trend_t_out.csv`)
     using `fabot read-array` on each `CaseResult.trends[...]`
     ArrayRef.
   - Take the **last 10 %** of samples by row count (minimum 20
     samples; if fewer, the segment is too short — extend it).
   - For PT: compute `(max - min) / mean` over the tail. **Pass** if
     ≤ **0.5 %** (≈ 5 mbar at 100 bar absolute).
   - For TM: compute `max - min` over the tail. **Pass** if
     ≤ **0.1 °C** absolute.
   - For HOL (multiphase only): pass if `max - min ≤ 0.01`
     absolute.
   - For LIQC (when requested): compute `(max - min) / mean` over
     the same tail window, **per branch**. Pass if ≤ **1 %** for
     downstream work; tighten to **0.1 %** when a downstream KPI
     depends on initial inventory closure (mass-balance checks in
     Recipes H / K).
   - **Converged** when *all* requested tail metrics pass on the
     same segment. If only some pass, run another segment.
5. **Hand-off**: the converged `CaseResult.restart_file` from the
   final segment is the seed for the next study. Set it as
   `restart_from` on the next `CaseSpec` and inherit
   `start_time_s = end_time_s_absolute` of the converged segment
   (or, more commonly, **reset to 0** if the downstream study wants
  its own time origin — say so explicitly in the report). Verify the
  result/lineage restart sidecars before using the seed; a
  `restart continuity` failure means the chain must stop and diagnose.

### Per-segment gate (recipe-G specific)

After **each segment's** convergence check (step 4 above), post a
**handoff block** (see
[workflow-bootstrap → Handoff block](workflow-bootstrap.instructions.md))
with the tail-spread table in the *Did* slot. Minimum domain
questions:

1. *Is the residual drift (PT tail %, TM tail °C, inventory %)
   small enough to call this "true" steady state for the
   downstream transient, given how time-sensitive that study's
   KPIs are?*
2. *If we're not converged: relax further (next segment), accept
   and proceed (label as "approximate steady"), or change the
   operating point because the line is genuinely oscillating?*
3. *Any tail metric trending non-monotonically segment-on-segment
   that warrants stopping and diagnosing instead of extending?*

**Wait for user OK before extending another segment, accepting
the current state, or handing the `.rsw` to the downstream
study**, unless the *Per-wave (F/G/H/J/K)* gate was set to `auto`
in the Step 2 plan. On `auto`, post the handoff block and proceed
per the convergence rule.

## Realism / sanity checks

- The first segment's KPIs should be close to (but not identical
  to) the steady solver's result. A *large* first-segment drift
  (> 5 % on arrival P, > 2 °C on arrival T) is the diagnostic that
  motivated this recipe in the first place — flag it; downstream
  cooldown/ramp studies that skipped the seek-steady step would
  have inherited a bad state.
- Tail metrics should **decrease monotonically** segment-on-segment.
  A non-monotonic trend means the line is oscillating (slug cycling,
  control-loop interaction). Flag and stop — pick a different
  operating point or report the slug period.
- The total liquid inventory (`liquid_inventory_m3` KPI, plus the
  per-branch `LIQC` trend tail when requested) should also
  stabilise. If PT/TM tails pass but inventory still drifts >
  2 % per segment, run one more segment regardless.

## Outputs to report

- A small table per converged segment: `case_index`, `t_seg`, tail
  PT spread (%), tail TM spread (°C), inventory drift vs previous,
  pass/fail.
- Path to the converged `.rsw` (this is the deliverable for the
  downstream study).
- A one-sentence note on the gap between the OLGA steady-solver
  result (run case 0) and the relaxed transient steady state.

## Cost guard

Each relaxation segment is one transient OLGA run. Cap the chain at
4 segments by default. Confirmation thresholds (≥ 5 cases / wave)
do not apply because the recipe is single-chain, sequential, and
budget-bounded by construction.

## Composition

Recipe G is rarely a study in itself — it is a **prelude** to
another transient study. Typical chain shapes:

- Cooldown study: `[seek_steady (G) ...] → cooldown_case`
- Blowdown study: `[seek_steady (G) ...] → blowdown_case`
  (continues into [Recipe H](recipe-h-blowdown.instructions.md)).
- Ramp-up after maintenance: `[seek_steady (G) at low rate ...] →
  ramp_case (low → design)`

When chaining G's output into a downstream `CaseSpec`, do **not**
re-relax — the converged `.rsw` is already at steady state. Just
set `restart_from` and write the schedule from `time_s=0`.

## Downstream cooldown / shut-in case requirements (load-bearing)

A cooldown case is **not** complete with only a mass-flow step to
zero. The well shut-in stops sources, but on any topology where the
arrival is a `pressure` node (the typical case — host separator,
flowline outlet to a fixed-pressure boundary), that node continues
to backfeed the line indefinitely. The line equilibrates to
host pressure plus hydrostatics within minutes and stays there for
the rest of the cooldown — fictitious and badly anti-conservative
for hydrate / blowdown studies, because real shut-in inventory
loses pressure as it cools (gas-compressibility-driven).

Mandatory construction for every cooldown / shut-in case:

1. **Outlet ESDV** — add a `ValveSpec` at `outlet` with schedule
   `[(0 s, 1.0), (t_shut_in_s, 0.0)]`, where `t_shut_in_s` matches
   the source-side shut-in step (typically 60 s). `stroke_time_s`
   defaults to 1.0 s; raise to a representative ESDV stroke
   (10 – 30 s) when reporting against a real piece of hardware.
   This isolates the cooled inventory from the host the moment
   flow stops.
2. **Source-side shut-in** — the existing `inlet_mass_flow_kg_s = 0`
   step at `t_shut_in_s` stays. Belt-and-braces: stops the wells,
   the ESDV stops the host backfeed.
3. **Wellhead ESDVs** are usually unnecessary for the cooldown
   physics (the mass-flow step is functionally equivalent), but
   add them when a study explicitly cares about wellhead stroke
   dynamics or trapped gas between wellhead and choke.

Numerics implication: with the outlet valve closing on a 1 – 30 s
stroke, set `numerics.max_dt_s = stroke_time_s / 5` for the
cooldown case (reuse the
[Recipe H](recipe-h-blowdown.instructions.md) rule). Default 30 s
MAXDT will skip across the closure.

Set cooldown `restart_snapshots` at the operational decision times: at
minimum `t_shut_in_s`, every hydrate / cold-spot decision time you may
hand to Recipe H or K, and `end_time_s`. For long horizons, include any
planned no-touch review times (e.g. 2 h, 4 h, 8 h, 12 h) explicitly so a
restart / blowdown follow-up consumes a known physical state rather than
the nearest hourly default.

### Host-isolation realism check (Tier 0, mandatory on every cooldown / shut-in case)

Within the first **30 minutes** after `t_shut_in_s`, the trunk
mid-line pressure must drift **away** from the host node pressure
by at least:

| Service | Minimum drift in 30 min |
|---|---|
| Gas / gas-condensate | 5 bar |
| Multiphase oil-dominated | 2 bar |
| Single-phase liquid | 0.5 bar (hydrostatic re-equilibration only) |

A flat trunk-pressure trace stuck at host pressure is the unambiguous
signature of a missing outlet ESDV — flag and **stop**, do not
publish hydrate or blowdown verdicts off the affected case. The
fix is the construction rule above; re-run the chain.

This check supersedes the bare "cooldown ran to completion" pass.
It is the cheapest and loudest diagnostic for the most common
modelling defect on cooldown studies.
