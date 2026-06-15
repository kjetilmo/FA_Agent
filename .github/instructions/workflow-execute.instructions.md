---
description: FA Expert workflow — execution phase. Step 3 build CaseSpec, Step 4 dashboard pre-flight, Step 5 run-case (single + wave + pilot-then-wave + streaming), Step 6 estimator, Step 7 realism, Step 8 stability. Includes realism check protocol and study-design pitfalls.
applyTo: 'runs/**'
---

# Workflow — execute + evaluate (Steps 3–8)

Execution and per-case evaluation phase of the FA Expert study loop.
Comes after [workflow-bootstrap](workflow-bootstrap.instructions.md);
followed by [workflow-report](workflow-report.instructions.md).
Hard rules apply throughout — see
[rules-hard](rules-hard.instructions.md).

## Step 3 — Build `CaseSpec`(s)

Validate against [fa-tool-reference](fa-tool-reference.instructions.md)
before invoking the CLI. Use absolute `fluid_path`. Write each case
to `runs/<project>/<scope>/<case-name>/case.json` so the CLI can
read it and the file persists as part of the audit trail. A starter
template lives at
[scripts/case_template.json](../../scripts/case_template.json).

The two non-negotiable schema rules
(`TrendRequest` ≥ 1, `t_in/t_out/p_in/p_out` scalars) are in
[rules-hard](rules-hard.instructions.md).

## Step 4 — Pre-flight: spectator dashboard

Dashboard lifecycle is user-managed. The user starts / restarts the
local dashboard outside the agent workflow, so the agent must not run
`restart-dashboard.ps1`, `fabot.dashboard`, or any equivalent
dashboard start command unless the user explicitly asks for it in that
turn.

Before launching the first OLGA case of the session, optionally probe
`http://127.0.0.1:8765/` with a 2 s timeout so the user can watch
progress:

```powershell
try { (Invoke-WebRequest -Uri 'http://127.0.0.1:8765/' -UseBasicParsing -TimeoutSec 2).StatusCode } catch { 'down' }
```

If the response is `down` (or any non-200), tell the user the
dashboard is not reachable and continue — the dashboard is
observability, not a gate. Do not start or restart it yourself. Skip
the probe entirely on later runs in the same session (one check per
session is enough).

## Step 5 — Run `fabot run-case`

Two patterns are allowed; pick by wave size.

**Single case** (the design point, a perturbation, a one-off):
invoke `fabot run-case` directly with
`--workdir runs/<project>/<scope>/<case-name>/`. Then verify with
`Test-Path runs/<project>/<scope>/<case-name>/result.json` and
inspect `status`, `physical_validity.verdict`, and
`numerics_health.verdict` before proceeding.

License checkout misses do **not** count as immediate case failures. The
live OPI adapter detects OLGA / FLEX license-unavailable messages and
retries the same local invocation every 30 s, up to 30 attempts. While
this happens the case is still running/queued; do not relaunch the
command.

**Wave of 2+ cases** (sweeps, brackets, perturbation pairs, Recipe E
grids, Recipe F waves): use the **library** wave runners. Three
options, picked by case shape:

- `fabot run-profile` — for production-profile sweeps (Recipe I).
- `fabot run-chain` — for restart-stitched sequences (Recipe G /
  H / K). Inherently sequential.
- `fabot run-wave wave.json --workdir runs/<project>/<scope>/<wave>/`
  — for an explicit list of `CaseSpec`s (recipes A / B / D / E /
  F / J pilot fans, realism brackets, sensitivity points). Build
  the `WaveSpec` JSON (a `{"name": "...", "cases": [{"name":
  "...", "case": {...full CaseSpec...}}, ...]}` document) once,
  then launch the CLI in async mode. Same handler exists as the
  `run_wave` MCP tool.

All three write `wave.manifest.json` (with `project` / `scope`
populated when the workdir sits in the canonical
`runs/<project>/<scope>/<wave>/` layout) and per-case
`lineage.json` automatically — no agent-side bookkeeping required.
Poll progress with `fabot wave-status` / `fabot wave-wait`; never
re-launch a wave command to "check" an in-flight wave.

**Hand-written wave wrappers are forbidden.** Do not shell
`python -m fabot.cli run-case` from a `run_wave.py` / `build_cases.py`
helper to iterate over a case list — this bypasses the wave manifest
and lineage sidecars, and the dashboard tree will classify every
case as "Unanchored". Refusal trigger; see
[rules-hard](rules-hard.instructions.md). If `build_cases.py` is
useful as a *case-materialisation* helper (turning sweep parameters
into JSON files), keep that role — but the *launch* step must end
in one of the three library calls above.

**Async-launch and re-launch rules are in
[rules-hard](rules-hard.instructions.md).** This section adds the
recovery procedure: if SIGINT killed an in-flight wave, clean the
half-finished workdir of the case that was interrupted (keep
`case.json` and `run.log`, delete OLGA artefacts), then re-launch
from that case forward.

### Pilot-then-wave (default gate, applies to waves ≥ 3 cases)

Before launching the full wave, run **one** representative case
("the pilot") and validate it. The pilot is the median /
nominal / design-point case in the planned set. Once the pilot is
done:

1. Call `fabot check-numerics runs/<project>/<scope>/<pilot>/`
   (or the `check_numerics` MCP tool) and inspect the verdict.
   `ok` → eligible to expand. `warn` → quote the reasons in the
   handoff block and ask the user whether to continue or revise
   numerics. `fail` → revise `IntegrationSpec`, geometry, or
   `end_time`, then re-pilot. Do **not** expand a wave on top of
   a `fail` pilot.
2. Read the pilot's `result.json` KPIs and compare against the
   realism heuristics — Step 7.
3. Post a **handoff block** (see
   [workflow-bootstrap → Handoff block](workflow-bootstrap.instructions.md)).
   Minimum domain questions for this gate:
   - *Do the pilot KPIs match what you expected for this
     operating point? Anything surprising worth chasing before we
     commit the wave?*
   - *Is the convergence / timestep behaviour acceptable for the
     remaining wave cases (same numerics will apply)?*
   - *Is the planned sweep range still right given how the pilot
     behaved, or should we widen / narrow / re-anchor?*
4. **Wait for user OK before expanding the wave**, unless the
   *Step 5 post-pilot* gate was set to `auto` in the Step 2 plan.
   On `auto`, post the handoff block and proceed.

**Skip-pilot exception** (separate from `auto`): the agent may
skip the explicit pilot when the wave shares geometry, fluid,
and numerics with a recently validated reference case in the
same project. Note the override in the report with one line, e.g.
*"Skipped pilot — same geometry and fluid as
`gas-in-the-north/blowdown/`, validated 2026-05-09 with numerics
verdict `ok`."* Even on skip, post the *Did + Domain question(s)*
handoff block so the user can object.

The pilot run is **always sync** (single case). The expansion
wave that follows uses the async + polling pattern.

### Streaming the wave (`wave-status` polling pattern)

`fabot run-profile` and `fabot run-chain` write a
`wave.manifest.json` at the workdir root **before any case starts**,
listing every planned case. Once the wave is launched async, poll
with `fabot wave-status <workdir>` (or the `wave_status` MCP tool)
to surface per-case results to the user as they land:

```text
launch wave async
loop:
    s = wave-status <workdir>
    for each case in s.done that I haven't analysed yet:
        check-numerics <case_dir>
        read result.json (KPIs, profiles, hydrate, physical_validity, ...)
        post a per-case mini-summary to chat (KPIs + physical/numerics realism flags)
    if s.all_done: break
    otherwise: call wave-wait <workdir> --until next-case,
        OR pick the next interleave-checklist item,
        OR end turn with explicit "Idle until OLGA notifies" line
```

This is the streaming idiom: the user sees results immediately as
each case completes and can **interrupt the wave** if a case
shows a problem (the per-case summary is the chance to do so).
The wave-level handoff block (with full *Did / Check / Domain
questions / Assuming next*) lands when `s.all_done` is true.
`wave-status` is read-only and never re-launches OLGA — it is
safe to call repeatedly.

When polling an async wave, inspect side files instead of re-running
the wave command:

```powershell
& 'C:\ProgramData\Anaconda3\python.exe' -m fabot.cli wave-status runs/<project>/<scope>/
Get-Content runs/<project>/<scope>/wave.log -Tail 20
Get-Process opi,python -ErrorAction SilentlyContinue
```

A quiet OLGA run (no `opi.exe` visible *and* no new `result.json`
for > 60 s) is the failure signal — read the latest `run.log` for
the traceback before relaunching.

### Never end the turn idle while a wave runs

After launching `mode=async`, the agent **MUST NOT** end its turn
with only "I've launched it, will check later". The terminal
completion notification on the wave script is the wake signal —
when it fires, re-enter the streaming loop immediately rather
than waiting for a user prompt. Until then, pick one of:

1. **`wave-wait`** (preferred when there's no useful interleave
   work). Long-polls the manifest and returns as soon as any case
   finishes (`--until next-case`, default) or every case is
   terminal (`--until all-done`). Default timeout 90 s — short
   enough that the call returns inside one tool-call budget; the
   agent re-invokes if the wave is still running, each invocation
   carrying back a fresh per-case event to summarise.
2. **Interleave checklist** — substantive work that pays off the
   moment the wave returns:
   - Draft the scope report scaffold up to *Results* (sections
     1\u20134 of the template).
   - Prepare the *next* wave's `case.json` files (Recipe F/G/H/J/K)
     so the bracket can fire the moment the current wave returns.
   - Draft plot scripts (`plot_*.py`) parameterised on workdir,
     ready to run once `result.json` lands.
   - Sanity-check the pilot's `result.json` against expectations
     (Recipe E/F/I).
   - Re-read the basis to confirm assumed envelope vs. observed
     pilot KPIs.
3. **Explicit idle**. If neither applies (no useful interleave
   work AND `wave-wait` is unavailable), end the turn with a
   handoff block whose *Did* line ends in *"Idle until OLGA
   notifies; nothing useful to do meanwhile"* so the user can see
   why you parked.

This is a hard rule \u2014 see
[rules-hard \u2192 OLGA wave orchestration](rules-hard.instructions.md).

### Per-wave relevance housekeeping

After a wave has been evaluated and the user accepts the next
engineering direction, review whether any earlier wave in the current
scope is now superseded, invalidated, or merely archived. Relevance
applies to **both** results and reports: the dashboard hides hidden
states from `/results`, `/reports`, and the tree by default, while
direct links remain accessible for audit.

Use the CLI, not hand edits, to write curation sidecars:

```powershell
& 'C:\ProgramData\Anaconda3\python.exe' -m fabot.cli relevance-set --key <project>/<scope>/<old-wave> --state superseded --superseded-by <project>/<scope>/<new-wave> --reason "<why this wave is no longer the active basis>"
```

State choices:

- `reference` stays visible and marks a baseline worth keeping in
  normal view.
- `superseded` hides an earlier exploratory / bracket wave replaced
  by a later accepted wave; always set `--superseded-by`.
- `outdated` hides runs made obsolete by changed assumptions or basis
  interpretation.
- `invalidated` hides runs whose numerics, topology, fluid, or setup
  were wrong; the reason must say what failed.
- `archived` hides material that is not wrong but no longer useful for
  day-to-day review.

When a new wave intentionally derives from an older one, record the
link on the new sidecar too if useful:

```powershell
& 'C:\ProgramData\Anaconda3\python.exe' -m fabot.cli relevance-set --key <project>/<scope>/<new-wave> --state current --derived-from <project>/<scope>/<old-wave> --supersedes <project>/<scope>/<old-wave> --reason "<accepted follow-up basis>"
```

Mention any relevance changes in the next handoff block. If the user
disagrees with a curation decision, leave the sidecar as-is and carry
the disagreement into the report's open items.

### Diagnosing failures

If `result.json` carries `status == "failed"`, diagnose from the
`error` field and the workdir contents — do not blindly retry. **If
`result.json` is missing entirely** after a run that produced
`*.tpl`, the empty-trends defect is the prime suspect (see
[rules-hard](rules-hard.instructions.md)). **If the workdir is
empty** (only `case.json` present), the OLGA process was interrupted
mid-write — re-run the case (and check that any wrapper used
`subprocess.run` synchronously, not `Popen` without `wait()`).

If `status == "ok"` but `physical_validity.verdict == "fail"`, treat
the case as solver-complete but physically invalid. Do not use it as a
restart seed, design basis, or recommendation row until the underlying
reason is resolved or the user explicitly accepts it as a labelled
non-design reference case.

## Step 6 — Run `fabot estimate-pressure-drop`

Same `case.json`. Pick ρ and μ from
[fa-heuristics](fa-heuristics.instructions.md) and **state your
choice** before invoking. Pass
`--out runs/<project>/<scope>/<case-name>/estimate.json`. The
estimator is single-phase; for multiphase service acknowledge it is
a coarse upper bound.

## Step 7 — Apply realism checks

Use the protocol below. Use `fabot read-array` only when the inline
`preview` in `result.json` is insufficient — typically when you
need profile values at intermediate sections. **Always read
`arrival P` and `arrival T` from the `p_out` / `t_out` scalars, not
from the `arrival_pressure_pa` / `arrival_temperature_C` KPI
fields** (single-pipe sparsity defect; see
[fa-heuristics](fa-heuristics.instructions.md)). The
`total_heat_loss_W`, `mean_holdup`, `max_segment_holdup`, and
`liquid_inventory_m3` KPIs are trustworthy.

Start by reading `CaseResult.physical_validity`. A `fail` verdict is a
blocking Tier-0 realism flag even when `status="ok"`; a `warn` verdict
must be listed in the handoff block and report. `status="ok"` means only
that OLGA produced artifacts, not that the artifacts are design-grade.

## Step 8 — Stability check (heavy rigour, default)

Re-run the design case with `inlet_mass_flow_kg_s` scaled by ±5 % —
write two extra case files (`case-low.json`, `case-high.json`) into
the study workdir and run them. Record KPI deltas and check
monotonicity (heuristics pack).

### Post-realism + stability gate (before report)

Once Steps 7 and 8 are complete, post a **handoff block** (see
[workflow-bootstrap → Handoff block](workflow-bootstrap.instructions.md))
covering both. Minimum domain questions for this gate:

1. *For each Tier 1–3 flag raised: is this a real physical
   concern for this asset / regime, or expected behaviour I
   should describe and move on?* (List the flags one by one — do
   not lump them.)
2. *Did any KPI surprise you compared to your prior expectation
   for this line — even one that "passed"? Worth chasing before
   I write the report?*
3. *Is the ±5 % stability response in the band you'd expect, or
   does the sensitivity warrant a wider perturbation pair?*

**Wait for user OK before proceeding to Step 9 (plots) and Step
10 (report)**, unless the *Step 7+8 post-realism* gate was set to
`auto` in the Step 2 plan.

## Realism check protocol

Apply all four tiers per case. Record the verdict in the report.

**Tier 1 — Range checks**
- `arrival_pressure_pa` strictly between 1 × 10⁵ Pa and the
  computed inlet pressure (which equals
  `outlet_pressure_pa + total_pressure_drop_pa`).
- `arrival_temperature_C` between min(ambient_T) and inlet T.
- All `HOL` values in `[0, 1]`. Flag exact 0 across the whole
  profile (likely single-phase flash).
- No NaN in `kpis`. Profile NaN is expected — explain in the report
  and add scalar requests at missing sections if more detail is
  needed.

**Tier 2 — Analytical cross-check**
- Compute the OLGA-vs-estimate ratio
  `total_pressure_drop_pa / dp_total_pa`.
- Pass: ratio in 0.5 – 2.0.
- Acceptable (note in report): 0.33 – 3.0.
- Suspect (flag loudly): outside 0.33 – 3.0, or the sign of
  hydrostatic ΔP disagrees on a line with > 100 m elevation change.
- Use the regime-aware ratio table in the heuristics pack to judge
  whether a "high" ratio is suspect or just a multiphase signature.

**Tier 3 — Flow-regime, sweep, and gravity-vs-friction**

Apply the rules in the heuristics pack section *"Flow-regime,
liquid-sweep, and gravity-vs-friction reasoning"* on **every** case.
Specifically:
- Compute or estimate `Usl`, `Usg`, `Um` per pipe.
- Classify the regime per the screening table; flag stratified-smooth
  and uphill-low-gas segments explicitly.
- Compute `f_grav = |dp_hydrostatic_pa| / |total_pressure_drop_pa|`
  per pipe and report which sizing-implication band each pipe sits
  in.
- For gas / gas-condensate service, compute the sweep velocity
  `Usg_min` and compare to `Usg`. For oil with water, check
  `Um ≥ 1 m/s`.
- If the **low-velocity gating rule** (heuristics pack) triggers on
  any pipe in the design case, you **must** add the upward sweep
  recommended there before issuing any sizing verdict.

**Tier 4 — Stability (perturbation pair)**
- ±5 % `inlet_mass_flow_kg_s` re-runs.
- Pass: monotonic, |Δ KPI| / |Δ input| ≤ ~2 (theoretical ≈ 2 for
  friction-dominated, ΔP ∝ v²).
- Sub-linear response (|Δ KPI| / |Δ input| ≪ 1) ⇒ confirms
  gravity-dominated; cross-reference with Tier 3.
- Suspect: non-monotonic, or > 50 % swing.

## Study-design pitfalls

Six recurring mistakes to avoid when designing a sweep / writing the
report. Originally surfaced by the Tyrving 2026-05-11 sizing study;
generalise across any tieback / network case.

### 1. KPI ≠ insight — never quote a single max/mean for a distributed quantity
`max_segment_holdup` is one section out of N-hundred — useless as a
slug-flow severity proxy. `mean_holdup` hides the distribution.

For distributed quantities (HOL, T, P along a branch), report the
**distribution**: `p50`, `p95`, `frac > threshold` (e.g.
`frac(HOL > 0.95)`), not max/mean alone.

If the canned KPI block doesn't have what you need, write a small
harvester that pulls the profile CSV and computes the percentile —
do not paper over it with a misleading scalar.

### 2. KPI location must match the physical question
On a tieback with a placeholder riser (high U, cold ambient), the
"topsides arrival temperature" trend (`t_out`) cools in minutes
regardless of the line — but that's the *riser*, not the line.

For cooldown / hydrate-margin KPIs on a tieback, anchor to a
**physical** location: PLEM, manifold, riser-base. Do not default to
the convenient "outlet" handle. Name the location in the report
("arrival T at PLEM" not "arrival T").

When the riser geometry is a placeholder (Wave A of a project,
lazy-wave 4-pipe substitute, etc.), explicitly call this out in the
report's "open items" — and avoid drawing conclusions from any KPI
that depends on the riser.

### 3. Sweep what actually moves the needle
Before launching a sweep, estimate the fraction of the headline KPI
attributable to the swept variable. If < 30 %, the sweep cannot move
the headline.

Use `estimate-pressure-drop` to break down ΔP per branch *before*
deciding which branch to sweep. If the dominant friction lives in a
*fixed* branch (e.g. an existing tie-in line), either:

- widen the sweep to include that branch, or
- pick a different decision variable (e.g. operating set-point, GLR),
  or
- reframe the question ("what's the cheapest pipe?" not "what's the
  optimal pipe?").

A sweep that produces 1–3 bar of spread on a 20 bar drop is not a
"close call" — it's the wrong sweep.

### 4. Numerical hacks — scope tightly, never carry across cases
OLGA's steady preprocessor rejects closed-inlet flowpaths with zero
flow. The standard workaround is a small "residual" MASSFLOW source
(e.g. 1 kg/s) on the inactive branch.

Such hacks must be applied **only** to the cases that need them. Do
not blanket-apply across a wave; in particular do not demote a
*real* source to the residual rate "for consistency" — that silently
shifts the operating point.

For cross-wave anchor cases ("the C-2W steady state should equal the
B01 baseline"), assert the equivalence explicitly — re-validate a
key KPI at boot:

    KPI(C-2W steady) ≈ KPI(B01)   # within tolerance

If the assertion fails, the chain is wired wrong; do not rationalise
the difference in prose.

### 5. Sanity-check the profile before writing the report
The trend CSV is one number per timestep; the profile CSV is a
spatial slice. Always pull the **profile at the final time** (or
each profile snapshot for transients) before declaring the result.

For a cooldown the check is: median pipe T at t=8 h. A PiP line with
U=1–1.4 W/m²K should hold > 12 h before any meaningful hydrate
exposure. If the trend says 25 °C at 4 h but the profile says
median 50 °C, the trend is reading the wrong location (Pitfall 2).

Domain-anchor the verdict against the order-of-magnitude expectation
from [fa-heuristics](fa-heuristics.instructions.md) — not against
the previous case's number.

### 6. Sizing recommendations must name the binding constraint
A sizing recommendation must end with: *"this size is selected
because constraint X binds; otherwise the smaller / cheaper option
would be preferred."*

If no constraint binds (ΔP roughly invariant, hydrate margin
comfortable, slug regime acceptable), the **smaller / cheaper
option wins by default**. Do not recommend the larger pipe "for
margin" without naming what margin and against what constraint.

Constraints to consider (non-exhaustive): MAOP at the inlet,
arrival T vs hydrate envelope, slug-handling at the topsides
separator, NTT vs operator hydrate-management procedure, mass-flow
turndown vs slug-flow regime onset.

## Helper-script set per study

The recommended helper-script set per study (all under the fence,
all auto-approved by the `runs/<...>.py` pattern):

- `build_cases.py` — generates the per-case `case.json` files
  from a single source of truth (e.g. a bathymetry result + the
  Recipe E grid). Eliminates copy-paste errors across the grid.
  May also assemble the `wave.json` (`WaveSpec`) document that
  `fabot run-wave` consumes.
- *(No bespoke wave launcher.)* The library's `fabot run-wave` /
  `fabot run-profile` / `fabot run-chain` is the only sanctioned
  way to drive a wave of OLGA cases. A `run_wave.py` script that
  shells `python -m fabot.cli run-case` in a loop is forbidden
  (see Step 5 and [rules-hard](rules-hard.instructions.md)) — it
  bypasses `wave.manifest.json` / `lineage.json` and renders the
  scope unreadable in the dashboard tree.
- `summarize.py` — walks the case workdirs, prints one line per
  case (status, scalars, KPIs). Used to verify all cases
  completed before plotting.
- `plot.py` — the figures. See
  [workflow-report](workflow-report.instructions.md) for the
  profile-plot protocol.

Helper scripts may import: `matplotlib`, `pandas`, `numpy`, plus
the standard library (`subprocess`, `json`, `pathlib`, `math`,
`sys`, `csv`, `dataclasses`, `typing`, ...). No network access; no
writes outside `runs/<project>/<scope>/`.
