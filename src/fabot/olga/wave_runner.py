"""Streaming wave control: planned-cases manifest + status queries.

The pilot-then-wave workflow needs the agent to:

1. Launch a multi-case run (``run-profile`` / ``run-chain``) once.
2. Walk away \u2014 ideally via ``run_in_terminal mode=async`` so the
   subprocess keeps running independently.
3. Poll progress without re-running the launcher (which would
   SIGINT the in-flight ``opi.exe`` child).
4. Interleave per-case analysis with the rest of the wave still
   computing.

This module provides the polling primitives. It does **not** spawn
or detach processes \u2014 backgrounding is handled by the caller's
terminal (the chosen design avoids Windows daemon plumbing).

Two on-disk artefacts are involved:

* ``wave.manifest.json`` \u2014 written by the wave launcher at the
  start of a run, before any case begins. Lists the planned case
  names + per-case workdir paths + run kind (``profile`` |
  ``chain``) + start timestamp. Never updated mid-run; the manifest
  is the **plan**.
* per-case ``result.json`` \u2014 written atomically by ``run_case``
  after each case finishes. Already in place; this module reuses
  the existing dashboard classifier (:mod:`fabot.dashboard.runs_index`)
  to map per-case directories to ``queued`` / ``running`` /
  ``ok`` / ``failed`` states.

:func:`wave_status` reads the manifest, classifies each planned case,
folds in cheap KPI / numerics-health summaries from the case's
``result.json``, and returns a structured snapshot the agent can quote
in its report.
"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from fabot.dashboard.runs_index import _classify

WaveKind = Literal["profile", "chain", "wave", "single"]
ManifestStatus = Literal["queued", "running", "ok", "failed"]

MANIFEST_FILENAME = "wave.manifest.json"

# Default stale-threshold for the runs-index classifier. Long OLGA
# transients can go quiet for minutes at a time during integration
# (no log flushes), so we use a generous bound. The dashboard's
# default is 210 s; we mirror it here.
_STALE_AFTER_S = 210.0


class PlannedCase(BaseModel):
    """One case the wave plans to run."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    name: str
    """User-facing case name (matches the case dir basename when sluggified)."""
    case_dir: str
    """Absolute (or workdir-relative) path the case will land in."""


class WaveManifest(BaseModel):
    """Planned-cases registry written before a wave starts.

    Schema v2 (Phase 1) adds ``project``, ``scope``, and
    ``parent_wave_key`` so the dashboard tree can stitch waves to their
    enclosing scope without parsing folder paths. These fields are
    optional in the model for compatibility with legacy callers; the
    library runners populate them unconditionally in Phase 2.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")
    schema_version: int = 2
    name: str
    """Wave name (profile name, chain name, or user-supplied label)."""
    kind: WaveKind
    workdir: str
    """Root dir under which the per-case dirs sit."""
    cases: list[PlannedCase]
    started_at: str
    """ISO-8601 UTC timestamp written by :func:`write_manifest`."""
    pid: int | None = None
    """Optional PID of the launching process. Informational only \u2014
    polling does not depend on it."""

    # --- v2 workspace-layout cross-references ----------------------------
    project: str | None = None
    """Project segment of ``runs/<project>/<scope>/<wave>/``."""
    scope: str | None = None
    """Scope segment of ``runs/<project>/<scope>/<wave>/``."""
    parent_wave_key: str | None = None
    """For chained waves: the ``<project>/<scope>/<wave>`` key of the
    wave that produced the restart state this wave consumes."""


class CaseSnapshot(BaseModel):
    """Per-case row in a :class:`WaveStatus`. Mirrors the dashboard's
    :class:`fabot.dashboard.runs_index.CaseEntry` plus a couple of
    cheap fields lifted from the case's ``result.json``."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    name: str
    case_dir: str
    status: ManifestStatus
    started_at: float | None = None
    finished_at: float | None = None
    duration_s: float | None = None
    error: str | None = None
    kpis: dict[str, float | None] = Field(default_factory=dict)
    """Top-level KPIs from ``result.json`` (empty for queued / running /
    failed-without-result rows)."""
    numerics_verdict: Literal["ok", "warn", "fail", "unknown"] | None = None
    """Convenience copy of ``result.json``'s ``numerics_health.verdict``
    when present."""
    physical_verdict: Literal["ok", "warn", "fail", "unknown"] | None = None
    """Convenience copy of ``result.json``'s ``physical_validity.verdict``
    when present."""
    olga_messages: list[str] = Field(default_factory=list)
    """First few WARNING/ERROR lines from the OLGA log, deduplicated.
    Empty for queued / running rows."""


class WaveStatus(BaseModel):
    """Snapshot of all planned cases plus aggregate counts. Returned by
    :func:`wave_status` and the matching CLI / MCP surface."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    name: str
    kind: WaveKind
    workdir: str
    started_at: str
    pid: int | None = None
    queued: list[CaseSnapshot]
    running: list[CaseSnapshot]
    done: list[CaseSnapshot]
    """Successful completions (``status == "ok"``)."""
    failed: list[CaseSnapshot]
    n_total: int
    n_queued: int
    n_running: int
    n_done: int
    n_failed: int
    all_done: bool
    """True iff every planned case has a terminal status (``ok`` or
    ``failed``)."""


# ---------------------------------------------------------------------------
# Manifest I/O
# ---------------------------------------------------------------------------


def _atomic_write_text(path: Path, text: str) -> None:
    """Write ``text`` to ``path`` via a same-directory temp file +
    ``os.replace`` so a crashing writer never leaves a half-written
    JSON file on disk."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def write_manifest(
    workdir: Path | str,
    *,
    name: str,
    kind: WaveKind,
    cases: list[PlannedCase],
    pid: int | None = None,
    project: str | None = None,
    scope: str | None = None,
    parent_wave_key: str | None = None,
) -> Path:
    """Write a :class:`WaveManifest` to ``<workdir>/wave.manifest.json``
    atomically. Returns the manifest path."""
    workdir = Path(workdir)
    if pid is None:
        pid = os.getpid()
    manifest = WaveManifest(
        name=name,
        kind=kind,
        workdir=str(workdir),
        cases=list(cases),
        started_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        pid=pid,
        project=project,
        scope=scope,
        parent_wave_key=parent_wave_key,
    )
    target = workdir / MANIFEST_FILENAME
    _atomic_write_text(target, manifest.model_dump_json(indent=2))
    return target


def read_manifest(workdir: Path | str) -> WaveManifest:
    """Read the manifest at ``<workdir>/wave.manifest.json`` and parse
    it. Raises :class:`FileNotFoundError` when missing."""
    workdir = Path(workdir)
    target = workdir / MANIFEST_FILENAME
    if not target.is_file():
        raise FileNotFoundError(f"no wave manifest at {target}")
    return WaveManifest.model_validate_json(
        target.read_text(encoding="utf-8")
    )


# ---------------------------------------------------------------------------
# Status query
# ---------------------------------------------------------------------------


def _read_result_payload(case_dir: Path) -> dict[str, Any] | None:
    from fabot.workspace import find_result_json

    result_json = find_result_json(case_dir)
    if result_json is None:
        return None
    try:
        return json.loads(result_json.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None


def _snapshot_for(planned: PlannedCase, *, now: float) -> CaseSnapshot:
    case_dir = Path(planned.case_dir)
    if not case_dir.exists():
        return CaseSnapshot(
            name=planned.name,
            case_dir=planned.case_dir,
            status="queued",
        )
    entry = _classify(case_dir, now=now, stale_after_s=_STALE_AFTER_S)
    payload = _read_result_payload(case_dir)
    kpis: dict[str, float | None] = {}
    numerics_verdict: str | None = None
    physical_verdict: str | None = None
    olga_messages: list[str] = []
    if payload is not None:
        raw_kpis = payload.get("kpis") or {}
        if isinstance(raw_kpis, dict):
            kpis = {str(k): v for k, v in raw_kpis.items()}
        nh = payload.get("numerics_health") or {}
        if isinstance(nh, dict):
            v = nh.get("verdict")
            if v in ("ok", "warn", "fail", "unknown"):
                numerics_verdict = v
        pv = payload.get("physical_validity") or {}
        if isinstance(pv, dict):
            v = pv.get("verdict")
            if v in ("ok", "warn", "fail", "unknown"):
                physical_verdict = v
        msgs = payload.get("olga_messages") or []
        if isinstance(msgs, list):
            # Cap to 5 to keep the wave-status payload small \u2014
            # the agent can still call check_numerics for the full list.
            olga_messages = [str(m) for m in msgs[:5]]
    return CaseSnapshot(
        name=planned.name,
        case_dir=planned.case_dir,
        status=entry.status,
        started_at=entry.started_at,
        finished_at=entry.finished_at,
        duration_s=entry.duration_s,
        error=entry.error,
        kpis=kpis,
        numerics_verdict=numerics_verdict,  # type: ignore[arg-type]
        physical_verdict=physical_verdict,  # type: ignore[arg-type]
        olga_messages=olga_messages,
    )


def wave_status(workdir: Path | str) -> WaveStatus:
    """Read the manifest at ``workdir`` and return a structured
    snapshot of every planned case's current state."""
    manifest = read_manifest(workdir)
    now = time.time()
    snaps = [_snapshot_for(p, now=now) for p in manifest.cases]

    queued = [s for s in snaps if s.status == "queued"]
    running = [s for s in snaps if s.status == "running"]
    done = [s for s in snaps if s.status == "ok"]
    failed = [s for s in snaps if s.status == "failed"]

    return WaveStatus(
        name=manifest.name,
        kind=manifest.kind,
        workdir=manifest.workdir,
        started_at=manifest.started_at,
        pid=manifest.pid,
        queued=queued,
        running=running,
        done=done,
        failed=failed,
        n_total=len(snaps),
        n_queued=len(queued),
        n_running=len(running),
        n_done=len(done),
        n_failed=len(failed),
        all_done=not queued and not running,
    )


class WaveWaitResult(BaseModel):
    """Return payload of :func:`wave_wait` — a final :class:`WaveStatus`
    plus the reason the wait returned."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    reason: Literal["progress", "all_done", "timeout"]
    """Why the wait returned. ``progress`` means at least one new case
    finished (``until="next-case"`` only); ``all_done`` means every
    planned case is in a terminal state; ``timeout`` means neither
    happened before ``timeout_s`` elapsed."""
    elapsed_s: float
    """Wall-clock seconds spent waiting (>= 0)."""
    new_terminal: int
    """Number of cases that transitioned into ok/failed during the
    wait (vs. the baseline taken on entry). Always 0 for ``timeout``
    when no progress was made; can be > 0 for ``all_done``."""
    status: WaveStatus
    """The final :class:`WaveStatus` snapshot."""


def wave_wait(
    workdir: Path | str,
    *,
    until: Literal["next-case", "all-done"] = "next-case",
    timeout_s: float = 90.0,
    poll_interval_s: float = 2.0,
) -> WaveWaitResult:
    """Block until the wave at ``workdir`` makes progress, finishes,
    or ``timeout_s`` elapses. **Read-only** — never sends signals or
    re-launches OLGA, so it is safe to call against an in-flight
    async wave.

    Designed as the FA agent's anti-zoning-out primitive: instead of
    ending a turn with "I'll check later", call this to keep the turn
    alive until OLGA has actually produced something new to report.

    Parameters
    ----------
    workdir
        Wave root dir (the one that holds ``wave.manifest.json``).
    until
        ``"next-case"`` (default) returns as soon as any case
        transitions out of queued/running into ok/failed compared to
        the baseline taken on entry. ``"all-done"`` waits until every
        planned case is in a terminal state.
    timeout_s
        Hard cap on wall-clock seconds to wait. Default 90 s — short
        enough to fit one tool-call budget so the agent can re-invoke
        with a fresh report. Use 0 for a single non-blocking
        snapshot.
    poll_interval_s
        Sleep between manifest reads. Default 2 s.

    Returns
    -------
    WaveWaitResult
        With ``reason`` set to ``"progress"``, ``"all_done"``, or
        ``"timeout"`` and ``status`` carrying the final snapshot.

    Raises
    ------
    FileNotFoundError
        If ``wave.manifest.json`` is not present in ``workdir``.
    ValueError
        If ``timeout_s`` or ``poll_interval_s`` is negative.
    """
    if timeout_s < 0:
        raise ValueError(f"timeout_s must be >= 0; got {timeout_s}")
    if poll_interval_s <= 0:
        raise ValueError(f"poll_interval_s must be > 0; got {poll_interval_s}")

    started = time.monotonic()
    snapshot = wave_status(workdir)
    baseline_terminal = snapshot.n_done + snapshot.n_failed

    def _result(reason: Literal["progress", "all_done", "timeout"],
                snap: WaveStatus) -> WaveWaitResult:
        return WaveWaitResult(
            reason=reason,
            elapsed_s=max(0.0, time.monotonic() - started),
            new_terminal=(snap.n_done + snap.n_failed) - baseline_terminal,
            status=snap,
        )

    if snapshot.all_done:
        return _result("all_done", snapshot)
    if timeout_s == 0:
        return _result("timeout", snapshot)

    deadline = started + timeout_s
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return _result("timeout", snapshot)
        time.sleep(min(poll_interval_s, remaining))
        snapshot = wave_status(workdir)
        terminal_now = snapshot.n_done + snapshot.n_failed
        if snapshot.all_done:
            return _result("all_done", snapshot)
        if until == "next-case" and terminal_now > baseline_terminal:
            return _result("progress", snapshot)


__all__ = [
    "MANIFEST_FILENAME",
    "CaseSnapshot",
    "PlannedCase",
    "WaveKind",
    "WaveManifest",
    "WaveStatus",
    "WaveWaitResult",
    "read_manifest",
    "wave_status",
    "wave_wait",
    "write_manifest",
]
