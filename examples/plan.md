# Two-Well Sine Tieback Integrated FA Plan

## Study Fence

Project: `two-well-sine-tieback`  
Scope: `integrated-fa`  
Primary plan artifact: `runs/two-well-sine-tieback/integrated-fa/plan.md`

This plan covers the staged workflow for sizing, insulation screening, cooldown, conditional blowdown, and restart for a two-well subsea tieback. No OLGA cases are built or run by this plan file.

## Confirmed Basis

- Network: two wells feeding one common subsea flowline, followed by a riser to the separator.
- Total liquid rate: 40,000 stb/d across both wells.
- Well split:
  - Well A: 60%, or 24,000 stb/d liquid.
  - Well B: 40%, or 16,000 stb/d liquid.
- Water-cut envelope: initial water cut through 80% water cut.
- Liquid-volume assumption: total stock-tank liquid volume remains constant across the water-cut envelope.
- GOR: 600 scf/stb, assumed tied to stock-tank oil volume.
- Oil stock-tank density: 800 kg/m3.
- Gas specific gravity: 0.7.
- Fluid model: generic black-oil screening model.
- Hydrate curve: generic no-MEG hydrate curve.
- MEG injection: none.
- Well/source temperature: 80 degC.
- Seabed ambient temperature: 4 degC.
- Separator inlet pressure: 25 bara.
- Separator inlet elevation: 30 m above MSL, at riser top.
- Flowline length: 10 km.
- Flowline seabed profile: sine-shaped, period 5 km, amplitude 30 m.
- Water depth at flowline/riser base: 300 m.
- Maximum allowable inlet pressure: 80 bara.
- Pipe material basis: carbon steel.
- Max incidental pressure basis for screening wall selection: 300 bara.
- Corrosion allowance: 3 mm.

## Unit Conversions Used In Planning

- Total liquid rate: 40,000 stb/d = approximately 6,359 m3/d = 0.0736 m3/s at stock-tank conditions.
- Well A liquid rate: 24,000 stb/d = approximately 3,816 m3/d = 0.0442 m3/s.
- Well B liquid rate: 16,000 stb/d = approximately 2,544 m3/d = 0.0294 m3/s.
- GOR: 600 scf/stb = approximately 106.9 Sm3/Sm3.

At 80% water cut with constant total liquid volume, the stock-tank oil rate is 20% of the total liquid rate. If GOR remains tied to oil volume, the gas standard rate drops to 20% of the initial all-oil gas rate. This makes late-life water-cut cases potentially less gas-lifted and more thermally conservative.

## Geometry Interpretation

The 10 km flowline seabed profile will be generated as:

```text
z(x) = -300 m + 30 sin(2 pi x / 5000 m), for 0 <= x <= 10000 m
```

This gives two full sine periods along the flowline. Elevation is relative to MSL, with negative values below sea level.

The riser will be represented initially as an equivalent riser segment from the seabed/riser base at about -300 m MSL to the separator inlet at +30 m MSL. This is a screening representation of the catenary riser. A true catenary model would need surveyed riser coordinates, touchdown location, hangoff geometry, or arc length and shape data.

## Study Objectives

1. Size the flowline and riser so the maximum inlet pressure remains at or below 80 bara while delivering to the 25 bara separator.
2. Select a screening-level insulation specification that provides acceptable hydrate margin over the water-cut envelope.
3. Generate a relaxed transient steady-state seed before shutdown transients.
4. Evaluate cooldown after shut-in with host isolation.
5. If cooldown enters the hydrate-stable region, bracket a controlled blowdown trigger time.
6. Evaluate restart from the cooled or depressurised state while staying outside the hydrate-stable region.

## Scope And Decision Limits

This is a screening study because the fluid is a generic black-oil model and the hydrate curve is a generic no-MEG curve. The study can shortlist hydraulic IDs, insulation U-values, and operating procedures, but any design-of-record recommendation should be repeated with measured PVT and a project hydrate curve.

The first pass will keep decision variables limited to:

- Global pipe inner diameter.
- Global insulation U-value.
- Restart hold/ramp schedule after the cooled or blown-down state is known.

Per-segment pipe ID variation, per-segment U-value optimisation, detailed riser catenary mechanics, flare-network hydraulics, and closed-loop blowdown controls are outside the first-pass scope.

## Stage 1 - Project Basis Build

Create the project basis before generating cases:

- Two-source network topology with Well A and Well B tied into the common flowline.
- Sine-profile bathymetry for the 10 km flowline.
- Equivalent riser segment to +30 m MSL.
- Generic black-oil fluid definition using oil density 800 kg/m3, gas SG 0.7, and GOR 600 scf/stb.
- Water-cut operating points.
- Generic no-MEG hydrate curve.
- Boundary conditions: 80 degC sources, 25 bara separator pressure, 4 degC ambient.
- Carbon-steel wall-screening basis using 300 bara max incidental pressure and 3 mm corrosion allowance.

The basis should record that it is read-only once created. Changes to topology, shared fluid, or geometry should open a new project or a new explicit basis revision.

## Stage 2 - Sizing Screen

Recipe basis: iterative design sizing using bathymetry-driven geometry.

Primary hard constraint:

- Maximum inlet pressure <= 80 bara.

Candidate pipe sizes should be generated from a practical NPS/wall ladder. For wall screening, use carbon steel with 300 bara max incidental pressure and 3 mm corrosion allowance. The first pass should use DNV-style pressure-containment screening to convert NPS/OD to estimated flow ID. External collapse and local buckling checks should be flagged as residual risks, especially because the line is in 300 m water depth.

Proposed first-wave candidates:

- 8 in class candidate.
- 10 in class candidate.
- 12 in class candidate.
- 14 in class candidate.
- 16 in class candidate.

The exact inner diameters should be calculated from wall selection before writing `case.json` files.

Operating points for the first sizing wave:

- Initial water cut at design liquid rate.
- 80% water cut at the same total liquid volume.

If the full ID x water-cut grid exceeds the desired wave size, run the full water-cut pair on the middle and largest ID first, then refine around passing candidates.

Outputs per sizing case:

- PT scalar at inlet and outlet.
- TM scalar at inlet and outlet.
- HOL scalar or profile support for terrain-holdup checks.
- PT, TM, and HOL profiles.
- PT and TM trends at inlet, midline/cold spots, and outlet where transient follow-up is likely.
- Pressure-drop estimator comparison as a sanity check.

Sizing realism checks:

- Inlet pressure must remain <= 80 bara.
- Pressure drop per km should be compared against multiphase oil-dominated screening bands, but the acceptance limit is the 80 bara inlet-pressure cap.
- Check whether the 80% water-cut case becomes the controlling pressure case because gas standard rate falls with oil rate.
- Check whether large IDs move low-gas late-life operation into a holdup or terrain-slugging regime.

## Stage 3 - Insulation Screen

Recipe basis: insulation sensitivity.

Apply U-value globally across the flowline and equivalent riser for the first screen.

Default U-value grid:

- 0.5 W/m2K.
- 1.5 W/m2K.
- 2.5 W/m2K.
- 5.0 W/m2K.
- 10.0 W/m2K.

Indicative insulation mapping:

- 0.5 to 1.5 W/m2K: pipe-in-pipe or high-performance insulation.
- 2 to 4 W/m2K: wet insulation.
- 5 to 8 W/m2K: GSPU-type insulation.
- 30 W/m2K and above: effectively uninsulated or anti-corrosion coating only.

Thermal acceptance basis:

- Use the pressure-aware generic hydrate curve.
- No MEG injection.
- Normal-flowing cases should keep positive hydrate margin along the full profile.
- Margin >= +5 degC is comfortable for screening.
- Margin from 0 to +5 degC is conditional and should be carried as a risk.
- Margin < 0 degC is a fail for the screened operating point.

Insulation realism checks:

- Arrival temperature should decrease monotonically as U-value increases at fixed flow and water cut.
- Arrival temperature should generally be lower in the more thermally conservative late-life case if gas rate falls with oil rate.
- Pressure drop should be weakly sensitive to U-value except through density and viscosity changes.
- Heat-loss trend should scale plausibly with U-value.

## Stage 4 - Seek-Steady Seed

Recipe basis: transient relaxation before shutdown studies.

For each selected design carried into cooldown, run a transient relaxation chain from the steady case so cooldown starts from a true transient steady state.

Default relaxation sequence:

- Segment 1: 1,800 s.
- Segment 2: 3,600 s if not converged.
- Segment 3: 7,200 s if not converged.
- Segment 4: 7,200 s if still not converged, with 8 h total relaxation cap.

Convergence checks:

- Outlet pressure tail spread <= 0.5%.
- Outlet temperature tail spread <= 0.1 degC.
- Holdup tail spread <= 0.01 where relevant.
- Branch liquid-inventory drift <= 1% for downstream cooldown, blowdown, or restart.

If the relaxation does not converge within the cap, stop and diagnose oscillation, terrain slugging, or an unsuitable operating point before running cooldown.

## Stage 5 - Cooldown

Recipe basis: shut-in cooldown from relaxed steady state.

Mandatory construction:

- Shut in both well sources.
- Close an outlet ESDV at the separator side at the same shut-in time.
- Keep the line isolated from host backfeed during cooldown.
- Use the generic no-MEG hydrate curve.
- Use profile snapshots dense enough to capture cold-spot evolution.

Default assumptions:

- Source shut-in time: 60 s.
- Outlet ESDV closure time: 60 s command time with representative stroke, to be confirmed.
- Cooldown horizon: 24 h unless hydrate breach occurs clearly earlier or a longer no-touch target is supplied.

Cooldown outputs:

- Time to first hydrate-margin breach.
- Location of first hydrate-margin breach.
- Minimum hydrate margin over the run.
- PT, TM, and HOL profiles through time.
- Pressure drift after host isolation.
- Liquid inventory trend.

Cooldown realism checks:

- Trunk pressure must drift away from separator pressure after outlet ESDV closure. A flat pressure trace pinned to host pressure indicates missing or ineffective host isolation and invalidates cooldown results.
- Hydrate breach should be evaluated with pressure-aware margin, not a fixed temperature threshold.
- Cold spots should align with terrain low points, riser base effects, or high-holdup regions; unexpected breach locations should be diagnosed before blowdown.

## Stage 6 - Conditional Blowdown

Recipe basis: controlled blowdown, only if cooldown shows hydrate-margin breach within the agreed response horizon.

If cooldown does not breach the hydrate curve within the agreed horizon, blowdown should be reported as not required for hydrate protection in this screening case.

If cooldown breaches, define:

- `t_breach`: first cooldown hydrate-margin breach time.

Initial blowdown trigger candidates:

- 0.5 x `t_breach`.
- 0.7 x `t_breach`.
- 0.9 x `t_breach`.

Default blowdown assumptions, to be confirmed before execution:

- Flare backpressure: 2 bara.
- Blowdown valve stroke time: 30 s.
- Minimum acceptable hydrate margin after blowdown: +3 degC.

Blowdown outputs:

- Trigger time versus minimum hydrate margin table.
- P-T path map over the hydrate curve.
- Hydrate-margin map versus distance and time.
- Cold-spot pressure and margin versus time.
- Recommended latest safe trigger, rounded down to the nearest 15 minutes.

Blowdown realism checks:

- Candidate trigger must keep minimum hydrate margin >= 0 degC everywhere and preferably >= +3 degC.
- Outlet pressure should track the scheduled blowdown pressure.
- Check for excessive JT cooling near the blowdown valve.
- Check for high outlet holdup or liquid carry-over risk during the blowdown window.
- Check mass-balance closure over the blowdown event.

## Stage 7 - Restart

Recipe basis: adaptive restart from cooled or depressurised state.

The restart seed depends on prior results:

- If no blowdown is required, restart from the extended cooled/shut-in state.
- If blowdown is required, restart from the blown-down state.

Because the network has two massflow sources, all non-zero restart ramp steps must be source-targeted. Untargeted non-zero ramping would apply the same ramp to both sources and is not acceptable for a 60/40 well split.

Default restart strategy:

- Restart Well A and Well B simultaneously in the 60/40 split.
- Keep source temperatures at 80 degC from restart flow onward.
- Test host restart first against the 25 bara separator pressure.
- If host restart fails hydrate margin, evaluate restart against flare backpressure, then consider handover to host after warm-up.

Initial restart wave:

- Fast: no low-rate hold, 15 min ramp to design total rate.
- Medium: 30 min low-rate hold, 60 min ramp to design total rate.
- Slow: 2 h low-rate hold, 180 min ramp to design total rate.

Restart success criteria:

- Hydrate margin remains non-negative for the full transient.
- Preferred minimum margin >= +3 degC.
- Inlet pressure remains <= 80 bara.
- Inlet pressure builds smoothly during the ramp.
- No severe holdup spike or slug sweep-out coincident with a hydrate-margin excursion.

Restart outputs:

- Candidate schedule versus minimum hydrate margin table.
- P-T path over hydrate curve.
- Margin heatmap versus distance and time.
- Inlet pressure and total restart flow versus time.
- Recommended restart route: host, flare, or flare-to-host handover.

## Proposed Gate Settings

Soft gates remain `wait` unless explicitly changed later:

- Step 1 post-restate: wait.
- Step 5 post-pilot: wait.
- Per-wave gates for sizing, seek-steady, blowdown, and restart: wait.
- Step 7/8 realism and stability review: wait.
- Step 10 pre-report draft review: wait.

Hard gates cannot be pre-authorised:

- No cloud execution.
- No individual wave above 10 cases without explicit confirmation.
- Stay within the active study fence for generated study artifacts.

## First Execution Plan After This Markdown Is Approved

1. Bootstrap the project basis under `runs/two-well-sine-tieback/basis/`.
2. Generate the sine bathymetry input and processed pipe segments.
3. Generate candidate NPS/wall/ID table using carbon steel, 300 bara max incidental pressure, and 3 mm corrosion allowance.
4. Build wave-1 sizing cases under `runs/two-well-sine-tieback/integrated-fa/wave-1/`.
5. Pause before OLGA execution with the case list and expected wave size.

## Open Items Before CaseSpec Construction

- Initial water cut value, if not intended to be 0%.
- Whether GOR should be tied to oil rate across water cut, as assumed here, or held as total produced gas at constant liquid volume.
- Catenary riser profile or permission to use the equivalent riser segment for screening.
- Flare backpressure for blowdown and flare restart, if different from 2 bara.
- Required cooldown no-touch time, if different from the default 24 h screening horizon.
- Minimum stable restart rate or well turn-down floor.
