---
description: FA Bot library internals — case-discovery layout, MultiBranch sequence protocol, fixed-defect log. Read when authoring or debugging fabot itself.
applyTo: 'src/fabot/**'
---

# FA Bot internals

Library facts that aren't part of the public schema. Audience:
developers (and agents) editing `src/fabot/`, debugging stitched
CSVs, or wondering why a chained case isn't visible to the dashboard.

For the *public schema* the FA agent fills in, see
[fa-tool-reference.instructions.md](fa-tool-reference.instructions.md).
For *what OLGA accepts*, see
[fa-olga-reference.instructions.md](fa-olga-reference.instructions.md).

## Case discovery — on-disk layout

Any wrapper that runs cases (CLI, `run_profile`, `run_chain`, future
runners) **must** persist `case.json` and `result.json` next to the
OLGA artefacts in each case workdir. Two consumers walk the
filesystem looking for them:

- The dashboard's runs-index (`fabot.dashboard`).
- `fabot.reporting.result_collector.collect_case`.

`fabot.olga.case_runner.run_case` itself does **not** write either file — it
returns a `CaseResult`. Wrappers persist:

```python
case_dir.mkdir(parents=True, exist_ok=True)
(case_dir / "case.json").write_text(spec.model_dump_json(indent=2))
result = run_case(spec, adapter, workdir=case_dir)
(case_dir / "result.json").write_text(result.model_dump_json(indent=2))
```

`run_chain` writes per-case `case.json` + `result.json` into each
`<workdir_root>/<NN>-<safe(name)>/` subdir, in addition to the
chain-level `chain_result.json`. Pre-fix chains can be backfilled by
fanning each entry of `chain.json` + `chain_result.json` into the
matching `<NN>-<name>/` subdir.

Reference implementation: `fabot.tools.profile_builder.run_profile`.

## MultiBranchNetwork sequence protocol

`MultiBranchNetwork` (`src/fabot/domain/network.py`) implements
`__len__`, `__iter__`, and `__getitem__` over the **flat pipe
sequence in branch order**. Mirrors the legacy single-branch
`Network` contract.

Two call sites depend on it (legacy fallbacks; do not remove without
porting them):

- `OpiBatchAdapter._segments_from_outputs`
  (`src/fabot/olga/opi_adapter.py:223`) — `n = len(network)` and
  `tuple(s.name for s in network)` to build the legacy
  `SegmentResults` shape on every steady run. Values are usually
  superseded by the per-branch `.ppl` snapshot in `case.run_case`
  (line ~1372), but the call still has to *not crash*.
- `case.run_case` transient-with-no-`.ppl` fallback
  (`src/fabot/olga/case_runner.py:1379`) — same pattern; builds a NaN-padded
  `SteadyResult` so KPI logic returns `None` gracefully.

Regression test:
`tests/test_domain_multibranch.py::TestMultiBranchNetwork::test_flat_sequence_protocol`.

Original symptom (before fix): every multi-branch steady run
post-processed to `status="failed"` with
`TypeError: object of type 'MultiBranchNetwork' has no len()` — the
OLGA child completed, .tpl/.ppl present, but `result.json` carried
empty KPIs and the error string.

## Fixed-defect log

One paragraph per resolved defect: symptom → cause → fix → regression
test. Open defects are flagged at the bottom.

### `end_time_s` ignored by case builder *(fixed)*

Pre-fix, `src/fabot/olga/genkey_builder.py:53` hard-coded
`end_time_s=600.0` in `MultiBranchRenderOptions(...)`, ignoring
`case.end_time_s`. Symptom: KPIs identical across 600 / 3600 / 14400
horizons because every run actually integrated 600 s. Caught by
spotting a +17 °C tail above ambient on a passively-cooled gas line
in a stage-2 plot.

Fix: `end_time_s` field added to `SteadyCase`, threaded through
`case_builder.write_steady` → `MultiBranchRenderOptions`, and
`run_case` now passes `spec.end_time_s` to the SteadyCase
constructor. Regression coverage:
`tests/test_case_to_genkey.py::test_steady_end_time_reaches_integration_endtime`
parametrises {600, 3600, 14400, 12345} and asserts the ENDTIME
keyword appears in the rendered genkey.

The companion *operational* rule (`end_time_s ≥ 2 × t_residence`,
the `fabot.tools.residence_estimator.estimate_residence_time` advisory, and the
`continue-case` rescue) lives in
[fa-heuristics.instructions.md](fa-heuristics.instructions.md)
under "End-time horizon vs fluid residence time".

### Profile snapshot lookup against absolute time *(fixed May 2026)*

`_profile_rows_from_ppl` in `src/fabot/olga/case_runner.py` looked up
`profile_snapshots_s` (case-relative, 0-based per the TransientSpec
contract) against `ppl.time_s`, which OLGA writes in **absolute
chain time** (the .ppl accumulates across restarts).

Symptom on any chained transient (Recipe G, H): per-case
`profile_*.csv` collapsed snapshots to the first available .ppl
frame — e.g. blowdown case requesting `[0, 30, 120, 300, 900, 1800,
3600, 7200]` returned only `[~600, ~900, ~1800, ~3600, ~7200]`. P-T
trajectory plots started **after** the depressurisation had already
happened, with no points captured during the steep pressure drop in
the first 60 – 300 s after the blowdown trigger.

Fix: `run_case` now offsets each snapshot by `spec.start_time_s`
before the argmin lookup. Side effect: the `time_s` column in
per-case profile CSVs is now on the **absolute** chain timeline.

Plot-script implication: any custom plotter that previously added
`t_offset = trigger_time` to put case-local times onto the absolute
timeline must drop that offset — otherwise the trajectory is
double-shifted. Check `generate_inline_plots.py` style scripts for
`t_offset_s` arguments.

The chain stitcher's `stitched_*.csv` files were already on the
absolute timeline (or re-based; see next entry), so they are
unaffected.

Diagnostic for future regressions: for any chain run, the per-case
profile CSV's first `time_s` should be very close to that case's
`start_time_s` (within `PROFILE DTPLOT` ≈ 60 s). If it equals 601
(the seed case's first .ppl frame) regardless of which case you're
inspecting, the bug is back.

### Chain stitched-trend / -profile time axis *(fixed May 2026)*

`fabot.olga.chain_runner` stitched outputs were partly per-case-local and partly
chain-absolute, depending on whether OLGA appended (trends) or reset
(profiles) on restart. Per-case trend CSVs **accumulate** the full
history with chain-absolute time on each restart; per-case profile
CSVs are **case-local**.

Both regimes are now handled at source:

- `_stitch_trends` dedups on monotone time (drops the duplicated
  pre-restart history that case N+1 carries).
- `_stitch_profiles` rebases each case's local snapshot times by
  `case.start_time_s`.

Tests:
- `test_stitch_trends_dedups_accumulating_restart_csvs`
- `test_stitch_profiles_rebases_per_case_local_time`.

The per-case-walk workaround in
`runs/manifold-two-well/blowdown/plot.py` is no longer required and
has been removed; `plot.py` now reads `stitched_*.csv` directly.

### Restart `.rsw` output selection and sidecar verification *(fixed May 2026)*

Restarted cases copy the parent `.rsw` into the child workdir before
OLGA runs. Pre-fix, `OpiBatchAdapter._collect_raw` recorded the first
`*.rsw` returned by the filesystem, so a child `CaseResult.restart_file`
could point back at the copied parent state instead of the child-produced
`<case>.rsw`. A downstream `run_chain` then restarted from stale physics
even though every case said `status="ok"`.

Fix: `_collect_raw` now prefers `<case_name>.rsw` and only falls back to
glob order when that exact file is absent. `restart_validator.verify_restart_state`
checks `result.json`, the physical `.rsw`, expected `<case>.rsw`, and the
optional lineage sidecar before `run_chain` auto-wires a child or
`continue-case` starts. Regression coverage:
`tests/test_opi_adapter.py::test_collect_raw_prefers_case_rsw_over_copied_parent`,
`tests/test_restart_validator.py::test_verify_restart_state_rejects_copied_parent_rsw`,
and `tests/test_chain_runner.py::test_chain_refuses_to_autowire_missing_parent_restart`.

### License checkout retry in the live OPI adapter *(fixed May 2026)*

Waves used to classify a transient license checkout miss as a failed
case, even though the correct action is to wait for a network license
token and retry the same local run. This was noisy in multi-case waves
and forced manual relaunches.

Fix: `OpiBatchAdapter` detects OLGA / FLEX license-checkout wording and,
by default, retries the same local `opi.exe` invocation every 30 s, capped
at **30 attempts** so a missing network token cannot loop indefinitely.
Cloud switches remain blocked and unrelated non-zero exits still raise
`OpiRunError`. Regression coverage:
`tests/test_opi_adapter.py::test_invoke_opi_retries_license_failure`,
`tests/test_opi_adapter.py::test_invoke_opi_stops_after_license_retry_cap`,
and `tests/test_opi_adapter.py::test_invoke_opi_can_disable_license_retry`.

### Solver `status="ok"` separated from physical validity *(fixed May 2026)*

Some OLGA runs normal-stop and produce complete result artifacts while
being unusable as engineering design points (non-converged steady
preprocessor, reverse/no-flow, drifting tails, missing headline KPIs).
Pre-fix, dashboard and wave summaries only surfaced `status` and
`numerics_health`, so an agent could accidentally treat these as valid.

Fix: `CaseResult.physical_validity` is now populated separately from
solver status. It fails on known physical-invalid warning phrases,
numerics failures, and missing arrival P/T KPIs; warns on numerics
warnings and runtime advisories. `wave-status` also carries
`physical_verdict`. Regression coverage:
`tests/test_case_runner.py::test_run_case_marks_solver_ok_nonconverged_physics_as_fail`.

### Black-oil reservoir contacts require feed keys *(fixed May 2026)*

Black-oil MASSFLOW sources already emitted `FEEDNAME` / `FEEDSTDFLOW`,
but pressure-driven and tabular IPR sources render as OLGA
`RESERVOIRCONTACT` lines. Pre-fix, those lines omitted `FEEDNAME` and
`FEEDVOLFRACTION`, causing OLGA verification to abort at time 0 with
`RESERVOIRCONTACT: Key FEEDNAME must be given`.

Fix: black-oil `RESERVOIRCONTACT` now appends `FEEDNAME="<feed>"` and
`FEEDVOLFRACTION=1`; source-level `feed_label` selects an extra feed
when present. The `.tab` path keeps the legacy keyword shape. Regression
coverage: `tests/test_blackoil_fluid.py::TestBlackoilReservoirContact`.

## Open defects

### Chain stitcher branch-column mismatch *(OPEN)*

`runs/<scope>/<chain>/stitched_profile_<var>_along.csv` value column
is wrong for **multi-branch** networks. Header looks correct
(`time_s, distance_m, pipe_index, case_index, <VAR>`) but the values
in the `<VAR>` column are actually 1/2/3 (= per-case `branch`
column), not the requested variable.

**Cause**: per-case `profile_<var>_along.csv` has 5 columns
`[time_s, distance_m, pipe_index, branch, <VAR>]`; stitched file has
5 columns `[time_s, distance_m, pipe_index, case_index, <VAR>]`. The
stitcher slots `case_index` into the position previously occupied by
`branch` and drops the actual `<VAR>` column. Single-branch v1 cases
never tripped this because `branch` did not exist.

**Workaround for plot generators** (until fixed): read per-case CSVs
directly from each chain's `<NN>-<NN>-<name>/profile_<var>_along.csv`.
Per-case files have correct columns. Times are case-relative (start
at 0) — fine for P-T path plots that don't need cross-case time
alignment.

**Affected reports** (regenerated from per-case CSVs):
- `runs/manifold-two-well/cooldown/plots/hydrate_trajectory.png`
- `runs/manifold-two-well/blowdown/plots/hydrate_trajectory_id-*.png`

**Fix location**: `fabot.olga.chain_runner` stitcher in `src/fabot/`. Either
(1) drop `branch` in favour of carrying it through alongside
`case_index`, OR (2) write 6-column stitched files
`[time_s, distance_m, pipe_index, branch, case_index, <VAR>]`.
Either way, regression test on a multi-branch chain
(manifold-two-well-blowdown is the canonical case).

### Trend write interval `TREND DTPLOT = 10 s` is hardcoded *(OPEN)*

`src/fabot/olga/genkey_emitter.py` (~line 170) writes a fixed
`TREND DTPLOT=10 s`; `CaseSpec` exposes no override. Profile
`PROFILE DTPLOT` is similarly fixed at 60 s.

**Impact** — slug / surge transient screens that need fast
sampling at the riser top:

- A 10 s trend on a riser with `Um ≈ 1–2 m/s` aliases the slug
  front (≈ 10–20 m of slug between samples). *Cycle* statistics
  (period, mean, std, peak-to-peak of the cumulative volume) are
  reliable. *Instantaneous peak* QLT, GLT, and DAF are lower
  bounds — quote them as such.
- Reports must footnote any QLT-peak quote with this caveat. The
  pattern is to derive engineering KPIs from the **cumulative
  ΔV** integral (low-pass and well-resolved at 10 s) rather than
  from raw QLT peaks.

**Fix location** (when needed): `multibranch_emitter.py`. Add
optional `OutputSpec.trend_dt_s` and `profile_dt_s` fields,
default to current values, plumb through to the emitter. Refuse
values below `min_dt_s` (writes faster than the integrator
oscillate).

Repo-memory note: `memories/repo/trend-dtplot-hardcoded.md`.
