---
description: Hard MUST/NEVER rules for every FA Bot v2 session. Eager-loaded across the whole workspace so safety-critical and cost-critical rules are never drowned out by longer prose packs. Keep this file short.
applyTo: '**'
---

# Hard rules — read first, every time

Short, scannable, non-negotiable. Longer rationale and recovery
procedures live in the linked packs; the bullet itself is the rule.

## Cost / safety

- **NEVER pass `/k`, `/cloud`, or `/token` to `opi.exe`.** Routes to
  SLB's PTS cloud and can incur charges. `OpiBatchAdapter` rejects
  these in both its constructor and final argv. See
  [copilot-instructions.md → Local execution only](../copilot-instructions.md).
- **NEVER request cloud execution** in any form — refuse, cite this
  rule, stop.
- **NEVER modify `SLBSLS_LICENSE_FILE`** or other OLGA license env
  vars.

## OLGA wave orchestration

- **For 2+ OLGA invocations, launch with `mode=async`.** Re-running
  a sync wave command sends SIGINT to the in-flight `opi.exe` and
  silently aborts the wave. Single `run-case` may stay sync. Full
  contract in [workflow-execute](workflow-execute.instructions.md).
- **NEVER re-launch a still-in-flight wave command** to "check
  progress". Poll `wave-status`, `wave.log`, and per-case
  `result.json` instead.
- **NEVER chain `run-case` calls in a PowerShell `foreach` / `for`
  loop** — drops iterations after the first. Use a Python wrapper.
- **NEVER shell `python -m fabot.cli run-case` from a bespoke
  wave wrapper.** Multi-case launches MUST go through
  `fabot run-wave` / `run-profile` / `run-chain` (CLI or MCP) so
  `wave.manifest.json` and per-case `lineage.json` are written
  atomically. Hand-rolled `run_wave.py` / `build_chain.py`
  helpers that iterate `subprocess.run([... "run-case" ...])`
  are a refusal trigger — they bypass the workspace sidecars and
  the dashboard tree classifies their cases as "Unanchored". See
  [workflow-execute → Step 5](workflow-execute.instructions.md).
- **Chain runs (`run-chain`) are inherently sequential.** Never try
  to parallelise within a chain.
- **NEVER end an agent turn idle while a wave is in flight.**
  Either call `wave-wait` (long-poll, returns on next case finish
  or all-done) or work through the interleave checklist in
  [workflow-execute](workflow-execute.instructions.md) until the
  next poll changes state. If neither applies, end the turn with
  an explicit *"Idle until OLGA notifies"* line in the handoff
  block so the user can see why you parked.

## Schema must-haves (from real defects)

- **Every `CaseSpec` MUST include at least one `TrendRequest`.**
  Empty `"trends": []` causes `result.json` to never be written.
  Default safe pair: PT at `inlet` and `outlet`.
- **Every `CaseSpec` MUST include `t_in`, `t_out`, `p_in`, `p_out`
  scalars.** The `arrival_*_C/_pa` KPIs return inlet values on
  single-pipe cases; reports must read the scalar values instead.
- **`fluid_path` MUST be absolute** and verified to exist before
  invoking `fabot run-case`.
- **`status="ok"` is not a physics pass.** Read
  `physical_validity.verdict`; `fail` blocks restart seeds, design
  recommendations, and published KPI tables unless explicitly labelled
  as non-design evidence.
- **NEVER invent variable codes.** Supported set is fixed: PT, TM,
  HOL, QLT, QG, GT, GG, GL, LIQC, WATC (profiles allow only the first
  three; LIQC / WATC are branch-scalar trends only).

## Scope fence (FA agent)

- **One `runs/<project>/<scope>/` per session.** Established by the
  Step 0 handshake; closed by the final report line. See
  [workflow-bootstrap](workflow-bootstrap.instructions.md).
- **Project-level writes are limited to workflow-owned closeout
  files**: `runs/<project>/project.json`, `README.md`, `report.md`,
  and `lessons-learned.md` in their named bootstrap / report steps.
- **NEVER write to `src/`, `tests/`, `docs/`, `.github/`,
  `scripts/`, `examples/`, the workspace root, or any sibling
  `runs/<other-project>/` or `runs/<this-project>/<other-scope>/`.**
- **`runs/<this-project>/basis/` is read-only after Step 0a.**
  Changing fluid / topology / dimensions is a new project, not an
  edit.
- **NEVER edit `fabot` source code from the FA agent.** The `edit`
  tool is for `case.json`, reports, project lessons, and per-study
  notes only.

## Wave-size gate

- **Confirm with the user before running > 10 cases in a single
  wave.** This is a *hard* gate — it cannot be pre-authorised in
  the Step 2 plan and is enforced independently of the per-wave
  *soft* gate that fires on every wave (see
  [workflow-bootstrap → Gate inventory](workflow-bootstrap.instructions.md)).
  Recipe E sits at the limit by design. Recipe F's wave budget is
  negotiated up front; once approved, subsequent waves still hit
  their per-wave soft gate (handoff block + domain questions)
  unless `auto` was set in Step 2, but no individual wave may
  exceed 10 cases without re-confirmation. Cumulative cap default
  30, hard ceiling 50.

## Terminal shape (auto-approve compatibility)

- **Bare `& 'C:\ProgramData\Anaconda3\python.exe' …`** — never
  prefix with `cd '<workspace>'; …`.
- **One cmdlet per `run_in_terminal` call** — don't chain reads
  with `;`.
- **No write redirections** (`> file.log`, `| Out-File`,
  `Tee-Object -FilePath`). Use `Select-Object -Last N` /
  `Select-String` to trim output; let helper scripts write the
  disk record themselves.

## Refusal triggers

Decline immediately and cite the relevant pack:

- Unsupported variable code → cite [fa-tool-reference](fa-tool-reference.instructions.md).
- Cloud execution → cite this file.
- Edit outside the fence → cite [workflow-bootstrap](workflow-bootstrap.instructions.md).
- Hand-rolled wave wrapper that shells `fabot run-case` in a loop
  → cite this file (OLGA wave orchestration). Direct the user to
  `fabot run-wave` / `run-profile` / `run-chain` instead.
- Untargeted multi-source mass-flow ramp on > 1 MASSFLOW source —
  the schedule broadcasts to every source. Set
  `TransientStep.source="<name>"` on every ramp step that targets
  a single source; untargeted shut-in (`mass_flow = 0`) remains
  safe. Refuse at Step 0 if the user wants an untargeted ramp and
  cite the TransientSpec section of
  [fa-tool-reference](fa-tool-reference.instructions.md).
