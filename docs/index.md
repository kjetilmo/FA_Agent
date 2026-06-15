# FA Bot v2

A thin MCP server that drives **OLGA flow-assurance studies** end-to-end.

The LLM hands the server a case description (a multi-branch `network`
of pipes + nodes + sources + connections, fluid path, which outputs
to extract). The server renders a `.genkey`, runs `opi.exe`, parses
the `.tpl` / `.ppl`, and returns KPIs and scalars inline plus CSV
side-files for any requested profiles or trends. Steady and transient
runs share one schema; multi-branch tree topologies (manifolds,
tiebacks, looped flowlines) are first-class.

```mermaid
flowchart LR
    L[LLM] -->|run_case &lpar;CaseSpec&rpar;| S[fabot.mcp.server]
    S --> R[fabot.olga.case_runner.run_case]
    R --> A[OpiBatchAdapter]
    A --> O[opi.exe]
    O --> T[.tpl / .ppl / log]
    T --> R
    R -->|CaseResult JSON| L
    R -.->|profile_*.csv<br/>trend_*.csv| F[(workdir)]
    L -->|read_array&lpar;path&rpar;| S
```

## Sixteen tools, one schema

| Tool | Purpose |
|---|---|
| `run_case` | Run a single OLGA case end-to-end (steady or transient). |
| `run_chain` | Run a sequence of cases that share a timeline via `.rsw` restarts. |
| `run_profile` | Materialise + run every selected point in a production profile. |
| `run_wave` | Run an explicit list of `CaseSpec`s under one wave dir. |
| `wave_status` | Read a `wave.manifest.json` and report per-case status (no OLGA). |
| `wave_wait` | Long-poll an in-flight async wave until it progresses or finishes. |
| `identify_critical_points` | Cheap (no OLGA) screen of a production profile. |
| `validate_network` | Cheap (no OLGA) `NetworkSpec` validation — catches topology errors before launching a run. |
| `estimate_pressure_drop` | Per-branch Darcy–Weisbach sanity bound for the same `CaseSpec`. |
| `check_numerics` | Post-hoc numerics-health verdict on a finished case dir (no OLGA). |
| `fetch_bathymetry` | Fetch a seabed elevation profile along a waypoint route. |
| `process_bathymetry` | Smooth + resample a raw seabed survey into as-built `PipeSpec`s. |
| `read_array` | Read rows from a profile/trend CSV referenced by an `ArrayRef`. |
| `scope_open` | Open (or reopen) a study scope under `runs/<project>/<scope>/`. |
| `scope_close` | Close a study scope (outcome `closed` or `aborted`). |
| `scope_status` | Read the `ScopeManifest` for a project/scope. |

That's the entire LLM-facing surface.

## Quick links

- [Architecture](architecture.md) — one-page conceptual map: layers, decisions, streaming wave loop.
- [Case schema](case-spec.md) — exact shape of `CaseSpec` (with `NetworkSpec`) and `CaseResult`.
- [MCP server](mcp.md) — how the tools behave.
- [OLGA integration](olga.md) — adapter, cloud-safety guards, pipe naming.
- [Production profiles](profile.md) — ingest, screen, and run a life-of-field profile.
- [Development](development.md) — env, tests, docs build.
