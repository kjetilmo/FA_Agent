# FA Bot v2

A Python library + MCP server that drives local OLGA flow-assurance
studies through a flat Pydantic schema (`fabot.olga.case_runner.CaseSpec`).

See [docs/plan.md](docs/plan.md) for the full plan.

## Quickstart

```powershell
& 'C:\ProgramData\Anaconda3\python.exe' -m pip install -e .[dev]
& 'C:\ProgramData\Anaconda3\python.exe' -m pytest -q
```

## Where to find what

| Topic | Location |
|---|---|
| Environment, interpreter, terminal patterns, OLGA install paths, cloud lock | [.github/copilot-instructions.md](.github/copilot-instructions.md) |
| FA Expert agent (running studies under `runs/`) | [.github/agents/flow-assurance.agent.md](.github/agents/flow-assurance.agent.md) |
| Instruction pack map (tool reference, recipes, heuristics, workflow, OLGA grammar, fabot internals) | [.github/instructions/README.md](.github/instructions/README.md) |
| Library design, roadmap | [docs/plan.md](docs/plan.md) |
| Rendered docs site (`mkdocs build`) | [docs/](docs/) |
| Reusable case / wave / plot templates the agent copies into a scope | [scripts/README.md](scripts/README.md) |
| Reference assets (Tieback20km, ManifoldTwoWell, BlackOilQuick) | [examples/](examples/) |
