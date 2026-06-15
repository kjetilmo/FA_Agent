"""ETA estimation for running cases.

Two progress signals, in priority order:

1. **OLGA's own ticker** — the running case's ``.live.log`` carries
   ``( X.X% of simulation completed )`` lines that OLGA prints during
   transient integration. When present this is the true simulation
   progress and drives the bar directly; ETA is extrapolated from the
   observed rate (elapsed ÷ fraction).
2. **Wall-clock heuristic** — when the ticker has not appeared yet
   (early transient, or a steady run that never prints it),
   ``expected_duration_s`` is the median ``duration_s`` over completed
   sibling cases under the same study slug, falling back to the
   workspace-wide median.
"""

from __future__ import annotations

import statistics
import time
from dataclasses import dataclass
from pathlib import Path

from fabot.olga.log_reader import latest_progress_pct

from .runs_index import CaseEntry


@dataclass(frozen=True)
class CaseProgress:
    elapsed_s: float
    expected_s: float | None  # None ⇒ no historical baseline available
    eta_s: float | None  # may be negative if the case has overrun
    fraction: float  # 0..0.999 (capped to avoid claiming 100% before result.json)
    olga_pct: float | None = None  # live ``% of simulation completed``, when seen
    source: str = "eta"  # "olga" ⇒ from the live-log ticker, "eta" ⇒ wall-clock


def _completed_durations(entries: list[CaseEntry]) -> list[float]:
    return [
        e.duration_s
        for e in entries
        if e.status == "ok" and e.duration_s is not None and e.duration_s > 0
    ]


_TAIL_BYTES = 64 * 1024


def read_olga_progress_pct(
    log_path: Path | None, *, tail_bytes: int = _TAIL_BYTES
) -> float | None:
    """Return the latest ``% of simulation completed`` from a case log.

    Reads only the trailing ``tail_bytes`` of the file so polling a
    large, actively-growing ``.live.log`` stays cheap. Returns ``None``
    on any IO error or when the ticker has not appeared yet.
    """
    if log_path is None:
        return None
    try:
        size = log_path.stat().st_size
        with log_path.open("rb") as fh:
            if size > tail_bytes:
                fh.seek(size - tail_bytes)
            data = fh.read()
    except OSError:
        return None
    return latest_progress_pct(data.decode("utf-8", errors="replace"))


def estimate_progress(
    entry: CaseEntry,
    all_entries: list[CaseEntry],
    *,
    now: float | None = None,
) -> CaseProgress:
    """Compute progress for a *running* case.

    Prefers OLGA's live-log ticker; falls back to the wall-clock
    sibling-median heuristic. Returns a CaseProgress with
    ``fraction == 0.0`` and ``eta_s == None`` when neither signal is
    available, or for non-running cases.
    """
    if now is None:
        now = time.time()

    if entry.status != "running" or entry.started_at is None:
        return CaseProgress(elapsed_s=0.0, expected_s=None, eta_s=None, fraction=0.0)

    elapsed_s = max(0.0, now - entry.started_at)

    # Prefer same-slug siblings, then any workspace case (used both as a
    # wall-clock fallback and as the ``expected_s`` display value).
    siblings = _completed_durations([e for e in all_entries if e.slug == entry.slug])
    if not siblings:
        siblings = _completed_durations(all_entries)
    expected_s = statistics.median(siblings) if siblings else None

    # 1. OLGA's own ticker — true simulation progress.
    olga_pct = read_olga_progress_pct(entry.log_path)
    if olga_pct is not None and olga_pct > 0:
        fraction = min(0.999, olga_pct / 100.0)
        if olga_pct < 100.0:
            # Extrapolate remaining wall time from the observed rate.
            eta_s = elapsed_s * (100.0 - olga_pct) / olga_pct
        else:
            eta_s = 0.0
        return CaseProgress(
            elapsed_s=elapsed_s,
            expected_s=expected_s,
            eta_s=eta_s,
            fraction=fraction,
            olga_pct=olga_pct,
            source="olga",
        )

    # 2. Wall-clock heuristic.
    if expected_s is None:
        return CaseProgress(elapsed_s=elapsed_s, expected_s=None, eta_s=None, fraction=0.0)

    eta_s = expected_s - elapsed_s
    fraction = min(0.99, elapsed_s / expected_s) if expected_s > 0 else 0.0
    return CaseProgress(
        elapsed_s=elapsed_s,
        expected_s=expected_s,
        eta_s=eta_s,
        fraction=fraction,
        olga_pct=None,
        source="eta",
    )

