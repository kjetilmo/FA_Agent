"""Wave orchestration — run an explicit list of :class:`CaseSpec`s
under a single wave directory, mirroring the on-disk shape that
``run-profile`` produces (per-case ``case.json`` + ``result.json`` +
``lineage.json`` siblings of a wave-level ``wave.manifest.json``).

This is the library replacement for the legacy
``scripts/run_wave_template.py`` shell-out pattern. Use it whenever a
study needs to run a handful of arbitrary cases together (pilot fans,
realism brackets, manual sensitivity points) that are *not* drawn
from a :class:`ProductionProfile` and are *not* a restart chain.

Three structural rules mirror the rest of ``fabot``:

* Each case lands in ``<workdir>/<safe(name)>/`` and its ``case.json``
  is written before :func:`fabot.olga.case_runner.run_case` is invoked.
* ``wave.manifest.json`` is written **before** any case starts so an
  external poller can see the queued cases (same pre-flight contract
  as ``run_chain`` / ``run_profile``).
* When ``workdir`` sits inside a canonical
  ``runs/<project>/<scope>/<wave>/`` layout the manifest and per-case
  lineage rows carry the project / scope / wave keys; outside that
  layout (e.g. ``tmp_path`` fixtures, scratch dirs) the keys are
  ``None`` and nothing else changes.

Parallelism mirrors :func:`run_profile`: ``max_workers=1`` runs
sequentially, ``>1`` dispatches concurrent ``opi.exe`` subprocesses
via a thread pool. OLGA shares a network license — raise the worker
count only after confirming headroom.
"""

from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from fabot.olga.adapter import OlgaAdapter
from fabot.olga.case_runner import CaseResult, CaseSpec, run_case
from fabot.olga.lineage import (
    lineage_from_result,
    make_sequence_id,
    write_case_lineage,
)
from fabot.olga.wave_runner import PlannedCase, write_manifest
from fabot.workspace import case_json_path, result_json_path, try_resolve_wave_context


_SAFE_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _safe_segment(name: str) -> str:
    """Render ``name`` as a filesystem-safe path segment."""
    cleaned = _SAFE_RE.sub("-", name.strip())
    return cleaned.strip("-") or "case"


class WaveCaseEntry(BaseModel):
    """One member of a wave: a name (becomes the case-dir basename)
    plus the full :class:`CaseSpec` payload."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    name: str
    case: CaseSpec


class WaveSpec(BaseModel):
    """Input schema for :func:`run_wave`. JSON-serialisable; the CLI's
    ``run-wave`` subcommand validates a file against this model."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    schema_version: int = 1
    name: str
    """Wave label (becomes the ``WaveManifest.name``)."""
    cases: list[WaveCaseEntry]


class WaveCaseResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    name: str
    case_dir: str
    status: Literal["ok", "failed"]
    error: str | None = None


class WaveResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    wave_name: str
    workdir: str
    n_total: int
    n_ok: int
    n_failed: int
    cases: tuple[WaveCaseResult, ...] = Field(default_factory=tuple)

    @property
    def status(self) -> Literal["ok", "failed"]:
        return "ok" if self.n_failed == 0 else "failed"


def run_wave(
    spec: WaveSpec,
    adapter: OlgaAdapter,
    workdir: Path | str,
    *,
    max_workers: int = 1,
) -> WaveResult:
    """Execute every case in ``spec`` under ``workdir``.

    Always writes ``wave.manifest.json`` first. Each case dir gets a
    ``case.json``, a ``result.json``, and (best-effort) a
    ``lineage.json``. The function never raises for a single case
    failure — failures are recorded in the returned :class:`WaveResult`.
    """
    if max_workers < 1:
        raise ValueError("max_workers must be >= 1")
    workdir = Path(workdir).expanduser().resolve()
    workdir.mkdir(parents=True, exist_ok=True)

    layout_ctx = try_resolve_wave_context(workdir)
    project = layout_ctx[1] if layout_ctx else None
    scope = layout_ctx[2] if layout_ctx else None
    wave_seg = layout_ctx[3] if layout_ctx else None
    scope_key = f"{project}/{scope}" if project and scope else None
    wave_key = (
        f"{project}/{scope}/{wave_seg}" if project and scope and wave_seg else None
    )

    # Plan + per-case dir resolution happens before any case starts.
    case_dirs: list[Path] = [
        workdir / _safe_segment(entry.name) for entry in spec.cases
    ]
    planned = [
        PlannedCase(name=entry.name, case_dir=str(cd))
        for entry, cd in zip(spec.cases, case_dirs)
    ]
    write_manifest(
        workdir,
        name=spec.name,
        kind="wave",
        cases=planned,
        project=project,
        scope=scope,
    )

    sequence_id = make_sequence_id(workdir, spec.name)

    def _run_one(index: int) -> WaveCaseResult:
        entry = spec.cases[index]
        case_dir = case_dirs[index]
        case_dir.mkdir(parents=True, exist_ok=True)
        case_dict = entry.case.model_dump(mode="json")
        case_json_path(case_dir, uid=entry.case.case_uid).write_text(
            json.dumps(case_dict, indent=2), encoding="utf-8"
        )
        try:
            result: CaseResult = run_case(entry.case, adapter, case_dir)
        except Exception as exc:  # noqa: BLE001 — adapter blew up; record
            return WaveCaseResult(
                name=entry.name,
                case_dir=str(case_dir),
                status="failed",
                error=f"run_case: {exc}",
            )

        # Mirror result.json for failures so the wave layout is uniform.
        result_path = result_json_path(case_dir, uid=entry.case.case_uid)
        if not result_path.exists():
            result_path.write_text(
                json.dumps(result.model_dump(mode="json"), indent=2),
                encoding="utf-8",
            )

        # Best-effort per-case lineage (wave member, no chain parent).
        try:
            lineage = lineage_from_result(
                sequence_id=sequence_id,
                sequence_label=spec.name,
                sequence_root=workdir,
                case_key=case_dir.name,
                case_dir=case_dir,
                case_index=index,
                case_name=entry.name,
                result=result,
                network=entry.case.network,
                scope_key=scope_key,
                wave_key=wave_key,
            )
            write_case_lineage(case_dir, lineage)
        except Exception:  # noqa: BLE001 — lineage is best-effort
            pass

        if result.status != "ok":
            return WaveCaseResult(
                name=entry.name,
                case_dir=str(case_dir),
                status="failed",
                error=result.error or "unknown",
            )
        return WaveCaseResult(
            name=entry.name,
            case_dir=str(case_dir),
            status="ok",
        )

    if max_workers == 1:
        rows = [_run_one(i) for i in range(len(spec.cases))]
    else:
        with ThreadPoolExecutor(max_workers=max_workers) as ex:
            futures = {ex.submit(_run_one, i): i for i in range(len(spec.cases))}
            indexed: dict[int, WaveCaseResult] = {}
            for fut, i in futures.items():
                indexed[i] = fut.result()
        rows = [indexed[i] for i in range(len(spec.cases))]

    n_ok = sum(1 for r in rows if r.status == "ok")
    n_failed = sum(1 for r in rows if r.status == "failed")
    return WaveResult(
        wave_name=spec.name,
        workdir=str(workdir),
        n_total=len(rows),
        n_ok=n_ok,
        n_failed=n_failed,
        cases=tuple(rows),
    )


__all__ = [
    "WaveCaseEntry",
    "WaveCaseResult",
    "WaveResult",
    "WaveSpec",
    "run_wave",
]
