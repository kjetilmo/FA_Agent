"""Dashboard discovery helpers for physical simulation lineage."""

from __future__ import annotations

import json
from pathlib import Path

from fabot.dashboard.runs_index import CaseEntry
from fabot.olga.lineage import (
    LINEAGE_FILENAME,
    SEQUENCE_MANIFEST_FILENAME,
    CaseLineage,
    SequenceManifest,
    infer_stage,
    read_case_lineage,
)


def lineage_payload(
    *,
    entries: list[CaseEntry],
    runs_root: Path,
    current_key: str,
) -> dict:
    """Return explicit or inferred lineage touching ``current_key``."""
    entry_by_key = {_case_key(entry): entry for entry in entries}
    current_entry = entry_by_key.get(current_key)
    if current_entry is None:
        return _empty_payload(current_key, "current case is not in the runs index")

    explicit = _explicit_sequences(entries, runs_root)
    current_explicit = explicit["by_key"].get(current_key)
    if current_explicit is not None:
        sequence_id = current_explicit.sequence_id
        rows = explicit["by_sequence"].get(sequence_id, [])
        rows = [row for row in rows if _row_entry_key(row, entries) in entry_by_key]
        rows.sort(key=lambda row: (row.case_index, row.start_time_s, row.case_key))
        return _payload_from_rows(
            rows=rows,
            entries=entries,
            current_key=current_key,
            confidence="explicit",
        )

    inferred = _inferred_sequence(entries, current_key)
    if inferred is not None:
        return inferred
    return _empty_payload(current_key, "no explicit or restart-inferred lineage found")


def _explicit_sequences(entries: list[CaseEntry], runs_root: Path) -> dict:
    entry_by_dir = {entry.workdir.resolve(): entry for entry in entries}
    rows_by_key: dict[str, CaseLineage] = {}
    rows_by_sequence: dict[str, list[CaseLineage]] = {}

    for manifest_path in runs_root.rglob(SEQUENCE_MANIFEST_FILENAME):
        try:
            manifest = SequenceManifest.model_validate_json(
                manifest_path.read_text(encoding="utf-8")
            )
        except (OSError, ValueError):
            continue
        for row in manifest.cases:
            entry = entry_by_dir.get(Path(row.case_dir).resolve())
            if entry is None:
                continue
            key = _case_key(entry)
            rows_by_key.setdefault(key, row)
            rows_by_sequence.setdefault(row.sequence_id, []).append(row)

    for entry in entries:
        if not (entry.workdir / LINEAGE_FILENAME).is_file():
            continue
        try:
            row = read_case_lineage(entry.workdir)
        except (OSError, ValueError):
            continue
        key = _case_key(entry)
        previous = rows_by_key.get(key)
        rows_by_key[key] = row
        if previous is not None:
            old_rows = rows_by_sequence.get(previous.sequence_id, [])
            rows_by_sequence[previous.sequence_id] = [
                item for item in old_rows if _row_entry_key(item, entries) != key
            ]
        rows_by_sequence.setdefault(row.sequence_id, []).append(row)

    return {"by_key": rows_by_key, "by_sequence": rows_by_sequence}


def _payload_from_rows(
    *,
    rows: list[CaseLineage],
    entries: list[CaseEntry],
    current_key: str,
    confidence: str,
) -> dict:
    if not rows:
        return _empty_payload(current_key, "lineage sequence has no indexed cases")
    entry_by_dir = {entry.workdir.resolve(): entry for entry in entries}
    key_by_uid: dict[str, str] = {}
    for row in rows:
        if row.case_uid:
            entry = entry_by_dir.get(Path(row.case_dir).resolve())
            if entry is not None:
                key_by_uid[row.case_uid] = _case_key(entry)
    cases = []
    for row in rows:
        entry = entry_by_dir.get(Path(row.case_dir).resolve())
        if entry is None:
            continue
        key = _case_key(entry)
        parent_key = key_by_uid.get(row.parent_case_uid) if row.parent_case_uid else None
        cases.append(_case_payload(entry, key, row, current_key, parent_case_key=parent_key))
    if not cases:
        return _empty_payload(current_key, "lineage sequence has no visible cases")
    first = rows[0]
    return {
        "available": len(cases) > 1,
        "current": current_key,
        "refs": [case["key"] for case in cases],
        "sequence": {
            "id": first.sequence_id,
            "label": first.sequence_label,
            "root": first.sequence_root,
            "confidence": confidence,
            "status": _sequence_status(rows),
        },
        "cases": cases,
        "notes": [],
    }


def _inferred_sequence(entries: list[CaseEntry], current_key: str) -> dict | None:
    entry_by_key = {_case_key(entry): entry for entry in entries}
    result_by_key = {
        key: result
        for key, entry in entry_by_key.items()
        if (result := _read_result(entry.workdir)) is not None
    }
    restart_to_key: dict[str, str] = {}
    for key, result in result_by_key.items():
        restart_file = _normal_path(result.get("restart_file"))
        if restart_file is not None:
            restart_to_key[restart_file] = key

    parent_by_child: dict[str, str] = {}
    children_by_parent: dict[str, list[str]] = {}
    for key, result in result_by_key.items():
        restart_parent = _normal_path(result.get("restart_parent"))
        if restart_parent is None:
            continue
        parent_key = restart_to_key.get(restart_parent)
        if parent_key is None or parent_key == key:
            continue
        parent_by_child[key] = parent_key
        children_by_parent.setdefault(parent_key, []).append(key)

    if current_key not in parent_by_child and current_key not in children_by_parent:
        return None

    component = _connected_component(current_key, parent_by_child, children_by_parent)
    ordered = sorted(
        component,
        key=lambda key: (
            float(result_by_key.get(key, {}).get("start_time_s") or 0.0),
            key,
        ),
    )
    cases = []
    for index, key in enumerate(ordered):
        entry = entry_by_key[key]
        result = result_by_key.get(key, {})
        parent_key = parent_by_child.get(key)
        case_payload = {
            "key": key,
            "slug": entry.slug,
            "name": entry.name,
            "group": _group_name(entry.slug),
            "label": f"{_group_name(entry.slug)} / {entry.name}",
            "current": key == current_key,
            "case_index": index,
            "stage": infer_stage(f"{entry.slug}/{entry.name}"),
            "parent_case_key": parent_key,
            "parent_restart_file": result.get("restart_parent"),
            "restart_file": result.get("restart_file"),
            "start_time_s": float(result.get("start_time_s") or 0.0),
            "end_time_s_absolute": result.get("end_time_s_absolute"),
            "status": result.get("status") or entry.status,
            "confidence": "inferred",
            "output_tpl": None,
            "output_ppl": None,
        }
        cases.append(case_payload)
    return {
        "available": len(cases) > 1,
        "current": current_key,
        "refs": [case["key"] for case in cases],
        "sequence": {
            "id": f"inferred:{ordered[0]}",
            "label": "Inferred restart lineage",
            "root": str(entry_by_key[ordered[0]].workdir.parent.resolve()),
            "confidence": "inferred",
            "status": _payload_status(cases),
        },
        "cases": cases,
        "notes": ["lineage inferred from result.json restart_file/restart_parent"],
    }


def _connected_component(
    current_key: str,
    parent_by_child: dict[str, str],
    children_by_parent: dict[str, list[str]],
) -> set[str]:
    seen: set[str] = set()
    stack = [current_key]
    while stack:
        key = stack.pop()
        if key in seen:
            continue
        seen.add(key)
        parent = parent_by_child.get(key)
        if parent is not None:
            stack.append(parent)
        stack.extend(children_by_parent.get(key, []))
    return seen


def _case_payload(
    entry: CaseEntry,
    key: str,
    row: CaseLineage,
    current_key: str,
    *,
    parent_case_key: str | None = None,
) -> dict:
    group = _group_name(entry.slug)
    return {
        "key": key,
        "slug": entry.slug,
        "name": entry.name,
        "group": group,
        "label": f"{group} / {entry.name}",
        "current": key == current_key,
        "case_index": row.case_index,
        "stage": row.stage,
        "parent_case_key": parent_case_key,
        "parent_case_uid": row.parent_case_uid,
        "parent_snapshot_id": row.parent_snapshot_id,
        "restart_file": row.restart_file,
        "start_time_s": row.start_time_s,
        "end_time_s_absolute": row.end_time_s_absolute,
        "status": row.status,
        "confidence": row.confidence,
        "output_tpl": row.output_tpl,
        "output_ppl": row.output_ppl,
    }


def _case_key(entry: CaseEntry) -> str:
    return f"{entry.slug}/{entry.name}" if entry.slug else entry.name


def _row_entry_key(row: CaseLineage, entries: list[CaseEntry]) -> str | None:
    row_dir = Path(row.case_dir).resolve()
    for entry in entries:
        if entry.workdir.resolve() == row_dir:
            return _case_key(entry)
    return None


def _read_result(workdir: Path) -> dict | None:
    from fabot.workspace import find_result_json

    path = find_result_json(workdir)
    if path is None:
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _normal_path(value: object) -> str | None:
    if not value:
        return None
    try:
        return str(Path(str(value)).expanduser().resolve()).lower()
    except OSError:
        return str(value).lower()


def _group_name(slug: str) -> str:
    parts = [part for part in slug.strip("/").split("/") if part]
    if len(parts) >= 2:
        return parts[1]
    if parts:
        return "(project root)"
    return "(root)"


def _sequence_status(rows: list[CaseLineage]) -> str:
    if any(row.status == "failed" for row in rows):
        return "failed"
    if any(row.status in {"queued", "running"} for row in rows):
        return "running"
    return "ok"


def _payload_status(cases: list[dict]) -> str:
    if any(case["status"] == "failed" for case in cases):
        return "failed"
    if any(case["status"] in {"queued", "running"} for case in cases):
        return "running"
    return "ok"


def _empty_payload(current_key: str, note: str) -> dict:
    return {
        "available": False,
        "current": current_key,
        "refs": [current_key],
        "sequence": None,
        "cases": [],
        "notes": [note],
    }


__all__ = ["lineage_payload"]