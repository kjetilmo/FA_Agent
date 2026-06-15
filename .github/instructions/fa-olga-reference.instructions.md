---
description: OLGA 2025.1.2 keyword grammar reference — what `opi.exe` accepts. Read when extending or debugging `src/fabot/olga/` emitters.
applyTo: 'src/fabot/olga/**'
---

# OLGA 2025.1.2 keyword grammar

What OLGA's genkey actually accepts. Verified against `opi.exe /c`
output on samples shipped with OLGA, plus the live-OLGA smoke runs
under `runs/_blackoil_smoke/` and `runs/spike-olga-grammar/`. The FA
agent never reads or writes raw OLGA keywords — this pack exists for
whoever extends `src/fabot/olga/genkey_builder.py` or diagnoses why a
genkey was rejected.

For the *fabot-side* schemas (what the agent fills in), see
[fa-tool-reference.instructions.md](fa-tool-reference.instructions.md).

## NETWORKCOMPONENT envelope

Both flowpaths and nodes share the same envelope:

```
NETWORKCOMPONENT TYPE=FLOWPATH, TAG=<TAG>
 PARAMETERS LABEL=<LABEL>
 BRANCH FLUID=Fluid1
 ... GEOMETRY, PIPE, TRENDDATA, PROFILEDATA, POSITION, RESERVOIRCONTACT, SOURCE ...
ENDNETWORKCOMPONENT

NETWORKCOMPONENT TYPE=NODE, TAG=<TAG>
 PARAMETERS LABEL=<LABEL>, TYPE=<MASSFLOW|PRESSURE|CLOSED|INTERNAL>, ...
ENDNETWORKCOMPONENT
```

## NODE types

| OLGA `TYPE=` | Our spec `kind` | Notes |
|---|---|---|
| `MASSFLOW` | (synthesised — see below) | Inlet boundary with prescribed mass flow. PARAMETERS carries `MASSFLOW=`, `TEMPERATURE=`, `PRESSURE=` (initial guess), `FLUID=`. |
| `PRESSURE` | `pressure` | Outlet pressure boundary. `TEMPERATURE=`, `PRESSURE=`, `FLUID=`. |
| `CLOSED` | `closed` | No flow / cap. No extra params besides `LABEL`. |
| `INTERNAL` | `junction` | Commingling junction. `FLUID=` only. **Not** named "JUNCTION" in OLGA. |

### Inlet-source promotion (critical mapping)

Our spec attaches inlet flow as a **SOURCE on a branch location**.
OLGA expresses an *inlet* boundary as a **NODE TYPE=MASSFLOW**, not a
SOURCE inside the FLOWPATH. The OLGA `SOURCE` keyword is for **mid-pipe
in-line** sources only.

Emitter rule:

- `SourceState` whose `location.pipe_index == 1, section == 1` AND
  whose resolved branch's *inlet* terminal connects to a `closed`
  node → promote the source to a `NODE TYPE=MASSFLOW` boundary on
  that node (replace `TYPE=CLOSED`). The `closed` node becomes the
  OLGA inlet boundary.
- All other `SourceState`s → mid-pipe `SOURCE` keyword inside the
  FLOWPATH, with `LABEL=`, `MASSFLOW=`, `TEMPERATURE=`,
  `GASFRACTION=`, `PIPE="PIPE-N"`, `SECTION=k`.

## CONNECTION grammar

```
CONNECTION TERMINALS = (FLOWPATH_<TAG> INLET, NODE_<TAG> FLOWTERM_<k>)
CONNECTION TERMINALS = (FLOWPATH_<TAG> OUTLET, NODE_<TAG> FLOWTERM_<k>)
```

`FLOWTERM_<k>` is **per node**, numbered 1..N in the order endpoints
attach to that node. One line per endpoint — a 3-way junction emits
3 separate CONNECTION lines, all referencing the same node with
k = 1, 2, 3.

## Junction node (commingling)

```
NETWORKCOMPONENT TYPE=NODE, TAG=NODE_2
 PARAMETERS LABEL=NODE_2, TYPE=INTERNAL, FLUID=Fluid1
ENDNETWORKCOMPONENT
```

Three connections all point at it with FLOWTERM_1, _2, _3.

## Linear IPR (`PressureDrivenSourceSpec`)

Three keywords cooperate:

```
LINEAR LABEL="<NAME>-PROD", MODELOPTION=MASS, A=0 kg/s, B=<PI> kg/s-Pa
LINEAR LABEL="<NAME>-INJ",  MODELOPTION=MASS, A=0 kg/s, B=<PI> kg/s-Pa
```

Inside the FLOWPATH:

```
POSITION LABEL="<NAME>-POS", PIPE="PIPE-N", SECTION=k
RESERVOIRCONTACT LABEL="<NAME>", \
    PRODIPR="<NAME>-PROD", INJIPR="<NAME>-INJ", \
    POSITION="<NAME>-POS", \
    PRESSURE=<reservoir P> bara, TEMPERATURE=<inflow T> C
```

The IPR equation is `q = A + B·(P_res − P_local)`, so for our
`PressureDrivenSourceSpec`:

- `A = 0`
- `B = productivity_index_kg_s_per_pa`
- `RESERVOIRCONTACT.PRESSURE = reservoir_pressure_pa`
- `RESERVOIRCONTACT.TEMPERATURE = temperature_C`
- Same LINEAR object for both PRODIPR and INJIPR (linear is symmetric).

When the case uses `COMPOSITIONAL=BLACKOIL`, append the feed keys to
the `RESERVOIRCONTACT` line:

```
FEEDNAME="<blackoil-feed>", FEEDVOLFRACTION=1 -
```

OLGA requires these on `RESERVOIRCONTACT` just as it requires them on a
blackoil pressure outlet. Omitting `FEEDNAME` fails verification at time 0.

## Tabular IPR (`InflowRelationSourceSpec`)

```
TABLE LABEL="<NAME>-TBL", \
    POINT=(dp1, q1, dp2, q2, ...), \
    XVARIABLE=DELTAP bar, YVARIABLE=FLOW kg/s
TABULAR LABEL="<NAME>-PROD", TABLE="<NAME>-TBL"
TABULAR LABEL="<NAME>-INJ",  TABLE="<NAME>-TBL"
```

**Conversion at emit time** (load-bearing): `XVARIABLE=DELTAP` means
the table is `(P_res − P_local, q)`, **not** absolute `(P_local, q)`.
Our spec `pressure_pa_table` is absolute, so:

- pick `P_res = max(pressure_pa_table)`,
- emit `dp_i = P_res − pressure_pa_table[i]` paired with
  `mass_flow_kg_s_table[i]`,
- the implied `RESERVOIRCONTACT.PRESSURE` is then `P_res`.

Document the conversion in the emitter so users get exactly the
curve they specified.

Blackoil tabular IPR uses the same `RESERVOIRCONTACT` feed suffix as
linear IPR: `FEEDNAME="<blackoil-feed>", FEEDVOLFRACTION=1 -`.

## Blackoil (parametric PVT, no `.tab`)

### Required global keys

```
OPTIONS COMPOSITIONAL=BLACKOIL, FLOWMODEL=OLGAHD[, STEADYSTATE=ON]
```

`COMPOSITIONAL=BLACKOIL` is the discriminator — `FLOWMODEL` stays
`OLGAHD`. **No `FILES PVTFILE=` line** (no `.tab` needed).

### Components and feed

```
BLACKOILCOMPONENT LABEL="Oil-Comp", TYPE=OIL, OILSPECIFICGRAVITY=0.85
BLACKOILCOMPONENT LABEL="Gas-Comp", TYPE=GAS, GASSPECIFICGRAVITY=0.75[,
        CO2MOLEFRACTION=0.1 -, N2MOLEFRACTION=0.02 -]
[BLACKOILCOMPONENT LABEL="Wat-Comp", TYPE=WATER, WATERSPECIFICGRAVITY=1.0]
BLACKOILFEED LABEL="MediumOil", OILCOMPONENT="Oil-Comp",
        GASCOMPONENT="Gas-Comp", GOR=150 Sm3/Sm3
```

`BRANCH FLUID="<feed-label>"` references the BLACKOILFEED label.

### SOURCE inside FLOWPATH (the binding constraint)

`SOURCE` with `COMPOSITIONAL=BLACKOIL` rejects bare
`MASSFLOW=...`+`GASFRACTION=...`. OLGA's verifier reports two valid
combinations:

1. **`PHASE` + `FEEDNAME` + `FEEDSTDFLOW`** — what the OLGA sample
   uses and what we emit. PHASE ∈ {OIL, GAS, WATER, LIQUID} (NOT
   THREE). `FEEDSTDFLOW` is volumetric at standard conditions in the
   chosen phase's units (Sm³/d, STB/D, etc.).
2. `GASCMASSFLOW` + `OILCMASSFLOW` + `WATERCMASSFLOW` — per-component
   mass flows. Each is a vector of length NUMBER_OF_COMPONENTS (for
   our two-component feed that's length 2). Awkward to drive; skipped.

`MASSFLOW=` combined with `FEEDNAME` is rejected ("Key FEEDSTDFLOW
must be given"). There is no `FEEDSTDMASSFLOW` keyword.

#### Mass-flow → FEEDSTDFLOW conversion

User input is `mass_flow_kg_s` + `gas_mass_fraction` (and optional
water cut). Closed form for `PHASE=OIL`:

- `rho_oil_SC   = oil_specific_gravity   * 999.014 kg/m³` (water reference)
- `rho_gas_SC   = gas_specific_gravity   * 1.2256 kg/m³` (air reference)
- `rho_water_SC = water_specific_gravity * 999.014 kg/m³`
- mass per unit oil volume at SC:
  `m_per_Vsc_oil = rho_oil_SC + GOR * rho_gas_SC + WOR * rho_water_SC`
  where `WOR = wc/(1-wc)` (water-oil ratio, by volume) and
  `GOR` is in Sm³/Sm³.
- `Q_oil_Sm3_s = mass_flow_kg_s / m_per_Vsc_oil`

For `PHASE=GAS` use
`m_per_Vsc_gas = rho_gas_SC + (1/CGR) * rho_oil_SC + WGR * rho_water_SC`
and feed `Q_gas_Sm3_s` instead, where `CGR = 1/GOR`.

The user's `gas_mass_fraction` is **redundant** under blackoil —
phase split is set by GOR + standard densities. Emitter behaviour:
ignore `gas_mass_fraction`, compute the implied GMF for sanity-check,
warn on mismatch (back-compat path).

### NODE TYPE=PRESSURE outlet under blackoil

Three accepted combinations; we emit the simplest:

```
NODE PARAMETERS LABEL=outlet, TYPE=PRESSURE,
        PRESSURE=5e6 Pa, TEMPERATURE=20 C,
        FEEDNAME="MediumOil", FEEDVOLFRACTION=1 -
```

Drop the `FLUID=`, `GASFRACTION=`, `TOTALWATERFRACTION=` keys we use
under OLGAHD-only — they belong to the `.tab` path.
`FEEDVOLFRACTION=1` means 100 % of the back-flow composition is the
named feed.

### What the blackoil emitter drops vs. tab path

- `FILES PVTFILE=` line.
- `FLUID=Fluid1` on the outlet NODE.
- `GASFRACTION=`, `TOTALWATERFRACTION=` on the outlet NODE.
- `MASSFLOW=`, `GASFRACTION=` on SOURCE.

### What stays unchanged

- `BRANCH FLUID="<label>"` — the label now points at the
  BLACKOILFEED label, not the .tab PVTTABLE LABEL.
- `WALL` / `MATERIAL` library.
- `PIPE` / `HEATTRANSFER` / `TRENDDATA` / `PROFILEDATA` blocks.
- `INTEGRATION`, `OUTPUT`, `PROFILE`, `TREND` headers.
- `CLOSED` inlet node.
- `CONNECTION` lines.

### Open / not-yet-tested under blackoil

- Multi-source MASSFLOW broadcast (existing v1 caveat) — should be
  unaffected since each SOURCE emits its own FEEDSTDFLOW value.
- LEAK / HYDROVALVE on a blackoil branch — expect to work unchanged
  (section-boundary devices, fluid-model-agnostic). Confirm in any
  Phase 6 live test.
- Restart from `.rsw` between cases (chain runs) — expect to work;
  fluid model is encoded in the genkey.
- Water-injection brine: requires a third BLACKOILCOMPONENT
  TYPE=WATER and a single-phase-water feed. Whether OLGA accepts a
  feed with GOR=0 and only a WATERCOMPONENT is untested.

## HYDROVALVE (section-boundary device)

Section-boundary device emitted **inside the FLOWPATH**. v1 emitter
supports endpoint locations only (PIPE-1 sectionboundary 1 or last
PIPE last sectionboundary). Schedule expressed inline as
`TIME=(...)` / `OPENING=(...)` arrays; STROKETIME for ramp.

The OLGA scheduling parameter on HYDROVALVE is `OPENING` (not
`VALVEOPENING`).

## LEAK (section-resident device)

Source: `Data\OPG Files\Process\Src-Leak-Choke_T\Src-Leak-Choke.opi`
(decompiled to genkey via `opi.exe /c`).

### Single-row syntax

```
LEAK LABEL="LEAK-1-1", PIPE="PIPE-1", SECTION=4, TIME=0 s, \
     BACKPRESSURE=200000 Pa, CD=1, DIAMETER=0.1779 m
```

### Scheduled opening (mirrors HYDROVALVE)

For a time-varying opening without an external CONTROL component:

```
LEAK LABEL="BD-01", PIPE="PIPE-2", SECTION=1, \
     BACKPRESSURE=500000 Pa, CD=1, DIAMETER=0.060 m, \
     TIME=(0, 30) s, VALVEOPENING=(0, 1) -
```

The scheduling parameter on LEAK is **`VALVEOPENING`**, not
`OPENING` (HYDROVALVE's name). Documented; verify in a live run if
ever changed.

### Section vs SECTIONBOUNDARY

LEAK uses `SECTION=N` (interior section number), **not**
`SECTIONBOUNDARY=N` (HYDROVALVE's idiom). Leaks attach to a section,
not the boundary between sections. For "leak at the outlet" use the
last section of the last pipe; for "leak at the inlet" use SECTION=1
of PIPE-1.

### Trend variables

```
TRENDDATA VARIABLE=GTLEAK, LEAK="LEAK-1-1"   ! kg/s, instantaneous
TRENDDATA VARIABLE=MGLEAK, LEAK="LEAK-1-1"   ! kg, cumulative removed
```

Likely siblings (untested): `GGLEAK` (gas mass rate), `GLLEAK`
(liquid mass rate). Verify before relying on them.

### CONNECTION (only when controlled externally)

```
CONNECTION TERMINALS = (CTRL_C-503 CONTR_1, FP_BRAN-1 LEAK-1-1@VALVESIG)
```

The `LEAK-X@VALVESIG` terminal is the external opening signal; if
the schedule is in-line via `TIME` / `VALVEOPENING`, no CONNECTION
is needed. Use the in-line form by default.

### LeakSpec → emitter mapping

- `LeakSpec.location` → branch + pipe + section
  (`_resolve_location`, same as `ValveSpec`).
- `LeakSpec.diameter_m` → `DIAMETER=` (required, no default —
  physically meaningful).
- `LeakSpec.backpressure_pa` → `BACKPRESSURE=` (required).
- `LeakSpec.discharge_coefficient` → `CD=` (default 1.0).
- `LeakSpec.stroke_time_s` → `STROKETIME=` (mirrors HYDROVALVE; OLGA
  may or may not honour this on LEAK — verify in a smoke test).
- `LeakSpec.schedule[i].time_s/opening` → `TIME=(...)`,
  `VALVEOPENING=(...)`.

Phase-1 LEAK emission, like HYDROVALVE, only supports the inlet
section (PIPE-1 SECTION=1) or outlet section (last PIPE last
section) of `branches[0]`. Mid-branch / multi-branch leaks land
later.

## RESTART

Source: `OLGAHelp 2025.1.2/.../keyword_CaseLevel_RESTART.htm` plus
`Introduction/OLGA2_Model_Basics/Restart_How to use.htm`.

### Writing

- **Automatic**: every OLGA run writes a `<case>.rsw` next to the
  genkey with two snapshots by default — after initialization, and
  at the final time step. No `RESTART` keyword needed.
- More snapshots: `RESTART WRITE=APPEND, DTWRITE=<s>` (or
  `WRITETIME=(...)`). `WRITE=OVERWRITE` (default) keeps only the two
  default chunks.

### Reading

- `RESTART READFILE=ON, FILE="parent.rsw"`.
- Optional `READTIME=<s>`. OLGA picks the chunk where
  `chunk_time >= READTIME + MAXDT_child`; without `READTIME` it uses
  the last chunk in the file.
- `RESTOREPOLICY=RESTOREALL` (default): TIME, SIMTIME, simulation
  speed all restored from the `.rsw`. ⇒ `INTEGRATION.STARTTIME`
  should be **left unset** on restart runs; OLGA continues from the
  parent's end time. `ENDTIME` is interpreted as absolute simulation
  time.
- `RESTOREPOLICY=USESTARTTIME`: use `INTEGRATION.STARTTIME` (or 0)
  as the new sim time after loading the restart.

### Implications for fabot

1. We don't expose a "write" flag — `.rsw` is always produced. Just
   locate `*.rsw` in `workdir` after the run and report it.
2. For restart runs (`restart_from` set):
   - Builder emits `RESTART READFILE=ON, FILE="<rsw_name>"`
     (relative reference, file is copied next to the new genkey).
   - Builder **drops** `STARTTIME` from the INTEGRATION line.
   - `INTEGRATION ENDTIME = start_time_s + relative_end_time`
     (absolute).
   - All `SOURCE TIME=(...)` and `NODE TIME=(...)` schedule entries
     are written in absolute simulation time =
     `start_time_s + user_time`.
3. `start_time_s` on `CaseSpec` is the *expected* parent end time.
   For chain runs this is set automatically from the parent's
   `end_time_s_absolute`; standalone restart runs must supply it
   explicitly.

## Open keyword questions

- `SOURCE` keyword inside a FLOWPATH for mid-pipe in-line withdrawal
  (negative MASSFLOW) — sample needed. Existing v1 emitter already
  emits `SOURCE` so we can copy that grammar; just need to confirm
  the sign convention for negative mass flow (sink). Action: convert
  `Process\Src-Leak-...` sample if available.
- `RESERVOIRCONTACT` with **only** PRODIPR (no INJIPR) for a
  production-only well.
- Time-varying `MASSFLOW` on a `NODE TYPE=MASSFLOW`. Current emitter
  uses TIME=() / MASSFLOW=() inside the SOURCE keyword; verify the
  same syntax works on a NODE.
