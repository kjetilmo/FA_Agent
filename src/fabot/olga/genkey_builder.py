"""Thin facade over :mod:`fabot.olga.genkey_emitter`.

Historically this module rendered a single-train OLGA genkey directly.
Phase 12.3b unified the renderer behind
:func:`fabot.olga.genkey_emitter.render_multibranch_genkey` (which
handles single- and multi-branch networks, steady and transient,
optional valves and chain restart). This file now just (a) copies the
PVT and parent ``.rsw`` next to the new genkey, and (b) calls the
unified renderer with the right options.

Kept as a separate module because :class:`fabot.olga.opi_adapter.OpiBatchAdapter`
takes a builder instance via dependency injection (line 78); other
adapters and tests rely on the same surface.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from fabot.olga.adapter import BoundaryFrame, SteadyCase, TransientCase
from fabot.domain.fluid import TabFluid
from fabot.olga.genkey_emitter import (
    MultiBranchRenderOptions,
    render_multibranch_genkey,
)


@dataclass(frozen=True)
class GeneratedCase:
    """Result of writing a `.genkey` to disk."""

    genkey_path: Path
    pvt_path: Path | None
    name: str


class GenkeyCaseBuilder:
    """Render :class:`SteadyCase` / :class:`TransientCase` to OLGA keyword input."""

    # ------------------------------------------------------------------
    # Public entry points
    # ------------------------------------------------------------------

    def write_steady(self, case: SteadyCase, workdir: Path) -> GeneratedCase:
        workdir = Path(workdir)
        workdir.mkdir(parents=True, exist_ok=True)
        pvt_dst = self._maybe_copy_pvt(case.fluid, workdir)
        text = render_multibranch_genkey(
            case.network,
            case.fluid,
            options=MultiBranchRenderOptions(
                case_name=case.name,
                end_time_s=case.end_time_s,
                dt_max_s=case.dt_max_s if case.dt_max_s is not None else 5.0,
                dt_min_s=case.dt_min_s,
                dt_start_s=case.dt_start_s,
                extra_trend_points=case.extra_trend_points or None,
                valves=tuple(case.valves),
                leaks=tuple(case.leaks),
                chokes=tuple(case.chokes),
                controllers=tuple(case.controllers),
                schedule=None,           # steady ⇒ no schedule
                restart_filename=None,
                start_time_s=0.0,
                extra_fluids=tuple(case.extra_fluids),
            ),
        )
        return self._write(workdir, case.name, text, pvt_dst)

    def write_transient(self, case: TransientCase, workdir: Path) -> GeneratedCase:
        workdir = Path(workdir)
        workdir.mkdir(parents=True, exist_ok=True)
        pvt_dst = self._maybe_copy_pvt(case.fluid, workdir)

        rsw_local_name: str | None = None
        if case.restart_from is not None:
            rsw_local_name = self._copy_rsw(case.restart_from, workdir)

        # A TransientCase always emits the transient genkey shape (no
        # STEADYSTATE=ON). When the caller omitted ``boundary_schedule``,
        # default to a single-frame schedule whose values fall back to
        # the network sources' static state. ``BoundaryFrame(time_s=0.0)``
        # with all-None fields triggers exactly that fallback inside
        # the SOURCE / NODE renderers.
        schedule: tuple[BoundaryFrame, ...] = (
            tuple(case.boundary_schedule)
            if case.boundary_schedule
            else (BoundaryFrame(time_s=0.0),)
        )
        text = render_multibranch_genkey(
            case.network,
            case.fluid,
            options=MultiBranchRenderOptions(
                case_name=case.name,
                end_time_s=case.end_time_s,
                dt_max_s=(
                    case.dt_max_s
                    if case.dt_max_s is not None
                    else max(1.0, case.end_time_s / 200.0)
                ),
                dt_min_s=case.dt_min_s,
                dt_start_s=case.dt_start_s,
                extra_trend_points=case.extra_trend_points or None,
                valves=tuple(case.valves),
                leaks=tuple(case.leaks),
                chokes=tuple(case.chokes),
                controllers=tuple(case.controllers),
                schedule=schedule,
                restart_filename=rsw_local_name,
                start_time_s=case.start_time_s,
                restart_write_times=tuple(case.restart_write_times),
                extra_fluids=tuple(case.extra_fluids),
            ),
        )
        return self._write(workdir, case.name, text, pvt_dst)

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    @staticmethod
    def _maybe_copy_pvt(fluid, workdir: Path) -> Path | None:
        """Copy a ``.tab`` next to the genkey for TabFluid; no-op for blackoil."""
        if not isinstance(fluid, TabFluid):
            return None
        return GenkeyCaseBuilder._copy_pvt(fluid.pvt_table_path, workdir)

    @staticmethod
    def _copy_pvt(src: Path, workdir: Path) -> Path:
        dst = workdir / src.name
        if dst.resolve() != src.resolve():
            dst.write_bytes(src.read_bytes())
        return dst

    @staticmethod
    def _copy_rsw(src: Path, workdir: Path) -> str:
        src = Path(src)
        dst = workdir / src.name
        if dst.resolve() != src.resolve():
            dst.write_bytes(src.read_bytes())
        return dst.name

    @staticmethod
    def _write(
        workdir: Path, case_name: str, text: str, pvt_dst: Path | None
    ) -> GeneratedCase:
        genkey_path = workdir / f"{case_name}.genkey"
        genkey_path.write_text(text, encoding="utf-8")
        return GeneratedCase(genkey_path=genkey_path, pvt_path=pvt_dst, name=case_name)


__all__ = ["GenkeyCaseBuilder", "GeneratedCase"]
