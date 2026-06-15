# Study scaffolding templates

Copy-target templates the agent uses when standing up a new project
or scope under `runs/<project>/<scope>/`. None of these are runtime
dependencies — copy into the project / scope fence and edit, don't
import from upstream.

| Template | Purpose | Copy as |
|---|---|---|
| [`project_template/`](project_template/) | Project-level skeleton: `README.md` (asset summary), `report.md` (project hub with TOC + per-scope abstracts), `lessons-learned.md` (reusable project memory), `basis/base-case.json` (canonical `CaseSpec` seed). Used by Step 0a when bootstrapping a new project. | `runs/<project>/` |
| [`case_template.json`](case_template.json) | Single-branch steady `CaseSpec` skeleton with the standard `p_in`/`p_out`/`t_in`/`t_out` scalars and a default trend pair. Starting point for Recipe A. | `runs/<project>/<scope>/<case>/case.json` |
| [`case_template_manifold.json`](case_template_manifold.json) | Multi-branch manifold skeleton (two MASSFLOW wells → junction → trunk → host PRESSURE node). Starting point for Recipe B / F on multi-source topologies. | `runs/<project>/<scope>/<case>/case.json` |
| [`case_template_transient.json`](case_template_transient.json) | Steady seed with a `transient` block attached (shut-in / cooldown shape). Starting point for Recipe G / H. | `runs/<project>/<scope>/<case>/case.json` |
| [`run_wave_template.py`](run_wave_template.py) | **Deprecated tombstone** — the legacy per-study `run_wave.py` shell-out pattern is replaced by the library `fabot run-wave` command. The tombstone exits non-zero with usage instructions if invoked. Build a `WaveSpec` JSON, then launch with `fabot run-wave wave.json --workdir runs/<project>/<scope>/<wave>/ --workers N`. Always launch with `mode=async` per the terminal-workflow rule. | _(do not copy — use `fabot run-wave`)_ |
| [`plot_stage_template.py`](plot_stage_template.py) | Per-stage diagnostic plot helpers (bathtub ΔP-vs-ID, arrival T vs U, cooldown trend, hydrate-margin). Each scope's `summarize.py` calls these so anomalies surface before the next stage starts. | imported from the scope's `summarize.py` (or copied if local edits are needed) |
| [`build_chains_blowdown_template.py`](build_chains_blowdown_template.py) | Recipe H 4-case chain builder (seed → relax → cool → blow). One chain per (ID, trigger) pair, ready for `fabot run-chain`. Uses `LeakSpec` as the preferred flare-blowdown idiom; staged outlet-pressure remains a screening fallback. | `runs/<project>/<scope>/build_chains.py` |
| [`plot_blowdown_bracket_template.py`](plot_blowdown_bracket_template.py) | Recipe H standard plots — outlet TM trace, cold-spot P-T path over hydrate curve, margin-grid heatmap. Reads `stitched_*.csv` directly (no per-case-walk workaround). | `runs/<project>/<scope>/plot.py` |

## Standalone tools (not templates)

| Script | Purpose |
|---|---|
| [`plot_topology.py`](plot_topology.py) | Render the project topology from `basis/base-case.json`. Writes both a static PNG (matplotlib, canonical embed for `report.md`) and a self-contained interactive HTML viewer (`topology.html`, Cytoscape.js) into `runs/<project>/plots/`. The HTML viewer lets the user drag nodes when the auto-layout overlaps; clicking *Save layout* downloads `topology.layout.json` — drop it next to the PNG and rerun the script to bake the dragged positions into the static PNG. Pass `--no-html` to skip the viewer. Vendored cytoscape.min.js lives in [`_assets/`](_assets/). |

## Conventions assumed by the templates

- Case-dir naming: `id-<float>-<flow>` (sizing), `u-<float-with-p>-<flow>` (insulation), `chain-trig-<seconds>s` (blowdown bracket). Adjust the `name_parser` callbacks in `plot_stage_template.py` for other schemes.
- Standard scalars present on every case: `p_in`, `p_out`, `t_in`, `t_out` (heuristics pack KPI-sparsity caveat).
- One `TrendRequest` minimum per case (heuristics pack empty-trends defect).
- Wave / stage dirs sit immediately under `runs/<project>/<scope>/<wave>/`; cases sit one level below.

## What does NOT belong here

- One-off study scripts (`build_cases.py`, `summarize.py`, `report.md`) — those live inside the scope fence.
- Runtime library code — that lives under `src/fabot/`.
- Synthetic-data generators (`synthetic_tieback.py`, `verify_multibranch_emit.py`) are kept here for now but will move to a dedicated `tools/` folder once the script count grows.
