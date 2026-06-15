---
description: Recipe C — Hydrate / wax screening. Use when the user asks about cold-end risk — whether throughput stays warm enough at arrival, or whether profile temperature drops below a hydrate or wax threshold.
applyTo: 'runs/**'
---

# Recipe C — Hydrate / wax screening

**Use when** the user asks about cold-end risk — typically whether a
proposed throughput stays warm enough at arrival, or whether profile
temperature drops below a hydrate or wax threshold.

**Output requests:**
- `scalars`: TM at every pipe boundary (use the heuristic-pack
  pattern to populate the profile densely).
- `profiles`: TM and HOL.
- `trends`: TM at `outlet`.

**Realism checks:**
- Temperature monotonically decreasing from inlet (no warming inside
  a passively-cooled pipe — flag if found).
- Apply the hydrate threshold from
  [fa-heuristics](fa-heuristics.instructions.md) to the
  arrival temperature **and** the profile minimum.
- Apply the WAT placeholder (30 °C) to the profile minimum; clearly
  state the placeholder nature.

**Reporting addition:** include a small table of (pipe_index,
TM_arrival, TM_inlet_to_pipe) so the user can see where the
temperature crosses the threshold, if anywhere.
