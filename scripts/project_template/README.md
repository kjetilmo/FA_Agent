# <Project name>

One-paragraph asset summary: what the project models (e.g. "two-well
manifold tieback to a host platform"), the topology in one line,
and the headline boundary conditions (line pressure, ambient T,
fluid label).

![Topology](plots/topology.png)

<!-- Bathymetry plot only when basis/bathymetry.json exists. -->
![Bathymetry](plots/bathymetry.png)

## Basis

The shared inputs for every scope under this project live in
[basis/](basis/). They are a **snapshot** taken at project
creation; treat them as read-only. Changing the fluid, topology,
or major dimensions is a new project, not an edit.

Reusable project memory lives in
[lessons-learned.md](lessons-learned.md). The agent reviews that
file at every scope closeout and records mistakes, improvements, and
ideas that should carry into later scopes or future projects.

| File | Purpose |
|---|---|
| `basis/base-case.json` | Canonical `CaseSpec` seed (geometry, topology, fluid_path). |
| `basis/pvt/<fluid>.tab` | Snapshot of the OLGA PVT table referenced by `base-case.json`. |
| `basis/bathymetry-input.json` / `bathymetry.json` | (Optional) raw seabed survey + processed `PipeSpec` list. |
| `basis/production_profile.json` | (Optional) life-of-field profile. |
| `basis/hydrate-curve.json` | (Optional) measured hydrate curve. Note `DEFAULT_NO_MEG_CURVE` here when no measurement is available. |

## Scopes

Each study scope (sizing, insulation, cooldown, blowdown,
feasibility-map, profile-sweep, transient, …) lives in its own
sub-directory and carries its own `report.md`. The project hub
[report.md](report.md) links them together with a short abstract
per scope.
