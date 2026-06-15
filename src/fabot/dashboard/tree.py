"""Workspace tree builder — read-only view of ``runs/``.

Walks the canonical ``runs/<project>/<scope>/<wave>/<case>/`` layout
and produces a :class:`WorkspaceTree`: typed Pydantic nodes for every
project / scope / wave / case found on disk, plus a global UID index
and a reverse-lineage map (parent UID → child UIDs).

This is the data backbone for the Phase 4B explorer rewrite. No UI
here; consumers (the dashboard, the CLI, tests) read the tree and
render whatever view they need.

Cases without canonical layout markers (missing ``project.json`` or
``scope.json``), and cases without a ``case_uid`` (pre-Phase-4A.6),
are bucketed under :attr:`WorkspaceTree.unanchored` so they are
visible but clearly distinguished from anchored cases.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from fabot.dashboard.runs_index import iter_case_workdirs
from fabot.workspace import (
    RelevanceRecord,
    SCOPE_MANIFEST_FILENAME,
    ScopeManifest,
    find_case_json,
    find_lineage_json,
    find_result_json,
    is_valid_uid,
    read_project_manifest,
    read_relevance,
    read_scope_manifest,
    try_resolve_layout,
)
from fabot.workspace.layout import PROJECT_MANIFEST_FILENAME

CaseStatus = Literal["queued", "running", "ok", "failed", "unknown"]
_IGNORED_DIR_NAMES = {"__pycache__"}


# ---------------------------------------------------------------------------
# Node models
# ---------------------------------------------------------------------------


class CaseNode(BaseModel):
    """One case directory found on disk."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    """Workdir basename."""
    case_dir: str
    """Absolute path to the case workdir."""
    case_uid: str | None = None
    """UID from ``case.<uid>.json`` filename or the spec's ``case_uid``
    field. ``None`` for legacy pre-4A.6 cases."""
    project: str | None = None
    scope: str | None = None
    wave: str | None = None
    case_key: str | None = None
    """``<project>/<scope>/<wave>/<case>`` when anchored, else ``None``."""
    parent_case_uid: str | None = None
    """From ``lineage.json`` when present."""
    parent_snapshot_id: str | None = None
    status: CaseStatus = "unknown"
    has_lineage: bool = False


class WaveNode(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    project: str
    scope: str
    name: str
    wave_dir: str
    wave_key: str
    """``<project>/<scope>/<wave>``."""
    kind: str | None = None
    """``wave`` | ``profile`` | ``chain`` from the manifest."""
    parent_wave_key: str | None = None
    relevance: RelevanceRecord
    case_uids: list[str] = Field(default_factory=list)
    """UIDs of anchored child cases that carry a UID."""
    legacy_case_dirs: list[str] = Field(default_factory=list)
    """Anchored child case dirs whose ``case.json`` carries no UID."""


class ScopeNode(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    project: str
    name: str
    scope_dir: str
    scope_key: str
    """``<project>/<scope>``."""
    recipe: str | None = None
    goal: str | None = None
    status: str | None = None
    """``open`` | ``closed`` | ``aborted`` from ``scope.json``."""
    relevance: RelevanceRecord
    wave_keys: list[str] = Field(default_factory=list)


class ProjectNode(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    project_dir: str
    description: str | None = None
    scope_keys: list[str] = Field(default_factory=list)


class WorkspaceTree(BaseModel):
    """Whole-workspace snapshot produced by :func:`build_tree`."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    runs_root: str
    projects: dict[str, ProjectNode] = Field(default_factory=dict)
    """Keyed by project name."""
    scopes: dict[str, ScopeNode] = Field(default_factory=dict)
    """Keyed by ``<project>/<scope>``."""
    waves: dict[str, WaveNode] = Field(default_factory=dict)
    """Keyed by ``<project>/<scope>/<wave>``."""
    cases_by_uid: dict[str, CaseNode] = Field(default_factory=dict)
    unanchored: list[CaseNode] = Field(default_factory=list)
    """Cases that either sit outside the canonical layout or have no
    ``case_uid`` to anchor them in the UID index."""
    children_by_uid: dict[str, list[str]] = Field(default_factory=dict)
    """Reverse lineage: parent UID → list of child UIDs. Built from
    each case's ``lineage.json``; cross-project edges are kept (the
    cross-project restart validator in Phase 4A.8 decides what to do
    with them)."""


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _read_json_quiet(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _is_visible_dir(path: Path) -> bool:
    return path.is_dir() and path.name not in _IGNORED_DIR_NAMES and not path.name.startswith(".")


def _status_from_result(case_dir: Path) -> CaseStatus:
    result = find_result_json(case_dir)
    if result is None:
        return "queued"
    payload = _read_json_quiet(result)
    if payload is None:
        return "failed"
    raw = payload.get("status")
    if raw == "ok":
        return "ok"
    if raw == "failed":
        return "failed"
    return "unknown"


def _uid_from_case_json(case_json: Path) -> str | None:
    """Extract a UID from ``case.<uid>.json`` filename, or from the
    case payload's ``case_uid`` field. Returns ``None`` if neither
    yields a valid UID."""
    # Filename form: case.<uid>.json
    stem_parts = case_json.name.split(".")
    if len(stem_parts) == 3 and stem_parts[0] == "case" and stem_parts[2] == "json":
        candidate = stem_parts[1]
        if is_valid_uid(candidate):
            return candidate
    payload = _read_json_quiet(case_json)
    if payload is None:
        return None
    uid = payload.get("case_uid")
    if isinstance(uid, str) and is_valid_uid(uid):
        return uid
    return None


def _build_case_node(case_dir: Path) -> CaseNode | None:
    """Build a :class:`CaseNode` for ``case_dir``. Returns ``None`` if
    no case sidecar is present (defensive — the caller already filters)."""
    case_json = find_case_json(case_dir)
    if case_json is None:
        return None
    case_uid = _uid_from_case_json(case_json)
    layout = try_resolve_layout(case_dir)
    project = layout.project if layout else None
    scope = layout.scope if layout else None
    wave = layout.wave if layout else None
    case_key = layout.case_key if layout else None

    lineage_path = find_lineage_json(case_dir)
    parent_uid: str | None = None
    parent_snapshot: str | None = None
    if lineage_path is not None:
        lineage_payload = _read_json_quiet(lineage_path)
        if lineage_payload is not None:
            raw_uid = lineage_payload.get("parent_case_uid")
            raw_snap = lineage_payload.get("parent_snapshot_id")
            if isinstance(raw_uid, str) and raw_uid:
                parent_uid = raw_uid
            if isinstance(raw_snap, str) and raw_snap:
                parent_snapshot = raw_snap

    return CaseNode(
        name=case_dir.name,
        case_dir=str(case_dir),
        case_uid=case_uid,
        project=project,
        scope=scope,
        wave=wave,
        case_key=case_key,
        parent_case_uid=parent_uid,
        parent_snapshot_id=parent_snapshot,
        status=_status_from_result(case_dir),
        has_lineage=lineage_path is not None,
    )


def _scan_projects(
    runs_root: Path,
) -> tuple[dict[str, ProjectNode], dict[str, ScopeNode], dict[str, WaveNode]]:
    """Walk top-level project / scope / wave dirs and build skeleton
    nodes from their manifests. Case lists are filled in later."""
    projects: dict[str, ProjectNode] = {}
    scopes: dict[str, ScopeNode] = {}
    waves: dict[str, WaveNode] = {}

    for project_dir in sorted(p for p in runs_root.iterdir() if _is_visible_dir(p)):
        if not (project_dir / PROJECT_MANIFEST_FILENAME).is_file():
            continue
        try:
            project_manifest = read_project_manifest(project_dir)
        except (OSError, ValueError):
            continue
        project_name = project_manifest.name
        scope_keys: list[str] = []

        for scope_dir in sorted(s for s in project_dir.iterdir() if _is_visible_dir(s)):
            if not (scope_dir / SCOPE_MANIFEST_FILENAME).is_file():
                continue
            try:
                scope_manifest: ScopeManifest = read_scope_manifest(scope_dir)
            except (OSError, ValueError):
                continue
            scope_key = f"{project_name}/{scope_dir.name}"
            scope_keys.append(scope_key)
            wave_keys: list[str] = []

            for wave_dir in sorted(w for w in scope_dir.iterdir() if _is_visible_dir(w)):
                wave_key = f"{scope_key}/{wave_dir.name}"
                wave_keys.append(wave_key)
                manifest_path = wave_dir / "wave.manifest.json"
                kind: str | None = None
                parent_wave_key: str | None = None
                if manifest_path.is_file():
                    payload = _read_json_quiet(manifest_path)
                    if payload is not None:
                        raw_kind = payload.get("kind")
                        if isinstance(raw_kind, str):
                            kind = raw_kind
                        raw_parent = payload.get("parent_wave_key")
                        if isinstance(raw_parent, str) and raw_parent:
                            parent_wave_key = raw_parent
                waves[wave_key] = WaveNode(
                    project=project_name,
                    scope=scope_dir.name,
                    name=wave_dir.name,
                    wave_dir=str(wave_dir),
                    wave_key=wave_key,
                    kind=kind,
                    parent_wave_key=parent_wave_key,
                    relevance=read_relevance(runs_root, wave_key),
                )

            scopes[scope_key] = ScopeNode(
                project=project_name,
                name=scope_dir.name,
                scope_dir=str(scope_dir),
                scope_key=scope_key,
                recipe=scope_manifest.recipe,
                goal=scope_manifest.goal,
                status=scope_manifest.status,
                relevance=read_relevance(runs_root, scope_key),
                wave_keys=wave_keys,
            )

        projects[project_name] = ProjectNode(
            name=project_name,
            project_dir=str(project_dir),
            description=project_manifest.description,
            scope_keys=scope_keys,
        )

    return projects, scopes, waves


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def build_tree(runs_root: Path | str) -> WorkspaceTree:
    """Walk ``runs_root`` and produce a :class:`WorkspaceTree`.

    The tree is built from on-disk sidecars only — no process probing,
    no log parsing. It is safe to call from any thread and from tests
    against a ``tmp_path`` fixture; missing or malformed sidecars are
    skipped silently (the case still appears under :attr:`unanchored`
    when its workdir is otherwise discoverable).
    """
    runs_root_path = Path(runs_root).expanduser().resolve()
    tree = WorkspaceTree(runs_root=str(runs_root_path))
    if not runs_root_path.is_dir():
        return tree

    projects, scopes, waves = _scan_projects(runs_root_path)

    cases_by_uid: dict[str, CaseNode] = {}
    unanchored: list[CaseNode] = []
    children_by_uid: dict[str, list[str]] = {}

    # Pre-resolve which wave node (if any) each anchored case belongs to,
    # so we can append to its `case_uids` / `legacy_case_dirs` lists.
    wave_case_uids: dict[str, list[str]] = {k: [] for k in waves}
    wave_legacy_dirs: dict[str, list[str]] = {k: [] for k in waves}

    for case_dir in iter_case_workdirs(runs_root_path):
        node = _build_case_node(case_dir)
        if node is None:
            continue

        anchored_wave_key: str | None = None
        if node.project and node.scope and node.wave:
            anchored_wave_key = f"{node.project}/{node.scope}/{node.wave}"
            # Only treat as anchored if both the scope and the wave
            # appear in the manifest scan; otherwise the path is
            # canonical-looking but unsupported.
            if anchored_wave_key not in waves:
                anchored_wave_key = None

        if node.case_uid is not None and anchored_wave_key is not None:
            cases_by_uid[node.case_uid] = node
            wave_case_uids[anchored_wave_key].append(node.case_uid)
        elif anchored_wave_key is not None:
            # Anchored layout but no UID → legacy case in a known wave.
            wave_legacy_dirs[anchored_wave_key].append(node.case_dir)
            unanchored.append(node)
        else:
            # No canonical layout → unanchored regardless of UID.
            unanchored.append(node)
            if node.case_uid is not None:
                # Still index by UID for cross-references; the case is
                # discoverable from the global index even though it
                # has no project/scope/wave parent.
                cases_by_uid[node.case_uid] = node

        if node.parent_case_uid is not None:
            children_by_uid.setdefault(node.parent_case_uid, []).append(
                node.case_uid or node.case_dir
            )

    # Fold per-wave child lists back into the wave nodes.
    waves_filled: dict[str, WaveNode] = {}
    for key, wave_node in waves.items():
        waves_filled[key] = wave_node.model_copy(
            update={
                "case_uids": wave_case_uids[key],
                "legacy_case_dirs": wave_legacy_dirs[key],
            }
        )

    return WorkspaceTree(
        runs_root=str(runs_root_path),
        projects=projects,
        scopes=scopes,
        waves=waves_filled,
        cases_by_uid=cases_by_uid,
        unanchored=unanchored,
        children_by_uid=children_by_uid,
    )


__all__ = [
    "CaseNode",
    "CaseStatus",
    "ProjectNode",
    "ScopeNode",
    "WaveNode",
    "WorkspaceTree",
    "build_tree",
]
