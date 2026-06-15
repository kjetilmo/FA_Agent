---
description: Flow-assurance heuristics — bulk fluid properties, plausible ranges, screening thresholds, and input-side sanity checks for OLGA studies.
applyTo: 'runs/**'
---

# Flow-assurance heuristics

Use these as defaults when the user has not supplied specifics. Always
state the chosen values and assumptions in any report.

## Fluid model choice — measured `.tab` vs parametric blackoil

`CaseSpec` accepts two fluid sources (exactly one):

- **`fluid_path`** — a measured `.tab` from PVTsim / Multiflash.
  The design-of-record path. Use whenever the study drives a sizing
  / insulation / blowdown decision the operator will commit capital
  to.
- **`fluid`** — a parametric `BlackOilFluid` (or one of the presets
  `light_gas_condensate()`, `medium_blackoil()`, `heavy_oil()` from
  `fabot.fluids.presets`). Native OLGA blackoil mode. Use when no
  measured `.tab` is available and the question is *screening* —
  early sizing, sensitivity sweeps, ranking candidate IDs / U-values,
  bracketing turn-down.

When the user has not specified, **default to the matching preset**
for the stated regime (oil / gas-condensate / heavy oil) and **flag
in every report** that the fluid is a screening-grade preset, not a
measured PVT. State the preset name and the GOR / γ values used.

**Refuse to issue a design-of-record recommendation off a preset
fluid.** Recipe F outcomes a / b that would commit ID, U, or
trigger times to operations require a measured `.tab` — recommend
the next stage be re-run on the operator's PVT before publishing.

Crossover sanity check: when the same nominal fluid is available as
both a `.tab` and a preset, the two should agree to within ~10 % on
arrival P, ΔP, and arrival T over a single horizontal pipe at design
rate. Larger drift means the preset's GOR / γ are not representative
of the measured fluid — flag and re-tune the preset (or switch to
the `.tab`).

## Bulk fluid properties for `estimate_pressure_drop`

Pick a single representative ρ and μ for the whole line — the estimator
is single-phase incompressible by design.

| Service | ρ [kg/m³] | μ [Pa·s] | Notes |
|---|---|---|---|
| Crude / dead oil | 850 | 5e-3 | Default if user just says "oil". |
| Light condensate / live oil | 750 | 1e-3 | Lower viscosity, lower density. |
| Water / brine | 1010 | 1.0e-3 | Use for water-injection lines. |
| Gas at line P (≈ 100 bara) | 80 | 1.5e-5 | Pressure-dependent — adjust ρ ≈ P/100·80. |
| Gas at high P (≈ 250 bara) | 200 | 2.0e-5 | Dense-phase gas. |
| Multiphase mixture (GMF ≈ 0.2) | 600 | 2e-3 | Coarse upper bound; flag in report. |
| Multiphase mixture (GMF ≈ 0.5) | 300 | 5e-4 | Coarse upper bound; flag in report. |

For multiphase service the estimator's accuracy degrades — expect the
OLGA-vs-estimate ratio to fall anywhere in 0.3–3.0. Treat the estimate as
a **sanity bound**, not a prediction.

## Plausible pressure-drop bands (rule of thumb)

| Service | Typical ΔP/km |
|---|---|
| Single-phase oil, design-rate | 5 – 90 kPa/km |
| Single-phase gas, design-rate | 1 – 30 kPa/km |
| Multiphase (oil-dominated) | 20 – 300 kPa/km |
| Multiphase (gas-dominated) | 5 – 150 kPa/km |

These are **typicality ranges**, not acceptance limits. Values
inside the band are unsurprising; values outside are worth a
sentence in the report ("ΔP/km of X is above the typical Y for
this service — driven by Z") but are *not* automatic failures.
Real systems routinely run above these bands by design (long
tiebacks, high-rate development wells, high-viscosity heavy oil).
The acceptance criteria for sizing come from the user's stated
ΔP cap or back-pressure budget, not from this table.

## Hydrate screening (no inhibitor)

Without thermodynamic inhibitor (MEG/MeOH), assume the hydrate
formation curve sits at roughly **20 °C at line pressures ≥ 50 bara**
for typical gas / gas-condensate fluids.

- `arrival_temperature_C` < 20 °C ⇒ **hydrate risk** flag.
- `arrival_temperature_C` between 20 and 25 °C ⇒ **conditional**;
  recommend MEG sizing or insulation review.
- `arrival_temperature_C` > 25 °C ⇒ **no hydrate concern at arrival**
  (still check profile minimum if available).

For oil systems with significant produced water, drop the threshold by
~5 °C to reflect lower hydrate stability.

### Pressure-aware hydrate margin (preferred over T-only)

The simple `T_arrival < 20 °C` rule above is a **proxy** — it
ignores that the hydrate boundary depends on pressure. For any
study where the pressure varies meaningfully over time or space
(cooldown, blowdown, depressurised line, deep-water riser), use
`fabot.tools.hydrate_evaluator.HydrateCurve` and the per-cell margin metric
instead. The default no-MEG curve is:

`(T_C, P_bara) = [(5, 12), (10, 22), (15, 38), (20, 70), (25, 130)]`
(`fabot.tools.hydrate_evaluator.DEFAULT_NO_MEG_CURVE`, source: this pack).

Anchored on the `~20 °C @ 50 bara` rule of thumb. **Placeholder
only**; replace with measured PVTsim / Multiflash data for any
study that drives a design decision.

Margin acceptance bands (`HydrateMarginResult.min_margin_C`):

| margin | Verdict | Action |
|---|---|---|
| ≥ +5 °C | Pass | Operationally comfortable. |
| 0 to +5 °C | Conditional | Recommend earlier blowdown trigger / inhibitor margin / insulation upgrade. Flag in report. |
| < 0 °C | Fail | Line is inside the hydrate-stable region. Mandatory mitigation: blowdown (Recipe H), MEG injection, or design change. |

A useful sanity property: the curve at typical line pressure
(50 bara) gives `T_hyd ≈ 16.9 °C` — *lower* than the 20 °C
T-only screening rule. So the T-only rule errs **safe** at line
pressure but becomes **anti-conservative** at higher line
pressures (e.g. 100 bara → T_hyd ≈ 18.5 °C; 200 bara → 22 °C).
For deepwater / high-pressure lines, always use the curve.

## Wax screening

Wax appearance temperature (WAT) is fluid-specific — if the user does
not provide it, assume **30 °C** as a placeholder.

- Profile `TM` minimum < WAT ⇒ **wax risk** flag for the affected
  segments. Recommend a WAT measurement.
- Always state that this is a placeholder, not a measurement.

## NPS vs flow ID (input-side sanity check)

`PipeSpec.inner_diameter_m` takes the literal flow ID, **not** the
nominal pipe size or the OD. A common authoring mistake is to map
NPS to ID via `NPS × 25.4`, which actually gives the OD for the
ASME B36.10 standard. Real flow ID is `OD − 2 · t_nom`, where the
wall thickness is governed (for pressure containment) by the design
pressure via DNV-ST-F101.

**Detection heuristic.** Flag
`inner_diameter_m ≈ NPS_inches × 0.0254` to within 0.1 mm on any
pipe — almost certainly OD-as-ID confusion. Stop, ask the user to
confirm `p_d` and the resulting wall, and re-derive ID with the
procedure below before drawing sizing conclusions.

### Sizing wall thickness from design pressure (DNV-ST-F101)

Use this procedure to **generate** a candidate ID list for a study
when only a design pressure is known. Confirm `p_d`, material
grade, safety class, and corrosion allowance with the user before
freezing IDs into a `CaseSpec`; if any are missing, adopt the
defaults below and state them in the report assumptions block.

**Inputs**

| Symbol | Meaning | Default if not given |
|---|---|---|
| `p_d` | Internal design pressure at the reference elevation [Pa] | **must be specified** |
| `p_e` | External (hydrostatic) pressure at deepest point [Pa] | `ρ_sw · g · h_water`, ρ_sw = 1025 kg/m³ |
| `OD` | Pipe outer diameter [m] | from NPS ladder below |
| Grade | Linepipe steel | X65 (SMYS = 450 MPa, SMTS = 535 MPa) |
| Safety class | DNV class | **Medium** (subsea production), `γ_SC = 1.138` |
| `t_corr` | Corrosion allowance [mm] | 3 mm sweet / 6 mm sour |
| `t_fab` | Fabrication thickness tolerance [mm] | `min(0.125 · t_nom, 1.0)` (UOE) |

Fixed factors (DNV-ST-F101, 2021 edition):

- Material resistance factor `γ_m = 1.15` (ULS).
- Material strength factor `α_U = 0.96` (supplementary requirement U).
- Derated strength: `f_y = (SMYS − f_y,temp) · α_U`,
  `f_u = (SMTS − f_u,temp) · α_U`. Take `f_·,temp = 0` for
  `T ≤ 50 °C`; otherwise apply the DNV derating curve
  (≈ 0.6 MPa/°C above 50 °C for C-Mn steels).
- Characteristic strength `f_cb = min(f_y, f_u / 1.15)`.

**Pressure-containment criterion** (DNV-ST-F101 §5.4.2.1):

$$
p_{li} - p_e \;\le\; \frac{p_b(t_1)}{\gamma_m \cdot \gamma_{SC}},
\qquad
p_b(t_1) \;=\; \frac{2 t_1}{D - t_1}\; f_{cb} \; \frac{2}{\sqrt 3}
$$

with the load-bearing thickness `t_1 = t_nom − t_corr − t_fab`. For
sizing, use `p_li − p_e = p_d − p_e`. The incidental check
`p_inc = 1.10 · p_d` is locally governing for most subsea systems —
re-run step 2 below with `p_inc` and pick the larger wall; if the
two land in the same wall step (the usual case for a screening
list) note it in the report and move on.

**Procedure**

1. Compute `f_cb` from grade + temperature.
2. Solve the criterion for `t_1`. Closed form (let
   `k = (γ_m · γ_SC · (p_d − p_e)) / (f_cb · 2/√3)`):
   `t_1 = k · D / (2 + k)`.
3. `t_nom = t_1 + t_corr + t_fab`. If `t_fab = 0.125 · t_nom`,
   iterate once: `t_nom ← (t_1 + t_corr) / (1 − 0.125)`, then cap
   `t_fab` at 1.0 mm.
4. **Snap up** to the next standard subsea wall step:
   `[14.3, 15.9, 17.5, 19.1, 20.6, 22.2, 23.8, 25.4, 27.0, 28.6,
   30.2, 31.8, 33.3, 34.9, 36.5, 38.1, 39.7, 41.3, 42.9, 44.5]` mm.
5. `ID = OD − 2 · t_nom,chosen`.

**Standard NPS / OD ladder** (ASME B36.10M, subsea-relevant
sizes):

| NPS | OD [mm] | NPS | OD [mm] |
|---|---|---|---|
| 6"  | 168.3 | 16" | 406.4 |
| 8"  | 219.1 | 18" | 457.2 |
| 10" | 273.0 | 20" | 508.0 |
| 12" | 323.9 | 24" | 609.6 |
| 14" | 355.6 | 30" | 762.0 |

**Collapse / buckle caveat.** At low design pressure
(`p_d ≲ 100 bara`) and deep water (`h_water ≳ 500 m`) the wall is
governed by external collapse (DNV-ST-F101 §5.4.2.3) and local
buckling, not hoop. The hoop-sized wall above will be too thin —
flag and recommend a collapse check before publishing IDs. A safe
screening lower bound while a proper collapse check is pending:
`D/t ≤ 35` for X65 in 1000 m water.

**Reference table** generated by the procedure for `p_d = 350 bara`,
X65, Medium safety class, `t_corr = 3 mm`, `t_fab = 1 mm`,
`p_e = 0` (worst case for hoop):

| NPS | OD [mm] | t_nom (DNV) [mm] | wall_chosen [mm] | ID [m] |
|---|---|---|---|---|
| 12" | 323.9 | 24.6 | 25.4 | 0.2731 |
| 14" | 355.6 | 27.0 | 27.0 | 0.3016 |
| 16" | 406.4 | 30.8 | 31.8 | 0.3428 |
| 18" | 457.2 | 34.7 | 34.9 | 0.3874 |
| 20" | 508.0 | 38.5 | 39.7 | 0.4286 |

For `p_d = 250 bara` walls drop ~one step; for `p_d = 150 bara`
they drop ~two steps (subject to the collapse caveat). Re-run the
procedure for the actual `p_d` rather than interpolating off this
table.


## Insulation U-value reference

`u_value_W_m2K` in `PipeSpec` is the overall heat-transfer coefficient
fluid-to-ambient. It is the **only** insulation knob exposed by the
schema — there is no per-layer thermal resistance model. Use this
table to map U back to a real-world insulation system when reporting:

| Insulation system | Typical U [W/m²K] |
|---|---|
| Bare carbon steel, water-side | 50 – 200 |
| Thin 3LPP / FBE anti-corrosion only (no insulation) | 30 – 80 |
| Single-layer GSPU coating, ~50 mm | 5 – 8 |
| 5-layer wet insulation, ~50 mm | 2 – 4 |
| Pipe-in-pipe with aerogel | 0.5 – 1.5 |
| Pipe-in-pipe vacuum / electrically heated | < 0.5 |

**Reporting rule** (load-bearing): every sizing KPI table must carry
a `U [W/m²K]` column, and the assumptions block must name the
coating system the U was chosen to represent (e.g. *3LPP, no
insulation, U = 50*). A reader cannot judge a sizing verdict — and
in particular cannot judge arrival-T or hydrate margin — without
this context. See the "Required basis items" rule in the recipes
pack.

Sanity properties of `total_heat_loss_W` (the integrated KPI):

- At constant flow and constant inlet/ambient T, heat loss scales
  **roughly linearly** with U for the typical subsea range (1 – 10
  W/m²K). It is *not* exactly linear because the fluid cools as it
  flows, shrinking the local ΔT — so a 10× U change typically gives
  6 – 9× heat loss, not exactly 10×.
- **Short-line caveat**: on lines where the fluid stays well above
  ambient over the whole length (typically `length_m < ~3 km` at
  modest U, or any line where `arrival_T − ambient > 0.7 · (inlet_T
  − ambient)`), heat loss can scale **near-linearly** in U — a 20×
  U change can give 18 – 19× heat loss instead of the 12 – 18× the
  general rule predicts. Mechanism: the fluid never cools enough
  for the local ΔT to shrink. Not a defect; flag in the report when
  observed.
- At constant U, heat loss **rises** with mass flow (the line stays
  warmer over a longer fraction of its length, so the area-integrated
  ΔT is larger).
- A non-monotonic response in either direction is a defect — flag and
  stop.

### (ID, U) substitution asymmetry

ID and U are **not symmetric substitutes** when meeting flow-assurance
constraints. Both appear in the arrival-T (hydrate) constraint —
larger ID gives more thermal mass per unit length, lower U gives less
heat loss — so they trade off along the hydrate-T frontier. But:

- Only **ID** appears in the friction-ΔP constraint (Δp ∝ 1/D⁵ at
  fixed flow). U has only second-order effect via temperature-
  dependent ρ/μ.
- Only **ID** appears in the liquid-sweep / `Usg_min` criterion.
  Insulation does not move gas velocity.
- U dominates the **cooldown / no-touch time** budget — cooldown
  scales as `m·c_p / (U·A·ΔT)`, so halving U roughly doubles
  cooldown time at fixed ID.

Consequence for any (ID, U) feasibility map (Recipe J): the
hydrate-T contour is **diagonal** (both axes in play), the ΔP-cap
and sweep contours are nearly **vertical** (ID-only), and the
cooldown contour (when present) is nearly **horizontal** (U-only).
A map that does not show this shape signature is a defect — flag
and investigate before publishing.

Practical implications:

- Steady arrival-T can almost always be recovered by tightening U
  *or* growing ID — these are interchangeable for the **steady**
  hydrate constraint.
- ΔP and sweep failures **cannot** be fixed with insulation; they
  bind ID directly. Do not let an arrival-T-only argument paper
  over a sweep failure on a small ID.
- Cooldown failures **cannot** be fixed with ID; they bind U
  directly (insulation upgrade or active heating).

## Holdup-vs-inclination expectations

| Inclination | Expected `HOL` behaviour |
|---|---|
| Horizontal (≈ 0°) | Stratified-to-slug, `HOL` typically 0.05 – 0.4 at moderate GMF. |
| Slight uphill (1 – 5°) | Liquid accumulation; `HOL` rises sharply, can exceed 0.7. |
| Steep uphill (> 10°) | Slugging likely; `HOL` 0.3 – 0.8. |
| Downhill | `HOL` drops; stratified gravity-driven. |

Flag holdup > 0.9 in any segment ⇒ probable liquid blockage or input
error. Flag `HOL` exactly 0 across the whole profile ⇒ likely
single-phase flash, double-check `inlet_gas_mass_fraction`.

### When to use which holdup metric

The schema gives you three holdup numbers — they are **not**
interchangeable, and one of the most common reporting mistakes is
using the wrong one for the question being asked.

| Metric | What it represents | Use it for |
|---|---|---|
| `liquid_inventory_m3` (KPI) | Total liquid in the branch / pipe (volume integral of HOL × pipe area) | **Comparing design options** — pipe sizing, fluid choices, throughput trade-offs. This is the "how much liquid does this design hold" number, and it's what drives slug-catcher sizing, blowdown / depressurisation duration, restart liquid-handling, and life-cycle inhibitor inventory. |
| `mean_holdup` (KPI) | Length-averaged HOL across all segments | Sanity / orientation only. Useful as a single number to compare regimes between cases of *the same* geometry; less useful when comparing different IDs (the inventory matters more, mean HOL hides the volume difference). |
| `max_segment_holdup` (KPI) and the per-segment HOL profile | Worst-segment local holdup | **Routing / low-flow** analysis: locating a slug-prone trough, identifying a turn-down operating point that pools liquid in a specific dip, sizing a pig-launcher catch-receiver, deciding whether terrain modification (rerouting) would help. Also the right metric for the bathtub diagnostic. |

**Default rule for design comparisons**: lead the report with
`liquid_inventory_m3` (preferably normalised to per-km, i.e.
`inventory / total_length_m × 1000`, so designs with different
lengths remain comparable). Cite `max_segment_holdup` only when
the local concentration matters for the question.

**Default rule for sensitivity sweeps and bathtub diagnostics**:
plot `mean_holdup` against the swept variable — it tracks the
flow-regime crossover cleanly. The per-segment HOL profile only
adds value when investigating a specific local feature (a
sub-sea trap, a riser base) that the integrated metrics can hide.

**Sizing-comparison heuristic on `liquid_inventory_m3`**:
- A 2× change in inventory between two design options is large —
  worth calling out as a slug-catcher sizing implication.
- Inventory typically scales close to ID² at fixed length and
  fixed flow regime (geometric); a stronger-than-square scaling
  with ID indicates the larger pipe is also operating closer to
  the bathtub minimum (more liquid pooling) and should be flagged.

## Profile sparsity workaround

OLGA writes profile values only at sections covered by an explicit
`TRENDDATA` line in the genkey. The library auto-adds two: PIPE-1
section 1 and the last PIPE section 1. Everything else comes back as
NaN.

To get values at intermediate sections, add `ScalarRequest`s at those
locations — each scalar location pulls a TRENDDATA line into the
genkey, which then populates the corresponding profile entry as a
side effect. Pattern:

```python
scalars = [
    ScalarRequest(name=f"p_{i}", variable="PT", location=f"PIPE-{i}"),
    ScalarRequest(name=f"t_{i}", variable="TM", location=f"PIPE-{i}"),
    for i in range(1, n_pipes + 1)
]
```

## Realism check thresholds (used by the chat-mode workflow)

When comparing OLGA `total_pressure_drop_pa` to
`estimate_pressure_drop`'s `dp_total_pa`:

- Ratio in **0.5 – 2.0** ⇒ pass.
- Ratio in **0.33 – 3.0** ⇒ acceptable; note in report.
- Ratio outside **0.33 – 3.0** ⇒ flag as *suspect*; investigate sizing,
  fluid-property choice, or OLGA convergence.
- If the line has significant elevation change (Δz > 100 m), additionally
  check that the **sign** of OLGA's ΔP relative to the hydrostatic
  component is consistent with the estimator. A sign disagreement is a
  loud failure.

Regime-aware expectations for the OLGA / estimator ratio:

| Service | Expected ratio | Note |
|---|---|---|
| Single-phase liquid | 0.8 – 1.3 | Estimator is appropriate. |
| Single-phase gas | 0.7 – 1.5 | Estimator OK if ρ chosen at average P. |
| Multiphase, friction-dominated, GMF ≈ 0.2 | 1.5 – 3.5 | Estimator under-predicts; slip + interfacial drag. |
| Multiphase, friction-dominated, GMF ≈ 0.5 | 2 – 4 | Stratified-to-slug; expect ≈ 2.9× under-prediction. |
| Multiphase, gravity-dominated (low v, inclined) | 5 – 50+ | Friction estimate is meaningless; use the gravity check below. |
| Multiphase on undulating seabed (sub-sweep) | 5 – 20 | Estimator only sees **net** elevation change; OLGA integrates local hold-up in every uphill — the difference shows up as a high ratio that is **not a defect**. |

### Undulating / periodic seabed caveat

`estimate_pressure_drop` computes hydrostatic head as
`ρ·g·L·sin(inclination_deg)` per segment and sums it. On a
periodic seabed (sine, sawtooth, real bathymetry with multiple
hills) the positive and negative segments cancel almost exactly,
leaving only the **net** start-to-end elevation change in
`dp_hydrostatic_pa`. OLGA, in contrast, sees liquid pooling in
every trough and pays the gravity head **on every uphill** without
the matching credit on the downhill (slip + non-zero hold-up
prevent symmetry). Consequence:

- A 7 – 20× OLGA / estimator ratio on an undulating multiphase line
  is the **expected signature**, not a sizing flag.
- Compute `f_grav` from the *integrated absolute* uphill head if you
  need a meaningful gravity-vs-friction split on such lines —
  `sum(max(0, ρ·g·L·sin(θ)))` instead of the signed sum.
- Always flag the case in the report as "estimator under-counts
  hydrostatic on undulating profile — apply integrated-uphill
  correction".

## KPI sparsity caveat (single-pipe cases)

`total_pressure_drop_pa`, `pressure_drop_per_km_pa`,
`arrival_pressure_pa`, and `arrival_temperature_C` in the KPI block are
all computed from the per-segment profile. On a **single-pipe case**
the default trend points (PIPE-1 sec 1, last PIPE sec 1) collapse to
the same section, so the KPI ΔP comes back as **0** and the arrival
KPIs return the **inlet** values even when the run is fine.

Workaround until the code is fixed (applies to **every** single-pipe
study):
- Always request scalars `p_in`, `p_out` (PT) and `t_in`, `t_out`
  (TM) at `inlet`/`outlet`. Use *those* values in the report —
  never the matching KPI fields.
- Compute ΔP yourself as `p_in.value − p_out.value`. State the
  override explicitly.
- For pipes longer than ~1 km, also add intermediate PT and TM
  scalars at every ~500 m (`PIPE-1:5`, `PIPE-1:10`, …) so the
  profile populates and (a) the plot script has data and (b) the KPI
  block becomes trustworthy once the code defect is fixed.
- `total_heat_loss_W`, `mean_holdup`, `max_segment_holdup`, and
  `liquid_inventory_m3` **are** trustworthy from the KPI block — they
  do not depend on the inlet/outlet section split.

## Empty-trends defect (CLI hard requirement)

`fabot.olga.case_runner` post-processing fails silently when `"trends": []` is
empty: OLGA runs to completion (you'll see `*.tpl`, `*.ppl`, `*.out`,
and the OLGA log say "NORMAL STOP IN EXECUTION") but `result.json`
is never written and the CLI exits with **no output and a zero exit
code**. Always include at least one `TrendRequest` in every
`CaseSpec`. The default safe pair, used by the case template:

```json
"trends": [
  {"name": "p_in_t", "variable": "PT", "location": "inlet"},
  {"name": "p_out_t", "variable": "PT", "location": "outlet"}
]
```

If `result.json` is missing after a `run-case` invocation that
produced `*.tpl`, this defect is the prime suspect.

## End-time horizon vs fluid residence time (load-bearing)

OLGA's `STEADYSTATE=ON` preprocessor produces a steady seed that
can sit far from the *true* dynamic equilibrium of a long, weakly
damped line — gas-condensate tiebacks at line pressure are the
canonical case. The seed needs to be **washed out by a dynamic
integration** of at least one fluid residence time (preferably
two) before the per-segment KPIs are trustworthy. Cases that stop
at `end_time_s` shorter than the residence time can publish a
**flat, hot temperature tail** along the cold half of the line —
the fluid simply hasn't had time to traverse the pipe and
exchange heat with the wall. This artifact is **not** a PVT
defect, not a meshing defect, and not detectable from the OLGA
exit code (`status="ok"` throughout).

**Rule of thumb**: for any steady study,
`end_time_s ≥ 2 × t_residence`, where

`t_residence ≈ V_total / Q_volumetric`,
`V_total = Σ (L_i · π·D_i²/4)` over all pipes,
`Q_volumetric ≈ ṁ / ρ_avg`.

For dense gas at line pressure (ρ ≈ 80 kg/m³) the back-of-envelope
shortcut is `t_residence [s] ≈ length [km] × 140` at typical
high-pressure tieback velocity (~7 m/s). A 91 km, 14″ gas line at
73 kg/s integrates to t_res ≈ 13 000 s, so `end_time_s` must be
≥ 26 000 s — the case-builder default of 600 s is a 50× shortfall
on such a line.

The runner emits a residence-time advisory in
`CaseResult.warnings` when `end_time_s < 2 × t_res` for cold
steady cases (`fabot.tools.residence_estimator.estimate_residence_time`); take it
seriously. Override with `--end-time-s` (or update the
`CaseSpec`) and rerun before reading any thermal KPI.

When a case has already run and only the integration horizon was
short, **continue the case rather than rerunning from cold** —
the STEADYSTATE re-seed is the expensive phase, and the `.rsw`
captures the converged state already paid for. Use:

```powershell
& 'C:\ProgramData\Anaconda3\python.exe' -m fabot.cli continue-case `
    runs/<scope>/<case>/ --extra-time-s 14400
```

This drops the new continuation into `<case>-cont/` and leaves
the original artifacts untouched (so the rollback story is
preserved).

## Numerics tuning

Two knobs on `CaseSpec` (and the `PipeSpec` it carries) let you
override the OLGA integrator and the spatial grid. **Defaults
reproduce today's behaviour byte-for-byte** — only deviate when
the study calls for it.

### Defaults

| Knob | Field | Default | OLGA keyword |
|---|---|---|---|
| Max time step | `numerics.max_dt_s` | `null` ⇒ 5.0 s steady, `max(1.0, end_time_s/200)` transient | `MAXDT` |
| Min time step | `numerics.min_dt_s` | 0.001 s | `MINDT` |
| Initial time step | `numerics.dt_start_s` | 0.01 s | `DTSTART` |
| Section length | `PipeSpec.section_length_m` | `null` ⇒ 100 m | `NSEGMENT = max(1, round(L/s))` |

Ordering rule: `min_dt_s ≤ dt_start_s ≤ max_dt_s` (when set).

### When to tighten

| Study | Recommended override | Reason |
|---|---|---|
| Valve stroke (Recipe H, schedule with `stroke_time_s`) | `max_dt_s ≤ stroke_time_s / 5` | Capture the closing curve; otherwise MAXDT skips over the stroke. |
| Blowdown / depressurisation | `max_dt_s ≤ 0.5 s` during the active stroke window | JT cooling and choked flow have characteristic times under 1 s. |
| Hydrate-margin study at the cold spot (Recipe H deliverable 1) | `section_length_m ≤ 25 m` on the cold-spot pipe(s) | The breach contour location matters; 100 m sections smear it. |
| Restart from a converged steady seed (Recipe G chain) | `dt_start_s = 1.0 s` | The system is already at equilibrium; the default 0.01 s wastes the first ~50 steps re-warming up. |
| Stiff multiphase slug regime | `min_dt_s ≤ 1e-5 s` | OLGA needs the headroom; otherwise the run aborts with "MINDT exceeded". |
| Long steady seek (Recipe G relaxation) | leave at defaults | The 5.0 s MAXDT is correct; tighter would just slow it down. |

### When NOT to tighten

- A steady run that already converges. Tighter time-step does
  nothing for steady-state — it's a transient knob.
- A long flow line (> 5 km) without a localised feature of
  interest. Halving `section_length_m` doubles cell count, doubles
  cost, and rarely changes the integrated KPIs. Refine **only**
  the pipe(s) you care about.

### Cost guard

- Runtime scales **roughly linearly in `1/MAXDT`** for transient
  cases (more time steps).
- Runtime scales **super-linearly in `1/section_length_m`** —
  more cells per pipe, plus tighter CFL forces a smaller effective
  time step. Halving `section_length_m` typically increases
  runtime by 3 – 5×, not 2×.
- Always state the chosen overrides in the report alongside the
  KPIs. A reader needs them to judge numerical convergence.

### Numerical-convergence check (Tier 1, when overrides are used)

Re-run the case with `max_dt_s` halved **or** the binding pipe's
`section_length_m` halved (one at a time). KPIs should change by
**< 5 %** between the two runs:

| KPI shift on refinement | Verdict |
|---|---|
| < 1 % | Converged. Original mesh / step is fine. |
| 1 – 5 % | Acceptable. Note in report. |
| > 5 % | Not converged. Use the refined run for the binding result; consider a third halving to confirm. |
| Non-monotone | **Defect.** The case is in a numerically-sensitive regime (slug cycling, near-CFL boundary). Investigate before trusting any of the runs. |

## Perturbation-stability check

For "heavy" rigour, re-run the case with `inlet_mass_flow_kg_s` scaled
by **±5 %** and compare KPIs:

- `total_pressure_drop_pa` should move **monotonically** with mass
  flow, with the relative change in the same order as the input change
  (≤ ~2× exaggeration). Friction-dominated lines follow ΔP ∝ v², so
  ±5 % flow → ≈ ±10 % ΔP is the expected *theoretical* response —
  call out any case that drifts far from this.
- A non-monotonic response, or > 50 % swing, is a sign of an
  ill-posed case (near a flow-regime boundary, near unstable solver
  state, near zero net flow on a steep line, etc.) — flag in report.
- A *sub-linear* response (|ΔKPI/Δinput| ≪ 1) on a multiphase line
  usually means the line is **gravity-dominated** — see next section.

## Flow-regime, liquid-sweep, and gravity-vs-friction reasoning

This is the section to consult **whenever sizing is being judged at
low velocities, on inclined/undulating lines, or on long horizontal
multiphase lines**. The single-phase ΔP/km bands above are useless in
the gravity-dominated regime — the line will look "oversized" while
actually being unable to clear liquid.

### Superficial velocities (always compute these)

For each pipe, with the OLGA scalar requests already in `result.json`,
compute (or, if `QG`/`QLT` were requested, read directly):

- Superficial gas velocity `Usg = QG / A`  [m/s]
- Superficial liquid velocity `Usl = QLT / A`  [m/s]
- Mixture velocity `Um = Usg + Usl`  [m/s]
- Cross-section `A = π·D²/4`  [m²]

If `QG`/`QLT` were not requested, estimate from the boundary inputs:
`Usl ≈ ṁ·(1−GMF) / (ρ_L·A)`, `Usg ≈ ṁ·GMF / (ρ_G·A)`. State the
estimate.

### Flow-regime screening (horizontal & near-horizontal, ±5°)

| Usl [m/s] | Usg [m/s] | Likely regime | Comment |
|---|---|---|---|
| < 0.1 | < 1 | Stratified smooth | Liquid lies on the bottom; cold spots; corrosion risk. |
| 0.1 – 1 | 1 – 10 | Stratified-wavy / slug | Normal operating regime for tiebacks. |
| < 0.5 | > 10 | Annular | Liquid film + droplets; usually OK. |
| > 1 | < 1 | Bubbly / dispersed | Liquid-dominated; treat as single-phase liquid for ΔP. |
| any | < 1 with `inclination > 1°` uphill | Liquid accumulation likely | See sweep section. |

Flag explicitly in the report if any segment falls in the first or
last row. Recommend a regime map check (Beggs–Brill or Taitel–Dukler)
in the conclusions when flagged.

### Liquid-sweep velocity (uphill segments)

Liquid will accumulate in any uphill segment where the gas cannot
push the film up the wall. As a screening criterion (Turner-style,
adapted for pipes):

`Usg_min ≈ 1.0 · √((ρ_L − ρ_G)·g·D / ρ_G)`  [m/s]

For a typical subsea gas/condensate line with ρ_L ≈ 700 kg/m³,
ρ_G ≈ 80 kg/m³, D = 0.2 m: `Usg_min ≈ 4 m/s`. Below this, liquid
accumulates in low spots and at uphill segments — terrain-induced
slugging, intermittent arrival flow, riser-base liquid hold-up.

Procedure:
1. Compute `Usg_min` for the worst (steepest uphill or largest D)
   segment with the heuristic-pack densities.
2. Compare to the **minimum** `Usg` along the profile (you may need
   to request `QG` scalars at intermediate sections to see this).
3. Flag any segment with `Usg < Usg_min` as **liquid-sweep risk**.

For oil-dominated (liquid-continuous) lines the criterion is
different — minimum mixture velocity ≈ 1 m/s to keep water entrained
and avoid stratified water at the bottom (corrosion driver). Apply
this whenever water is present and `Um < 1 m/s`.

### Gravity-vs-friction split (always do this on inclined lines)

For each pipe, decompose the OLGA ΔP into hydrostatic and frictional
parts using the estimator output:

- `dp_hydrostatic_pa` from `estimate.json` is exact (`ρ·g·L·sinθ`)
  given the chosen bulk ρ.
- `dp_friction_OLGA ≈ total_pressure_drop_pa − dp_hydrostatic_pa`.
- Define **gravity fraction** `f_grav = |dp_hydrostatic_pa| / |total_pressure_drop_pa|`.

| `f_grav` | Regime | Sizing implication |
|---|---|---|
| < 0.2 | Friction-dominated | ΔP/km bands and Darcy estimator apply; sizing on ID is meaningful. |
| 0.2 – 0.6 | Mixed | Both ID and routing matter. State both contributions. |
| 0.6 – 0.9 | Gravity-dominated | ID has weak effect on ΔP; sizing is driven by liquid sweep, not friction. **Refuse to recommend a smaller ID purely on ΔP grounds** — recommend a sweep-velocity check instead. |
| > 0.9 | Hydrostatic head only | Effectively a static column. Throughput is set by elevation, not friction. |

### Multiphase ΔP-vs-velocity minimum (the "bathtub")

For multiphase flow in any line with significant elevation change
(undulating seabed, riser, uphill flowline), the total pressure drop
as a function of mixture velocity has a **U-shape**, not a monotone
falling curve. Three branches:

| Branch | `Um` regime | What dominates ΔP | Direction of dΔP/dUm |
|---|---|---|---|
| Left  | low velocity, high holdup  | hydrostatic head from liquid pooled in low spots and uphill segments | **negative** (raising flow *lowers* ΔP) |
| Bottom | minimum, sweep-positive  | balance of gravity + friction | ≈ 0 |
| Right | high velocity, friction-dominated | wall friction (∝ v²) | **positive** (raising flow raises ΔP) |

The bottom of the bathtub typically sits in `Um ≈ 1 – 3 m/s` for
oil-dominated multiphase tiebacks at moderate inclination, and at
`Usg ≈ Usg_min` for gas-condensate lines. **Operating on the left
branch is bad practice**:

- ΔP increases as throughput drops — so a turn-down command
  *raises* the back-pressure on the wells.
- Holdup builds (HOL > 0.5 across long sections) — terrain slugging
  and intermittent arrival flow.
- The system has a **negative-stiffness** working point: small flow
  perturbations are amplified by the rising ΔP, sometimes enough to
  shut the wells in.

The right branch is normal sizing territory. The minimum is the
*latest* operating point you should accept; conservative practice
puts the worst-case turn-down at **1.3 – 1.5 × the velocity at the
ΔP minimum**, so all expected flow rates sit on the right branch
with margin.

#### Diagnostic — `dp_vs_velocity` sweep

To locate the minimum, sweep `inlet_mass_flow_kg_s` over a range
that brackets the suspected minimum (typically the design point and
half/double of it) — **5 – 7 points log-spaced** are plenty. Use a
fixed pipe geometry; vary only flow. For each point read `p_in`,
`p_out`, then plot:

- x: `Um` (or `Usl + Usg`) at the inlet, m/s.
- y1: `ΔP_total = p_in − p_out`, bar.
- y2 (twin axis): `mean_holdup` from the KPI block.

Read directly off the plot:

- The flow rate at the minimum ΔP — `Um_min`.
- The **left branch** — every point with `dΔP/dUm < 0`. Mark it as
  forbidden in the report.
- The **HOL crossover** — the holdup typically jumps from < 0.3 to
  > 0.5 within one or two flow steps either side of the minimum.
  This is the cleanest diagnostic when ΔP is noisy.

#### Sizing implications

When the user asks for a pipe ID at a given duty:

1. Run the dp-vs-velocity sweep at the **smallest plausible ID**
   first. If the design point sits on the *left* branch, the ID is
   already too small — friction is fine but liquid is pooling.
   Move ID up.
2. At each candidate ID, check that the **lowest expected flow
   rate** sits at `Um ≥ 1.3 × Um_min` (right branch, with margin).
   That is the binding constraint on ID, not the design-rate ΔP.
3. The smallest ID that places turn-down on the right branch with
   margin is the recommended ID. Going smaller saves nothing
   because ΔP rises anyway (left branch); going larger costs
   capex without ΔP benefit.

This rule supersedes the naive "smallest ID with ΔP ≤ cap" rule
on every multiphase line with elevation change. State it
explicitly in the report when applied.

### Low-velocity gating rule

If, on the **design** case, *any* pipe has `Um < 1 m/s` **or**
`f_grav > 0.6` **or** `Usg < Usg_min` (gas service), then before
giving any sizing or throughput recommendation:

1. Quote the offending value(s) explicitly.
2. State which regime the line is in.
3. Run a sensitivity sweep on `inlet_mass_flow_kg_s` *upward* to find
   the throughput that brings the line back into a friction-dominated,
   sweep-positive regime (Recipe D, swept variable = mass flow).
4. The recommendation must be the larger of (a) the user's target
   throughput and (b) the regime-recovery throughput from step 3 —
   or an explicit "this line is mis-sized for the duty" verdict.

This rule overrides the bare "ΔP looks small, line is fine"
conclusion that the friction-only checks would otherwise produce.

## Transient slug / surge analysis methodology

When the user asks for slug-flow loads — surge into the inlet
separator, riser-top bend reaction, separator level swing,
arrival-flow oscillation amplitude — a *steady* run is not enough.
Steady KPIs (`max_holdup`, `mean_holdup`) only flag that *some*
liquid is pooling; they do not size the surge. Use the protocol
below.

### Sim end-time: cover ≥ 6 expected slug periods

Severe-slugging periods on tieback risers run **30 – 90 min** for
typical tropical-to-North-Sea geometries (riser 100 – 400 m, oil-
dominated multiphase). Pick `end_time_s` so that:

- Drop the first **1 hour spinup** (initial-condition transient).
- Retain at least **6 full slug cycles** in the analysis window —
  i.e. ≥ 6 × expected period, plus the spinup.
- For unknown period: **24 h** is the safe default for a riser
  slug screen. 4 h or shorter is **too short** — a quiet 1 h
  sample on a 50 min-period system can read zero slugs and miss
  the regime entirely. (Ask Tyrving wave-D v2: the original 4 h
  end-time mis-classified the 10" line as slug-free; the 24 h
  re-run found 4 slugs / 4 h at 50 min period.)

### Worst-window sliding analysis

Quoting "the last 1 h" of a 24 h trace is brittle — slug bursts
cluster in time. Instead:

1. Drop the spinup hour.
2. Slide a **4 h window** (one cycle for the longest plausible
   period × ~4) across the remainder in **30 min steps**.
3. For each window, compute peak-to-peak cumulative ΔV under the
   steady-drain assumption (`ΔV(t) = ∫₀ᵗ (Q(τ) − ⟨Q⟩) dτ`).
4. Pick the window with the largest p-p ΔV. Report its `[t₀, t₁]`
   in the table; this is the worst-surge bracket.

This is robust to where the slug train happens to land in the
24 h window and produces a defensible "design surge" number.

### Hysteresis slug counter (not threshold-and-connected)

A naive "samples above 1.2 × mean QLT" detector and connected-
component count merges an entire oscillation half-cycle into one
"slug" — the count is wrong, the per-slug volume is wrong, and
the inter-slug period is meaningless. Use a **hysteresis Schmitt-
trigger** instead:

- Up-cross threshold: `1.10 × mean(QLT)`.
- Down-cross threshold: `0.95 × mean(QLT)`.
- A slug starts at an up-cross and ends at the next down-cross.
- Per-slug volume: `∫_slug Q dt`. Period: time between up-crosses.

Tuned on Tyrving wave-D v2 (50 – 70 min periods, mean QLT
1 – 3 m³/s). Bands tighten / widen with mean QLT noise level —
inspect the QLT trace before applying.

### Always plot raw QLT next to cumulative ΔV

`ΔV(t)` is an integral, hence low-pass, hence visually smooth.
Reading a flat ΔV plot as "no slugging" is the standard pitfall.
Default to a **twin-axis plot per case**:

- Left y: cumulative ΔV (m³).
- Right y: raw QLT (m³/s) — same time axis.

The slug structure shows on the right axis; the engineering
surge number reads off the left. If a plot is presented with only
the integrated trace, expect a domain-question gate.

### Indicative separator level Δh = ΔV / A

Translate the surge volume into a separator-level swing for
operations:

- Δh = ΔV_pp / A, with **A = surface area** at normal liquid
  level.
- Default A: 30 m² (typical 90 m³ horizontal KO-drum at NLL
  fill ≈ 50 %). State the assumed drum geometry in every report.
- Quote Δh in mm and as % of NLL-to-HLL margin where the operator
  has supplied that margin; otherwise as % of total drum volume.

This is *indicative*, not a sloshing / dynamic-level model. The
real number depends on internals, drain dynamics, and inlet
geometry. Caveat in every report.

### Caveat — trend sampling is 10 s

`fabot` writes trends at `DTPLOT = 10 s` (hardcoded; see
`fa-internals → Trend write interval`). On a riser at 1 – 2 m/s
this aliases the slug front: instantaneous QLT peak and DAF are
**lower bounds**, while period / mean / cumulative ΔV are
reliable. Footnote every quoted peak. A 1 s re-run requires a
fabot dev-mode change.

## PID-on-flow tuning protocol

`PidControllerSpec` (PID-on-flow driving a choke opening) does not
self-tune. Eyeballing `(gain, integral_time_s, norm_range)` against
one transient is the standard way to waste a wave: under-tune and
the controller never moves the choke (wells stick at the seed
opening); over-tune and the loop overshoots with a multi-thousand-
second integral unwind. Source: `runs/north-sea-lean-gas-tieback`
*well-tubing-depletion (PID tuning pilot)* — first attempt
`Kp = 0.002, Ti = 60 s, NORMRANGE = 25` gave an AMP/NORMRANGE ratio
of 8 × 10⁻⁵ per kg/s of error (negligible kick); the retune to
`Kp = 2` overshot from 23.75 → 41 kg/s with the integral still
unwinding at sim-end.

### Always run a tuning sweep before a controlled-flow program

For any study that uses `PidControllerSpec` non-trivially (i.e.
the controller is doing real work, not just holding a seeded
opening), insert a tuning wave *before* the main program:

1. **Single-well surrogate.** Reduce the network to one branch
   carrying one controller. Multi-well manifold coupling is a
   2nd-order perturbation on the gain — the tuning that works
   on the surrogate stays usable on the full topology.
2. **6 – 10 candidates** on a coarse `(gain × integral_time_s)`
   grid spanning ~3 decades. Hold `norm_range` ≈ setpoint and
   `bias` at the seed opening.
3. **Score each case** with
   `fabot.tools.pid_tuning_scorer.score_step_response`: overshoot %,
   5 %-band settling time, steady-state error, ITAE
   (`∫ t · |error| dt`), oscillation count after `t = 200 s`, and
   saturation fraction (if the choke opening trend is available).
4. **Acceptance:** lowest-ITAE case among those that meet the
   guards in `AcceptanceCriteria` (defaults: overshoot ≤ 30 %,
   settling ≤ 600 s, oscillations ≤ 2 after `t = 200 s`).
   `select_best()` does this ranking — feed it the wave's
   `{case_name: metrics}` mapping.

The tuning wave counts against the wave-size soft gate but is
worth the budget: a 6 – 8-case surrogate sweep is far cheaper than
re-running a 40-case multi-well depletion program with a dead
controller.

### Polarity sanity check — OLGA's error sign is reversed

OLGA's PIDCONTROLLER computes `ERRVAR = MEASUREMENT − SETPOINT`,
not the textbook `SETPOINT − MEASUREMENT` (verified empirically
on `runs/north-sea-lean-gas-tieback/well-tubing-depletion`: at
`t = 0` with `MEAS = 24.83`, `SP = 23.75`, `ERRVAR` logged as
`+1.08`). Consequence for a flow-out-of-choke measurement (`GT`)
driving the choke opening directly:

- A **positive** `gain` is *positive feedback* — flow over SP
  raises the controller output, which opens the choke further,
  which raises flow more. The choke slams to 1.0 and stays there.
  Symptom: flow plateaus at the wide-open natural rate
  (`PI × drawdown`), `CONTR` reads ≈ 1.0, no oscillation — looks
  identical to saturation.
- A **negative** `gain` is the correct negative feedback for this
  configuration (flow up → output down → choke closes).

Default to `gain < 0` for "PID-on-flow → choke opening" setups.
The `PidControllerSpec.gain` docstring carries the same warning.

Always confirm polarity before re-tuning. The
`_pid_controller_block` emitter writes
`TRENDDATA VARIABLE=(CONTR, ERRVAR, INTGVAR, MEASVAR, SETPVAR)`
on every `PidControllerSpec` — these five live only in the `.tpl`
(they are not extractable as `TrendRequest` variables; the
supported set is fixed at
`PT, TM, HOL, QLT, QG, GT, GG, GL, LIQC, WATC`). Read them with
`fabot.tools.tpl_reader.read_tpl(...)` to verify:

- `MEASVAR` — the measurement OLGA actually sees.
- `SETPVAR` — the setpoint the controller is comparing against.
- `ERRVAR` — `MEASVAR − SETPVAR`.
- `INTGVAR` — the integral state (saturated unwind shows here).
- `CONTR` — the normalised controller output (0…1) feeding the
  choke.

Decision rules from the diagnostic trends:

- `CONTR` pegged at 0 or 1 with non-zero `ERRVAR` and a *positive*
  gain on a flow-driven choke → polarity flip (negate gain) before
  retuning.
- `CONTR` moves with the correct sign but the choke does not
  respond → suspect the controller-to-choke connection, not the
  sign.
- `CONTR` moves correctly and the choke responds but `ERRVAR`
  never converges → genuine tuning issue, run the tuning sweep
  above.
