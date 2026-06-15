---
description: Recipe D — Sensitivity sweep (flow / GMF / outlet pressure). Use for "what if throughput is X higher / lower", "what if the field gets gassier", or "how does the line behave across the operating envelope".
applyTo: 'runs/**'
---

# Recipe D — Sensitivity sweep (flow / GMF / outlet pressure)

**Use when** the user asks "what if throughput is X higher / lower",
"what if the field gets gassier", or "how does the line behave across
the operating envelope".

**Steps:**
1. Identify the swept variable: one of
   `inlet_mass_flow_kg_s`, `inlet_gas_mass_fraction`,
   `outlet_pressure_pa`. Reject sweeps over more than one variable
   at a time unless the user asked for a grid.
2. Pick 3 – 5 sweep points spanning the requested range. Default
   centred on the design point: 50 / 75 / 100 / 125 / 150 % for
   mass flow; ±0.1 in steps of 0.05 for GMF; ±20 % in steps of 10 %
   for outlet P.
3. Run one `fabot run-case` invocation per point. Use distinct
   workdirs: `runs/<project>/<scope>/sweep-<var>-<value>/`.
4. Tabulate KPIs in the report; plot as ASCII table or markdown.

**Realism checks:**
- KPI monotonicity in the swept variable
  ([fa-heuristics](fa-heuristics.instructions.md)).
- Each individual case passes
  [Recipe A](recipe-a-arrival.instructions.md)'s checks.
- The OLGA-vs-estimate ratio should drift smoothly with the swept
  variable; abrupt jumps are a flow-regime crossing and worth a
  flag.
- **Multiphase flow sweeps**: ΔP is **not** monotone in
  `inlet_mass_flow_kg_s` on lines with elevation change. Expect a
  U-shape (the heuristics pack "bathtub"). When the swept variable
  is mass flow and the line is multiphase, *always* span at least
  half-to-double the design rate so the minimum is bracketed, and
  report the location of `Um_min` plus which expected operating
  points sit on the left vs right branch. A monotone-decreasing
  ΔP across the swept range means you have not gone low enough —
  extend the sweep downward.

**Note on cost:** N points · 1 case + perturbation pair on the
design point only (do not perturb every sweep point) = N + 2 OLGA
runs. Always confirm with the user before running > 10 cases
(see [rules-hard](rules-hard.instructions.md)).
