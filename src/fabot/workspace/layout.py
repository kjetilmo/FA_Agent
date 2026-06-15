"""Canonical 3-level workspace layout.

Every case workdir under ``runs/`` MUST sit at exactly the path
``runs/<project>/<scope>/<wave>/<case>/``. The :class:`WorkspaceLayout`
resolver is the single source of truth for parsing this; the dashboard
tree, runners, and CLI all go through it instead of slicing slug parts
by hand.

Reserved project name ``_scratch`` allows ad-hoc single-case runs
without a prior ``scope open`` — they land at
``runs/_scratch/<auto-id>/<wave>/<case>/`` and the dashboard tags them
with a "scratch" banner.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

PROJECT_MANIFEST_FILENAME = "project.json"
SCOPE_MANIFEST_FILENAME = "scope.json"

#: Number of path components under ``runs/`` that identify a case dir:
#: ``<project>/<scope>/<wave>/<case>``.
LAYOUT_DEPTH = 4

#: Reserved project name for ad-hoc, unscoped one-off runs.
SCRATCH_PROJECT = "_scratch"

_SEGMENT_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]*$")

ScopeStatus = Literal["open", "closed", "aborted"]


class LayoutError(ValueError):
    """A path does not match the canonical workspace layout."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def validate_segment(segment: str, *, kind: str) -> str:
    """Return ``segment`` if it is a safe filesystem name, else raise."""
    if not isinstance(segment, str) or not segment:
        raise LayoutError(f"empty {kind} name")
    if not _SEGMENT_RE.match(segment):
        raise LayoutError(
            f"invalid {kind} name {segment!r}: must start with an "
            "alphanumeric and contain only letters, digits, '.', '-', '_'"
        )
    if segment in {".", ".."}:
        raise LayoutError(f"reserved {kind} name {segment!r}")
    return segment


# ---------------------------------------------------------------------------
# Manifest models
# ---------------------------------------------------------------------------


class ProjectManifest(BaseModel):
    """Top-level project metadata."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: int = 1
    name: str = Field(min_length=1)
    created_at: str = Field(default_factory=_utc_now)
    updated_at: str = Field(default_factory=_utc_now)
    description: str | None = None
    basis_paths: tuple[str, ...] = ()
    """Workspace-relative paths to basis files (genkey, fluid, bathymetry).
    Informational only; the dashboard surfaces them as quick links."""
    topology_signature: str | None = None
    fluid_signature: str | None = None
    notes: str | None = None


class ScopeManifest(BaseModel):
    """One scope = one fenced study under ``runs/<project>/<scope>/``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: int = 1
    project: str = Field(min_length=1)
    name: str = Field(min_length=1)
    recipe: str | None = None
    """Recipe id (A..K) or free-form label."""
    goal: str | None = None
    """One-line study goal as stated by the user at fence handshake."""
    opened_at: str = Field(default_factory=_utc_now)
    closed_at: str | None = None
    status: ScopeStatus = "open"
    fence_root: str = Field(min_length=1)
    """Absolute path of the scope dir, captured at open time so
    relocations of ``runs/`` are detectable."""
    summary: str | None = None
    """Optional one-line summary written at close time."""


# ---------------------------------------------------------------------------
# Atomic JSON helpers
# ---------------------------------------------------------------------------


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def write_project_manifest(project_dir: Path | str, manifest: ProjectManifest) -> Path:
    target = Path(project_dir) / PROJECT_MANIFEST_FILENAME
    _atomic_write_text(target, manifest.model_dump_json(indent=2))
    return target


def read_project_manifest(project_dir: Path | str) -> ProjectManifest:
    target = Path(project_dir) / PROJECT_MANIFEST_FILENAME
    return ProjectManifest.model_validate_json(target.read_text(encoding="utf-8"))


def write_scope_manifest(scope_dir: Path | str, manifest: ScopeManifest) -> Path:
    target = Path(scope_dir) / SCOPE_MANIFEST_FILENAME
    _atomic_write_text(target, manifest.model_dump_json(indent=2))
    return target


def read_scope_manifest(scope_dir: Path | str) -> ScopeManifest:
    target = Path(scope_dir) / SCOPE_MANIFEST_FILENAME
    return ScopeManifest.model_validate_json(target.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# WorkspaceLayout resolver
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class WorkspaceLayout:
    """Resolved location of one case in the canonical layout.

    Use :meth:`for_case_dir` to parse a path; use :meth:`for_new_case`
    to assemble a canonical path from named segments.
    """

    runs_root: Path
    project: str
    scope: str
    wave: str
    case: str

    # ----- factories -----

    @classmethod
    def for_case_dir(
        cls, case_dir: Path | str, *, runs_root: Path | str
    ) -> WorkspaceLayout:
        """Parse ``case_dir`` as ``runs/<project>/<scope>/<wave>/<case>/``.

        Raises :class:`LayoutError` if the path is not exactly four
        levels under ``runs_root``.
        """
        runs = Path(runs_root).expanduser().resolve()
        case = Path(case_dir).expanduser().resolve()
        try:
            rel = case.relative_to(runs)
        except ValueError as exc:
            raise LayoutError(
                f"case dir {case} is not under runs_root {runs}"
            ) from exc
        parts = rel.parts
        if len(parts) != LAYOUT_DEPTH:
            raise LayoutError(
                f"case dir {case} is at depth {len(parts)} under runs_root, "
                f"expected {LAYOUT_DEPTH} (runs/<project>/<scope>/<wave>/<case>/). "
                f"Got parts={parts!r}."
            )
        project, scope, wave, case_name = parts
        for seg, kind in (
            (project, "project"),
            (scope, "scope"),
            (wave, "wave"),
            (case_name, "case"),
        ):
            validate_segment(seg, kind=kind)
        return cls(runs_root=runs, project=project, scope=scope,
                   wave=wave, case=case_name)

    @classmethod
    def for_new_case(
        cls,
        *,
        runs_root: Path | str,
        project: str,
        scope: str,
        wave: str,
        case: str,
    ) -> WorkspaceLayout:
        runs = Path(runs_root).expanduser().resolve()
        return cls(
            runs_root=runs,
            project=validate_segment(project, kind="project"),
            scope=validate_segment(scope, kind="scope"),
            wave=validate_segment(wave, kind="wave"),
            case=validate_segment(case, kind="case"),
        )

    # ----- derived paths -----

    @property
    def project_dir(self) -> Path:
        return self.runs_root / self.project

    @property
    def scope_dir(self) -> Path:
        return self.project_dir / self.scope

    @property
    def wave_dir(self) -> Path:
        return self.scope_dir / self.wave

    @property
    def case_dir(self) -> Path:
        return self.wave_dir / self.case

    @property
    def project_manifest_path(self) -> Path:
        return self.project_dir / PROJECT_MANIFEST_FILENAME

    @property
    def scope_manifest_path(self) -> Path:
        return self.scope_dir / SCOPE_MANIFEST_FILENAME

    # ----- keys (canonical / URL-safe identifiers) -----

    @property
    def project_key(self) -> str:
        return self.project

    @property
    def scope_key(self) -> str:
        return f"{self.project}/{self.scope}"

    @property
    def wave_key(self) -> str:
        return f"{self.project}/{self.scope}/{self.wave}"

    @property
    def case_key(self) -> str:
        return f"{self.project}/{self.scope}/{self.wave}/{self.case}"

    @property
    def is_scratch(self) -> bool:
        return self.project == SCRATCH_PROJECT


# ---------------------------------------------------------------------------
# Best-effort resolvers — walk up looking for scope.json / project.json
# markers so runners can self-locate without an explicit ``runs_root``.
# Return ``None`` for paths outside a canonical layout (e.g. test
# fixtures under ``tmp_path``) so callers can degrade gracefully.
# ---------------------------------------------------------------------------


def try_resolve_wave_context(wave_dir: Path | str) -> tuple[Path, str, str, str] | None:
    """If ``wave_dir`` sits at ``runs/<project>/<scope>/<wave>/`` with both
    ``project.json`` and ``scope.json`` present at the right levels,
    return ``(runs_root, project, scope, wave)``. Otherwise ``None``.
    """
    wd = Path(wave_dir).expanduser().resolve()
    scope_dir = wd.parent
    if not (scope_dir / SCOPE_MANIFEST_FILENAME).is_file():
        return None
    project_dir = scope_dir.parent
    if not (project_dir / PROJECT_MANIFEST_FILENAME).is_file():
        return None
    runs_root = project_dir.parent
    try:
        validate_segment(project_dir.name, kind="project")
        validate_segment(scope_dir.name, kind="scope")
        validate_segment(wd.name, kind="wave")
    except LayoutError:
        return None
    return (runs_root, project_dir.name, scope_dir.name, wd.name)


def try_resolve_layout(case_dir: Path | str) -> WorkspaceLayout | None:
    """Walk up from ``case_dir`` looking for scope.json/project.json
    markers. Returns a :class:`WorkspaceLayout` when found, else ``None``.
    """
    cd = Path(case_dir).expanduser().resolve()
    wave_ctx = try_resolve_wave_context(cd.parent)
    if wave_ctx is None:
        return None
    runs_root, project, scope, wave = wave_ctx
    try:
        validate_segment(cd.name, kind="case")
    except LayoutError:
        return None
    return WorkspaceLayout(
        runs_root=runs_root, project=project, scope=scope,
        wave=wave, case=cd.name,
    )


__all__ = [
    "LAYOUT_DEPTH",
    "PROJECT_MANIFEST_FILENAME",
    "SCOPE_MANIFEST_FILENAME",
    "SCRATCH_PROJECT",
    "LayoutError",
    "ProjectManifest",
    "ScopeManifest",
    "ScopeStatus",
    "WorkspaceLayout",
    "read_project_manifest",
    "read_scope_manifest",
    "try_resolve_layout",
    "try_resolve_wave_context",
    "validate_segment",
    "write_project_manifest",
    "write_scope_manifest",
]
