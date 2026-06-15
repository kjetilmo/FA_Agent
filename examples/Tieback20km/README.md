# Tieback20km — reference case

A 20 km subsea oil tieback with a steep riser to a topside facility,
covering a life-of-field production decline from plateau to late-life.
This is a **reference case for testing** — the geometry and operating
points are defined here once and reused by studies that need a
representative full-scale tieback.

## Narrative (as given)

> A 20 km tieback in 300 m water depth to a riser base at 200 m water
> depth, and a riser to a topside facility 40 m above sea level with
> a 1st-stage separator operating at 25 bara. The available flowing
> wellhead pressure is 150 bara max. Production profile goes from
> 30 000 bbl/d oil to 5 000 bbl/d on a typical decay while water
> production increases, keeping total liquid production constant at
> 30 000 bbl/d. GOR is 150 Sm³/Sm³, constant.

## Derived parameters

### Geometry

| Element | Value | Notes |
|---|---|---|
| Flowline length | 20 000 m | along-seabed |
| Flowline depth (subsea wellhead) | -300 m | inlet end |
| Flowline depth (riser base) | -200 m | outlet end |
| Net flowline elevation rise | +100 m over 20 km | average inclination ≈ +0.286° |
| Riser length | 240 m | from -200 m to +40 m above sea level |
| Riser inclination | +90° | vertical |
| Total length | 20 240 m | flowline + riser |

For studies that need a real bathymetry profile, see
[bathymetry-input.json](bathymetry-input.json) (a 2-point linear
seabed is supplied; replace with a real survey when available).
Otherwise the case JSONs in this folder use a pre-baked 2-pipe
geometry: `flowline (20 km @ +0.286°) + riser (240 m @ 90°)`.

### Pipe specs (defaults — override per study)

| Field | Value | Source |
|---|---|---|
| `inner_diameter_m` | 0.254 (10") | typical tieback ID; **size in any sizing study** |
| `wall_thickness_m` | 0.018 | typical for 300 m water depth |
| `roughness_m` | 5 × 10⁻⁵ | bare carbon steel |
| `u_value_W_m2K` | 2.5 (flowline) / 8.0 (riser) | flowline = 5-layer wet insulation; riser = single-layer GSPU (heuristics pack) |
| `ambient_temperature_C` | 4.0 (flowline) / 10.0 (riser) | seabed / sea surface average |

### Boundary conditions (life-of-field)

Conversions used throughout:
- 1 bbl = 0.158 987 m³, 1 d = 86 400 s
- ρ_oil = 850 kg/m³ (placeholder — set by PVT)
- ρ_water = 1025 kg/m³ (produced brine)
- ρ_gas_std = 0.85 kg/Sm³ (assumed light gas, MW ≈ 20)
- Wellhead T = 75 °C (typical for 300 m water depth)
- Outlet P (separator) = 25 bara = 2.5 × 10⁶ Pa
- Maximum FWHP = 150 bara is a **design constraint** to check
  against the computed inlet P, not a boundary condition.

| Case | Oil [bbl/d] | Water [bbl/d] | Total liq [bbl/d] | Water cut | Q_oil [kg/s] | Q_water [kg/s] | Q_gas [kg/s] | Q_total [kg/s] | GMF |
|---|---|---|---|---|---|---|---|---|---|
| `plateau` | 30 000 | 0 | 30 000 | 0 % | 46.93 | 0.00 | 7.04 | **53.97** | **0.130** |
| `midlife` | 15 000 | 15 000 | 30 000 | 50 % | 23.46 | 28.29 | 3.52 | **55.27** | **0.064** |
| `latelife` | 5 000 | 25 000 | 30 000 | 83 % | 7.82 | 47.16 | 1.17 | **56.15** | **0.021** |

Notes:
- `BoundaryConditions.inlet_gas_mass_fraction` carries the **GMF**
  (gas vs total). The oil/water split is fixed by the PVT table —
  the `3phase.tab` placeholder may not match these water cuts;
  swap for a real PVT (`black-oil-GOR150-WC*.tab`) for any study
  that depends on the liquid split.
- Total mass flow is nearly constant across life (≈ 54–56 kg/s);
  the operating envelope is dominated by GMF, water cut, and
  back-pressure changes, not throughput.

### Fluid

`fluid_path` points to `examples/BasicCase/3phase.tab` as a
**placeholder** so the case is runnable out-of-the-box. Replace
with a project-specific PVT (matching GOR 150 Sm³/Sm³ black oil,
with the relevant water cut) before drawing engineering
conclusions.

## Files

| File | Purpose |
|---|---|
| `README.md` | This document. |
| `bathymetry-input.json` | Input for `fabot process-bathymetry`. 2-point linear seabed, 300 m → 200 m over 20 km. Replace with real survey for sizing studies. |
| `production_profile.json` | Machine-readable life-of-field operating points (the table above). |
| `case-plateau.json` | Plateau operating point (year 1). Run with `fabot run-case`. |
| `case-midlife.json` | 50 % water cut operating point. |
| `case-latelife.json` | Late-life operating point (year N). |

## Usage example

```powershell
# Run the plateau case
& 'C:\ProgramData\Anaconda3\python.exe' -m fabot.cli run-case `
    examples/Tieback20km/case-plateau.json `
    --workdir runs/<study-slug>/plateau/

# Sanity-check ΔP (multiphase coarse upper bound; heuristics pack)
& 'C:\ProgramData\Anaconda3\python.exe' -m fabot.cli estimate-pressure-drop `
    examples/Tieback20km/case-plateau.json --rho 600 --mu 2e-3 `
    --out runs/<study-slug>/plateau/estimate.json
```

For sizing or insulation studies, copy the case JSON into the study
workdir and modify `inner_diameter_m` / `u_value_W_m2K` / boundary
fields per the study playbook (Playbook B / E / F).

## Open items / residual risks

1. PVT placeholder — `3phase.tab` is generic. A black-oil PVT
   matching GOR 150 Sm³/Sm³ with variable water cut is needed for
   any study that drives a design decision. Until then, treat
   liquid split and density as approximate.
2. Bathymetry — the supplied 2-point linear profile hides any
   terrain-induced slugging or undulating-line hydrostatic
   over-counting (heuristics pack). Replace with a real survey
   before slug or holdup conclusions.
3. Pipe ID is a starting guess (10"). The smallest ID that keeps
   late-life turn-down on the **right branch** of the
   ΔP-vs-velocity bathtub (heuristics pack) and the inlet P below
   150 bara is the binding constraint — see Playbook F for the
   sizing workflow.
4. Riser-base U is a single-layer GSPU placeholder. A real riser
   spec (PIP, ETH, jacketed) needs vendor data.
5. No transient operating modes defined here (start-up, shut-in,
   blowdown). Add as separate `case-*.json` files when needed,
   following the transient idioms in the tool reference.
