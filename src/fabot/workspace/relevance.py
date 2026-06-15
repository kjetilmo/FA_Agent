"""Run/report relevance sidecars for dashboard curation.

Execution manifests describe what was run. Relevance sidecars describe
whether a scope or wave is still useful in the dashboard's default view.
Keeping those concerns separate lets stale work move out of the way
without rewriting the audit trail.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, computed_field, field_validator, model_validator

from fabot.workspace.layout import validate_segment

RELEVANCE_FILENAME = "relevance.json"

RelevanceLevel = Literal["scope", "wave"]
RelevanceState = Literal[
    "current",
    "reference",
    "superseded",
    "outdated",
    "invalidated",
    "archived",
]

HIDDEN_RELEVANCE_STATES: frozenset[RelevanceState] = frozenset(
    {"superseded", "outdated", "invalidated", "archived"}
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _clean_tuple(values: tuple[str, ...] | list[str] | None) -> tuple[str, ...]:
    if not values:
        return ()
    out: list[str] = []
    seen: set[str] = set()
    for value in values:
        item = str(value).strip()
        if not item or item in seen:
            continue
        seen.add(item)
        out.append(item)
    return tuple(out)


class RelevanceRecord(BaseModel):
    """Dashboard curation metadata for one scope or wave."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: int = 1
    level: RelevanceLevel
    key: str = Field(min_length=1)
    """``<project>/<scope>`` or ``<project>/<scope>/<wave>``."""
    state: RelevanceState = "current"
    tags: tuple[str, ...] = ()
    reason: str | None = None
    superseded_by: tuple[str, ...] = ()
    supersedes: tuple[str, ...] = ()
    derived_from: tuple[str, ...] = ()
    updated_at: str = Field(default_factory=_utc_now)
    updated_by: str | None = None

    @field_validator("tags", "superseded_by", "supersedes", "derived_from", mode="before")
    @classmethod
    def _clean_tuple_fields(cls, value):
        return _clean_tuple(value)

    @model_validator(mode="after")
    def _check_key_shape(self) -> "RelevanceRecord":
        level, _project, _scope, _wave = split_relevance_key(self.key)
        if level != self.level:
            raise ValueError(
                f"level {self.level!r} does not match key {self.key!r} ({level})"
            )
        return self

    @property
    def hidden_by_default(self) -> bool:
        return is_hidden_state(self.state)


class RelevanceAuditIssue(BaseModel):
    """One read-only housekeeping issue found under a project."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    key: str
    severity: Literal["info", "warn"] = "warn"
    code: str
    message: str


class RelevanceAudit(BaseModel):
    """Read-only curation audit for a project."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    project: str
    n_records: int
    n_hidden: int
    issues: tuple[RelevanceAuditIssue, ...] = ()

    @computed_field
    @property
    def status(self) -> Literal["ok", "warn"]:
        return "warn" if self.issues else "ok"


def is_hidden_state(state: RelevanceState | str) -> bool:
    return state in HIDDEN_RELEVANCE_STATES


def split_relevance_key(key: str) -> tuple[RelevanceLevel, str, str, str | None]:
    """Parse and validate a scope/wave relevance key."""
    parts = [part for part in key.strip("/").split("/") if part]
    if len(parts) not in {2, 3}:
        raise ValueError(
            "relevance key must be <project>/<scope> or <project>/<scope>/<wave>"
        )
    project = validate_segment(parts[0], kind="project")
    scope = validate_segment(parts[1], kind="scope")
    if len(parts) == 2:
        return "scope", project, scope, None
    wave = validate_segment(parts[2], kind="wave")
    return "wave", project, scope, wave


def relevance_path_for_key(runs_root: Path | str, key: str) -> Path:
    level, project, scope, wave = split_relevance_key(key)
    root = Path(runs_root).expanduser().resolve()
    if level == "scope":
        return root / project / scope / RELEVANCE_FILENAME
    assert wave is not None
    return root / project / scope / wave / RELEVANCE_FILENAME


def default_relevance(key: str) -> RelevanceRecord:
    level, _project, _scope, _wave = split_relevance_key(key)
    return RelevanceRecord(level=level, key=key)


def read_relevance(runs_root: Path | str, key: str) -> RelevanceRecord:
    """Read a relevance sidecar, defaulting to ``current`` when absent."""
    path = relevance_path_for_key(runs_root, key)
    if not path.is_file():
        return default_relevance(key)
    return RelevanceRecord.model_validate_json(path.read_text(encoding="utf-8"))


def write_relevance(runs_root: Path | str, record: RelevanceRecord) -> Path:
    """Atomically write ``record`` under its canonical scope/wave root."""
    # Re-parse via the path helper so malformed keys fail before writing.
    target = relevance_path_for_key(runs_root, record.key)
    level, _project, _scope, _wave = split_relevance_key(record.key)
    if level != record.level:
        raise ValueError(f"record level {record.level!r} does not match key")
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_text(record.model_dump_json(indent=2), encoding="utf-8")
    os.replace(tmp, target)
    return target


def update_relevance(
    runs_root: Path | str,
    key: str,
    *,
    state: RelevanceState | None = None,
    tags: list[str] | tuple[str, ...] | None = None,
    reason: str | None = None,
    superseded_by: list[str] | tuple[str, ...] | None = None,
    supersedes: list[str] | tuple[str, ...] | None = None,
    derived_from: list[str] | tuple[str, ...] | None = None,
    updated_by: str | None = None,
) -> RelevanceRecord:
    """Read, update, and write one relevance sidecar."""
    existing = read_relevance(runs_root, key)
    updated = existing.model_copy(
        update={
            "state": state if state is not None else existing.state,
            "tags": _clean_tuple(tags) if tags is not None else existing.tags,
            "reason": reason if reason is not None else existing.reason,
            "superseded_by": (
                _clean_tuple(superseded_by)
                if superseded_by is not None
                else existing.superseded_by
            ),
            "supersedes": (
                _clean_tuple(supersedes)
                if supersedes is not None
                else existing.supersedes
            ),
            "derived_from": (
                _clean_tuple(derived_from)
                if derived_from is not None
                else existing.derived_from
            ),
            "updated_at": _utc_now(),
            "updated_by": updated_by if updated_by is not None else existing.updated_by,
        }
    )
    write_relevance(runs_root, updated)
    return updated


def iter_project_relevance(
    runs_root: Path | str,
    project: str,
) -> list[RelevanceRecord]:
    """Return every explicit relevance sidecar under ``runs/<project>``."""
    project = validate_segment(project, kind="project")
    project_dir = Path(runs_root).expanduser().resolve() / project
    if not project_dir.is_dir():
        return []
    records: list[RelevanceRecord] = []
    for path in sorted(project_dir.rglob(RELEVANCE_FILENAME), key=lambda p: p.as_posix()):
        try:
            records.append(RelevanceRecord.model_validate_json(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    return records


def audit_relevance(runs_root: Path | str, project: str) -> RelevanceAudit:
    """Read-only project curation audit.

    This first pass keeps the audit deliberately conservative: it
    validates explicit sidecars and flags hidden items that lack the
    minimum human-readable reason/supersession trail.
    """
    records = iter_project_relevance(runs_root, project)
    issues: list[RelevanceAuditIssue] = []
    for record in records:
        if record.hidden_by_default and not (record.reason or "").strip():
            issues.append(
                RelevanceAuditIssue(
                    key=record.key,
                    code="hidden-without-reason",
                    message="hidden relevance states should carry a reason",
                )
            )
        if record.state == "superseded" and not record.superseded_by:
            issues.append(
                RelevanceAuditIssue(
                    key=record.key,
                    code="superseded-without-target",
                    message="superseded items should name superseded_by",
                )
            )
    return RelevanceAudit(
        project=project,
        n_records=len(records),
        n_hidden=sum(1 for record in records if record.hidden_by_default),
        issues=tuple(issues),
    )


__all__ = [
    "HIDDEN_RELEVANCE_STATES",
    "RELEVANCE_FILENAME",
    "RelevanceAudit",
    "RelevanceAuditIssue",
    "RelevanceLevel",
    "RelevanceRecord",
    "RelevanceState",
    "audit_relevance",
    "default_relevance",
    "is_hidden_state",
    "iter_project_relevance",
    "read_relevance",
    "relevance_path_for_key",
    "split_relevance_key",
    "update_relevance",
    "write_relevance",
]