# <Project name> — flow-assurance program

- Asset: <one sentence>
- Created: <ISO date>
- Basis: [basis/base-case.json](basis/base-case.json) (fluid, topology, geometry — shared by every scope)
- Lessons: [lessons-learned.md](lessons-learned.md) (reusable mistakes, improvements, ideas)
- See [README.md](README.md) for the full asset description and basis inventory.

![Topology](plots/topology.png)

## Current scope index

| Scope | Playbook | Status | Headline finding |
|---|---|---|---|
| [sizing](sizing/report.md) | F | <not started \| in progress \| complete> | <one line> |
| [insulation](insulation/report.md) | E | <…> | <…> |
| [cooldown](cooldown/report.md) | G chain | <…> | <…> |
| [blowdown](blowdown/report.md) | H | <…> | <…> |
| [feasibility-map](feasibility-map/report.md) | J | <…> | <…> |

(Add or remove rows as scopes are created. Active and reference
scopes stay here. Move superseded, outdated, invalidated, or archived
scopes to the archive section below during Step 11b housekeeping.)

## Archive / superseded scopes

| Scope | State | Superseded by | Reason |
|---|---|---|---|
| <scope> | <superseded \| outdated \| invalidated \| archived> | replacement scope/wave or - | <why it is hidden from default dashboard views> |

(Rows here mirror scope-level `relevance.json` decisions. Wave-level
archive decisions usually stay in the scope report unless they change
the project-level story.)

## Abstracts

### sizing

≤ 3 sentences pulled from [sizing/report.md](sizing/report.md)'s
TL;DR. Updated when the scope report changes.

### insulation

≤ 3 sentences pulled from [insulation/report.md](insulation/report.md)'s
TL;DR.

<!-- Continue with one ## section per scope. -->

## Cross-scope notes

Project-wide observations that span scopes (e.g. "every scope
flagged the riser base as the binding location"; "the hydrate
curve placeholder is the dominant uncertainty across all scopes").
Optional. Durable lessons that should change future behavior belong
in [lessons-learned.md](lessons-learned.md), with links back to the
scope report or artifact that supports them.
