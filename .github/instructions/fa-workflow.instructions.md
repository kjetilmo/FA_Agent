---
description: Index for the FA Expert workflow packs (split by phase). Read this if you arrived via an old cross-link; otherwise jump directly to the phase pack you need.
applyTo: 'runs/**'
---

# FA Expert workflow — pack index

The original single-file workflow was split into phase-scoped packs
to keep each one short and focused. All three sit under
`runs/**` so they load together when a study is in progress; this
index exists only so legacy cross-links keep resolving.

| Phase | Steps | Pack |
|---|---|---|
| Bootstrap | 0 (fence) · 0a (project) · 1 (restate) · 2 (plan) | [workflow-bootstrap](workflow-bootstrap.instructions.md) |
| Execute + evaluate | 3 (CaseSpec) · 4 (dashboard) · 5 (run-case) · 6 (estimator) · 7 (realism) · 8 (stability) | [workflow-execute](workflow-execute.instructions.md) |
| Report + audit | 9 (plots) · 10 (report) · 11 (project hub) · 11a (project lessons) · 12 (log-usage) | [workflow-report](workflow-report.instructions.md) |

Hard MUST/NEVER rules common to all phases live in
[rules-hard](rules-hard.instructions.md). Per-study procedures live
in [fa-recipes](fa-recipes.instructions.md). Schemas in
[fa-tool-reference](fa-tool-reference.instructions.md). Physics
constants and acceptance bands in
[fa-heuristics](fa-heuristics.instructions.md).

## Cross-cutting topics — where they moved

| Topic | New home |
|---|---|
| Scope fence (writable / forbidden / wave-size gate) | `workflow-bootstrap` |
| Async-wave / SIGINT / pilot-then-wave / streaming polling | `workflow-execute` (rule itself in `rules-hard`) |
| Realism check protocol (Tiers 1–4) | `workflow-execute` |
| Study-design pitfalls (1–6) | `workflow-execute` |
| Helper-script set per study | `workflow-execute` |
| Profile-plot protocol + plot catalogue + inline-figures rule | `workflow-report` |
| Report markdown template | `workflow-report` |
| Project lessons learned maintenance | `workflow-report` |
| Published-report rollback protocol | `workflow-report` |
| Constraints / refusal patterns | `rules-hard` |
