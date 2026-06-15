# OLGA integration

## Install assumptions

| | Path |
|---|---|
| OLGA | `C:\Program Files\Schlumberger\Olga 2025.1.2\` |
| OLGA-S | `C:\Program Files\Schlumberger\OLGA-S 2025.1.2\` |
| Batch driver | `Olga 2025.1.2\opi.exe` |
| License env var | `SLBSLS_LICENSE_FILE` (network license servers) |

`Toolchain.discover()` walks these locations; pass a custom `Toolchain`
to `OpiBatchAdapter` if your install lives elsewhere.

## Local-only execution

`OpiBatchAdapter` is local-only by design. The OLGA cloud (PTS)
submission switches `/k`, `/cloud`, `/token` are blocked in two
places: in the constructor (rejected from `extra_args`) and in the
final argv before `subprocess.run`.

If local OLGA exits with recognizable license-checkout wording, the
adapter waits and retries the same `opi.exe` run every 30 s. The default
cap is 30 attempts; after that it raises `OpiLicenseUnavailable` so the
wave stops cleanly instead of waiting forever for a network token.

## How a `CaseSpec` becomes a `.genkey`

```mermaid
sequenceDiagram
    participant RC as fabot.olga.case_runner.run_case
    participant SC as SteadyCase
    participant GB as GenkeyCaseBuilder
    participant FS as Filesystem
    participant OPI as opi.exe

    RC->>RC: _materialize(spec) - Network/OperatingPoint/Fluid
    RC->>RC: _required_trend_points(spec)
    RC->>SC: SteadyCase(name, network, fluid, op, extras)
    RC->>GB: write_steady(case, workdir)
    GB->>FS: name.genkey + 3phase.tab copy
    GB-->>RC: GeneratedCase
    RC->>OPI: opi.exe /t 4 /p Normal /l name.olgalog name.genkey
    OPI->>FS: name.tpl, name.ppl, name.olgalog
    OPI-->>RC: returncode
    RC->>FS: parse_tpl(name.tpl)
```

The builder always emits internal pipe labels `PIPE-1..PIPE-N`. There
are no user-facing pipe names in the v2 schema — `PipeSpec` instances
are positional, and their order in `CaseSpec.pipes` is the order of
the internal labels.

## TRENDDATA generation

Default trend points are PIPE-1 section 1 + last-pipe section 1. On
top, the runner threads any `(pipe, section)` pair derived from the
requested `location` strings into `SteadyCase.extra_trend_points`, and
the builder emits one extra `TRENDDATA VARIABLE=(...) PIPE="<pipe>"
SECTION=<n>` line per unique entry.

## Adapters

| Adapter | When |
|---|---|
| `OpiBatchAdapter` | Live runs (default in MCP). Cloud-safe. |
| `StubAdapter` | Unit tests. Linear pressure/temperature gradient. |

`fabot.olga.case_runner.run_case` only knows about the `OlgaAdapter` ABC; it has
no opinion on which back-end is used.

## Known limitations

- **Sparse profiles.** `ProfileRequest` arrays carry NaN for any
  segment that wasn't backed by a `TRENDDATA` line. A `.ppl` parser
  would fix this; today, add a `ScalarRequest` at any sections you
  want represented in the profile and the runner will emit the
  required trend points.
- **No transient runs.** `OlgaAdapter.run_transient` exists but the
  flat `CaseSpec` is steady-only.
