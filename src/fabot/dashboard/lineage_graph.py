"""Project-level lineage graph discovery for the dashboard explorer."""

from __future__ import annotations

import json
from collections import defaultdict, deque
from pathlib import Path
from typing import Any

from fabot.dashboard import explorer as _explorer
from fabot.dashboard.runs_index import CaseEntry
from fabot.olga.lineage import (
    LINEAGE_FILENAME,
    SEQUENCE_MANIFEST_FILENAME,
    CaseLineage,
    SequenceManifest,
    infer_stage,
    read_case_lineage,
    topology_signature_for_network,
)
from fabot.olga.network_builder import NetworkSpec

_TIME_TOLERANCE_S = 1.0e-3


def build_project_graph(
    *,
    entries: list[CaseEntry],
    runs_root: Path,
    project: str,
    seed_case_key: str | None = None,
) -> dict:
    """Build a restart-lineage graph for one project."""
    project = project.strip("/")
    project_entries = _project_entries(entries, project)
    entry_by_key = {_case_key(entry): entry for entry in project_entries}
    explicit = _explicit_lineage(project_entries, runs_root)

    nodes_by_key: dict[str, dict] = {}
    for key, entry in entry_by_key.items():
        lineage = explicit["by_key"].get(key)
        nodes_by_key[key] = _node_payload(entry, key, lineage)

    edges_by_pair: dict[tuple[str, str], dict] = {}
    for child_key, row in explicit["by_key"].items():
        if child_key not in nodes_by_key:
            continue
        parent_key = _explicit_parent_key(row, explicit, entry_by_key, nodes_by_key)
        if parent_key is None or parent_key not in nodes_by_key or parent_key == child_key:
            continue
        edge = _edge_payload(
            nodes_by_key,
            parent_key=parent_key,
            child_key=child_key,
            confidence=row.confidence,
            source="lineage",
        )
        edges_by_pair[(parent_key, child_key)] = edge

    for child_key, child in nodes_by_key.items():
        parent_restart = child.get("restart_parent")
        if not parent_restart:
            continue
        parent_key = _restart_file_owner(nodes_by_key, parent_restart)
        if parent_key is None or parent_key == child_key:
            continue
        pair = (parent_key, child_key)
        if pair in edges_by_pair:
            continue
        edges_by_pair[pair] = _edge_payload(
            nodes_by_key,
            parent_key=parent_key,
            child_key=child_key,
            confidence="inferred",
            source="result-json",
        )

    edges = sorted(
        edges_by_pair.values(),
        key=lambda edge: (
            _node_sort_key(nodes_by_key[edge["parent"]]),
            _node_sort_key(nodes_by_key[edge["child"]]),
        ),
    )
    roots = _roots(nodes_by_key, edges)
    depths = _depths(nodes_by_key, edges, roots)
    for key, depth in depths.items():
        nodes_by_key[key]["depth"] = depth

    seed = seed_case_key if seed_case_key in nodes_by_key else None
    if seed is None:
        seed = _default_seed(nodes_by_key, roots)
    selection = default_selection(nodes_by_key, edges, seed)

    return {
        "kind": "lineage-graph",
        "project": project,
        "seed_case_key": seed,
        "roots": roots,
        "nodes": sorted(nodes_by_key.values(), key=_node_sort_key),
        "edges": edges,
        "default_selection": selection,
        "notes": _graph_notes(nodes_by_key, edges),
    }


def selection_from_graph(
    graph: dict,
    *,
    seed_case_key: str | None = None,
    mode: str = "path",
    selected_case_keys: list[str] | None = None,
) -> dict:
    """Return selected refs/lanes from a graph payload."""
    nodes_by_key = {node["key"]: node for node in graph.get("nodes", [])}
    edges = list(graph.get("edges", []))
    if mode not in {"path", "branches"}:
        raise ValueError("mode must be 'path' or 'branches'")
    seed = seed_case_key if seed_case_key in nodes_by_key else graph.get("seed_case_key")
    if seed not in nodes_by_key:
        seed = _default_seed(nodes_by_key, graph.get("roots", []))
    if mode == "path":
        return default_selection(nodes_by_key, edges, seed)

    targets = [key for key in (selected_case_keys or []) if key in nodes_by_key]
    if not targets:
        targets = default_selection(nodes_by_key, edges, seed).get("refs", [])[-1:]
    parent_by_child = _parent_by_child(edges)
    lanes = []
    all_refs: list[str] = []
    seen: set[str] = set()
    for index, target in enumerate(targets, start=1):
        refs = _path_to_node(target, parent_by_child)
        lane = {
            "id": f"lane-{index}",
            "target": target,
            "refs": refs,
            "label": nodes_by_key[target].get("label") or target,
        }
        lanes.append(lane)
        for ref in refs:
            if ref not in seen:
                seen.add(ref)
                all_refs.append(ref)
    return {
        "mode": "branches",
        "seed_case_key": seed,
        "refs": all_refs,
        "edges": _edge_ids_for_refs(edges, all_refs),
        "lanes": lanes,
        "branch_points": _branch_points(nodes_by_key, edges),
        "notes": [],
    }


def default_selection(
    nodes_by_key: dict[str, dict],
    edges: list[dict],
    seed_case_key: str | None,
) -> dict:
    if seed_case_key not in nodes_by_key:
        return {
            "mode": "path",
            "seed_case_key": seed_case_key,
            "refs": [],
            "edges": [],
            "lanes": [],
            "branch_points": [],
            "notes": ["no selectable seed case"],
        }
    parent_by_child = _parent_by_child(edges)
    children_by_parent = _children_by_parent(edges, nodes_by_key)
    refs = _path_to_node(seed_case_key, parent_by_child)
    cursor = seed_case_key
    while len(children_by_parent.get(cursor, [])) == 1:
        cursor = children_by_parent[cursor][0]
        refs.append(cursor)
    return {
        "mode": "path",
        "seed_case_key": seed_case_key,
        "refs": refs,
        "edges": _edge_ids_for_refs(edges, refs),
        "lanes": [
            {
                "id": "lane-1",
                "target": refs[-1] if refs else seed_case_key,
                "refs": refs,
                "label": "Selected path",
            }
        ],
        "branch_points": _branch_points(nodes_by_key, edges),
        "notes": [],
    }


def _project_entries(entries: list[CaseEntry], project: str) -> list[CaseEntry]:
    if not project:
        return list(entries)
    prefix = project + "/"
    return [
        entry for entry in entries
        if entry.slug == project or entry.slug.startswith(prefix)
    ]


def _explicit_lineage(entries: list[CaseEntry], runs_root: Path) -> dict:
    entry_by_dir = {entry.workdir.resolve(): entry for entry in entries}
    by_key: dict[str, CaseLineage] = {}
    sequence_rows: dict[str, list[CaseLineage]] = defaultdict(list)
    sequence_case_to_key: dict[tuple[str, str], str] = {}
    case_uid_to_key: dict[str, str] = {}

    for manifest_path in runs_root.rglob(SEQUENCE_MANIFEST_FILENAME):
        try:
            manifest = SequenceManifest.model_validate_json(
                manifest_path.read_text(encoding="utf-8")
            )
        except (OSError, ValueError):
            continue
        for row in manifest.cases:
            key = _key_for_case_dir(row.case_dir, entry_by_dir)
            if key is None:
                continue
            by_key.setdefault(key, row)
            sequence_rows[row.sequence_id].append(row)
            sequence_case_to_key[(row.sequence_id, row.case_key)] = key
            if row.case_uid:
                case_uid_to_key.setdefault(row.case_uid, key)

    for entry in entries:
        if not (entry.workdir / LINEAGE_FILENAME).is_file():
            continue
        try:
            row = read_case_lineage(entry.workdir)
        except (OSError, ValueError):
            continue
        key = _case_key(entry)
        by_key[key] = row
        sequence_rows[row.sequence_id].append(row)
        sequence_case_to_key[(row.sequence_id, row.case_key)] = key
        if row.case_uid:
            case_uid_to_key[row.case_uid] = key

    return {
        "by_key": by_key,
        "sequence_rows": sequence_rows,
        "sequence_case_to_key": sequence_case_to_key,
        "case_uid_to_key": case_uid_to_key,
    }


def _node_payload(
    entry: CaseEntry,
    key: str,
    lineage: CaseLineage | None,
) -> dict:
    result = _read_result(entry.workdir) or {}
    outputs = _explorer.find_output_files(entry.workdir)
    topology_signature = (
        lineage.topology_signature if lineage is not None else _topology_signature(entry.workdir)
    )
    start_time = _first_number(
        lineage.start_time_s if lineage is not None else None,
        result.get("start_time_s"),
    )
    end_time = _first_number(
        lineage.end_time_s_absolute if lineage is not None else None,
        result.get("end_time_s_absolute"),
    )
    restart_file = (
        lineage.restart_file if lineage is not None and lineage.restart_file else result.get("restart_file")
    )
    restart_parent = result.get("restart_parent")
    group, group_slug = _group_for_slug(entry.slug)
    return {
        "key": key,
        "slug": entry.slug,
        "name": entry.name,
        "label": f"{group} / {entry.name}",
        "group": group,
        "group_slug": group_slug,
        "stage": lineage.stage if lineage is not None else infer_stage(f"{entry.slug}/{entry.name}"),
        "status": lineage.status if lineage is not None else entry.status,
        "mode": entry.mode or result.get("mode"),
        "case_dir": str(entry.workdir.resolve()),
        "href": f"/cases/{key}/explorer",
        "case_href": f"/cases/{key}",
        "started_at": entry.started_at,
        "finished_at": entry.finished_at,
        "start_time_s": start_time,
        "end_time_s_absolute": end_time,
        "restart_file": restart_file,
        "restart_parent": restart_parent,
        "topology_signature": topology_signature,
        "has_tpl": "tpl" in outputs,
        "has_ppl": "ppl" in outputs,
        "tpl_name": outputs["tpl"].name if "tpl" in outputs else None,
        "ppl_name": outputs["ppl"].name if "ppl" in outputs else None,
        "confidence": lineage.confidence if lineage is not None else "none",
        "sequence_id": lineage.sequence_id if lineage is not None else None,
        "sequence_label": lineage.sequence_label if lineage is not None else None,
        "depth": 0,
    }


def _edge_payload(
    nodes_by_key: dict[str, dict],
    *,
    parent_key: str,
    child_key: str,
    confidence: str,
    source: str,
) -> dict:
    parent = nodes_by_key[parent_key]
    child = nodes_by_key[child_key]
    restart_match = _normal_path(parent.get("restart_file")) == _normal_path(
        child.get("restart_parent")
    )
    time_status = _time_status(parent.get("end_time_s_absolute"), child.get("start_time_s"))
    topology_match = _topology_match(parent.get("topology_signature"), child.get("topology_signature"))
    if restart_match and time_status == "ok" and topology_match is not False:
        continuity = "ok"
    elif restart_match is False or time_status in {"gap", "overlap"} or topology_match is False:
        continuity = "warn"
    else:
        continuity = "unknown"
    return {
        "id": f"{parent_key} -> {child_key}",
        "parent": parent_key,
        "child": child_key,
        "confidence": confidence,
        "source": source,
        "restart_match": restart_match,
        "time_continuity": time_status,
        "topology_match": topology_match,
        "continuity": continuity,
    }


def _explicit_parent_key(
    row: CaseLineage,
    explicit: dict,
    entry_by_key: dict[str, CaseEntry],
    nodes_by_key: dict[str, dict],
) -> str | None:
    parent_uid = row.parent_case_uid
    if not parent_uid:
        return None
    mapped = explicit["case_uid_to_key"].get(parent_uid)
    if mapped is not None and mapped in nodes_by_key:
        return mapped
    return None


def _restart_file_owner(nodes_by_key: dict[str, dict], restart_file: str) -> str | None:
    needle = _normal_path(restart_file)
    if needle is None:
        return None
    for key, node in nodes_by_key.items():
        if _normal_path(node.get("restart_file")) == needle:
            return key
    return None


def _roots(nodes_by_key: dict[str, dict], edges: list[dict]) -> list[str]:
    children = {edge["child"] for edge in edges}
    roots = [key for key in nodes_by_key if key not in children]
    roots.sort(key=lambda key: _node_sort_key(nodes_by_key[key]))
    return roots


def _depths(nodes_by_key: dict[str, dict], edges: list[dict], roots: list[str]) -> dict[str, int]:
    children = _children_by_parent(edges, nodes_by_key)
    depths: dict[str, int] = {}
    queue = deque((root, 0) for root in roots)
    while queue:
        key, depth = queue.popleft()
        if key in depths and depths[key] <= depth:
            continue
        depths[key] = depth
        for child in children.get(key, []):
            queue.append((child, depth + 1))
    for key in nodes_by_key:
        depths.setdefault(key, 0)
    return depths


def _default_seed(nodes_by_key: dict[str, dict], roots: list[str]) -> str | None:
    plottable_roots = [key for key in roots if nodes_by_key[key].get("has_tpl") or nodes_by_key[key].get("has_ppl")]
    if plottable_roots:
        return plottable_roots[0]
    plottable = [key for key, node in nodes_by_key.items() if node.get("has_tpl") or node.get("has_ppl")]
    if plottable:
        return sorted(plottable, key=lambda key: _node_sort_key(nodes_by_key[key]))[0]
    return roots[0] if roots else (next(iter(nodes_by_key), None))


def _parent_by_child(edges: list[dict]) -> dict[str, str]:
    out: dict[str, str] = {}
    for edge in edges:
        out.setdefault(edge["child"], edge["parent"])
    return out


def _children_by_parent(edges: list[dict], nodes_by_key: dict[str, dict]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = defaultdict(list)
    for edge in edges:
        out[edge["parent"]].append(edge["child"])
    for children in out.values():
        children.sort(key=lambda key: _node_sort_key(nodes_by_key[key]))
    return dict(out)


def _path_to_node(key: str, parent_by_child: dict[str, str]) -> list[str]:
    out = [key]
    seen = {key}
    while key in parent_by_child:
        key = parent_by_child[key]
        if key in seen:
            break
        seen.add(key)
        out.append(key)
    out.reverse()
    return out


def _edge_ids_for_refs(edges: list[dict], refs: list[str]) -> list[str]:
    pairs = set(zip(refs, refs[1:]))
    return [edge["id"] for edge in edges if (edge["parent"], edge["child"]) in pairs]


def _branch_points(nodes_by_key: dict[str, dict], edges: list[dict]) -> list[dict]:
    children = _children_by_parent(edges, nodes_by_key)
    out = []
    for key, child_keys in children.items():
        if len(child_keys) < 2:
            continue
        out.append({"key": key, "children": child_keys})
    return out


def _graph_notes(nodes_by_key: dict[str, dict], edges: list[dict]) -> list[str]:
    notes = []
    if not nodes_by_key:
        notes.append("project has no indexed cases")
    if any(edge["confidence"] == "inferred" for edge in edges):
        notes.append("some lineage edges were inferred from result.json restart paths")
    if any(edge["continuity"] == "warn" for edge in edges):
        notes.append("some lineage edges have continuity warnings")
    return notes


def _key_for_case_dir(case_dir: str, entry_by_dir: dict[Path, CaseEntry]) -> str | None:
    entry = entry_by_dir.get(Path(case_dir).resolve())
    return _case_key(entry) if entry is not None else None


def _case_key(entry: CaseEntry) -> str:
    return f"{entry.slug}/{entry.name}" if entry.slug else entry.name


def _group_for_slug(slug: str) -> tuple[str, str]:
    parts = [part for part in slug.strip("/").split("/") if part]
    if len(parts) >= 2:
        return parts[1], "/".join(parts[:2])
    if parts:
        return "(project root)", parts[0]
    return "(root)", ""


def _read_result(workdir: Path) -> dict | None:
    from fabot.workspace import find_result_json

    path = find_result_json(workdir)
    if path is None:
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _topology_signature(workdir: Path) -> str | None:
    from fabot.workspace import find_case_json

    try:
        case_path = find_case_json(workdir)
        if case_path is None:
            return None
        data = json.loads(case_path.read_text(encoding="utf-8"))
        network = NetworkSpec.model_validate(data.get("network"))
        return topology_signature_for_network(network)
    except (OSError, json.JSONDecodeError, ValueError, TypeError):
        return None


def _first_number(*values: Any) -> float | None:
    for value in values:
        if value is None:
            continue
        try:
            return float(value)
        except (TypeError, ValueError):
            continue
    return None


def _normal_path(value: object) -> str | None:
    if not value:
        return None
    try:
        return str(Path(str(value)).expanduser().resolve()).lower()
    except OSError:
        return str(value).lower()


def _time_status(parent_end: object, child_start: object) -> str:
    parent = _first_number(parent_end)
    child = _first_number(child_start)
    if parent is None or child is None:
        return "unknown"
    delta = child - parent
    if abs(delta) <= _TIME_TOLERANCE_S:
        return "ok"
    return "gap" if delta > 0 else "overlap"


def _topology_match(parent_sig: object, child_sig: object) -> bool | None:
    if not parent_sig or not child_sig:
        return None
    return str(parent_sig) == str(child_sig)


def _node_sort_key(node: dict) -> tuple:
    return (
        node.get("start_time_s") is None,
        float(node.get("start_time_s") or 0.0),
        node.get("group") or "",
        node.get("name") or "",
        node.get("key") or "",
    )


__all__ = ["build_project_graph", "selection_from_graph", "default_selection"]
