# Architecture & decision flow

A one-page conceptual map of FA Bot v2: where information lives,
how it moves between layers, and where the LLM (or a human) makes
decisions vs. delegating to the tool.

For exact schemas see [Case schema](case-spec.md); for tool
signatures see [MCP server](mcp.md). This page is the mental model
that ties them together.

## The four layers

```mermaid
flowchart TB
    subgraph A[1. Intent &mdash; the agent]
        direction LR
        A1[Pick recipe] --> A2[Build CaseSpec / ProductionProfile]
    end
    subgraph B[2. Orchestration &mdash; fabot.olga.case_runner / .profile / .chain]
        direction LR
        B1[Validate spec] --> B2[Render .genkey] --> B3[Run adapter] --> B4[Parse .tpl/.ppl/log]
    end
    subgraph C[3. Solver &mdash; OLGA via opi.exe]
        C1[Local opi.exe<br/>cloud disabled by guard]
    end
    subgraph D[4. Evidence &mdash; on disk]
        D1[result.json]
        D2[profile_*.csv / trend_*.csv]
        D3[.out / .olgalog / .live.log]
        D4[wave.manifest.json]
        D5[lineage.json / sequence.manifest.json]
    end
    A --> B
    B --> C
    C --> D
    D --> B
    B -->|CaseResult / WaveStatus| A
```

Three rules follow from this picture:

1. **The agent never reads OLGA artefacts directly** — always via a
   tool that parses + summarises. Raw paths are surfaced as
   `ArrayRef`s so the agent can pull rows on demand without
   pre-loading large CSVs.
2. **Every layer's output is JSON-serialisable.** Adapters, parsers,
   and orchestrators return Pydantic models with `extra="forbid"`,
   so contract drift surfaces as validation errors, not silent
   coercion.
3. **All evidence lives on disk before any tool returns.**
   `result.json` is written atomically, side-files are flushed,
   `wave.manifest.json` exists from the moment a wave is launched.
   That's what makes async polling cheap and idempotent.

## The case lifecycle

A single `run-case` is the atomic unit. Every other tool composes it.

```mermaid
sequenceDiagram
    autonumber
    participant Agent
    participant case as fabot.olga.case_runner
    participant olga as OpiBatchAdapter
    participant fs as workdir/

    Agent->>case: run_case(CaseSpec)
    case->>case: validate (Pydantic)
    case->>fs: render <name>.genkey
    case->>olga: launch opi.exe
    olga->>fs: .tpl / .ppl / .out / .live.log
    olga-->>case: exit code
    case->>fs: parse + write profile_*.csv, trend_*.csv
    case->>case: compute KPIs
    case->>case: evaluate_numerics(workdir)
    case->>fs: result.json (atomic)
    case-->>Agent: CaseResult { kpis, arrays, numerics_health, ... }
```

The `numerics_health` block is attached on **every** ok path — the
agent gets a verdict + raw OLGA excerpts inline, no extra round-trip
needed for the common case.

The dashboard has two result-viewing surfaces. Case detail pages link to
a lightweight output inspector at `/cases/<case>/explorer`; it reads one
case's `.tpl` / `.ppl` output without re-running the case and avoids
project topology or lineage controls. The separate Results tab
(`/results`) is the entry point for project-level analysis; it is scoped
around projects, available result data, lineage/topology affordances,
and representative network thumbnails rather than simulation status
counts. For `.ppl`
outputs it can either plot one branch at a time or use
the `CaseSpec.network` topology to stitch dense branch profiles into
source-to-pressure-outlet paths, so a manifold can be inspected as a
whole system while preserving path identity. In that topology view, the
project explorer can overlay sibling cases from the same run scope, for example
`runs/<project>/cooldown/*`, filtering to cases with matching topology
and `.ppl` output. The Results explorer also treats the first folder below a
project as a calculation group, so `steady`, `cooldown`, `blowdown`,
and `start-up` cases can be jumped between or selected together. Trend
views can concatenate selected cases onto one stitched time axis with
subtle group bands. In the Results explorer, profile snapshots use the
same stitched time axis: each case's profile is mapped onto its case
time segment so lineage selections align across trend, trace, and
profile views instead of overlaying sibling cases on one distance axis.
Rendered trace identity owns the colour, so multiple measurements from
the same case can still be separated visually. Branch identity is kept
as dash style, hover metadata, and compact legend markup. The explorer
assigns colours from the active trace selection to avoid hash
collisions, and exposes trace colour pickers for manual clarity.
Time-axis unit changes also convert the stitched case-segment
markup, so switching from seconds to hours keeps the plotted range and
case bands on the same scale.

Physical run sequences are tracked separately from those folder groups.
When `run_chain` or `continue-case` creates a restart-derived run, it
writes a per-case `lineage.json` and a sequence-level
`sequence.manifest.json`. The explorer's lineage mode follows those
records first, and falls back to inferred links only when old cases have
matching `result.json.restart_parent` / `restart_file` paths. This lets
the dashboard scroll a single physical timeline from steady production
through shutdown, blowdown, and restart without guessing from directory
names.

The project-level explorer was retired in Phase 5 (wipe + schema
break). Lineage evidence now surfaces in two places: the dashboard
tree on the landing page anchors each case under its project →
scope → wave, with inline `↳ continues …` / `→ continued by …`
badges for restart edges; and each case's `/cases/<case>/explorer`
page keeps a per-case lineage tab seeded from
`lineage_graph.build_project_graph`. Selecting a node in that
per-case graph chooses the root-to-node physical path so later UI
slices can still plot restart alternatives as separate lanes while
reusing the same stitched trend/profile payloads.

Reports stay Markdown on disk. The dashboard's Reports tab (`/reports`)
discovers project hubs (`runs/<project>/report.md`), scope reports
(`runs/<project>/<scope>/report.md`), lessons, README files, draft
plans, and nested scope Markdown such as per-wave summaries and
digests, then renders those Markdown documents to sanitized HTML on
demand. Relative links remain project-scoped: linked Markdown opens in
the report viewer, while plots and other artifacts are served through a
read-only artifact route under the same project. Report pages also scan
the current document folder for adjacent plot artifacts: image files in
`plots/` are shown as a gallery, and small CSV summaries are exposed as
embedded Plotly charts with x/y/group selectors. When report tables or
inline code spans mention a real case workdir name, the renderer links
that case reference to the case's dashboard output inspector. This keeps
the agent's reporting format versionable and plain-text while making it
browsable and inspectable from the dashboard.

## Decisions: who decides what

```mermaid
flowchart LR
    subgraph Agent[Agent decides]
        D1[Recipe choice]
        D2[Topology &amp; basis]
        D3[Pilot vs wave]
        D4[Realism judgement]
        D5[Recovery on failure]
    end
    subgraph Tool[Tool decides]
        T1[Spec validity]
        T2[OLGA invocation]
        T3[Parse / KPI extraction]
        T4[Numerics verdict]
        T5[Case classification<br/>queued/running/ok/failed]
    end
    D2 --> T1
    D3 --> T2
    T3 --> D4
    T4 --> D4
    T5 --> D5
```

The dividing line is sharp:

- **Tool decisions are mechanical** — schema validity, parse
  success, threshold-based verdicts (`ok`/`warn`/`fail`/`unknown`),
  status from file-mtime classification.
- **Agent decisions are interpretive** — is this verdict a real
  problem in context? Is the KPI plausible for this geometry? Did
  the recipe match the operator question?

The numerics layer is the canonical example: the tool says
`verdict="warn", walltime_per_simsec=0.004, n_warnings=3` and quotes
the warnings verbatim. The agent decides whether those warnings
matter for the study.

## The streaming wave loop

The pilot-then-wave pattern (see workflow Step 5) is what knits the
case lifecycle into a study:

```mermaid
flowchart TB
    Start([Study question]) --> P[Run 1 pilot case &mdash; sync]
    P --> N[check-numerics]
    N -->|verdict ok or warn| Plan[Plan the wave]
    N -->|verdict fail| Fix[Diagnose &amp; fix basis]
    Fix --> P
    Plan --> Launch[Launch run-profile / run-chain<br/>mode=async]
    Launch --> Loop{wave-status}
    Loop -->|new cases done| Report[Read result.json<br/>write report section]
    Report --> Loop
    Loop -->|all_done| Done([Final report])
```

Two properties make this safe under interruption:

- **Manifest-first.** `wave.manifest.json` is written before the
  first OLGA invocation, so `wave-status` works the moment the wave
  exists. A killed agent can resume by re-reading the manifest.
- **Per-case atomic results.** Each `result.json` is written via
  temp + rename, so a crash mid-wave leaves a consistent partial
  picture: $k$ done, $n-k$ queued, never half-written.

## Where to go next

- [Case schema](case-spec.md) — the `CaseSpec` and `CaseResult`
  models in full detail.
- [Production profiles](profile.md) — how `run-profile` materialises
  a life-of-field profile into a wave of cases.
- [MCP server](mcp.md) — the tool surface as an MCP catalogue.
- [OLGA integration](olga.md) — adapter internals and the
  cloud-execution guard.
