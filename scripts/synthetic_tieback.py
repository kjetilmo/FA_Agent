"""Synthetic-tieback demo.

Generates a realistic raw seabed survey (long sine + short-scale random
hills/troughs), processes it via :mod:`fabot.tools.bathymetry_smoother`, builds a
:class:`fabot.olga.case_runner.CaseSpec` (flowline + vertical riser), and runs it
through the configured OLGA adapter.

This script is **not** part of the library or the MCP surface — raw
bathymetry generation is a per-project concern. Use it as a recipe.

Usage::

    & 'C:\\ProgramData\\Anaconda3\\python.exe' scripts/synthetic_tieback.py

By default the script prints the resulting KPIs and writes case files
to ``runs/synthetic_tieback/``.
"""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np

from fabot.tools.bathymetry_smoother import RawBathymetry, process_bathymetry
from fabot.olga.case_runner import (
    BoundaryConditions,
    CaseSpec,
    PipeSpec,
    ScalarRequest,
    run_case,
)
from fabot.olga.opi_adapter import OpiBatchAdapter
from fabot.olga.toolchain import Toolchain


def generate_raw(
    *,
    total_length_m: float = 10_000.0,
    sample_step_m: float = 20.0,
    sine_amplitude_m: float = 30.0,
    sine_period_m: float = 3000.0,
    noise_amplitude_m: float = 2.5,
    seed: int = 0,
) -> RawBathymetry:
    """Synthesise a raw seabed survey: sine + small-scale random hills/troughs.

    The first sample is anchored at (0, 0). Noise is uniform in
    ``[-noise_amplitude_m, +noise_amplitude_m]``; both sine and noise
    are subtracted by their value at x=0 to keep the inlet at z=0.
    """
    n = int(round(total_length_m / sample_step_m)) + 1
    d = np.linspace(0.0, total_length_m, n)
    sine = sine_amplitude_m * np.sin(2 * math.pi * d / sine_period_m)
    rng = np.random.default_rng(seed)
    noise = rng.uniform(-noise_amplitude_m, noise_amplitude_m, size=n)
    z = sine + noise
    z = z - z[0]
    return RawBathymetry(distance_m=d, elevation_m=z)


def main() -> None:
    raw = generate_raw()
    processed = process_bathymetry(
        raw,
        smoothing_window_m=100.0,
        segment_target_length_m=200.0,
    )
    riser = PipeSpec(
        length_m=300.0,
        inner_diameter_m=0.2032,
        wall_thickness_m=0.012,
        roughness_m=5e-5,
        inclination_deg=90.0,
        u_value_W_m2K=4.0,
        ambient_temperature_C=10.0,
    )
    pipes = (*processed.pipes, riser)

    fluid_path = Path("tests/data/mini.tab").resolve()
    spec = CaseSpec(
        name="synthetic_tieback",
        pipes=pipes,
        fluid_path=fluid_path,
        boundary=BoundaryConditions(
            inlet_mass_flow_kg_s=20.0,
            inlet_temperature_C=70.0,
            inlet_gas_mass_fraction=0.1,
            outlet_pressure_pa=10e5,
        ),
        end_time_s=0.0,
        scalars=(
            ScalarRequest(variable="PT", location="inlet"),
            ScalarRequest(variable="PT", location="outlet"),
            ScalarRequest(variable="TM", location="outlet"),
        ),
    )

    workdir = Path("runs/synthetic_tieback").resolve()
    workdir.mkdir(parents=True, exist_ok=True)

    toolchain = Toolchain.discover()
    adapter = OpiBatchAdapter(toolchain=toolchain)
    result = run_case(spec, adapter=adapter, workdir=workdir)

    print(f"status: {result.status}")
    if result.error:
        print(f"error:  {result.error}")
        return
    print(f"workdir: {result.workdir}")
    print(f"n_pipes: {len(pipes)}  total_length: "
          f"{sum(p.length_m for p in pipes):.0f} m")
    print("KPIs:")
    for k, v in result.kpis.items():
        print(f"  {k}: {v:.4g}")
    print("Scalars:")
    for s in result.scalars:
        print(f"  {s.variable}@{s.location}: {s.value:.4g} {s.unit}")


if __name__ == "__main__":
    main()
