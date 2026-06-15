# ManifoldTwoWell

A minimal multi-branch example: two wells (A, B) commingle at a subsea
manifold, then a single trunk line carries the combined flow up a
short riser to the host platform.

## Topology

```
wellA_head (closed) ──[ branch A: 2000 m ]──┐
                                            ├── manifold (junction) ──[ branch trunk: 5000 m + 200 m riser ]── host (pressure, 80 bara)
wellB_head (closed) ──[ branch B: 1500 m ]──┘
```

Sources:

- `wellA` — MASSFLOW, 8 kg/s @ 70 °C, GMF 0.4, on `BRANCH-A:PIPE-1:1`.
- `wellB` — MASSFLOW, 6 kg/s @ 65 °C, GMF 0.6, on `BRANCH-B:PIPE-1:1`.

Outlet: PRESSURE node `host` at 80 bara, 25 °C.

## Files

- [`case.json`](case.json) — full `CaseSpec` JSON ready for
  `fabot run-case` / `validate-network`.

## Run it

```powershell
# Cheap validation (no OLGA):
& 'C:\ProgramData\Anaconda3\python.exe' -m fabot.cli validate-network examples/ManifoldTwoWell/case.json --out -

# Per-branch Darcy estimate (no OLGA):
& 'C:\ProgramData\Anaconda3\python.exe' -m fabot.cli estimate-pressure-drop examples/ManifoldTwoWell/case.json --rho 600 --mu 2e-3

# Full OLGA run (writes runs/manifold-two-well/result.json):
& 'C:\ProgramData\Anaconda3\python.exe' -m fabot.cli run-case examples/ManifoldTwoWell/case.json
```

## What to expect

- `result.per_branch` carries one `BranchKpis` block each for `A`,
  `B`, and `trunk`.
- Top-level `kpis.liquid_inventory_m3` and `kpis.total_heat_loss_W`
  are sums across the three branches.
- `kpis.mean_holdup` is length-weighted across the three branches.
- The Darcy estimator's `per_branch.trunk` reports
  `inlet_mass_flow_kg_s = 0` (the estimator does not do junction
  mixing — see the heuristics-pack note on per-branch estimation).
  The trunk's true mass flow inside OLGA is 14 kg/s (8 + 6).
