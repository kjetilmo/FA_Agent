"""On-disk classification of every case workdir under ``runs/``.

A *case workdir* is a directory that contains a ``case.json``. The
classifier walks ``runs/`` recursively and reports one
:class:`CaseEntry` per workdir. Status is derived from on-disk evidence
only — no process list, no locks, no IPC. The process_monitor module
adds a complementary live-process view; consumers join the two.

Status rules (first match wins):

- ``running`` — an OLGA log file (``BatchExecutionSummary.txt`` or any
  ``*.olgalog``) exists with mtime newer than ``result.json`` (or no
  ``result.json`` at all) and was modified within ``stale_after_s``
  seconds. This catches resubmitted cases whose prior ``result.json``
  is now stale.
- ``failed``  — ``result.json`` parses and ``status == "failed"``;
  *or* a log newer than ``result.json`` has been quiet for more than
  ``stale_after_s`` seconds (resubmit died); *or* no ``result.json``
  but a log idle past the threshold.
- ``ok``      — ``result.json`` parses and ``status == "ok"`` and no
  newer log is on disk.
- ``queued``  — ``case.json`` present, none of the above.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Literal

CaseStatus = Literal["queued", "running", "ok", "failed"]

DEFAULT_STALE_AFTER_S = 210.0


@dataclass(frozen=True)
class CaseEntry:
    """Snapshot of one case workdir."""

    slug: str
    """Top-level dir under ``runs/``. Multi-level slugs use ``/`` separators."""

    name: str
    """Workdir basename (the ``<case>`` part)."""

    workdir: Path
    """Absolute path to the case workdir."""

    status: CaseStatus
    mode: str | None  # "steady" | "transient" | None when unknown
    started_at: float | None  # epoch seconds; mtime of OLGA log or case.json
    finished_at: float | None  # epoch seconds; mtime of result.json
    duration_s: float | None  # from result.json when ok/failed
    log_path: Path | None  # most-recently-modified OLGA log file, if any
    error: str | None  # from result.json when failed


def _slug_for(workdir: Path, runs_root: Path) -> tuple[str, str]:
    """Split (relative slug, case name).

    For ``runs/foo/case-1/`` returns ``("foo", "case-1")``.
    For ``runs/foo/bar/case-1/`` returns ``("foo/bar", "case-1")``.
    """
    rel = workdir.relative_to(runs_root)
    parts = rel.parts
    if len(parts) == 1:
        return ("", parts[0])
    return ("/".join(parts[:-1]), parts[-1])


def _find_log(workdir: Path) -> Path | None:
    """Return the most recently modified OLGA log file, or None."""
    candidates: list[Path] = []
    # Prefer the live-tee log (written incrementally by OpiBatchAdapter)
    # because opi.exe only flushes ``*.olgalog`` / ``.simOut`` at exit,
    # so those files are useless for live SSE tailing.
    candidates.extend(workdir.glob("*.live.log"))
    candidates.extend(workdir.glob("*.olgalog"))
    bes = workdir / "BatchExecutionSummary.txt"
    if bes.is_file():
        candidates.append(bes)
    candidates.extend(workdir.glob("*.out"))
    if not candidates:
        return None
    return max(candidates, key=lambda p: p.stat().st_mtime)


def _classify(workdir: Path, *, now: float, stale_after_s: float) -> CaseEntry:
    from fabot.workspace import case_json_path, result_json_path

    case_json = case_json_path(workdir)
    result_json = result_json_path(workdir)
    log_path = _find_log(workdir)
    started_at = log_path.stat().st_mtime if log_path else case_json.stat().st_mtime
    finished_at: float | None = None
    duration_s: float | None = None
    error: str | None = None
    mode: str | None = None
    status: CaseStatus = "queued"

    # Detect a resubmit-in-flight: a fresh OLGA log newer than the
    # prior result.json means the case is being re-run and the on-disk
    # result.json is stale. Prefer the log over the stale result.
    resubmit_in_flight = False
    resubmit_stale = False
    if log_path is not None and result_json.is_file():
        log_mtime = log_path.stat().st_mtime
        if log_mtime > result_json.stat().st_mtime:
            if (now - log_mtime) <= stale_after_s:
                resubmit_in_flight = True
            else:
                resubmit_stale = True

    if resubmit_in_flight:
        assert log_path is not None  # for the type checker
        status = "running"
        started_at = log_path.stat().st_mtime
    elif resubmit_stale:
        assert log_path is not None
        log_age = now - log_path.stat().st_mtime
        status = "failed"
        started_at = log_path.stat().st_mtime
        error = (
            f"resubmit OLGA log idle for {log_age:.0f}s with no fresh "
            f"result.json (threshold {stale_after_s:.0f}s); prior "
            f"result.json is stale"
        )
    elif result_json.is_file():
        finished_at = result_json.stat().st_mtime
        try:
            data = json.loads(result_json.read_text(encoding="utf-8"))
            status_val = data.get("status")
            mode = data.get("mode")
            duration_s = data.get("duration_s")
            error = data.get("error")
            if status_val == "ok":
                status = "ok"
            elif status_val == "failed":
                status = "failed"
            else:  # corrupt result.json — treat as failed
                status = "failed"
                error = error or f"unrecognised status={status_val!r}"
        except (json.JSONDecodeError, OSError) as exc:
            status = "failed"
            error = f"could not read result.json: {exc}"
    elif log_path is not None:
        log_age = now - log_path.stat().st_mtime
        if log_age <= stale_after_s:
            status = "running"
        else:
            status = "failed"
            error = (
                f"OLGA log idle for {log_age:.0f}s with no result.json "
                f"(threshold {stale_after_s:.0f}s)"
            )
    else:
        status = "queued"

    rel_slug, _ = _slug_for(workdir, workdir.parents[1] if workdir.parents else workdir)
    # ^ we'll override slug at the caller; keep field present
    return CaseEntry(
        slug=rel_slug,
        name=workdir.name,
        workdir=workdir,
        status=status,
        mode=mode,
        started_at=started_at,
        finished_at=finished_at,
        duration_s=duration_s,
        log_path=log_path,
        error=error,
    )


def iter_case_workdirs(runs_root: Path) -> Iterator[Path]:
    """Yield every directory under ``runs_root`` that contains a case sidecar.

    Recognises both the UID-tagged ``case.<uid>.json`` (Phase 4A.6+)
    and the legacy bare ``case.json`` form. Yields each directory at
    most once even if multiple sidecars happen to coexist during
    migration.
    """
    if not runs_root.is_dir():
        return
    seen: set[Path] = set()
    for case_json in runs_root.rglob("case.*.json"):
        if case_json.is_file() and case_json.parent not in seen:
            seen.add(case_json.parent)
            yield case_json.parent
    for case_json in runs_root.rglob("case.json"):
        if case_json.is_file() and case_json.parent not in seen:
            seen.add(case_json.parent)
            yield case_json.parent


# ---------------------------------------------------------------------------
# Caches (Phase 1.1) — avoid rewalking + reclassifying on every page hit.
#
# `_walk_cache`  : runs_root → (last_walk_t, list[workdir]).  TTL'd so a
#                  brand-new case.json shows up within `_WALK_TTL_S` seconds
#                  even though `rglob` is the expensive part on big trees.
# `_classify_cache` : workdir → (case_mtime_ns, result_mtime_ns,
#                                log_path, log_mtime_ns, stale_after_s,
#                                CaseEntry).
#                  Reclassify only when one of those mtimes changes; the
#                  classifier reads result.json + does several stat calls
#                  per workdir, which dominates large-tree latency.
# ---------------------------------------------------------------------------

_WALK_TTL_S = 8.0

_walk_cache: dict[Path, tuple[float, list[Path]]] = {}
_classify_cache: dict[
    Path, tuple[int, int, Path | None, int, float, CaseEntry]
] = {}


def clear_runs_cache() -> None:
    """Drop both runs_index caches (test hook)."""
    _walk_cache.clear()
    _classify_cache.clear()


def _list_workdirs_cached(runs_root: Path, now: float) -> list[Path]:
    cached = _walk_cache.get(runs_root)
    if cached is not None and (now - cached[0]) < _WALK_TTL_S:
        return cached[1]
    fresh = list(iter_case_workdirs(runs_root))
    _walk_cache[runs_root] = (now, fresh)
    return fresh


def _classify_cached(
    workdir: Path, *, now: float, stale_after_s: float
) -> CaseEntry:
    from fabot.workspace import case_json_path, result_json_path

    case_json = case_json_path(workdir)
    result_json = result_json_path(workdir)
    try:
        case_m = case_json.stat().st_mtime_ns
    except OSError:
        # case.json vanished — bypass cache, let _classify raise naturally.
        _classify_cache.pop(workdir, None)
        return _classify(workdir, now=now, stale_after_s=stale_after_s)
    result_m = result_json.stat().st_mtime_ns if result_json.is_file() else 0
    log_path = _find_log(workdir)
    log_m = log_path.stat().st_mtime_ns if log_path is not None else 0

    cached = _classify_cache.get(workdir)
    if (
        cached is not None
        and cached[0] == case_m
        and cached[1] == result_m
        and cached[2] == log_path
        and cached[3] == log_m
        and cached[4] == stale_after_s
    ):
        # Status that depends on `now` (running vs stale-failed) is recomputed
        # cheaply: if the cached status is "running" or hinges on log_age, we
        # need to re-evaluate. The only `now`-dependent transitions are
        # "running" ↔ "failed (idle)". Re-run _classify when log is present
        # and result.json is missing or older than the log.
        cached_entry = cached[5]
        log_recent_decisive = log_path is not None and (
            result_m == 0 or log_m > result_m
        )
        if not log_recent_decisive:
            return cached_entry
        # Log-driven status — recompute (cheap; no JSON read).
    entry = _classify(workdir, now=now, stale_after_s=stale_after_s)
    _classify_cache[workdir] = (
        case_m, result_m, log_path, log_m, stale_after_s, entry
    )
    return entry


def scan_runs(
    runs_root: Path,
    *,
    now: float | None = None,
    stale_after_s: float = DEFAULT_STALE_AFTER_S,
) -> list[CaseEntry]:
    """Walk ``runs_root`` and classify every case workdir.

    Returns entries sorted newest-first by ``started_at``.

    The walk + per-workdir classification are cached; see module-level
    comment. Pass an explicit ``now`` for deterministic test runs.
    """
    if now is None:
        now = time.time()
    runs_root = runs_root.resolve()
    out: list[CaseEntry] = []
    for workdir in _list_workdirs_cached(runs_root, now):
        entry = _classify_cached(workdir, now=now, stale_after_s=stale_after_s)
        slug, name = _slug_for(workdir, runs_root)
        out.append(
            CaseEntry(
                slug=slug,
                name=name,
                workdir=workdir,
                status=entry.status,
                mode=entry.mode,
                started_at=entry.started_at,
                finished_at=entry.finished_at,
                duration_s=entry.duration_s,
                log_path=entry.log_path,
                error=entry.error,
            )
        )
    out.sort(key=lambda e: e.started_at or 0.0, reverse=True)
    return out


def find_case(
    runs_root: Path,
    slug: str,
    name: str,
    *,
    stale_after_s: float = DEFAULT_STALE_AFTER_S,
) -> CaseEntry | None:
    """Look up a single case by slug + name. Returns None if not found."""
    runs_root = runs_root.resolve()
    workdir = runs_root.joinpath(*slug.split("/"), name) if slug else runs_root / name
    from fabot.workspace import find_case_json

    if find_case_json(workdir) is None:
        return None
    now = time.time()
    entry = _classify(workdir, now=now, stale_after_s=stale_after_s)
    real_slug, real_name = _slug_for(workdir, runs_root)
    return CaseEntry(
        slug=real_slug,
        name=real_name,
        workdir=workdir,
        status=entry.status,
        mode=entry.mode,
        started_at=entry.started_at,
        finished_at=entry.finished_at,
        duration_s=entry.duration_s,
        log_path=entry.log_path,
        error=entry.error,
    )
