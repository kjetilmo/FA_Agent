"""Post-hoc numerics health check for a finished OLGA case directory.

Designed for the **pilot-then-wave** workflow: after running one
representative case the agent can call :func:`evaluate_numerics` on the
case dir, look at the verdict + raw context, and decide whether to
expand the wave or revise numerics first.

Design choices
--------------
* **Read-only and post-hoc.** Operates on artefacts already on disk
  (``.out``, ``.olgalog``, ``.olgalog.simOut``, ``.live.log``). Does
  not invoke OLGA, never mutates the case dir.
* **Minimal interpretation, maximum context.** The result carries
  cheap parsed scalars (DT bounds, step counts, walltime ratio) *and*
  the verbatim TIME STEP / TIMING / Mass error blocks plus the
  WARNING/ERROR list. The verdict is a coarse three-state hint
  (``ok``/``warn``/``fail``); the LLM consumes both the verdict and
  the raw OLGA wording.
* **Conservative thresholds.** Defaults are global (see
  :data:`DEFAULT_THRESHOLDS`) and intentionally lenient — we want to
  flag obviously broken runs, not nag on borderline cases.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from fabot.olga.log_reader import LogSummary, parse_olga_log

Verdict = Literal["ok", "warn", "fail", "unknown"]


@dataclass(frozen=True)
class NumericsThresholds:
    """Global defaults for the verdict heuristics. Override per-project
    by passing a custom instance to :func:`evaluate_numerics`."""

    # Fraction of timesteps that had to be retried with a smaller DT
    # before we call the run "wobbly".
    step_cut_fraction_warn: float = 0.05
    # Walltime / simulated-time ratio above which we warn. 1.0 means
    # the simulation took as long as it modelled (i.e. real-time);
    # anything slower is suspicious for a steady or transient run.
    walltime_per_simsec_warn: float = 1.0
    # Final progress fraction below which we treat the run as a fail
    # even when no banner says so.
    min_final_progress_pct: float = 95.0


DEFAULT_THRESHOLDS = NumericsThresholds()


class NumericsHealth(BaseModel):
    """Verdict + raw OLGA context for a finished case."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    verdict: Verdict
    """``ok`` — nothing flagged. ``warn`` — non-fatal anomalies (slow
    walltime, many step cuts, lingering warnings). ``fail`` — abnormal
    stop, mass-error report, or progress < threshold. ``unknown`` —
    no parseable log artefacts found."""

    reasons: list[str] = Field(default_factory=list)
    """Short human-readable bullets explaining the verdict. Each
    reason quotes the trigger (e.g. ``"step cuts 412/8288 = 5.0% > 5%
    threshold"``) so the agent can reproduce the judgement."""

    # --- Parsed scalars (from LogSummary) ---------------------------
    normal_stop: bool | None = None
    final_progress_pct: float | None = None
    n_time_steps: int | None = None
    n_time_step_cuts: int | None = None
    min_time_step_s: float | None = None
    max_time_step_s: float | None = None
    avg_time_step_s: float | None = None
    total_simulated_time_s: float | None = None
    total_execution_time_s: float | None = None
    simulation_time_s: float | None = None
    walltime_per_simsec: float | None = None
    """``total_execution_time_s / total_simulated_time_s``. ``None``
    when either is unknown or simulated time is zero."""

    # --- Raw context excerpts (verbatim) ----------------------------
    time_step_excerpt: str | None = None
    timing_excerpt: str | None = None
    mass_error_excerpts: list[str] = Field(default_factory=list)
    olga_messages: list[str] = Field(default_factory=list)
    """Verbatim WARNING/ERROR lines from the log (deduplicated with
    ``(×N)`` suffix when repeated)."""

    # --- Source bookkeeping -----------------------------------------
    log_paths: list[str] = Field(default_factory=list)
    """Files that were read to build this report, in scan order."""


def _walltime_ratio(
    total_execution_time_s: float | None,
    total_simulated_time_s: float | None,
) -> float | None:
    if (
        total_execution_time_s is None
        or total_simulated_time_s is None
        or total_simulated_time_s <= 0
    ):
        return None
    return total_execution_time_s / total_simulated_time_s


def _verdict_for(
    summary: LogSummary,
    walltime_ratio: float | None,
    thresholds: NumericsThresholds,
) -> tuple[Verdict, list[str]]:
    """Apply the (small, conservative) verdict rules to a parsed summary.

    The order of checks matters: a single fail-trigger short-circuits to
    ``fail``; otherwise multiple warn-triggers are collected.
    """
    reasons: list[str] = []

    has_out_block = summary.time_step_summary is not None
    has_any_log_signal = (
        has_out_block
        or summary.normal_stop
        or summary.final_progress_pct is not None
        or bool(summary.messages)
    )
    if not has_any_log_signal:
        return ("unknown", ["no parseable OLGA log artefacts in case dir"])

    # --- Fail triggers ---------------------------------------------------
    if summary.mass_error_excerpts:
        reasons.append(
            f"mass-balance report present ({len(summary.mass_error_excerpts)} "
            "non-empty Mass error block(s))"
        )
    abnormal = [
        m for m in summary.messages
        if "ABNORMAL STOP" in m.upper() or "ERROR STOP" in m.upper()
    ]
    if abnormal:
        reasons.append(f"abnormal stop banner: {abnormal[0]}")
    if summary.n_errors > 0 and not abnormal:
        reasons.append(f"{summary.n_errors} ERROR line(s) in log")
    if (
        summary.final_progress_pct is not None
        and summary.final_progress_pct < thresholds.min_final_progress_pct
    ):
        reasons.append(
            f"final progress {summary.final_progress_pct:.1f}% < "
            f"{thresholds.min_final_progress_pct:.0f}% threshold"
        )
    # `normal_stop=False` alone is not a fail — short steady runs may
    # not emit the banner. We require at least one corroborating signal
    # (low progress, ERROR, abnormal banner, mass error) which the
    # checks above already cover.
    if reasons:
        return ("fail", reasons)

    # --- Warn triggers ---------------------------------------------------
    if (
        summary.n_time_step_cuts is not None
        and summary.n_time_steps
        and summary.n_time_steps > 0
    ):
        frac = summary.n_time_step_cuts / summary.n_time_steps
        if frac > thresholds.step_cut_fraction_warn:
            reasons.append(
                f"step cuts {summary.n_time_step_cuts}/{summary.n_time_steps} "
                f"= {frac * 100:.1f}% > "
                f"{thresholds.step_cut_fraction_warn * 100:.0f}% threshold"
            )
    if (
        walltime_ratio is not None
        and walltime_ratio > thresholds.walltime_per_simsec_warn
    ):
        reasons.append(
            f"walltime / simulated-time = {walltime_ratio:.3f} > "
            f"{thresholds.walltime_per_simsec_warn:.2f} threshold"
        )
    if summary.n_warnings > 0:
        reasons.append(f"{summary.n_warnings} WARNING line(s) in log")

    if reasons:
        return ("warn", reasons)
    return ("ok", [])


# Files we'll concatenate to feed the parser. Order matters only for
# the recorded log_paths list; parse_olga_log scans the whole blob
# regardless of order.
_LOG_GLOBS: tuple[str, ...] = (
    "*.out",
    "*.live.log",
    "*.olgalog.simOut",
    "*.olgalog",
)


def _gather_logs(case_dir: Path) -> tuple[list[Path], str]:
    """Find OLGA log artefacts under ``case_dir`` and return them plus
    their concatenated text."""
    paths: list[Path] = []
    for pattern in _LOG_GLOBS:
        paths.extend(sorted(case_dir.glob(pattern)))
    chunks: list[str] = []
    kept: list[Path] = []
    for p in paths:
        try:
            chunks.append(p.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        kept.append(p)
    return kept, "\n".join(chunks)


def evaluate_numerics(
    case_dir: Path | str,
    *,
    thresholds: NumericsThresholds = DEFAULT_THRESHOLDS,
) -> NumericsHealth:
    """Read OLGA log artefacts under ``case_dir`` and return a
    :class:`NumericsHealth` verdict.

    The function never invokes OLGA. If no log files are found the
    verdict is ``"unknown"`` with a single reason saying so.
    """
    case_dir = Path(case_dir)
    log_paths, blob = _gather_logs(case_dir)
    summary = parse_olga_log(blob)
    walltime_ratio = _walltime_ratio(
        summary.total_execution_time_s, summary.total_simulated_time_s
    )
    verdict, reasons = _verdict_for(summary, walltime_ratio, thresholds)
    return NumericsHealth(
        verdict=verdict,
        reasons=reasons,
        normal_stop=summary.normal_stop if log_paths else None,
        final_progress_pct=summary.final_progress_pct,
        n_time_steps=summary.n_time_steps,
        n_time_step_cuts=summary.n_time_step_cuts,
        min_time_step_s=summary.min_time_step_s,
        max_time_step_s=summary.max_time_step_s,
        avg_time_step_s=summary.avg_time_step_s,
        total_simulated_time_s=summary.total_simulated_time_s,
        total_execution_time_s=summary.total_execution_time_s,
        simulation_time_s=summary.simulation_time_s,
        walltime_per_simsec=walltime_ratio,
        time_step_excerpt=summary.time_step_summary,
        timing_excerpt=summary.timing_summary,
        mass_error_excerpts=list(summary.mass_error_excerpts),
        olga_messages=list(summary.messages),
        log_paths=[str(p) for p in log_paths],
    )


__all__ = [
    "DEFAULT_THRESHOLDS",
    "NumericsHealth",
    "NumericsThresholds",
    "Verdict",
    "evaluate_numerics",
]
