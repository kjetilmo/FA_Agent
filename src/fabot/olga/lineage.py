"""Persistent simulation-lineage metadata.

Lineage records describe physical continuity between OLGA runs. Folder
layout is useful for browsing, but restart-driven timelines need explicit
metadata: which case produced the restart state, which case consumed it,
and what time window each case occupies on the shared simulation clock.
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

LINEAGE_FILENAME = "lineage.json"
SEQUENCE_MANIFEST_FILENAME = "sequence.manifest.json"

LineageConfidence = Literal["explicit", "inferred"]
LineageStatus = Literal["queued", "running", "ok", "failed"]
SequenceStatus = Literal["running", "ok", "failed"]


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class CaseLineage(BaseModel):
    """One case's position in a physical simulation sequence.

    Schema v2 added ``scope_key`` and ``wave_key`` so the dashboard
    tree can stitch a case to its scope/wave without parsing folder
    paths. Both are required for ``confidence="explicit"`` rows
    (written by the library runners) and optional for
    ``confidence="inferred"`` rows (built on the fly by the dashboard
    fallback path).

    Schema v3 introduced globally-unique case identifiers (Phase 4A):
    ``case_uid`` mirrors :attr:`fabot.olga.case_runner.CaseSpec.case_uid`
    onto the lineage row, and ``parent_case_uid`` / ``parent_snapshot_id``
    replace the path-based ``parent_restart_file`` reference with a
    location-independent edge into the parent's ``restart_artefacts``
    list. Schema v4 (Phase 5 wipe) drops the legacy path-based fields
    ``parent_case_key`` and ``parent_restart_file``; restart lineage
    is now UID-only.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: int = 4
    sequence_id: str = Field(min_length=1)
    sequence_label: str = Field(min_length=1)
    sequence_root: str = Field(min_length=1)
    case_key: str = Field(min_length=1)
    case_dir: str = Field(min_length=1)
    case_index: int = Field(ge=0)
    stage: str | None = None
    restart_file: str | None = None
    start_time_s: float = Field(ge=0.0)
    end_time_s_absolute: float | None = None
    output_tpl: str | None = None
    output_ppl: str | None = None
    topology_signature: str | None = None
    status: LineageStatus = "queued"
    confidence: LineageConfidence = "explicit"
    created_at: str = Field(default_factory=_utc_now)

    # --- v2 additions: workspace-layout cross-references -----------------
    scope_key: str | None = None
    """``<project>/<scope>`` — the scope this case belongs to."""
    wave_key: str | None = None
    """``<project>/<scope>/<wave>`` — the wave this case belongs to."""

    # --- v3 additions: UID-anchored lineage edges ------------------------
    case_uid: str | None = None
    """Globally-unique case identifier mirrored from the CaseSpec."""
    parent_case_uid: str | None = None
    """UID of the case whose restart artefact this case consumes."""
    parent_snapshot_id: str | None = None
    """``snapshot_id`` of the chunk inside the parent's ``.rsw`` consumed
    by this case (matches one of the parent's ``restart_artefacts``)."""

    @model_validator(mode="after")
    def _check_time_window(self) -> CaseLineage:
        if (
            self.end_time_s_absolute is not None
            and self.end_time_s_absolute < self.start_time_s
        ):
            raise ValueError(
                "end_time_s_absolute must be >= start_time_s "
                f"({self.end_time_s_absolute} < {self.start_time_s})"
            )
        if self.case_index == 0 and self.parent_case_uid is not None:
            raise ValueError("case_index=0 cannot have parent_case_uid")
        if (
            self.case_index > 0
            and self.parent_case_uid is None
            and self.confidence == "explicit"
            and self.wave_key is None
        ):
            raise ValueError(
                "explicit non-root lineage rows need parent_case_uid "
                "(or wave_key for parallel wave members)"
            )
        # v3: parent_case_uid and parent_snapshot_id travel together —
        # the snapshot_id is meaningless without the case it lives in,
        # and a UID parent reference is incomplete without picking a
        # chunk inside that parent's .rsw.
        if (self.parent_case_uid is None) ^ (self.parent_snapshot_id is None):
            raise ValueError(
                "parent_case_uid and parent_snapshot_id must be set together"
            )
        # Phase-1 note: scope_key / wave_key are optional in the model
        # (compatibility with the legacy chain_runner caller). Phase 2
        # populates them in every library-written explicit row, and
        # Phase 4 enforces presence at the dashboard-tree read site.
        return self


class SequenceManifest(BaseModel):
    """Manifest for a physical run sequence."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: int = 1
    sequence_id: str = Field(min_length=1)
    sequence_label: str = Field(min_length=1)
    sequence_root: str = Field(min_length=1)
    status: SequenceStatus = "running"
    chain_end_time_s: float | None = None
    cases: tuple[CaseLineage, ...] = ()
    created_at: str = Field(default_factory=_utc_now)
    updated_at: str = Field(default_factory=_utc_now)

    @model_validator(mode="after")
    def _check_unique_cases(self) -> SequenceManifest:
        indices = [case.case_index for case in self.cases]
        if len(indices) != len(set(indices)):
            raise ValueError("duplicate case_index values in sequence manifest")
        keys = [case.case_key for case in self.cases]
        if len(keys) != len(set(keys)):
            raise ValueError("duplicate case_key values in sequence manifest")
        return self


def make_sequence_id(sequence_root: Path | str, label: str) -> str:
    """Return a stable id for a sequence rooted at ``sequence_root``."""
    root = str(Path(sequence_root).expanduser().resolve()).lower()
    digest = hashlib.sha1(root.encode("utf-8")).hexdigest()[:10]
    safe_label = _safe_segment(label or "sequence")
    return f"{safe_label}-{digest}"


def infer_stage(label: str) -> str:
    """Best-effort stage label from a case or chain step name."""
    text = label.lower().replace("_", "-")
    if "steady" in text or "seed" in text or "production" in text:
        return "steady"
    if "cool" in text or "shutdown" in text or "shut-in" in text:
        return "cooldown"
    if "blow" in text or "depress" in text:
        return "blowdown"
    if "restart" in text or "start-up" in text or "startup" in text or "warm" in text:
        return "restart"
    if "relax" in text:
        return "relax"
    return label


def topology_signature_for_network(network: Any) -> str:
    """Hash the restart-relevant network topology and geometry."""
    payload = {
        "branches": [
            {
                "name": branch.name,
                "pipes": [
                    {
                        "length_m": pipe.length_m,
                        "inner_diameter_m": pipe.inner_diameter_m,
                        "wall_thickness_m": pipe.wall_thickness_m,
                        "roughness_m": pipe.roughness_m,
                        "inclination_deg": pipe.inclination_deg,
                    }
                    for pipe in branch.pipes
                ],
            }
            for branch in network.branches
        ],
        "nodes": sorted((node.name, node.kind) for node in network.nodes),
        "connections": sorted(
            (
                conn.node,
                tuple(sorted((endpoint.branch, endpoint.terminal) for endpoint in conn.endpoints)),
            )
            for conn in network.connections
        ),
    }
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def lineage_from_result(
    *,
    sequence_id: str,
    sequence_label: str,
    sequence_root: Path | str,
    case_key: str,
    case_dir: Path | str,
    case_index: int,
    case_name: str,
    result: Any,
    network: Any,
    confidence: LineageConfidence = "explicit",
    scope_key: str | None = None,
    wave_key: str | None = None,
    parent_case_uid: str | None = None,
    parent_snapshot_id: str | None = None,
) -> CaseLineage:
    """Build a lineage row from a completed ``CaseResult``-like object."""
    case_dir = Path(case_dir)
    outputs = _output_files(case_dir)
    return CaseLineage(
        sequence_id=sequence_id,
        sequence_label=sequence_label,
        sequence_root=str(Path(sequence_root).expanduser().resolve()),
        case_key=case_key,
        case_dir=str(case_dir.expanduser().resolve()),
        case_index=case_index,
        stage=infer_stage(case_name),
        restart_file=getattr(result, "restart_file", None),
        start_time_s=float(getattr(result, "start_time_s", 0.0) or 0.0),
        end_time_s_absolute=getattr(result, "end_time_s_absolute", None),
        output_tpl=str(outputs["tpl"]) if "tpl" in outputs else None,
        output_ppl=str(outputs["ppl"]) if "ppl" in outputs else None,
        topology_signature=topology_signature_for_network(network),
        status=getattr(result, "status", "queued"),
        confidence=confidence,
        scope_key=scope_key,
        wave_key=wave_key,
        case_uid=getattr(result, "case_uid", None),
        parent_case_uid=parent_case_uid,
        parent_snapshot_id=parent_snapshot_id,
    )


def write_case_lineage(case_dir: Path | str, lineage: CaseLineage) -> Path:
    from fabot.workspace import lineage_json_path

    case_dir = Path(case_dir)
    target = lineage_json_path(case_dir, uid=lineage.case_uid)
    _atomic_write_text(target, lineage.model_dump_json(indent=2))
    return target


def read_case_lineage(case_dir: Path | str) -> CaseLineage:
    from fabot.workspace import lineage_json_path

    target = lineage_json_path(Path(case_dir))
    return CaseLineage.model_validate_json(target.read_text(encoding="utf-8"))


def write_sequence_manifest(
    sequence_root: Path | str,
    manifest: SequenceManifest,
) -> Path:
    target = Path(sequence_root) / SEQUENCE_MANIFEST_FILENAME
    _atomic_write_text(target, manifest.model_dump_json(indent=2))
    return target


def read_sequence_manifest(sequence_root: Path | str) -> SequenceManifest:
    target = Path(sequence_root) / SEQUENCE_MANIFEST_FILENAME
    return SequenceManifest.model_validate_json(target.read_text(encoding="utf-8"))


def manifest_with_case(
    manifest: SequenceManifest,
    lineage: CaseLineage,
    *,
    status: SequenceStatus | None = None,
    chain_end_time_s: float | None = None,
) -> SequenceManifest:
    """Return ``manifest`` with ``lineage`` inserted or replaced."""
    rows = [case for case in manifest.cases if case.case_key != lineage.case_key]
    rows.append(lineage)
    rows.sort(key=lambda case: case.case_index)
    return manifest.model_copy(
        update={
            "cases": tuple(rows),
            "status": status or manifest.status,
            "chain_end_time_s": chain_end_time_s,
            "updated_at": _utc_now(),
        }
    )


def _output_files(workdir: Path) -> dict[str, Path]:
    out: dict[str, Path] = {}
    for suffix, key in ((".tpl", "tpl"), (".ppl", "ppl")):
        candidates = [
            path for path in workdir.glob(f"*{suffix}")
            if path.is_file() and path.stat().st_size > 0
        ]
        if candidates:
            candidates.sort(key=lambda path: path.stat().st_mtime, reverse=True)
            out[key] = candidates[0].resolve()
    return out


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _safe_segment(label: str) -> str:
    return "".join(char if char.isalnum() or char in "-_." else "_" for char in label)


__all__ = [
    "LINEAGE_FILENAME",
    "SEQUENCE_MANIFEST_FILENAME",
    "CaseLineage",
    "SequenceManifest",
    "infer_stage",
    "lineage_from_result",
    "make_sequence_id",
    "manifest_with_case",
    "read_case_lineage",
    "read_sequence_manifest",
    "topology_signature_for_network",
    "write_case_lineage",
    "write_sequence_manifest",
]