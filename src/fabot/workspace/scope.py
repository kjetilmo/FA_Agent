"""Scope lifecycle — ``open_scope`` / ``close_scope`` / ``scope_status``.

The agent's Step 0 fence handshake calls :func:`open_scope`, which is
the only legal way to begin writing inside ``runs/<project>/<scope>/``.
The final-report step calls :func:`close_scope`. Both are idempotent on
benign re-entry (re-opening an already-open scope is a no-op) and
explicit about errors (re-opening a closed scope refuses unless
``reopen=True``).
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from fabot.workspace.layout import (
    ProjectManifest,
    ScopeManifest,
    ScopeStatus,
    SCRATCH_PROJECT,
    read_project_manifest,
    read_scope_manifest,
    validate_segment,
    write_project_manifest,
    write_scope_manifest,
)


class ScopeStateError(RuntimeError):
    """The requested scope-lifecycle transition is not legal."""


CloseOutcome = Literal["closed", "aborted"]


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _ensure_project_manifest(
    runs_root: Path,
    project: str,
    *,
    description: str | None = None,
) -> ProjectManifest:
    """Read or create the ``project.json`` for ``project``."""
    project_dir = runs_root / project
    project_dir.mkdir(parents=True, exist_ok=True)
    if (project_dir / "project.json").is_file():
        return read_project_manifest(project_dir)
    manifest = ProjectManifest(name=project, description=description)
    write_project_manifest(project_dir, manifest)
    return manifest


def open_scope(
    runs_root: Path | str,
    *,
    project: str,
    scope: str,
    recipe: str | None = None,
    goal: str | None = None,
    description: str | None = None,
    reopen: bool = False,
) -> ScopeManifest:
    """Open ``runs/<project>/<scope>/`` for writes.

    Idempotent for already-open scopes (returns the existing manifest).
    Refuses to re-open a ``closed`` or ``aborted`` scope unless
    ``reopen=True``, in which case the manifest is updated to ``open``
    with a fresh ``opened_at`` timestamp.
    """
    runs_root = Path(runs_root).expanduser().resolve()
    project = validate_segment(project, kind="project")
    scope = validate_segment(scope, kind="scope")

    _ensure_project_manifest(runs_root, project, description=description)

    scope_dir = runs_root / project / scope
    scope_dir.mkdir(parents=True, exist_ok=True)

    if (scope_dir / "scope.json").is_file():
        existing = read_scope_manifest(scope_dir)
        if existing.status == "open":
            return existing
        if not reopen:
            raise ScopeStateError(
                f"scope {project}/{scope} is {existing.status!r}; "
                "pass reopen=True to re-open"
            )

    manifest = ScopeManifest(
        project=project,
        name=scope,
        recipe=recipe,
        goal=goal,
        opened_at=_utc_now(),
        closed_at=None,
        status="open",
        fence_root=str(scope_dir),
    )
    write_scope_manifest(scope_dir, manifest)
    return manifest


def close_scope(
    runs_root: Path | str,
    *,
    project: str,
    scope: str,
    summary: str | None = None,
    outcome: CloseOutcome = "closed",
) -> ScopeManifest:
    """Mark ``runs/<project>/<scope>/`` as ``closed`` (or ``aborted``).

    Refuses to close a scope that was never opened. Closing an
    already-closed scope is a no-op if ``outcome`` matches; mismatched
    outcomes raise.
    """
    runs_root = Path(runs_root).expanduser().resolve()
    project = validate_segment(project, kind="project")
    scope = validate_segment(scope, kind="scope")

    scope_dir = runs_root / project / scope
    if not (scope_dir / "scope.json").is_file():
        raise ScopeStateError(
            f"cannot close scope {project}/{scope}: no scope.json at {scope_dir}"
        )

    existing = read_scope_manifest(scope_dir)
    if existing.status != "open":
        if existing.status == outcome:
            return existing
        raise ScopeStateError(
            f"scope {project}/{scope} is already {existing.status!r}, "
            f"cannot transition to {outcome!r}"
        )

    final_status: ScopeStatus = outcome
    closed = existing.model_copy(update={
        "status": final_status,
        "closed_at": _utc_now(),
        "summary": summary if summary is not None else existing.summary,
    })
    write_scope_manifest(scope_dir, closed)
    return closed


def scope_status(
    runs_root: Path | str,
    *,
    project: str,
    scope: str,
) -> ScopeManifest | None:
    """Return the :class:`ScopeManifest` if present, else ``None``."""
    runs_root = Path(runs_root).expanduser().resolve()
    project = validate_segment(project, kind="project")
    scope = validate_segment(scope, kind="scope")
    scope_dir = runs_root / project / scope
    if not (scope_dir / "scope.json").is_file():
        return None
    return read_scope_manifest(scope_dir)


def is_scratch_project(project: str) -> bool:
    return project == SCRATCH_PROJECT


__all__ = [
    "ScopeStateError",
    "close_scope",
    "is_scratch_project",
    "open_scope",
    "scope_status",
]
