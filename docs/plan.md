# Plan: Flow Assurance Proxy-Model Bot (FA Bot v2)

## TL;DR
A Python library that drives OLGA steady-state cases via a flat Pydantic
schema (`fabot.olga.case_runner.CaseSpec`) and an MCP server, with hooks for an LLM
"flow-assurance expert" agent. The longer-term ambition — per-segment
Gaussian Process surrogates, transient scenarios on top of the steady
proxy, and an optimization layer — is staged behind the current,
working live-OLGA surface.

> **Status (2026-05):** the live-OLGA pipeline, the MCP surface, the
> bathymetry processor, the Darcy–Weisbach validation helper, and
> transient-mode `run_case` (with a flexible boundary schedule, the
> `.ppl` profile reader, and first-passage KPIs) are all delivered.
> **Phase 12 (multi-branch network topology) is done** — schema,
> emitter, per-branch results, per-branch estimator, profile / chain
> overrides, MCP `validate_network`, and a manifold example all
> landed. The proxy / optimization roadmap is intact but not yet started.

---

## Done

### Phase 0 — Scaffolding ✅
- `pyproject.toml`, package layout `src/fabot/`, `tests/`, `docs/`,
  `scripts/`, `examples/`.
- Anaconda `base` env (Python 3.13.5) is the standard interpreter; no
  per-project venv. Dev extras: `pytest`, `ruff`, `mypy`. Docs extras:
  `mkdocs`, `mkdocs-material`, `pymdown-extensions`. MCP extra: `mcp>=1.0`.

### Phase 1 — Domain model ✅ *(scoped down)*
- `fabot.domain` — `PipeSegment`, `Network`, `OperatingPoint`, `Fluid`
  (Pydantic v2, frozen, `extra="forbid"`).
- **Deferred:** `.tab` PVT parser and `OperatingRange` — not needed
  until the DoE / proxy work starts (Phase 4+). The current adapter
  passes `.tab` paths straight to OLGA without parsing.

### Phase 2 — OLGA adapter ✅
- `fabot.olga.OlgaAdapter` interface, `OpiBatchAdapter` (live `opi.exe`),
  `StubAdapter` (test-only).
- `GenkeyCaseBuilder` translates `Network` + `OperatingPoint` + `Fluid`
  into a `.genkey`. `Toolchain.discover()` resolves OLGA paths and
  validates the license file.
- Cloud-execution hard-blocked: `/k`, `/cloud`, `/token` rejected in
  `OpiBatchAdapter.__init__` and in the final argv (defence in depth).
- `tpl_reader.py` parses trends and per-segment profiles from `.tpl`.
  `.ppl` parsing remains a follow-up.

### Phase 3 — LLM-facing surface ✅ *(replaces the original "mock feasibility study")*
The original plan called for a hand-built sizing / cooldown / restart
notebook. That was scrapped in favour of a reusable, agent-driven
surface — the chat agent now plays the role of the analyst.

- `fabot.olga.case_runner` — single-module flat API: `CaseSpec`, `PipeSpec`,
  `BoundaryConditions`, `ScalarRequest` / `ProfileRequest` /
  `TrendRequest`, `run_case` → `CaseResult`. KPIs always populated on
  `status="ok"`; profiles & trends written as CSV side files referenced
  by `ArrayRef`. Failures returned as `status="failed"` with `error`,
  never raised.
- `fabot.tools.bathymetry_smoother` — `RawBathymetry`, `smooth`, `resample`,
  `as_built_pipes`, `process_bathymetry`. Synthetic raw-data generation
  lives in `scripts/synthetic_tieback.py` (out of the library / MCP
  surface on purpose).
- `fabot.tools.pressure_drop_validator.darcy_weisbach_estimate` — single-phase
  Darcy–Weisbach ΔP estimator. Swamee–Jain for Re ≥ 4000, `64/Re` for
  Re < 2300, linear blend in between. Hydrostatic
  `ρ·g·L·sin(inclination)`. Pure-Python, no PVT coupling.
- `fabot.mcp.server` — four stdio tools: `run_case`, `read_array`,
  `process_bathymetry`, `estimate_pressure_drop`. Tool descriptions
  are load-bearing — they are the only thing the LLM sees.
- Agent guidance: `.github/instructions/fa-tool-reference.instructions.md`,
  `.github/instructions/fa-heuristics.instructions.md`,
  `.github/instructions/fa-recipes.instructions.md` ship the
  ρ/μ defaults, plausibility bands, and study recipes the agent uses
  during the realism check.

### Verification (current state) ✅
- `pytest -q` → **37 passed, 1 skipped** (the skip is the live-OLGA
  smoke gate).
- Live-OLGA smoke run: `BasicCase` produces a real `.tpl` and the
  parser returns finite KPIs.
- `mkdocs build --strict` clean. Docs site has `index`, `case-spec`,
  `mcp`, `olga`, `development`, `plan`.

---

## Outstanding

### Phase 4 — Transient runs through the MCP ✅
The CLI/MCP `run_case` now dispatches transient cases when the
`CaseSpec` carries an optional `transient` block.

1. `CaseSpec` gained `transient: TransientSpec | None`. `TransientSpec`
   wraps a forward-fillable boundary `schedule` (`TransientStep`s for
   inlet mass flow / T / GMF / outlet pressure), a list of
   first-passage `kpis` (`TransientKpiRequest`s — e.g. cooldown time,
   depressurisation time), and `profile_snapshots_s` for per-time
   profile extraction. The single flexible schedule covers ramp,
   shut-in (mass flow → 0), blowdown (outlet P drops), and restart in
   one shape.
2. `GenkeyCaseBuilder.write_transient` now emits the schedule as
   parallel `TIME=()` / `MASSFLOW=()` / `TEMPERATURE=()` arrays on the
   SOURCE block, and switches the outlet NODE to a `TIME=()` /
   `PRESSURE=()` form when the schedule carries a varying outlet P.
   Known limitation: OLGA 2025.1.x does not accept time-varying
   `GASFRACTION` on a SOURCE — the first-row value is held constant.
3. `parse_ppl` parses the `.ppl` profile-output file, including
   BOUNDARY-typed (length N+1) and SECTION-typed (length N) variables.
   Steady runs now also parse `.ppl` when present, replacing the
   sparse-trend KPI/profile fallback.
4. `run_case` dispatches steady vs. transient on the presence of the
   `transient` block — no separate tool. `CaseResult` gained `mode`
   and `transient_kpis` fields. Transient profile CSVs use the
   `(time_s, distance_m, pipe_index, var)` shape; steady CSVs keep the
   `(segment_index, var)` shape.
5. Heuristics-pack updates for cooldown / blowdown / restart
   thresholds remain a follow-up — open against the playbooks pack.

> **Scope guard:** still no transient *control* loop from Python via
> `OlgaIntSim` — that is Phase 8 territory. Phase 4 is batch transient
> only, driven by `opi.exe`.

### Phase 5 — Simulation matrix (DoE)
1. `fabot.range.OperatingRange` — Pydantic schema for per-variable
   min/max + distribution.
2. `fabot.doe.lhs` — Latin-Hypercube over an `OperatingRange`, with
   simple constraint support (e.g., `P_in > P_out`).
3. `fabot.doe.matrix` — bind samples to a `CaseSpec` template; persist
   to parquet; resumable runs.
4. License-aware parallel runner on top of `OpiBatchAdapter` (process
   pool, throttled by license count).
5. Sample-size heuristic baked in (≈10·d for LHS) so the agent can
   ask "give me a screening matrix" without picking N itself.

### Phase 6 — Per-segment GP proxy
1. `fabot.tools.tab_reader` — `.tab` reader + interpolators
   (`rho_g(P,T)`, `rho_l(P,T)`, `mu`, enthalpies, GOR). Required so
   the proxy can produce closure quantities without re-reading the
   `.tab` from disk every call.
2. `fabot.proxy.SegmentGP` — one GP per output (ΔP, ΔT, holdup,
   regime), shared kernel where reasonable, sklearn GPR first with a
   `gpytorch` swap path.
3. `fabot.proxy.NetworkComposer` — chain `SegmentGP`s in network
   order; resolve specified-`P_in`/`P_out` boundaries by Newton on the
   unknown ṁ split.
4. `fabot.proxy.training` — per-segment train/val split, hyperparameter
   search, LOO CV, joblib persistence.
5. `fabot.proxy.metrics` — segment R², network boundary-condition
   error against an OLGA holdout.

### Phase 7 — Adaptive refinement
1. Acquisition = GP posterior variance + boundary-error surrogate.
2. Loop: train → score uncertainty over the operating range → batch
   the next OLGA runs → retrain. Stop on tolerance or budget.
3. Sample provenance + convergence stored alongside the matrix.

### Phase 8 — Transient engine on the proxy
1. `fabot.transient.state` — per-segment ODE state (lumped or radial
   wall T, liquid inventory, average P). Closure terms come from the
   `SegmentGP` evaluated quasi-steadily each step.
2. Scenarios: shut-in cooldown, restart / warm-up, blowdown, rate
   ramp, terrain slugging.
3. Integrator: `scipy.integrate.solve_ivp` (BDF/LSODA) with event
   detection (e.g., T crosses hydrate curve).
4. Validate against OLGA transient runs from Phase 4 / Phase 5; report
   error envelopes.

### Phase 9 — Optimization
1. `fabot.optimization.envelope` — feasibility region (no-touch
   hydrate/wax, max ΔP, max holdup) using GP posterior mean ± k·σ.
2. `fabot.optimization.uvalue_design` — choose per-segment U-values
   minimizing a CAPEX proxy s.t. cooldown-time ≥ target.
3. `fabot.optimization.restart_schedule` — multi-stage ramp profile
   minimizing time s.t. transient pressure & slug constraints.
4. `fabot.optimization.throughput` — maximize total flow s.t. envelope
   + transient constraints.
5. Common `Problem` adapter on top of `scipy.optimize` and `pymoo`.

### Phase 10 — Worked notebooks
Once the proxy + transient layers are in:
`01_define_range_and_fluid.ipynb`, `02_build_simulation_matrix.ipynb`,
`03_train_proxy.ipynb`, `04_transient_scenarios.ipynb`,
`05_optimization.ipynb`. The current `scripts/synthetic_tieback.py`
covers the steady-only use case the agent already supports.

### Phase 11 — Local dashboard

**Phase 11a — Spectator dashboard (in progress)**
A localhost FastAPI + HTMX/Alpine app that watches `runs/`, surfaces
live status of every case workdir, embeds a custom SVG profile
renderer of the network, tails OLGA logs in real time, and shows ETA
progress bars. No write endpoints — strictly read-only over the
filesystem and the OS process list. New module
`src/fabot/dashboard/`. Launch via `python -m fabot.dashboard`.

**Phase 11b — Browser-hosted agent chat (deferred)**
Adds an in-browser chat panel that drives `fabot.olga.case_runner.run_case` /
`fabot.olga.chain_runner.run_chain` in-process behind a strict allow-list (no
shell, no source edits, no cloud, per-session case-count budget).
LLM provider pluggable; system prompt loaded from the three
`.github/instructions/fa-*.instructions.md` packs. Gated behind an
explicit `enable_chat=True` flag and a process-wide `socket`
egress lock.

### Phase 12 — Multi-branch network topology (done)

Replace the flat single-train `pipes + boundary` schema with a
graph-based `NetworkSpec` (branches + nodes + sources + connections)
that can express general DAGs with multiple inlets, junction
commingling, in-line offtakes, and multiple outlets. Source kinds:
**MASSFLOW** (signed; current behaviour, negative = sink),
**PRESSUREDRIVEN** (linear IPR), **INFLOWRELATION** (P/Q table).
Hard migration — old `runs/` deleted, no compatibility shim.

**Decisions (May 2026):**
- General DAG topology; cycles rejected.
- Per-source `ProductionProfile` overrides; per-pressure-node outlet
  overrides. Single-source/single-pressure-node shorthand kept.
- Location grammar `BRANCH-<name>:PIPE-<n>[:section]`. Bare
  `inlet`/`outlet` only valid on single-branch / single-source /
  single-pressure-node networks.
- Per-branch Darcy estimator only — no junction pressure-balance.
- Hydrate curve stays global (one fluid table per case).
- `process_bathymetry` stays single-branch.

**Phase status:**

| # | Phase | Status |
|---|---|---|
| 12.1 | Schema (`NetworkSpec` + child models, `CaseSpec` rewrite, location parser) | ✅ Done (May 5, 2026; 236 tests pass) |
| 12.2 | Domain layer refactor (`Branch` / `Node` / `Connection`, per-source state) | ✅ Done — additive (255 tests pass). New types live alongside legacy `Network` / `OperatingPoint` until Phase 12.3 swaps the emitter. `NetworkSpec.to_domain()` bridge in place. |
| 12.3a | Multi-branch steady emitter (`olga/multibranch_emitter.py`) + spike grammar verification | ✅ Done — 266 tests pass (11 new). OLGA grammar verified live by running an emitted two-well manifold + junction case end-to-end (`opi.exe`, NORMAL STOP). PRESSUREDRIVEN, INFLOWRELATION, in-line MASSFLOW, junction commingling all covered. Spike findings recorded in `.github/instructions/fa-olga-reference.instructions.md`. Not yet wired into the run path. |
| 12.3b | Port transient / valves / restart into the multi-branch emitter; switch `SteadyCase` / `TransientCase` + `_materialize` to consume `MultiBranchNetwork` | ✅ Done — 270 tests pass. Source promotion (NODE TYPE=MASSFLOW) dropped in favour of always-emit-SOURCE inside FLOWPATH (matches legacy emitter, unifies steady + transient). `render_multibranch_genkey` + `MultiBranchRenderOptions` now handle schedules, valves, and restart. `case_builder.GenkeyCaseBuilder` reduced to a ~120-line facade. `StubAdapter` derives flat scalars from the network. Live OLGA re-verification: SOURCE-based two-well manifold runs to NORMAL STOP. |
| 12.3 | Genkey emitter (flowpath-per-branch, NODE/CONNECTION blocks, source dispatcher) | ✅ Done — superseded by 12.3a + 12.3b. |
| 12.4 | Result parsing (branch-aware `.tpl` / `.ppl` columns, per-pressure-node KPIs, `per_branch` block on `CaseResult`) | ✅ Done — 272 tests pass. `_parse_tag_pairs` rewrite of catalog parsing; `BranchKpis` + `CaseResult.per_branch`; `_aggregate_kpis` produces top-level KPIs from per-branch (length-weighted mean_holdup, sum of inventory + heat loss). Multi-branch profile CSVs gain `branch_idx` column. |
| 12.5 | Per-branch ΔP estimator | ✅ Done — `BranchEstimate` per branch; in-line negative MASSFLOW reduces downstream flow correctly; PRESSUREDRIVEN/INFLOWRELATION listed in `skipped_sources`. Top-level `dp_total_pa` reports the largest branch ΔP. Junction pressure-balance intentionally skipped — documented in the docstring. |
| 12.6 | Profile / chain (per-source overrides, topology-equality guard) | ✅ Done — `ProfilePoint.{sources, outlet_pressures}` per-name override dicts; back-compat shorthand preserved. `ChainSpec` topology-equality guard rejects mismatched pipes / branches / nodes / connections. |
| 12.7 | MCP / CLI surface (tool descriptions, new `validate_network` tool, templates) | ✅ Done — 281 tests. New `validate_network` MCP tool + `validate-network` CLI subcommand. `run_case` description revised. New `scripts/case_template_manifold.json` (3-branch tree with two wells + manifold + riser). |
| 12.8 | Docs / instructions / examples (incl. new `examples/ManifoldTwoWell/`) | ✅ Done — plan, instruction packs, and example case files refreshed. |

**Phase 12.1 deliverables (done):**
- `src/fabot/olga/network_builder.py` — `BranchSpec`, `NodeSpec`,
  `EndpointRef`, `ConnectionSpec`, `SourceSpec` discriminated union
  (massflow / pressuredriven / inflowrelation), `NetworkSpec` with
  unique-name / endpoint-coverage / ≥1-pressure-node / acyclicity /
  source-location validators, `parse_location` + `resolve_location`.
- `src/fabot/olga/case_runner.py` — `CaseSpec.network` replaces `pipes` +
  `boundary`. `BoundaryConditions` retained as a value-object compat
  shim. New `make_single_branch_network()` helper bridges old
  fixtures. Mid-branch valves and multi-branch / multi-source /
  multi-PRESSURE-node topologies validate but raise clear "Phase
  12.3" errors inside `run_case`.
- `validation.py`, `profile.py` (`materialise_case`,
  `identify_critical`), `dashboard/network.py`, `studies/cases.py`
  migrated to read from `network`.
- MCP `run_case` tool description rewritten around `network`.
- 236 / 236 tests passing.

**Verification (full Phase 12):**
- Genkey spike: hand-authored 2-branch + junction + PRESSUREDRIVEN
  genkey runs through `opi.exe` end-to-end; verified keyword grammar
  captured in repo memory before 12.3 emitter coding.
- Golden genkeys for 5 fixture topologies (single-branch, tree, DAG,
  withdrawal, IPR).
- Live OLGA smoke on `examples/ManifoldTwoWell/`.
- Estimator parity on `examples/Tieback20km/` (single-branch case)
  vs pre-refactor result.
- `mkdocs build` clean.

---

## House decisions (still good)
- Python only. The MCP server is the single LLM-facing surface — no CLI.
- OLGA is **always local**. `OpiBatchAdapter` blocks cloud switches in
  two places.
- `pydantic.BaseModel` with `frozen=True, extra="forbid"` everywhere.
  No `dict`-typed configs leak across module boundaries.
- Per-segment GPs (matches OLGA's structure, reusable across topologies)
  rather than a monolithic network surrogate.
- Transients on top of the steady proxy + segment ODEs (not LSTMs).
- LHS + variance-based adaptive DoE, not Sobol.
- Branched / looped networks deferred — v1 stays serial.

## Open questions (carry into Phase 4+)
1. **Phase 4 schema**: extend `CaseSpec` in place, or split into
   `SteadyCaseSpec` / `TransientCaseSpec` Pydantic types? Decide once
   the transient-input surface is mapped out.
2. **GP library**: start with `scikit-learn` GPR for v1 (Phase 6),
   abstract behind `SegmentGP`, switch to `gpytorch` if scaling or
   deep kernels become necessary.
3. **PVT scope**: `.tab` interpolation remains the design-of-record
   path. **Native OLGA blackoil (`COMPOSITIONAL=BLACKOIL`) is
   supported** as of the Phase 12 follow-up — see
   `BlackOilFluid` in `src/fabot/domain/fluid.py` and the
   `fabot.fluids.presets` library — for screening cases without a
   measured `.tab`. Compositional EOS (e.g., `neqsim`) is out of
   scope unless a downstream user demands it.
