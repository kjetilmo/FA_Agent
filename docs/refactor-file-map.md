# Refactor file map — DRAFT (v2)

Annotate this freely: strike through with `~~text~~`, add `%%comments`, change proposed names directly. I'll read it back as-is.

## Conventions locked

- **Role-suffixed nouns** for modules (e.g. `bathymetry_fetcher.py`)
- **Flat per bucket** (no sub-packages unless there's a real reason)
- **Suffix vocabulary**: `_reader`, `_writer`/`_emitter`, `_fetcher`, `_builder`, `_runner`, `_adapter`; nouns alone for data/domain types
- **PEP 8**: lowercase modules, lowercase no-underscore packages, plural packages
- **Private helpers**: `_internal.py` (leading underscore, package-private)
- **Tests mirror source loosely** (not strict 1:1)

## Decisions locked from v1

- `results.py` stays plural
- chain/wave runners live under `olga/`
- `pvt/` flattens into `tools/`
- `flow`, `kpis`, `studies/bathymetry` move to `tools/` (pure calculators)
- `tpl_reader.py` splits → `tpl_reader.py` + `ppl_reader.py` (currently one file holds both)
- `core/` and `interfaces/` collapsed — `domain/` stays as shared, entry points sit at package root

## Target layout

```
fabot/
  domain/         shared types only
  tools/          OLGA-agnostic utilities, parsers, calculators
  olga/           OLGA interface AND orchestration
  dashboard/      web UI
  reporting/      analysis composition (uses tools to build studies/reports)
  cli.py          entry point
  mcp/            entry point package
```

---

## `fabot/domain/` — shared types (unchanged)

| Current | New | Note |
|---|---|---|
| `domain/__init__.py` (+ contents) | `domain/` | stays at top level; widely imported by every bucket |

## `fabot/tools/` — OLGA-agnostic utilities, parsers, calculators

| Current | New | Note |
|---|---|---|
| `bathymetry_fetch.py` | `tools/bathymetry_fetcher.py` | normalize suffix |
| `bathymetry.py` | `tools/bathymetry_smoother.py` | clarify role |
| `profile.py` | `tools/profile_builder.py` | matches "as-built profile builder" |
| `pvt/tab_parser.py` | `tools/tab_reader.py` | unify reader vocabulary; `pvt/` removed |
| `discretisation.py` | `tools/segmentation_builder.py` | "discretisation" is jargon |
| `hydrate.py` | `tools/hydrate_evaluator.py` | role suffix |
| `validation.py` | `tools/pressure_drop_validator.py` | name describes scope |
| `numerics_health.py` | `tools/convergence_checker.py` | role suffix |
| `residence.py` | `tools/residence_estimator.py` | role suffix |
| `olga/tpl_reader.py` (TPL portion) | `tools/tpl_reader.py` | parser, not OLGA mechanics |
| `olga/tpl_reader.py` (PPL portion) | `tools/ppl_reader.py` | split into its own file |
| `studies/flow.py` | `tools/flow_regime_classifier.py` | reusable calculator |
| `studies/kpis.py` | `tools/kpi_calculator.py` | reusable calculator |
| `studies/bathymetry.py` | `tools/seabed_profile_builder.py` | derives profile from pipes |
| `studies/io.py` | `tools/case_result_reader.py` | reader vocabulary |
| `src/fabot/tools/topology_plotter.py` | `tools/topology_plotter.py` | real plotting utility, reusable |
| `src/fabot/tools/genkey_emit_verifier.py` | `tools/genkey_emit_verifier.py` | verification helper |

## `fabot/olga/` — OLGA interface + orchestration

| Current | New | Note |
|---|---|---|
| `olga/adapter.py` | `olga/adapter.py` | abstract base |
| `olga/opi_adapter.py` | `olga/opi_adapter.py` | OPI is product name |
| `olga/stub_adapter.py` | `olga/stub_adapter.py` | keep |
| `olga/case_builder.py` | `olga/genkey_builder.py` | builds genkey, not "cases" |
| `olga/multibranch_emitter.py` | `olga/genkey_emitter.py` | drop "multibranch" qualifier — **TBD during move: merge with `genkey_builder.py`?** |
| `olga/log_summary.py` | `olga/log_reader.py` | unify reader vocabulary |
| `olga/results.py` | `olga/results.py` | keep plural |
| `olga/toolchain.py` | `olga/toolchain.py` | keep |
| `case.py` | `olga/case_runner.py` | drives OLGA cases; **2227 lines — splits later in a separate refactor** |
| `network_spec.py` | `olga/network_builder.py` | builds OLGA-bound network specs |
| `chain.py` | `olga/chain_runner.py` | runs chained OLGA cases |
| `wave.py` | `olga/wave_runner.py` | runs case waves |
| `usage.py` | `olga/usage_logger.py` | logs OLGA license usage |
| — | `olga/_internal.py` | placeholder for shared private helpers |

## `fabot/dashboard/` — user dashboard app

| Current | New | Note |
|---|---|---|
| `dashboard/app.py` | `dashboard/app.py` | FastAPI entry |
| `dashboard/__main__.py` | `dashboard/__main__.py` | keep |
| `dashboard/explorer.py` | `dashboard/explorer.py` | UI feature |
| `dashboard/network.py` | `dashboard/network_view.py` | distinguish from domain network |
| `dashboard/topology_view.py` | `dashboard/topology_view.py` | already role-suffixed |
| `dashboard/runs_index.py` | `dashboard/runs_index.py` | "index" is the role |
| `dashboard/process_monitor.py` | `dashboard/process_monitor.py` | keep |
| `dashboard/tail.py` | `dashboard/log_tailer.py` | role suffix |
| `dashboard/eta.py` | `dashboard/eta_estimator.py` | role suffix |

## `fabot/reporting/` — analysis composition (uses `tools/` to build studies)

| Current | New | Note |
|---|---|---|
| `studies/cases.py` | `reporting/case_study_runner.py` | composes tools into a study |
| `studies/collect.py` | `reporting/result_collector.py` | aggregator |
| `studies/requests.py` | `reporting/study_request.py` | data model; singular |

## Package-root entry points (unchanged)

| Current | New | Note |
|---|---|---|
| `cli.py` | `cli.py` | stays at root |
| `mcp/cli.py` | `mcp/cli.py` | stays at root |
| `mcp/server.py` | `mcp/server.py` | stays at root |

## Untouched by this refactor

- `tests/` — internal layout follows source loosely; no enforced 1:1
- `examples/` — reference projects
- `scripts/` — keeps templates and scaffolding (`case_template*.json`, `*_template.py`, `project_template/`, `synthetic_tieback.py`); only `plot_topology.py` and `verify_multibranch_emit.py` move to `tools/`
- `.github/` — agent definition + 24 instruction packs; updated as the **final** step after paths stabilize

---

## Open questions for v2

1. `olga/usage_logger.py` — is OLGA license usage the only thing it logs, or is it more general? If general, it could live in `tools/` instead.
2. `genkey_builder.py` + `genkey_emitter.py` — keep separate or merge? (deciding during the move)
3. Anything else you want to surface?

## Free-form notes
