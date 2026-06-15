# BlackOilQuick — parametric blackoil smoke case

A 2 km horizontal flowline carrying a 30 °API black oil with GOR
150 Sm³/Sm³, 5 kg/s mass flow at 60 °C, 50 bara outlet. **No `.tab`
file** — fluid PVT is defined inline by a `BlackOilFluid` block, which
the genkey emits as `OPTIONS COMPOSITIONAL=BLACKOIL` plus
`BLACKOILCOMPONENT` / `BLACKOILFEED`.

Equivalent Python:

```python
from fabot.olga.case_runner import CaseSpec, run_case
from fabot.fluids.presets import medium_blackoil
from fabot.olga.opi_adapter import OpiBatchAdapter

spec = CaseSpec.model_validate_json(open("case.json").read())
# spec.fluid is the BlackOilFluid; spec.fluid_path is None.
# Same construction with a preset:
#   spec = spec.model_copy(update={"fluid": medium_blackoil()})
result = run_case(spec, OpiBatchAdapter(), workdir="runs/blackoil-quick")
```

Run from the workspace root:

```powershell
& 'C:\ProgramData\Anaconda3\python.exe' -m fabot.cli run-case `
    examples/BlackOilQuick/case.json --workdir runs/blackoil-quick/
```

This is a **screening-grade** fluid; for design-of-record studies use a
measured `.tab` from PVTsim / Multiflash.
