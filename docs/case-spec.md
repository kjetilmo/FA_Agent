# Case schema

Everything the LLM sends and receives is defined in
[src/fabot/olga/case_runner.py](https://github.com/kjetilmo/fabot-v2/blob/main/src/fabot/olga/case_runner.py)
and [src/fabot/olga/network_builder.py](https://github.com/kjetilmo/fabot-v2/blob/main/src/fabot/olga/network_builder.py).
Both schemas are Pydantic v2 models with `extra="forbid"`; unknown
fields raise.

## `CaseSpec` — input

```python
CaseSpec(
    name="case",                      # optional
    network=NetworkSpec(              # required: branches + nodes + connections + sources
        branches=(BranchSpec(name="trunk", pipes=(PipeSpec(...), ...)),),
        nodes=(
            NodeSpec(name="src",  kind="closed"),
            NodeSpec(name="sink", kind="pressure",
                     pressure_pa=5.0e6, temperature_C=20.0),
        ),
        connections=(
            ConnectionSpec(node="src",  endpoints=(EndpointRef(branch="trunk", terminal="inlet"),)),
            ConnectionSpec(node="sink", endpoints=(EndpointRef(branch="trunk", terminal="outlet"),)),
        ),
        sources=(
            MassFlowSourceSpec(
                name="inlet_well",
                location="BRANCH-trunk:PIPE-1:1",
                mass_flow_kg_s=5.0,
                temperature_C=60.0,
                gas_mass_fraction=0.5,
            ),
        ),
    ),
    # Exactly one of:
    fluid_path=Path(".../3phase.tab"),  # measured PVT — emits FILES PVTFILE=
    fluid_label=None,                   # auto-detected if omitted
    # fluid=BlackOilFluid(...),         # parametric — emits OPTIONS COMPOSITIONAL=BLACKOIL
    end_time_s=600.0,
    scalars=(ScalarRequest(...), ...),
    profiles=(ProfileRequest(...), ...),
    trends=(TrendRequest(...), ...),
    transient=None,                   # TransientSpec for transient runs
    restart_from=None,                # Path to a .rsw seed (transient only)
    start_time_s=0.0,                 # Absolute time at which this run begins
)
```

For a single-train case there is exactly one branch, one `closed`
node at the inlet, one `pressure` node at the outlet, and one
MASSFLOW source. Multi-branch tree topologies (manifolds, looped
flowlines) just add more branches, junction nodes, and sources.

```mermaid
classDiagram
    class CaseSpec {
        +str name
        +NetworkSpec network
        +Path|None fluid_path
        +BlackOilFluid|None fluid
        +str|None fluid_label
        +float end_time_s
        +tuple~ScalarRequest~ scalars
        +tuple~ProfileRequest~ profiles
        +tuple~TrendRequest~ trends
        +TransientSpec|None transient
        +Path|None restart_from
        +float start_time_s
    }
    class NetworkSpec {
        +tuple~BranchSpec~ branches
        +tuple~NodeSpec~ nodes
        +tuple~ConnectionSpec~ connections
        +tuple~SourceSpec~ sources
    }
    class BranchSpec {
        +str name
        +tuple~PipeSpec~ pipes
    }
    class NodeSpec {
        +str name
        +Literal kind
        +float|None pressure_pa
        +float|None temperature_C
    }
    class ConnectionSpec {
        +str node
        +tuple~EndpointRef~ endpoints
    }
    class PipeSpec {
        +float length_m
        +float inner_diameter_m
        +float wall_thickness_m
        +float roughness_m
        +float inclination_deg
        +float u_value_W_m2K
        +float ambient_temperature_C
    }
    CaseSpec --> NetworkSpec
    NetworkSpec --> "n" BranchSpec
    NetworkSpec --> "n" NodeSpec
    NetworkSpec --> "n" ConnectionSpec
    NetworkSpec --> "n" SourceSpec
    BranchSpec --> "n" PipeSpec
```

### `NetworkSpec` building blocks

| Type | Required fields | Notes |
|---|---|---|
| `BranchSpec` | `name`, `pipes` | Each branch has its own pipe indexing (`PIPE-1`..`PIPE-N`). |
| `NodeSpec` | `name`, `kind` | `kind` is `"pressure"`, `"closed"`, or `"junction"`. Pressure nodes carry `pressure_pa`, optional `temperature_C` and `gas_mass_fraction`. |
| `ConnectionSpec` | `node`, `endpoints` | Each `EndpointRef` is `{branch, terminal: inlet|outlet}`. A junction collects two or more endpoints; a pressure / closed node usually collects one. |
| `MassFlowSourceSpec` | `name`, `location`, `mass_flow_kg_s`, `temperature_C` | Signed mass flow; negative = withdrawal. |
| `PressureDrivenSourceSpec` | `reservoir_pressure_pa`, `productivity_index_kg_s_per_pa` | Linear IPR. |
| `InflowRelationSourceSpec` | `pressure_pa`, `mass_flow_kg_s` (tuples) | Tabulated IPR. |

Validators reject duplicate names, dangling endpoints, missing
pressure nodes, cycles, and locations that don't resolve. Use the
`validate_network` MCP tool / CLI subcommand for a cheap pre-flight
check before spending OLGA time.

### Fluid — measured `.tab` or parametric blackoil

`CaseSpec` accepts **exactly one** of two fluid sources; setting
both or neither is a validation error.

#### Measured PVT (`fluid_path`)

The original v1 path. Point at an absolute `.tab` file produced by
PVTsim / Multiflash:

```python
CaseSpec(..., fluid_path=Path(".../3phase.tab"), fluid_label=None)
```

The genkey emits `OPTIONS FLOWMODEL=OLGAHD` and `FILES PVTFILE=...`.
Use this for design-of-record studies.

#### Parametric blackoil (`fluid`)

For screening when no measured `.tab` is available, attach a
`BlackOilFluid` directly. The genkey switches to
`OPTIONS COMPOSITIONAL=BLACKOIL, FLOWMODEL=OLGAHD` plus a
`BLACKOILCOMPONENT` / `BLACKOILFEED` library; SOURCE blocks emit
`FEEDNAME / PHASE / FEEDSTDFLOW` and the outlet PRESSURE node emits
`FEEDNAME / FEEDVOLFRACTION`.

```python
from fabot.fluids.presets import medium_blackoil

CaseSpec(..., fluid=medium_blackoil())
```

Three presets are shipped in
[`fabot.fluids.presets`](https://github.com/kjetilmo/fabot-v2/blob/main/src/fabot/fluids/presets.py):

| Preset | Regime | γ_oil | γ_gas | GOR [Sm³/Sm³] |
|---|---|---|---|---|
| `light_gas_condensate()` | `gas_condensate` | 0.78 | 0.70 | 8000 |
| `medium_blackoil()` | `oil` | 0.876 (30 °API) | 0.75 | 150 |
| `heavy_oil()` | `oil` | 0.946 (18 °API) | 0.70 | 30 |

All three accept keyword overrides (e.g.
`medium_blackoil(gor_Sm3_Sm3=200.0)`).

`BlackOilFluid` fields:

| Field | Notes |
|---|---|
| `kind` | Discriminator — fixed to `"blackoil"`. |
| `label` | Feed label echoed into BLACKOILFEED and the FLOWPATH `BRANCH FLUID=`. |
| `regime` | `"oil"` → SOURCE `PHASE=OIL`; `"gas_condensate"` → `PHASE=GAS`. |
| `oil_specific_gravity` | Dimensionless; ρ_oil_SC = γ_oil · 999.014 kg/m³. |
| `gas_specific_gravity` | ρ_gas_SC = γ_gas · 1.2256 kg/m³. |
| `gor_Sm3_Sm3` | Producing GOR; CGR = 1 / GOR for `gas_condensate`. |
| `co2_mole_fraction`, `n2_mole_fraction` | Optional gas non-HC fractions. |
| `water_specific_gravity`, `water_cut` | Optional brine. `water_cut > 0` adds a third BLACKOILCOMPONENT and emits `WATERCUT` on the feed. |

The user's `gas_mass_fraction` on each MASSFLOW source is **ignored**
under blackoil — phase split is set by GOR + standard densities.

See [examples/BlackOilQuick/](https://github.com/kjetilmo/fabot-v2/blob/main/examples/BlackOilQuick/case.json)
for a runnable case.

### Locations

`location` is a string, resolved as:

| Form | Resolves to |
|---|---|
| `inlet` | First branch, `PIPE-1`, section 1 — only when there is exactly one branch / source / pressure node. |
| `outlet` | Last branch's last pipe, last section — same single-train shorthand. |
| `PIPE-N` / `PIPE-N:section` | First branch, `PIPE-N`, given section — same shorthand. |
| `BRANCH-<name>:PIPE-<n>[:section]` | Fully-qualified — use this on every multi-branch case. |

Each pipe is split into `NSEGMENT = max(1, round(length_m / 100))`
sections.

### Variables

| Kind | Allowed |
|---|---|
| `ScalarRequest.variable` / `TrendRequest.variable` | `PT, TM, HOL, QLT, QG, GT, GG, GL` |
| `ProfileRequest.variable` | `PT, TM, HOL` |

Units: `PT` Pa, `TM` °C, `HOL` dimensionless, `Q*` m³/s, `G*` kg/s.

## `CaseResult` — output

```python
CaseResult(
    name="case",
    status="ok" | "failed",
    workdir="runs/case",
    duration_s=21.8,
    error=None,
    mode="steady" | "transient",
    start_time_s=0.0,                 # absolute time this run started
    end_time_s_absolute=600.0,        # start_time_s + end_time_s
    restart_file="runs/case/case.rsw",  # produced by every successful run
    restart_parent=None,              # the .rsw this run was seeded from, if any
    kpis={...},                       # always populated on status="ok"
    per_branch={"trunk": BranchKpis(...), ...},  # one per branch
    scalars={"p_in": ScalarValue(...), ...},
    profiles={"p_along": ArrayRef(...), ...},
    trends={"p_t": ArrayRef(...), ...},
)
```

### KPIs (always computed)

| Name | Meaning |
|---|---|
| `arrival_pressure_pa` | Pressure at the outlet node. |
| `arrival_temperature_C` | Temperature at the outlet node. |
| `total_pressure_drop_pa` | inlet PT − outlet PT. |
| `pressure_drop_per_km_pa` | Total ΔP divided by total length. |
| `max_segment_holdup` | NaN-safe max over per-segment holdup. |
| `mean_holdup` | NaN-safe mean. |
| `liquid_inventory_m3` | Σ A·L·holdup over segments with finite holdup. |
| `total_heat_loss_W` | Σ U·π·D·L·(T_seg − T_amb). |

Any KPI that can't be computed (missing data) returns `null`.

### `per_branch` — multi-branch breakdown

On a multi-branch case `CaseResult.per_branch` carries one
`BranchKpis` block per branch (same eight fields). The top-level
`kpis` block is an aggregate:

- `arrival_pressure_pa`, `arrival_temperature_C`,
  `total_pressure_drop_pa`, `pressure_drop_per_km_pa` are taken
  from the **first** branch as a back-compat proxy.
- `liquid_inventory_m3` and `total_heat_loss_W` are **summed**
  across branches.
- `mean_holdup` is **length-weighted** across branches.
- `max_segment_holdup` is the **max** across branches.

For multi-outlet topologies (manifolds, looped flowlines), lead
reports with `per_branch` rather than the aggregate.

### `ArrayRef` for profiles & trends

```python
ArrayRef(
    path="runs/case/profile_p_along.csv",
    columns=("segment_index", "PT"),
    n_rows=51,
    preview=((1.0, 9.66e6), (2.0, 9.65e6), ...),  # first 5 rows
    note="...",
)
```

Use the `read_array` MCP tool (or just open the CSV) to fetch rows
beyond the inline preview.

!!! note "Profile density"
    When OLGA writes a `.ppl` profile file, the runner reads the dense
    per-section profile for every branch. If a run does not produce a
    `.ppl`, the older sparse trend-point fallback is still used and the
    profile `ArrayRef.note` explains the limitation. The dashboard
    explorer can also stitch branch-local `.ppl` profiles into
    source-to-outlet topology paths for whole-system viewing.

## Failure mode

If the OLGA run raises, the result is returned with
`status="failed"` and `error` set; nothing else is populated. The MCP
tool does not raise — the LLM always gets a structured response.

## Restart files and chained runs

Every successful run writes an OLGA `.rsw` restart snapshot to its
workdir; the path is reported in `CaseResult.restart_file`. To seed
a transient run from that snapshot, set `restart_from=<path>` on the
next `CaseSpec` (the path must exist and end in `.rsw`, and the
spec must carry a `transient` block).

`start_time_s` is the absolute simulation time at which a run
begins. All times in `transient.schedule` and `profile_snapshots_s`
are written 0-based and the runner offsets them by `start_time_s`
when emitting the genkey. `end_time_s_absolute = start_time_s +
end_time_s` is the absolute end of the run.

Multi-stage scenarios (steady seed → shut-in → restart) are
expressed as a `ChainSpec` and run via the `run_chain` MCP tool.
The chain runner auto-wires `restart_from` and `start_time_s`
between adjacent cases and writes stitched trend / profile CSVs at
the chain root with absolute time on the first column.

### Lineage sidecars

Wrappers that create restart-derived sequences also persist explicit
lineage metadata next to the normal case artifacts:

| File | Location | Purpose |
|---|---|---|
| `lineage.json` | each case workdir | A `CaseLineage` row: sequence id, case index, stage, parent case / parent `.rsw`, this case's `.rsw`, absolute start/end times, output `.tpl` / `.ppl` paths, topology signature, status, and confidence. |
| `sequence.manifest.json` | sequence root | Ordered `CaseLineage` rows for a physical run sequence, including partial rows when a chain stops on a failed case. |

The dashboard treats calculation groups and lineage differently. Folder
groups such as `steady`, `cooldown`, `blowdown`, and `restart` are
navigation and scenario-comparison hints. Physical continuity is based
on restart metadata: the child consumes the parent's `restart_file`, the
child `start_time_s` lines up with the parent's `end_time_s_absolute`,
and the topology signature matches. Old runs without sidecars can be
indexed best-effort by matching `result.json.restart_parent` to another
case's `result.json.restart_file`; inferred links are marked
`confidence="inferred"`.
