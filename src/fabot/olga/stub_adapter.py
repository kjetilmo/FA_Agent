"""Stub OLGA adapter for unit tests — returns physics-free canned results."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np

from fabot.domain import MultiBranchNetwork, SourceKind
from fabot.olga.adapter import OlgaAdapter, SteadyCase, TransientCase
from fabot.olga.results import (
    SegmentResults,
    SteadyResult,
    TransientResult,
    TrendSeries,
)


@dataclass(frozen=True)
class _SteadyView:
    """Compatibility shim: derive a flat operating-point view from the
    network. The stub doesn't need a real ``OperatingPoint`` — only the
    handful of scalars used to draw the canned profile.
    """

    p_inlet_pa: float
    p_outlet_pa: float
    t_inlet_C: float
    t_ambient_C: float
    mass_flow_total_kg_s: float
    gas_mass_fraction: float
    n_segments: int
    segment_names: tuple[str, ...]

    @property
    def mass_flow_liquid_kg_s(self) -> float:
        return self.mass_flow_total_kg_s * (1.0 - self.gas_mass_fraction)

    @property
    def total_mass_flow_kg_s(self) -> float:
        return self.mass_flow_total_kg_s


def _view_from_network(network: MultiBranchNetwork) -> _SteadyView:
    """Pull the steady-seed scalars out of a (single-branch) network."""
    pressure_nodes = [n for n in network.nodes if n.kind == "pressure"]
    if not pressure_nodes:
        raise ValueError("StubAdapter needs at least one PRESSURE node.")
    outlet = pressure_nodes[0]
    massflow_sources = [s for s in network.sources if s.kind is SourceKind.MASSFLOW]
    if not massflow_sources:
        raise ValueError("StubAdapter needs at least one MASSFLOW source.")
    src = massflow_sources[0]
    branch = network.branches[0]
    pipes = list(branch.pipes)
    return _SteadyView(
        # Sentinel inlet pressure (the real solver computes it).
        p_inlet_pa=max(outlet.pressure_pa * 2.0, outlet.pressure_pa + 1e5),
        p_outlet_pa=outlet.pressure_pa,
        t_inlet_C=src.temperature_C,
        t_ambient_C=pipes[0].ambient_temperature_C,
        mass_flow_total_kg_s=float(src.mass_flow_kg_s),
        gas_mass_fraction=float(src.gas_mass_fraction),
        n_segments=len(pipes),
        segment_names=tuple(p.name for p in pipes),
    )


class StubAdapter(OlgaAdapter):
    """Deterministic stand-in used by unit tests / interface contract checks.

    Produces a smooth linear pressure/temperature drop down the line. **Not**
    a physical model — do not use for notebooks or proxy training.
    """

    def run_steady(self, case: SteadyCase, *, workdir: Path) -> SteadyResult:
        op = _view_from_network(case.network)
        n = op.n_segments
        # Linearly drop from inlet to outlet conditions across segments.
        p_grid = np.linspace(op.p_inlet_pa, op.p_outlet_pa, n + 1)
        t_inlet_K = op.t_inlet_C + 273.15
        t_amb_K = op.t_ambient_C + 273.15
        # Exponential approach to ambient as a placeholder.
        t_grid = t_amb_K + (t_inlet_K - t_amb_K) * np.exp(-np.linspace(0.0, 1.0, n + 1))
        rsw = _emit_stub_rsw(workdir, case.name)
        return SteadyResult(
            case_name=case.name,
            segments=SegmentResults(
                segment_names=op.segment_names,
                pressure_pa=p_grid[:-1],
                temperature_K=t_grid[:-1],
                liquid_holdup=np.full(
                    n, op.mass_flow_liquid_kg_s / max(op.total_mass_flow_kg_s, 1e-9)
                ),
                pressure_drop_pa=-np.diff(p_grid),
                temperature_drop_K=-np.diff(t_grid),
                outlet_pressure_pa=float(p_grid[-1]),
                outlet_temperature_K=float(t_grid[-1]),
            ),
            workdir=Path(workdir),
            log_path=None,
            raw_outputs={"rsw": rsw} if rsw is not None else {},
        )

    def run_transient(self, case: TransientCase, *, workdir: Path) -> TransientResult:
        n_steps = 21
        # Trend time stamps are absolute on the global timeline so they
        # match what real OLGA emits when STARTTIME is offset (or when a
        # restart shifts the simulation clock forward).
        t = np.linspace(
            case.start_time_s,
            case.start_time_s + case.end_time_s,
            n_steps,
        )
        op = _view_from_network(case.network)
        decay = np.exp(-(t - case.start_time_s) / max(case.end_time_s, 1.0))
        p_in = op.p_inlet_pa * (1.0 - 0.05 * (1.0 - decay))
        t_C = op.t_inlet_C + (op.t_ambient_C - op.t_inlet_C) * (1.0 - decay)
        rsw = _emit_stub_rsw(workdir, case.name)
        return TransientResult(
            case_name=case.name,
            trends=(
                TrendSeries(variable="PT", unit="Pa", time_s=t, values=p_in, pipe="PIPE-1", section=1),
                TrendSeries(variable="TM", unit="C", time_s=t, values=t_C, pipe="PIPE-1", section=1),
            ),
            profiles=(),
            workdir=Path(workdir),
            log_path=None,
            raw_outputs={"rsw": rsw} if rsw is not None else {},
        )


def _emit_stub_rsw(workdir: Path, case_name: str) -> Path | None:
    """Drop a placeholder .rsw next to the genkey.

    Real OLGA writes a binary restart file at the end of every run; the
    stub mirrors that by touching an (empty) file with the same naming
    convention so chain code can hand the path off to the next case
    without a real OLGA installation.
    """
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    rsw = workdir / f"{case_name}.rsw"
    rsw.write_bytes(b"")
    return rsw
