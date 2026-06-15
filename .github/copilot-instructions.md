# Copilot Instructions — FA Bot v2

Project: a Python library that drives **OLGA** flow-assurance studies
through a flat Pydantic schema (`fabot.olga.case_runner.CaseSpec`) and an MCP
server, with a longer-term ambition to layer per-segment Gaussian
Process surrogates on top. See [docs/plan.md](../docs/plan.md) for
the full plan.

This file holds environment + house rules that apply to **every**
chat session in this workspace. The FA Expert agent has its own
specialised pack under
[`.github/instructions/`](instructions/README.md) — start with the
README there if you're running studies or extending the agent.

## Agent posture

The FA Expert agent is a **peer orchestrator**, not an autonomous
service. The user is presumed to be a flow-assurance engineer who
knows the asset and the physics; the agent's job is to plan
sweeps, drive `fabot`, surface findings clearly, and pause at
named *domain* checkpoints so the user keeps control of the
engineering decisions that matter.

Concretely, this means:

- Default mode is **opt-in for substantive steps**: the agent
  pauses for explicit user OK at five named checkpoints
  (post-restate, post-plan, post-pilot, post-realism, pre-report)
  and at every per-wave boundary in multi-wave recipes (F, G, H,
  J). The wave-size > 10 hard gate (rules-hard) is one specific
  case of this general pattern, not a one-off.
- **Gates ask domain questions, not execution questions.** Every
  pause surfaces engineering decisions the user is best placed to
  make (assumed PVT envelope, what counts as feasible, whether a
  realism flag is a real concern, which insulation classes to
  bracket). Operational confirmations (approve fence, approve
  wave size) piggy-back on the domain gate, not vice versa.
- **Pre-authorisation is allowed.** During Step 2 the user may
  pre-authorise specific gates ("skip the pilot gate, post the
  digest but don't wait") to keep short studies snappy. Hard
  gates (cloud execution, fence breach, > 10-case wave) cannot be
  pre-authorised.
- **Output discipline is mandatory.** Every gate ends with a
  *handoff block* (canonical format defined in
  [workflow-bootstrap → Handoff block](instructions/workflow-bootstrap.instructions.md)):
  *Did* / *You should check* / *Domain question(s)* / *Assuming
  next*. The agent does not bury open questions inside *Assuming
  next* to avoid pausing.

The agent does **not** push through ambiguous decisions, fill in
missing inputs from "vibes", or treat the report as final until
the user has reviewed the draft. When the user is unreachable on
a domain question, the agent stops and says so — it does not
guess.

## Environment

### Python — Anaconda (base env)
- Interpreter: `C:\ProgramData\Anaconda3\python.exe` (Python 3.13.5).
- Conda: `C:\ProgramData\Anaconda3\Scripts\conda.exe`. Only the
  `base` env exists.
- Already installed in `base`: `numpy 2.1`, `scipy 1.15`,
  `scikit-learn 1.6`, `pandas 2.2`, `pydantic 2.10`,
  `matplotlib 3.10`, `jupyter/jupyterlab 4.3`, `pyzmq 26.2`.
- Likely missing (install when first needed): `gpytorch`, `pymoo`,
  `ruff`, `mypy`, `pre-commit`, `pyarrow` (verify before assuming).

### Conventions
- Use the absolute interpreter path in commands; PowerShell's
  `python` resolves to the Microsoft Store stub and will fail.
- Do **not** create or activate a separate venv unless asked — work
  in `base`.
- Install extra deps with
  `& 'C:\ProgramData\Anaconda3\python.exe' -m pip install <pkg>`
  (or `conda install` if pip would conflict).
- Run tests with
  `& 'C:\ProgramData\Anaconda3\python.exe' -m pytest -q`.
- Run notebooks with the same interpreter as the kernel.

## Terminal command shape (auto-approve compatibility)

The auto-approve patterns in
[.vscode/settings.json](../.vscode/settings.json) are anchored to
`^&` — i.e. a command that **starts** with the call operator and the
quoted interpreter path. Two common ways to break the match (and
trigger an approval prompt that doesn't need to happen):

- **Don't prefix `cd '<workspace>'; ...`.** The terminal already
  opens in the workspace folder; the `cd` shifts the regex anchor
  and every pattern misses. Use bare
  `& 'C:\ProgramData\Anaconda3\python.exe' -m pytest ...` instead.
- **Avoid output redirections like `| Out-File ...` or `> file.log`.**
  These aren't on the allowlist and will prompt. Pipe through
  `Select-Object -Last N`, `Select-String`, or `Tee-Object`
  (read-only cmdlets are allowlisted) when you need to trim long
  output.
- **One cmdlet per `run_in_terminal` call.** Don't chain reads with
  `;` (e.g. `Get-Content a.log; Get-ChildItem b/`) — composite
  commands miss the auto-approve regex and prompt unnecessarily.
  Issue them as separate `run_in_terminal` calls (they parallelise
  anyway).

### Async-by-default for OLGA waves

Any helper script that wraps **two or more OLGA invocations**
(`run-case`, `run-chain`, `run-profile` loops, multi-case
`run_wave.py`) **must** be launched with `mode=async`. Status comes
from polling `wave.log` (or the chain log) and
`Get-ChildItem runs/<project>/<scope>/**/result.json` — not from
re-running the wrapper.

Re-launching a still-in-flight sync command sends SIGINT/CtrlBreak
to the child Python, which kills the in-flight `opi.exe` and
silently aborts the wave. Symptom: only the first case has a
`result.json`, the wave script's terminal shows `KeyboardInterrupt`
at `subprocess.communicate(...)`. The full wave-launch contract
(polling cadence, recovery procedure) lives in
[fa-workflow.instructions.md](instructions/fa-workflow.instructions.md)
under "Step 5".

Single-case `run-case` invocations may stay sync; the rule kicks in
at 2+ OLGA runs.

### Parallel OLGA cases (opt-in)

Wave runners default to **one** concurrent `opi.exe` subprocess —
the historical, license-safe behaviour. Two opt-in entry points
raise the worker count:

- `fabot run-profile --workers N` (CLI) / `max_workers=N` on the
  `run_profile` MCP tool.
- `fabot run-wave --workers N` (CLI) / `max_workers=N` on the
  library `run_wave` entry. Replaces the legacy
  `scripts/run_wave_template.py` shell-out pattern (now a
  tombstone).

OLGA shares a network license. Confirm license-server headroom for
`N` concurrent sessions before raising the count — license
exhaustion shows up as a hung `opi.exe` waiting on a token, not a
clean error. Rule of thumb: start with `--workers 2`, watch the
dashboard's process monitor, escalate from there.

Chain runs (`fabot run-chain`) are **inherently sequential** — each
case restarts from the previous case's `.rsw`. Do not attempt to
parallelise within a chain.

## OLGA

### Install
- OLGA 2025.1.2 at `C:\Program Files\Schlumberger\Olga 2025.1.2\`.
- OLGA-S 2025.1.2 at `C:\Program Files\Schlumberger\OLGA-S 2025.1.2\`.
- License: env var `SLBSLS_LICENSE_FILE` (network license servers;
  already set system-wide). Do not modify.

### Local execution only
FA Bot v2 always runs OLGA on this machine via `opi.exe`. **Never
pass `/k`, `/cloud`, or `/token` to `opi.exe`** — those route to
SLB's PTS cloud and can incur charges. `OpiBatchAdapter` rejects
those switches in both its constructor (`extra_args`) and its final
argv as defence in depth, raising `CloudExecutionDisabled`.

### Key executables
| Tool | Path | Purpose |
| --- | --- | --- |
| `opi.exe` | `C:\Program Files\Schlumberger\Olga 2025.1.2\opi.exe` | Batch driver — launches steady/transient cases from `.opi/.inp/.key/.geninp/.genkey` files. |
| `OlgaIntSim-2025.1.2.exe` | `…\OlgaExecutables\` | Interactive simulation server (ZeroMQ). For streaming/transient control. |
| `Olga-2025.1.2.exe` | `…\OlgaExecutables\` | OLGA GUI / engine. |
| `OlgaOpc-2025.1.2.exe` | `…\OlgaExecutables\` | OPC UA server. |
| Sample cases | `C:\Program Files\Schlumberger\Olga 2025.1.2\Data\OPG Files\` | Use `Basic\BasicCase_T*` for smoke tests. |

> No first-party `opi` Python wheel ships with OLGA 2025.1.2.
> Integrate through (a) `opi.exe` as a subprocess for batch DoE
> runs, and (b) `pyzmq` against `OlgaIntSim` for
> interactive/transient control.

### Running OLGA from PowerShell
```powershell
# Version check (sanity)
& 'C:\Program Files\Schlumberger\Olga 2025.1.2\opi.exe' /v

# Batch run a single case (4 threads, normal priority)
& 'C:\Program Files\Schlumberger\Olga 2025.1.2\opi.exe' /t 4 /p Normal path\to\case.genkey

# Convert .opi to OLGA input keyfile without running
& 'C:\Program Files\Schlumberger\Olga 2025.1.2\opi.exe' /c path\to\case.opi
```

`opi.exe` writes `BatchExecutionSummary.txt` (+ `.simOut`) in the
working directory; override with `/l <name>`. Output trends/profiles
land next to the case as `.tpl` and `.ppl` files.

## Adapters in this codebase
- `fabot.olga.OpiBatchAdapter` — wraps `opi.exe` for steady runs.
- `fabot.olga.StubAdapter` — canned responses for unit tests only.
- A `Toolchain` helper resolves executable paths and verifies the
  license file is reachable; tests requiring live OLGA must skip
  cleanly when it is not.

## Orchestration overview

The whole LLM-facing API lives in **`fabot.olga.case_runner`**:

- **`CaseSpec`** — flat Pydantic model with `extra="forbid"`.
- **`run_case(spec, adapter, workdir) → CaseResult`** materialises
  the spec, runs the adapter, parses the `.tpl` / `.ppl`, returns a
  `CaseResult` (KPIs always populated on `status="ok"`).
- **`fabot.cli`** wraps `run_case` and friends with
  argparse-driven subcommands.
- **`fabot.mcp.server`** exposes the same operations as stdio MCP
  tools.

Schemas, tool surfaces, and KPI definitions are in
[fa-tool-reference.instructions.md](instructions/fa-tool-reference.instructions.md).
Library internals (case discovery, sequence protocol, fixed-defect
log) are in
[fa-internals.instructions.md](instructions/fa-internals.instructions.md).
OLGA keyword grammar is in
[fa-olga-reference.instructions.md](instructions/fa-olga-reference.instructions.md).

## House rules
- Read [docs/plan.md](../docs/plan.md) before non-trivial changes;
  keep it in sync when scope shifts.
- Before non-trivial changes to `src/fabot/`, `.github/instructions/`,
  `.github/agents/`, workflow docs, dashboard behavior, or templates,
  surface generated project lessons with
  `& 'C:\ProgramData\Anaconda3\python.exe' -m fabot.cli lessons-index --focus implementation`.
  Then read any relevant `runs/**/lessons-learned.md` source file
  before implementing. Treat lessons as evidence-backed backlog:
  validate them against code/tests and promote only the durable part
  into source, tests, docs, or instruction packs. When a generated
  lesson is implemented or addressed, update that lesson's `Status:`
  line (or add one) with `implemented <date>` or `addressed <date>`
  plus the code / doc / instruction artifact. Otherwise do not edit
  generated run lessons from a coding-agent turn unless the user
  explicitly asks.
- Keep adapter boundaries clean — domain / case code must not
  import OLGA paths or `pyzmq` directly.
- Prefer `pathlib.Path` over string paths; quote Windows paths with
  spaces.
- Dashboard app lifecycle is user-managed outside the agent workflow:
  do not run `restart-dashboard.ps1`, `fabot.dashboard`, or equivalent
  start / restart commands unless the user explicitly asks in that
  turn.
- Long-running OLGA jobs: launch async, capture stdout/stderr to
  per-case log files, surface non-zero exit codes loudly.
- The MCP tools should stay thin dispatchers. Logic lives in
  `fabot.olga.case_runner`.
