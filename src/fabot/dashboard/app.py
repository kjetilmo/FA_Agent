"""FastAPI application factory for the FA Bot dashboard."""

from __future__ import annotations

import json
import time as _time
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import ValidationError

from fabot.olga.case_runner import CaseSpec
from fabot.olga.network_builder import NetworkSpec
from fabot.workspace import (
    case_json_path,
    find_case_json,
    find_lineage_json,
    find_result_json,
    read_relevance,
    result_json_path,
)

from . import explorer as _explorer
from . import lineage as _lineage
from . import lineage_graph as _lineage_graph
from . import reports as _reports
from . import topology_view as _topo
from .eta_estimator import estimate_progress
from .log_tailer import tail_file
from .network_view import render_network
from .process_monitor import list_olga_processes
from .runs_index import find_case, scan_runs

PACKAGE_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = PACKAGE_DIR / "templates"
STATIC_DIR = PACKAGE_DIR / "static"


def _explorer_etag(path: Path, *, kind: str, **params) -> str:
    """Stable ETag for an explorer response.

    Keyed on the source file's mtime + the response-shape parameters
    (decimation knobs, kind, var indices). Matching ``If-None-Match``
    lets the browser skip the JSON download entirely.
    """
    try:
        mtime_ns = path.stat().st_mtime_ns
    except OSError:
        mtime_ns = 0
    parts = [kind, str(mtime_ns)]
    for key in sorted(params):
        parts.append(f"{key}={params[key]}")
    return 'W/"' + "|".join(parts) + '"'


def _fmt_duration(seconds: float | None) -> str:
    if seconds is None:
        return "—"
    s = float(seconds)
    if s < 1:
        return f"{s * 1000:.0f} ms"
    if s < 60:
        return f"{s:.1f} s"
    if s < 3600:
        m, sec = divmod(s, 60)
        return f"{int(m)}m {int(sec)}s"
    h, rem = divmod(s, 3600)
    m = rem // 60
    return f"{int(h)}h {int(m)}m"


def _fmt_timestamp(epoch: float | None) -> str:
    if epoch is None:
        return "—"
    age = _time.time() - epoch
    dt = datetime.fromtimestamp(epoch)
    if age < 60:
        return f"{int(age)}s ago"
    if age < 3600:
        return f"{int(age // 60)}m ago"
    if age < 86400:
        return dt.strftime("%H:%M:%S")
    return dt.strftime("%Y-%m-%d %H:%M")


def _resolve_runs_root(runs_root: Path | None) -> Path:
    if runs_root is not None:
        return runs_root.resolve()
    # Default: ./runs/ relative to current working dir
    return (Path.cwd() / "runs").resolve()


def _load_case_network(workdir: Path) -> NetworkSpec:
    """Load only the ``network`` block from a case workdir."""
    case_json = case_json_path(workdir)
    case_data = json.loads(case_json.read_text(encoding="utf-8"))
    network = case_data.get("network")
    if not network:
        raise ValueError("case.json has no network block")
    return NetworkSpec.model_validate(network)


def _load_case_hydrate_curve(workdir: Path):
    """Return the case hydrate curve, when the case declares one."""
    try:
        case_json = case_json_path(workdir)
        case_data = json.loads(case_json.read_text(encoding="utf-8"))
        return CaseSpec.model_validate(case_data).hydrate_curve
    except (OSError, json.JSONDecodeError, ValueError, ValidationError):
        return None


def _network_topology_signature(network: NetworkSpec) -> tuple:
    """Topology identity for same-scope dashboard comparisons.

    Includes graph shape and source placement, but not operating state,
    pipe sizes, fluids, or pressures. That lets cooldown/rate scenarios
    compare while filtering out genuinely different systems.
    """
    branches = tuple(branch.name.lower() for branch in network.branches)
    nodes = tuple(sorted((node.name.lower(), node.kind) for node in network.nodes))
    connections = tuple(
        sorted(
            (
                conn.node.lower(),
                tuple(
                    sorted(
                        (endpoint.branch.lower(), endpoint.terminal)
                        for endpoint in conn.endpoints
                    )
                ),
            )
            for conn in network.connections
        )
    )
    sources: list[tuple] = []
    for source in network.sources:
        try:
            resolved = network.resolve_location(source.location)
        except ValueError:
            continue
        sources.append(
            (
                source.name.lower(),
                getattr(source, "kind", ""),
                resolved.branch.lower(),
                resolved.pipe_index,
                resolved.section,
            )
        )
    return (branches, nodes, connections, tuple(sorted(sources)))


def _comparable_case_entries(
    *,
    slug: str,
    name: str,
    workdir: Path,
) -> list[dict]:
    """Return same-scope, same-topology cases with PPL output."""
    try:
        current_signature = _network_topology_signature(_load_case_network(workdir))
    except (OSError, json.JSONDecodeError, ValueError, ValidationError):
        return []
    out: list[dict] = []
    parent = workdir.parent
    if not parent.is_dir():
        return out
    for candidate in sorted(parent.iterdir(), key=lambda p: p.name.lower()):
        if not candidate.is_dir() or find_case_json(candidate) is None:
            continue
        outputs = _explorer.find_output_files(candidate)
        if "ppl" not in outputs:
            continue
        try:
            signature = _network_topology_signature(_load_case_network(candidate))
        except (OSError, json.JSONDecodeError, ValueError, ValidationError):
            continue
        if signature != current_signature:
            continue
        out.append(
            {
                "name": candidate.name,
                "slug": slug,
                "label": candidate.name,
                "current": candidate.name == name,
                "ppl_name": outputs["ppl"].name,
            }
        )
    return out


_GROUP_ORDER = {
    "steady": 0,
    "steady-state": 0,
    "steady_state": 0,
    "arrival": 0,
    "cooldown": 1,
    "cool-down": 1,
    "blowdown": 2,
    "blow-down": 2,
    "startup": 3,
    "start-up": 3,
    "restart": 3,
}


def _case_key(slug: str, name: str) -> str:
    slug = slug.strip("/")
    return f"{slug}/{name}" if slug else name


def _split_case_key(key: str) -> tuple[str, str]:
    parts = [part for part in key.strip("/").split("/") if part]
    if not parts or any(part in {".", ".."} for part in parts):
        raise ValueError(f"invalid case key {key!r}")
    if any("\\" in part for part in parts):
        raise ValueError(f"invalid case key {key!r}")
    name = parts[-1]
    slug = "/".join(parts[:-1])
    return slug, name


def _project_and_group(slug: str) -> tuple[str, str, str]:
    parts = [part for part in slug.strip("/").split("/") if part]
    project = parts[0] if parts else ""
    group = parts[1] if len(parts) >= 2 else "(project root)"
    group_slug = "/".join(parts[:2]) if len(parts) >= 2 else project
    return project, group, group_slug


def _group_sort_key(group_name: str) -> tuple[int, str]:
    normalized = group_name.strip().lower().replace(" ", "-")
    return (_GROUP_ORDER.get(normalized, 50), normalized)


def _same_project_entries(entries: list, project: str) -> list:
    if not project:
        return entries
    out = []
    prefix = project + "/"
    for entry in entries:
        if entry.slug == project or entry.slug.startswith(prefix):
            out.append(entry)
    return out


def _entry_hidden_by_relevance(runs_root: Path, entry) -> bool:
    parts = [part for part in entry.slug.strip("/").split("/") if part]
    if len(parts) < 2:
        return False
    try:
        scope = read_relevance(runs_root, f"{parts[0]}/{parts[1]}")
        if scope.hidden_by_default:
            return True
        if len(parts) >= 3:
            wave = read_relevance(runs_root, f"{parts[0]}/{parts[1]}/{parts[2]}")
            return wave.hidden_by_default
    except (OSError, ValueError):
        return False
    return False


def _visible_entries(entries: list, runs_root: Path, *, show_stale: bool) -> list:
    if show_stale:
        return entries
    return [entry for entry in entries if not _entry_hidden_by_relevance(runs_root, entry)]


def _case_route(slug: str, name: str, suffix: str = "") -> str:
    parts = [part for part in slug.strip("/").split("/") if part]
    parts.append(name)
    return "/cases/" + "/".join(quote(part, safe="") for part in parts) + suffix


def _result_restart_parent(workdir: Path) -> str | None:
    path = find_result_json(workdir)
    if path is None:
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    value = data.get("restart_parent")
    return str(value) if value else None


def _project_summary_rows(entries: list, *, show_stale: bool = False) -> list[dict]:
    projects: dict[str, dict] = {}
    for entry in entries:
        project, group, _ = _project_and_group(entry.slug)
        if not project:
            continue
        project_href = f"/projects/{quote(project, safe='')}/explorer"
        if show_stale:
            project_href = f"{project_href}?show_stale=1"
        row = projects.setdefault(
            project,
            {
                "name": project,
                "href": project_href,
                "report_href": _reports.project_report_href(project),
                "case_count": 0,
                "groups": {},
                "tpl_count": 0,
                "ppl_count": 0,
                "system_profile_count": 0,
                "lineage_count": 0,
                "output_case_count": 0,
                "has_network_layout": False,
                "thumbnail_href": None,
                "seed_href": project_href,
                "seed_case_href": None,
                "seed_label": None,
                "latest": 0.0,
            },
        )
        row["case_count"] += 1
        scope = row["groups"].setdefault(
            group,
            {"name": group, "case_count": 0, "tpl_count": 0, "ppl_count": 0},
        )
        scope["case_count"] += 1
        row["latest"] = max(row["latest"], entry.started_at or entry.finished_at or 0.0)

        outputs = _explorer.find_output_files(entry.workdir)
        has_tpl = "tpl" in outputs
        has_ppl = "ppl" in outputs
        if has_tpl or has_ppl:
            row["output_case_count"] += 1
        if has_tpl:
            row["tpl_count"] += 1
            scope["tpl_count"] += 1
        if has_ppl:
            row["ppl_count"] += 1
            scope["ppl_count"] += 1

        if row["thumbnail_href"] is None:
            try:
                _load_case_network(entry.workdir)
            except (OSError, json.JSONDecodeError, ValueError, ValidationError):
                pass
            else:
                key = _case_key(entry.slug, entry.name)
                row["has_network_layout"] = True
                row["thumbnail_href"] = _case_route(entry.slug, entry.name, "/topology.svg")
                sep = "&" if "?" in row["href"] else "?"
                row["seed_href"] = f"{row['href']}{sep}seed={quote(key, safe='')}"
                row["seed_case_href"] = _case_route(entry.slug, entry.name)
                row["seed_label"] = f"{group} / {entry.name}"
        if find_lineage_json(entry.workdir) is not None or _result_restart_parent(entry.workdir):
            row["lineage_count"] += 1
    out = []
    for row in projects.values():
        copied = dict(row)
        copied["groups"] = sorted(
            copied["groups"].values(),
            key=lambda value: _group_sort_key(value["name"]),
        )
        copied["scope_count"] = len(copied["groups"])
        if copied["ppl_count"] and copied["has_network_layout"]:
            copied["system_profile_count"] = copied["ppl_count"]
        data_views: list[dict] = []
        if copied["tpl_count"]:
            data_views.append({"label": "trends", "detail": f"{copied['tpl_count']} .tpl"})
        if copied["ppl_count"]:
            data_views.append({"label": "profiles", "detail": f"{copied['ppl_count']} .ppl"})
        if copied["system_profile_count"]:
            data_views.append({"label": "system profiles", "detail": "topology stitched"})
        if copied["lineage_count"]:
            data_views.append({"label": "lineage timeline", "detail": f"{copied['lineage_count']} linked"})
        copied["data_views"] = data_views
        if copied["lineage_count"]:
            copied["insight"] = "Lineage data is available for stitched timelines."
        elif copied["system_profile_count"]:
            copied["insight"] = "Topology-aware profile views are available."
        elif copied["tpl_count"] or copied["ppl_count"]:
            copied["insight"] = "Single-case result outputs are available."
        else:
            copied["insight"] = "No plottable result files indexed yet."
        out.append(copied)
    out.sort(key=lambda row: (-(row["latest"] or 0.0), row["name"].lower()))
    return out


def _plot_group_payload(
    *,
    slug: str,
    name: str,
    workdir: Path,
    entries: list,
    file: str,
) -> dict:
    """Return project groups and plottable case refs for explorer controls."""
    project, current_group, _ = _project_and_group(slug)
    current_key = _case_key(slug, name)
    current_signature = None
    if file == "ppl":
        try:
            current_signature = _network_topology_signature(_load_case_network(workdir))
        except (OSError, json.JSONDecodeError, ValueError, ValidationError):
            current_signature = None

    cases: list[dict] = []
    for entry in _same_project_entries(entries, project):
        outputs = _explorer.find_output_files(entry.workdir)
        if file not in outputs:
            continue
        if file == "ppl" and current_signature is not None:
            try:
                signature = _network_topology_signature(_load_case_network(entry.workdir))
            except (OSError, json.JSONDecodeError, ValueError, ValidationError):
                continue
            if signature != current_signature:
                continue
        _, group_name, group_slug = _project_and_group(entry.slug)
        key = _case_key(entry.slug, entry.name)
        cases.append(
            {
                "key": key,
                "slug": entry.slug,
                "name": entry.name,
                "group": group_name,
                "group_slug": group_slug,
                "label": f"{group_name} / {entry.name}",
                "current": key == current_key,
                "status": entry.status,
                "mode": entry.mode,
                "started_at": entry.started_at,
                "href": f"/cases/{key}/explorer",
                "output_name": outputs[file].name,
            }
        )
    cases.sort(
        key=lambda c: (
            _group_sort_key(c["group"]),
            c.get("started_at") is None,
            -(c.get("started_at") or 0.0),
            c["key"].lower(),
        )
    )

    groups_by_name: dict[str, dict] = {}
    for case in cases:
        group = groups_by_name.setdefault(
            case["group"],
            {
                "name": case["group"],
                "label": case["group"],
                "group_slug": case["group_slug"],
                "current": case["group"] == current_group,
                "case_count": 0,
                "href": case["href"],
            },
        )
        group["case_count"] += 1
        if case["current"]:
            group["href"] = case["href"]
    groups = sorted(groups_by_name.values(), key=lambda g: _group_sort_key(g["name"]))
    return {
        "project": project,
        "current_group": current_group,
        "current_key": current_key,
        "file": file,
        "groups": groups,
        "cases": cases,
    }


def _match_tpl_index(data, descriptor: dict) -> int | None:
    exact: list[int] = []
    branch_match: list[int] = []
    name_match: list[int] = []
    name = descriptor["name"].upper()
    for index, variable in enumerate(data.variables):
        if variable.name.upper() != name:
            continue
        name_match.append(index)
        if variable.branch == descriptor.get("branch"):
            branch_match.append(index)
        if (
            variable.location == descriptor.get("location")
            and variable.branch == descriptor.get("branch")
        ):
            exact.append(index)
    if exact:
        return exact[0]
    if len(branch_match) == 1:
        return branch_match[0]
    if len(name_match) == 1:
        return name_match[0]
    return None


def _match_ppl_index(data, descriptor: dict) -> int | None:
    exact: list[int] = []
    branch_match: list[int] = []
    name_match: list[int] = []
    name = descriptor["name"].upper()
    for index, variable in enumerate(data.variables):
        if variable.name.upper() != name:
            continue
        name_match.append(index)
        if variable.branch == descriptor.get("branch"):
            branch_match.append(index)
            if variable.location_type == descriptor.get("location_type"):
                exact.append(index)
    if exact:
        return exact[0]
    if len(branch_match) == 1:
        return branch_match[0]
    if len(name_match) == 1:
        return name_match[0]
    return None


_SEQUENCE_TIME_TOLERANCE_S = 120.0


def _sequence_time_tolerance(window: tuple[float, float | None] | None) -> float:
    if window is None:
        return 2.0
    start, end = window
    if end is None or end <= start:
        return 2.0
    return min(_SEQUENCE_TIME_TOLERANCE_S, max(2.0, 0.002 * (float(end) - start)))


def _case_time_window(case_dir: Path) -> tuple[float, float | None] | None:
    """Read a case's physical sequence window from lineage/result sidecars."""
    for finder in (find_lineage_json, find_result_json):
        try:
            sidecar = finder(case_dir)
        except OSError:
            sidecar = None
        if sidecar is None:
            continue
        try:
            data = json.loads(sidecar.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        start = data.get("start_time_s")
        end = data.get("end_time_s_absolute")
        if start is None and end is None:
            continue
        try:
            start_f = float(start or 0.0)
        except (TypeError, ValueError):
            start_f = 0.0
        try:
            end_f = float(end) if end is not None else None
        except (TypeError, ValueError):
            end_f = None
        return start_f, end_f
    return None


def _axis_uses_absolute_time(
    values: list[float], window: tuple[float, float | None] | None
) -> bool:
    if not values or window is None:
        return False
    start, end = window
    tol = _sequence_time_tolerance(window)
    if start <= tol:
        return True
    min_value = min(values)
    max_value = max(values)
    if min_value >= start - tol:
        return True
    return end is not None and max_value >= float(end) - tol


def _indices_in_time_window(
    values: list[float], window: tuple[float, float | None]
) -> list[int]:
    start, end = window
    tol = _sequence_time_tolerance(window)
    lo = start - tol
    hi = (float(end) + tol) if end is not None else float("inf")
    return [i for i, value in enumerate(values) if lo <= value <= hi]


def _slice_sequence_payload(payload: dict, indices: list[int]) -> None:
    if not indices:
        payload["shared_x"] = []
        for trace in payload.get("traces", []):
            trace["y"] = []
        payload["n_returned"] = 0
        return
    source_x = payload.get("shared_x") or []
    payload["shared_x"] = [source_x[i] for i in indices if i < len(source_x)]
    for trace in payload.get("traces", []):
        y = trace.get("y") or []
        trace["y"] = [y[i] for i in indices if i < len(y)]
    payload["n_returned"] = len(payload["shared_x"])


def _merge_y_ranges(target: dict[str, list[float]], source: dict | None) -> None:
    if not isinstance(source, dict):
        return
    for unit, bounds in source.items():
        if not isinstance(bounds, list | tuple) or len(bounds) != 2:
            continue
        try:
            lo = float(bounds[0])
            hi = float(bounds[1])
        except (TypeError, ValueError):
            continue
        key = str(unit or "")
        if key in target:
            target[key][0] = min(target[key][0], lo)
            target[key][1] = max(target[key][1], hi)
        else:
            target[key] = [lo, hi]


def _sequence_time_axis(
    source_x: list,
    *,
    source_start: float,
    source_end: float,
    cursor: float,
    stitch: int,
    window: tuple[float, float | None] | None,
) -> tuple[list[float], list[int] | None, float, float, bool]:
    values: list[float] = []
    for x in source_x:
        try:
            values.append(float(x))
        except (TypeError, ValueError):
            values.append(0.0)
    if not stitch:
        return values, None, source_start, source_end, False
    if window is not None:
        start, end = window
        if _axis_uses_absolute_time(values, window):
            keep = _indices_in_time_window(values, window)
            x_out = [values[i] for i in keep]
        else:
            keep = None
            x_out = [value - source_start + start for value in values]
        if x_out:
            segment_start = min(start, x_out[0])
            segment_end = max(float(end) if end is not None else x_out[-1], x_out[-1])
        else:
            segment_start = start
            segment_end = float(end) if end is not None else start
        return x_out, keep, segment_start, segment_end, True
    duration = max(0.0, source_end - source_start)
    x_out = [value - source_start + cursor for value in values]
    return x_out, None, cursor, cursor + duration, False


def _profile_time_index_for_case(
    time_values,
    requested_index: int,
    window: tuple[float, float | None] | None,
) -> int:
    n_times = int(time_values.size) if hasattr(time_values, "size") else len(time_values)
    if n_times <= 0:
        return 0
    values = [float(time_values[i]) for i in range(n_times)]
    if window is not None and _axis_uses_absolute_time(values, window):
        indices = _indices_in_time_window(values, window)
        if indices:
            if requested_index < 0:
                return indices[-1]
            return indices[min(requested_index, len(indices) - 1)]
    if requested_index < 0:
        return n_times - 1
    return min(requested_index, n_times - 1)


def _sequence_snapshot_axis(
    time_values,
    *,
    window: tuple[float, float | None] | None,
    cursor: float,
    stitch: int,
) -> tuple[list[int], list[float], float, float, bool]:
    n_times = int(time_values.size) if hasattr(time_values, "size") else len(time_values)
    values = [float(time_values[i]) for i in range(n_times)]
    if not values:
        return [], [], cursor, cursor, False
    source_start = values[0]
    source_end = values[-1]
    if not stitch:
        return list(range(n_times)), values, source_start, source_end, False
    if window is not None:
        start, end = window
        if _axis_uses_absolute_time(values, window):
            indices = _indices_in_time_window(values, window)
            times = [values[i] for i in indices]
        else:
            indices = list(range(n_times))
            times = [value - source_start + start for value in values]
        if times:
            segment_start = min(start, times[0])
            segment_end = max(float(end) if end is not None else times[-1], times[-1])
        else:
            segment_start = start
            segment_end = float(end) if end is not None else start
        return indices, times, segment_start, segment_end, True
    duration = max(0.0, source_end - source_start)
    times = [value - source_start + cursor for value in values]
    return list(range(n_times)), times, cursor, cursor + duration, False


# File-extension priority for the case-detail Files panel. Lower = earlier.
_FILE_PRIORITY = {
    ".genkey": 0,
    ".opi": 1,
    ".inp": 2,
    ".key": 3,
    ".geninp": 4,
    ".json": 5,
    ".tpl": 6,
    ".ppl": 7,
    ".rsw": 8,
    ".log": 9,
    ".txt": 10,
    ".csv": 11,
}


def _fmt_size(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KB"
    if n < 1024 * 1024 * 1024:
        return f"{n / (1024 * 1024):.1f} MB"
    return f"{n / (1024 * 1024 * 1024):.2f} GB"


def _list_workdir_files(workdir: Path) -> list[dict]:
    """List immediate (non-recursive) files in ``workdir`` for the UI.

    Sorted by extension priority (genkey first), then by name. Hidden
    dotfiles and directories are skipped.
    """
    out: list[dict] = []
    try:
        entries = list(workdir.iterdir())
    except OSError:
        return out
    for p in entries:
        if not p.is_file() or p.name.startswith("."):
            continue
        try:
            stat = p.stat()
        except OSError:
            continue
        out.append(
            {
                "name": p.name,
                "size": stat.st_size,
                "size_h": _fmt_size(stat.st_size),
                "mtime": stat.st_mtime,
                "priority": _FILE_PRIORITY.get(p.suffix.lower(), 99),
            }
        )
    out.sort(key=lambda f: (f["priority"], f["name"].lower()))
    return out


def _entry_dict(entry, progress=None) -> dict:
    """Render a CaseEntry into a template-friendly dict."""
    return {
        "slug": entry.slug,
        "name": entry.name,
        "workdir": str(entry.workdir),
        "status": entry.status,
        "mode": entry.mode,
        "started_at": entry.started_at,
        "finished_at": entry.finished_at,
        "duration_s": entry.duration_s,
        "log_path": str(entry.log_path) if entry.log_path else None,
        "error": entry.error,
        "progress": (
            {
                "elapsed_s": progress.elapsed_s,
                "expected_s": progress.expected_s,
                "eta_s": progress.eta_s,
                "fraction": progress.fraction,
                "olga_pct": progress.olga_pct,
                "source": progress.source,
            }
            if progress is not None
            else None
        ),
    }


def create_app(runs_root: Path | None = None) -> FastAPI:
    """Create the dashboard FastAPI app.

    ``runs_root`` defaults to ``./runs/`` resolved at app-creation time.
    """
    runs_root_resolved = _resolve_runs_root(runs_root)
    app = FastAPI(title="FA Bot dashboard", docs_url=None, redoc_url=None)

    if not TEMPLATES_DIR.is_dir():
        raise RuntimeError(f"templates dir missing: {TEMPLATES_DIR}")
    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
    templates.env.globals["runs_root"] = str(runs_root_resolved)
    templates.env.filters["duration"] = _fmt_duration
    templates.env.filters["timestamp"] = _fmt_timestamp

    if STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    # Vendor mount: serves cytoscape.min.js (et al.) from scripts/_assets/.
    # Single source of truth — no copy-into-static duplication.
    _vendor_dir = _topo.cytoscape_js_path().parent
    if _vendor_dir.is_dir():
        app.mount("/vendor", StaticFiles(directory=str(_vendor_dir)), name="vendor")

    # ------------------------------------------------------------------
    # Snapshot cache: shared across /cases, /waves, /index so concurrent
    # HTMX polls coalesce to one scan_runs() per ``_SNAPSHOT_TTL_S`` window.
    # We cache the *entries* (the expensive part — disk walk + classify),
    # NOT the built rows: ``progress.elapsed_s`` depends on the current
    # wall-clock and must be refreshed on every request, otherwise the
    # progress bar stutters at the snapshot cadence.
    # ------------------------------------------------------------------
    _SNAPSHOT_TTL_S = 1.5
    _PROCESSES_TTL_S = 5.0
    snapshot_state: dict[str, object] = {"t": 0.0, "entries": []}
    procs_state: dict[str, object] = {"t": 0.0, "procs": []}

    def _entries() -> list:
        now = _time.time()
        if (now - float(snapshot_state["t"])) < _SNAPSHOT_TTL_S:
            return snapshot_state["entries"]  # type: ignore[return-value]
        entries = scan_runs(runs_root_resolved)
        snapshot_state["t"] = now
        snapshot_state["entries"] = entries
        return entries

    def _processes() -> list:
        now = _time.time()
        if (now - float(procs_state["t"])) < _PROCESSES_TTL_S:
            return procs_state["procs"]  # type: ignore[return-value]
        procs = list_olga_processes(runs_root_resolved)
        procs_state["t"] = now
        procs_state["procs"] = procs
        return procs

    def _running_rows() -> list[dict]:
        """Every case ``scan_runs`` classifies as running, with live
        progress. Independent of tree anchoring, so in-flight cases
        that are not yet anchored (single ``run-case``, hand-rolled
        wave dirs) are still visible."""
        entries = _entries()
        rows: list[dict] = []
        for entry in entries:
            if entry.status != "running":
                continue
            row = _entry_dict(entry, estimate_progress(entry, entries))
            project, _, _ = _project_and_group(entry.slug)
            row["project"] = project
            rows.append(row)
        rows.sort(key=lambda r: r.get("started_at") or 0.0, reverse=True)
        return rows

    def _process_rows() -> list[dict]:
        """Live OLGA processes joined to their running case's live-log
        progress (when the process workdir maps to a running case)."""
        procs = _processes()
        entries = _entries()
        running_by_wd: dict[str, object] = {}
        for entry in entries:
            if entry.status == "running":
                running_by_wd[str(Path(entry.workdir).resolve())] = entry
        rows: list[dict] = []
        for proc in procs:
            wd = str(Path(proc.workdir).resolve()) if proc.workdir else None
            entry = running_by_wd.get(wd) if wd else None
            olga_pct: float | None = None
            case_href: str | None = None
            if entry is not None:
                olga_pct = estimate_progress(entry, entries).olga_pct
                case_href = (
                    f"/cases/{entry.slug}/{entry.name}"
                    if entry.slug
                    else f"/cases/{entry.name}"
                )
            rows.append({"proc": proc, "olga_pct": olga_pct, "case_href": case_href})
        return rows

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _safe_workdir(slug: str, name: str) -> Path:
        """Return the workdir under runs_root, refusing path traversal."""
        slug_clean = slug.strip("/")
        if slug_clean:
            workdir = runs_root_resolved.joinpath(*slug_clean.split("/"), name)
        else:
            workdir = runs_root_resolved / name
        workdir = workdir.resolve()
        try:
            workdir.relative_to(runs_root_resolved)
        except ValueError:
            raise HTTPException(status_code=400, detail="invalid path")
        if not workdir.is_dir():
            raise HTTPException(status_code=404, detail="not found")
        return workdir

    def _graph_for_project(project: str, seed: str | None = None) -> dict:
        return _lineage_graph.build_project_graph(
            entries=_entries(),
            runs_root=runs_root_resolved,
            project=project,
            seed_case_key=seed,
        )

    def _project_plottable_candidates(project: str, *, show_stale: bool = False) -> list[dict]:
        candidates: list[dict] = []
        entries = _visible_entries(_entries(), runs_root_resolved, show_stale=show_stale)
        for entry in _same_project_entries(entries, project):
            outputs = _explorer.find_output_files(entry.workdir)
            if "tpl" not in outputs and "ppl" not in outputs:
                continue
            try:
                _load_case_network(entry.workdir)
            except (OSError, json.JSONDecodeError, ValueError, ValidationError):
                has_valid_network = False
            else:
                has_valid_network = True
            candidates.append(
                {
                    "entry": entry,
                    "outputs": outputs,
                    "has_valid_network": has_valid_network,
                    "latest": entry.finished_at or entry.started_at or 0.0,
                    "key": _case_key(entry.slug, entry.name),
                }
            )
        candidates.sort(
            key=lambda candidate: (
                not candidate["has_valid_network"],
                -candidate["latest"],
                candidate["key"].lower(),
            )
        )
        return candidates

    def _select_project_explorer_seed(
        project: str,
        seed: str | None,
        *,
        show_stale: bool = False,
    ) -> dict:
        candidates = _project_plottable_candidates(project, show_stale=show_stale)
        if not candidates:
            raise HTTPException(
                status_code=404,
                detail="project has no indexed plottable cases",
            )
        if seed:
            try:
                seed_slug, seed_name = _split_case_key(seed)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc))
            seed_project, _, _ = _project_and_group(seed_slug)
            if seed_project != project:
                raise HTTPException(status_code=400, detail="seed case is outside project")
            seed_key = _case_key(seed_slug, seed_name)
            for candidate in candidates:
                if candidate["key"] == seed_key:
                    return candidate
            raise HTTPException(
                status_code=400,
                detail="seed case is not an indexed plottable case",
            )
        return candidates[0]

    def _report_document_context(project: str, rel_path: str) -> dict:
        try:
            return _reports.document_context(runs_root_resolved, project, rel_path)
        except _reports.ReportPathError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    def _project_report_context(project: str) -> dict:
        try:
            context = _report_document_context(project, "report.md")
            context["missing"] = False
            return context
        except HTTPException as exc:
            if exc.status_code != 404:
                raise
            # Missing project report is a useful dashboard state: the
            # project exists, but the agent has not published the hub yet.
            try:
                _reports.resolve_project_dir(runs_root_resolved, project)
            except _reports.ReportPathError as path_exc:
                raise HTTPException(status_code=400, detail=str(path_exc)) from path_exc
            except FileNotFoundError as missing_exc:
                raise HTTPException(status_code=404, detail=str(missing_exc)) from missing_exc
            return {
                "project": project,
                "title": f"{project} report",
                "rel_path": "report.md",
                "html": "",
                "raw_href": None,
                "plot_assets": {"images": [], "plotly": []},
                "mtime": None,
                "relevance": None,
                "missing": True,
            }

    def _report_project_summary(project: str, *, show_stale: bool = False) -> dict | None:
        return next(
            (
                row
                for row in _reports.scan_reports(runs_root_resolved, show_stale=show_stale)
                if row["name"] == project
            ),
            None,
        )

    # ------------------------------------------------------------------
    # Data builders
    # ------------------------------------------------------------------
    def _build_tree_view(entries, *, show_stale: bool = False) -> list[dict]:
        """Hierarchical project → scope → wave → case view (Phase 4B).

        Joins :func:`fabot.dashboard.tree.build_tree` (static structure
        from sidecar manifests + UID index) with the live entries from
        :func:`scan_runs` (running/ok/failed/queued + progress). Cases
        outside the canonical layout, and cases without a ``case_uid``,
        are deliberately excluded — the user-facing tree only shows
        anchored cases.
        """
        from fabot.dashboard.tree import build_tree

        tree = build_tree(runs_root_resolved)
        entry_by_workdir: dict[str, object] = {}
        for e in entries:
            entry_by_workdir[str(Path(e.workdir).resolve())] = e
        name_by_uid: dict[str, str] = {
            uid: node.name for uid, node in tree.cases_by_uid.items()
        }

        def _empty_counts() -> dict[str, int]:
            return {"queued": 0, "running": 0, "ok": 0, "failed": 0, "total": 0}

        def _accumulate(parent: dict[str, int], child: dict[str, int]) -> None:
            for k in parent:
                parent[k] += child[k]

        def _empty_hidden_counts() -> dict[str, int]:
            return {"scopes": 0, "waves": 0, "cases": 0, "total": 0}

        def _add_hidden(parent: dict[str, int], child: dict[str, int]) -> None:
            for k in parent:
                parent[k] += child[k]

        def _wave_case_count(wave_node) -> int:
            return len(wave_node.case_uids) + len(wave_node.legacy_case_dirs)

        def _scope_hidden_case_count(scope_node) -> int:
            return sum(
                _wave_case_count(tree.waves[wave_key])
                for wave_key in scope_node.wave_keys
                if wave_key in tree.waves
            )

        def _relevance_view(record) -> dict:
            return {
                "state": record.state,
                "hidden": record.hidden_by_default,
                "reason": record.reason,
                "tags": list(record.tags),
                "superseded_by": list(record.superseded_by),
                "css_class": f"relevance-{record.state}",
            }

        def _render_case(case_node) -> dict:
            workdir_str = str(Path(case_node.case_dir).resolve())
            entry = entry_by_workdir.get(workdir_str)
            if entry is not None:
                progress = (
                    estimate_progress(entry, entries)
                    if entry.status == "running"
                    else None
                )
                row = _entry_dict(entry, progress)
            else:
                row = {
                    "slug": None,
                    "name": case_node.name,
                    "workdir": case_node.case_dir,
                    "status": case_node.status if case_node.status != "unknown" else "queued",
                    "mode": None,
                    "started_at": None,
                    "finished_at": None,
                    "duration_s": None,
                    "log_path": None,
                    "error": None,
                    "progress": None,
                }
            uid = case_node.case_uid or ""
            child_uids = tree.children_by_uid.get(uid, []) if uid else []
            row["uid"] = case_node.case_uid
            row["case_key"] = case_node.case_key
            row["restart_parent"] = (
                {
                    "uid": case_node.parent_case_uid,
                    "name": name_by_uid.get(
                        case_node.parent_case_uid, case_node.parent_case_uid[:8]
                    ),
                    "case_key": (
                        tree.cases_by_uid[case_node.parent_case_uid].case_key
                        if case_node.parent_case_uid in tree.cases_by_uid
                        else None
                    ),
                }
                if case_node.parent_case_uid
                else None
            )
            row["restart_children"] = [
                {
                    "uid": c,
                    "name": name_by_uid.get(c, c[:8]),
                    "case_key": (
                        tree.cases_by_uid[c].case_key
                        if c in tree.cases_by_uid
                        else None
                    ),
                }
                for c in child_uids
            ]
            return row

        projects_out: list[dict] = []
        for project_name in sorted(tree.projects):
            project_node = tree.projects[project_name]
            scopes_out: list[dict] = []
            project_hidden = _empty_hidden_counts()
            for scope_key in project_node.scope_keys:
                scope_node = tree.scopes[scope_key]
                if scope_node.relevance.hidden_by_default and not show_stale:
                    project_hidden["scopes"] += 1
                    project_hidden["cases"] += _scope_hidden_case_count(scope_node)
                    project_hidden["total"] += 1
                    continue
                waves_out: list[dict] = []
                scope_hidden = _empty_hidden_counts()
                for wave_key in scope_node.wave_keys:
                    wave_node = tree.waves[wave_key]
                    if wave_node.relevance.hidden_by_default and not show_stale:
                        scope_hidden["waves"] += 1
                        scope_hidden["cases"] += _wave_case_count(wave_node)
                        scope_hidden["total"] += 1
                        continue
                    cases_out = [
                        _render_case(tree.cases_by_uid[u])
                        for u in wave_node.case_uids
                        if u in tree.cases_by_uid
                    ]
                    # Sort cases by started_at descending; queued/unstarted last.
                    cases_out.sort(
                        key=lambda r: r.get("started_at") or 0.0,
                        reverse=True,
                    )
                    counts = _empty_counts()
                    for c in cases_out:
                        s = c.get("status") or "queued"
                        if s in counts:
                            counts[s] += 1
                        counts["total"] += 1
                    waves_out.append(
                        {
                            "name": wave_node.name,
                            "wave_key": wave_key,
                            "kind": wave_node.kind,
                            "parent_wave_key": wave_node.parent_wave_key,
                            "relevance": _relevance_view(wave_node.relevance),
                            "cases": cases_out,
                            "counts": counts,
                        }
                    )
                scope_counts = _empty_counts()
                for w in waves_out:
                    _accumulate(scope_counts, w["counts"])
                _add_hidden(project_hidden, scope_hidden)
                scopes_out.append(
                    {
                        "name": scope_node.name,
                        "scope_key": scope_key,
                        "recipe": scope_node.recipe,
                        "status": scope_node.status,
                        "goal": scope_node.goal,
                        "relevance": _relevance_view(scope_node.relevance),
                        "hidden": scope_hidden,
                        "report": _reports.scope_primary_document(
                            runs_root_resolved, project_name, scope_node.name
                        ),
                        "waves": waves_out,
                        "counts": scope_counts,
                    }
                )
            proj_counts = _empty_counts()
            for s in scopes_out:
                _accumulate(proj_counts, s["counts"])
            projects_out.append(
                {
                    "name": project_name,
                    "description": project_node.description,
                    "report_href": _reports.project_report_href(project_name),
                    "scopes": scopes_out,
                    "counts": proj_counts,
                    "hidden": project_hidden,
                }
            )
        return projects_out

    # ------------------------------------------------------------------
    # Pages
    # ------------------------------------------------------------------
    @app.get("/", response_class=HTMLResponse)
    def index(
        request: Request,
        cases_page: int = 1,
        waves_page: int = 1,
        show_stale: bool = False,
    ) -> Response:
        entries = _entries()
        projects = _build_tree_view(entries, show_stale=show_stale)
        procs = _processes()
        return templates.TemplateResponse(
            request,
            "index.html",
            {
                "projects": projects,
                "procs": procs,
                "process_rows": _process_rows(),
                "running_rows": _running_rows(),
                "show_stale": show_stale,
            },
        )

    @app.get("/tree", response_class=HTMLResponse)
    def tree_partial(request: Request, show_stale: bool = False) -> Response:
        """HTMX partial: re-render just the projects tree."""
        entries = _entries()
        projects = _build_tree_view(entries, show_stale=show_stale)
        return templates.TemplateResponse(
            request,
            "_tree.html",
            {"projects": projects, "show_stale": show_stale},
        )

    @app.get("/results", response_class=HTMLResponse)
    def results_index(request: Request) -> Response:
        entries_all = _entries()
        show_stale = request.query_params.get("show_stale") in {"1", "true", "True"}
        hidden_case_count = sum(
            1 for entry in entries_all if _entry_hidden_by_relevance(runs_root_resolved, entry)
        )
        entries = _visible_entries(entries_all, runs_root_resolved, show_stale=show_stale)
        return templates.TemplateResponse(
            request,
            "results.html",
            {
                "projects": _project_summary_rows(entries, show_stale=show_stale),
                "show_stale": show_stale,
                "hidden_case_count": hidden_case_count,
            },
        )

    @app.get("/reports", response_class=HTMLResponse)
    def reports_index(request: Request, show_stale: bool = False) -> Response:
        return templates.TemplateResponse(
            request,
            "reports_index.html",
            {
                "projects": _reports.scan_reports(runs_root_resolved, show_stale=show_stale),
                "show_stale": show_stale,
            },
        )

    @app.get("/reports/{project}", response_class=HTMLResponse)
    def project_report(project: str, request: Request, show_stale: bool = False) -> Response:
        context = _project_report_context(project)
        context["project_summary"] = _report_project_summary(project, show_stale=show_stale)
        return templates.TemplateResponse(request, "report_view.html", context)

    @app.get("/reports/{project}/docs/{doc_path:path}", response_class=HTMLResponse)
    def report_document(
        project: str,
        doc_path: str,
        request: Request,
        show_stale: bool = False,
    ) -> Response:
        context = _report_document_context(project, doc_path)
        context["missing"] = False
        context["project_summary"] = _report_project_summary(project, show_stale=show_stale)
        return templates.TemplateResponse(request, "report_view.html", context)

    @app.get("/reports/{project}/artifacts/{artifact_path:path}")
    async def report_artifact(project: str, artifact_path: str) -> FileResponse:
        try:
            target = _reports.resolve_project_file(runs_root_resolved, project, artifact_path)
        except _reports.ReportPathError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return FileResponse(target, media_type=_reports.media_type_for(target))

    @app.get("/reports/{project}/plot-data/{csv_path:path}")
    async def report_plot_data(project: str, csv_path: str) -> JSONResponse:
        try:
            payload = _reports.csv_plot_payload(runs_root_resolved, project, csv_path)
        except _reports.ReportPathError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except UnicodeDecodeError as exc:
            raise HTTPException(status_code=422, detail=f"CSV decode error: {exc}") from exc
        return JSONResponse(payload)

    @app.get("/processes", response_class=HTMLResponse)
    def processes_table(request: Request) -> Response:
        """HTMX partial: live OLGA process list."""
        procs = _processes()
        return templates.TemplateResponse(
            request, "_processes_table.html", {"procs": procs, "process_rows": _process_rows()}
        )

    @app.get("/running", response_class=HTMLResponse)
    def running_table(request: Request) -> Response:
        """HTMX partial: live in-flight cases with progress bars."""
        return templates.TemplateResponse(
            request, "_running_table.html", {"running_rows": _running_rows()}
        )

    @app.get("/cases/{slug:path}/{name}/files/{filename}")
    async def case_file(slug: str, name: str, filename: str) -> FileResponse:
        """Serve an artifact from a case workdir for download/inspection.

        Refuses path traversal: ``filename`` must be a single path component
        with no separators, and the resolved file must lie inside the
        workdir.
        """
        if "/" in filename or "\\" in filename or filename in ("", ".", ".."):
            raise HTTPException(status_code=400, detail="invalid filename")
        workdir = _safe_workdir(slug, name)
        target = (workdir / filename).resolve()
        try:
            target.relative_to(workdir)
        except ValueError:
            raise HTTPException(status_code=400, detail="invalid filename")
        if not target.is_file():
            raise HTTPException(status_code=404, detail="not found")
        # Force download for genkey/opi/log so browsers don't try to render them
        suffix = target.suffix.lower()
        text_like = {".genkey", ".opi", ".inp", ".key", ".geninp", ".log",
                     ".txt", ".csv", ".json", ".tpl", ".ppl", ".rsw",
                     ".simout"}
        media = "text/plain; charset=utf-8" if suffix in text_like else "application/octet-stream"
        return FileResponse(target, media_type=media, filename=filename)

    @app.get("/cases/{slug:path}/{name}/network.svg")
    async def case_network_svg(slug: str, name: str, branch: int = 0) -> Response:
        workdir = _safe_workdir(slug, name)
        case_json = case_json_path(workdir)
        case_data = json.loads(case_json.read_text(encoding="utf-8"))
        try:
            spec = CaseSpec.model_validate(case_data)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=422, detail=str(exc))
        # Try to resolve an absolute MSL inlet elevation from the
        # project's basis bathymetry; render relative if not found.
        project = (slug.strip("/").split("/", 1)[0]) if slug.strip("/") else ""
        inlet_elev: float | None = None
        if project:
            branches = case_data.get("network", {}).get("branches", [])
            if 0 <= branch < len(branches):
                inlet_elev = _topo.infer_inlet_elevation_m(
                    runs_root_resolved,
                    project,
                    branch=branches[branch],
                    network=case_data.get("network", {}),
                )
        return Response(
            content=render_network(
                spec,
                branch_index=branch,
                inlet_elevation_m=inlet_elev or 0.0,
                msl_relative=inlet_elev is not None,
            ),
            media_type="image/svg+xml",
        )

    @app.get("/cases/{slug:path}/{name}/topology.svg")
    async def case_topology_svg(slug: str, name: str) -> Response:
        workdir = _safe_workdir(slug, name)
        case_json = case_json_path(workdir)
        try:
            case_data = json.loads(case_json.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        network = case_data.get("network")
        if not network:
            raise HTTPException(status_code=404, detail="case has no network")

        project = (slug.strip("/").split("/", 1)[0]) if slug.strip("/") else ""
        pos: dict[str, tuple[float, float]] | None = None
        if project:
            matches = _topo.match_basis_for_network(runs_root_resolved, project, network)
            if len(matches) == 1:
                png_path = _topo.default_png_path(runs_root_resolved, project, matches[0])
                pos = _topo._pt._load_layout_override(png_path)
        return Response(
            content=_topo.render_topology_svg(
                network,
                pos=pos,
                title=case_data.get("name") or name,
            ),
            media_type="image/svg+xml",
        )

    @app.get("/cases/{slug:path}/{name}/network/elements")
    async def case_network_elements(slug: str, name: str) -> Response:
        workdir = _safe_workdir(slug, name)
        case_json = case_json_path(workdir)
        try:
            case_data = json.loads(case_json.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        network = case_data.get("network")
        if not network:
            raise HTTPException(status_code=404, detail="case has no network")
        # Resolve project + matching basis files for the
        # "Save layout for reporting" button. If exactly one basis
        # matches and a saved layout exists for it, apply that layout
        # to the Cytoscape elements so reopening the case shows the
        # last-saved positions instead of the auto-layout.
        project = (slug.strip("/").split("/", 1)[0]) if slug.strip("/") else ""
        matches: list[str] = []
        applied_layout: str | None = None
        pos: dict[str, tuple[float, float]] | None = None
        if project:
            matches = _topo.match_basis_for_network(runs_root_resolved, project, network)
            if len(matches) == 1:
                png_path = _topo.default_png_path(
                    runs_root_resolved, project, matches[0]
                )
                pos = _topo._pt._load_layout_override(png_path)
                if pos is not None:
                    applied_layout = matches[0]
        elements = _topo.build_elements_from_network(network, pos=pos)
        branches = [b.get("name") for b in network.get("branches", [])]
        return JSONResponse({
            "elements": elements,
            "branches": branches,
            "report_target": {
                "project": project,
                "basis_matches": matches,
                "applied_layout": applied_layout,
            },
        })

    @app.post("/cases/{slug:path}/{name}/network/save-layout")
    async def case_network_save_layout(
        slug: str, name: str, request: Request, basis: str | None = None,
    ) -> Response:
        workdir = _safe_workdir(slug, name)
        case_json = case_json_path(workdir)
        try:
            case_data = json.loads(case_json.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        network = case_data.get("network") or {}
        project = (slug.strip("/").split("/", 1)[0]) if slug.strip("/") else ""
        if not project:
            raise HTTPException(status_code=400, detail="case is at runs/ root; no project to save into")
        try:
            body = await request.json()
        except json.JSONDecodeError as exc:
            raise HTTPException(status_code=400, detail=f"invalid JSON: {exc}")
        nodes = body.get("nodes") if isinstance(body, dict) else None
        if not isinstance(nodes, dict) or not nodes:
            raise HTTPException(status_code=400, detail="nodes payload missing")

        if basis is None:
            matches = _topo.match_basis_for_network(runs_root_resolved, project, network)
            if not matches:
                raise HTTPException(
                    status_code=404,
                    detail=(f"no basis under runs/{project}/basis/ matches "
                            "this case's network signature"),
                )
            if len(matches) > 1:
                # Client should re-POST with ?basis=<chosen>.
                return JSONResponse(
                    {"error": "ambiguous", "candidates": matches},
                    status_code=409,
                )
            basis = matches[0]

        try:
            basis_path = _topo.basis_path(runs_root_resolved, project, basis)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        png_path = _topo.default_png_path(runs_root_resolved, project, basis)
        try:
            out = _topo.save_layout_and_render(basis_path, png_path, nodes)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except (OSError, RuntimeError) as exc:
            raise HTTPException(status_code=500, detail=str(exc))
        return JSONResponse({
            "project": project,
            "basis": basis,
            "png_path": str(png_path),
            "png_mtime": out["png_mtime"],
        })

    # --- Results explorer (.tpl / .ppl) -------------------------------
    @app.get("/projects/{project}/explorer", response_class=HTMLResponse)
    async def project_explorer(
        project: str,
        request: Request,
        seed: str | None = None,
        show_stale: bool = False,
    ) -> Response:
        candidate = _select_project_explorer_seed(project, seed, show_stale=show_stale)
        entry = candidate["entry"]
        outputs = candidate["outputs"]
        seed_key = candidate["key"]
        return templates.TemplateResponse(
            request,
            "explorer.html",
            {
                "slug": entry.slug,
                "name": entry.name,
                "workdir": str(entry.workdir),
                "has_tpl": "tpl" in outputs,
                "has_ppl": "ppl" in outputs,
                "tpl_name": outputs["tpl"].name if "tpl" in outputs else None,
                "ppl_name": outputs["ppl"].name if "ppl" in outputs else None,
                "explorer_scope": "project",
                "project": project,
                "seed_key": seed_key,
                "graph_base": _case_route(entry.slug, entry.name, "/explorer"),
                "case_detail_href": _case_route(entry.slug, entry.name),
            },
        )

    @app.get("/cases/{slug:path}/{name}/explorer", response_class=HTMLResponse)
    async def case_explorer(slug: str, name: str, request: Request) -> Response:
        workdir = _safe_workdir(slug, name)
        outputs = _explorer.find_output_files(workdir)
        project, _, _ = _project_and_group(slug)
        current_key = _case_key(slug, name)
        graph_base = f"/cases/{current_key}/explorer"
        return templates.TemplateResponse(
            request,
            "explorer.html",
            {
                "slug": slug,
                "name": name,
                "workdir": str(workdir),
                "has_tpl": "tpl" in outputs,
                "has_ppl": "ppl" in outputs,
                "tpl_name": outputs["tpl"].name if "tpl" in outputs else None,
                "ppl_name": outputs["ppl"].name if "ppl" in outputs else None,
                "explorer_scope": "case",
                "project": project,
                "seed_key": current_key,
                "graph_base": graph_base,
                "case_detail_href": f"/cases/{current_key}",
            },
        )

    @app.get("/cases/{slug:path}/{name}/explorer/graph")
    async def case_explorer_graph(slug: str, name: str) -> Response:
        _safe_workdir(slug, name)
        project, _, _ = _project_and_group(slug)
        payload = _graph_for_project(project, _case_key(slug, name))
        return JSONResponse(
            payload,
            headers={"Cache-Control": "private, max-age=0, must-revalidate"},
        )

    @app.get("/cases/{slug:path}/{name}/explorer/catalog")
    async def case_explorer_catalog(
        slug: str, name: str, file: str, request: Request
    ) -> Response:
        workdir = _safe_workdir(slug, name)
        outputs = _explorer.find_output_files(workdir)
        if file not in {"tpl", "ppl"}:
            raise HTTPException(status_code=400, detail="file must be 'tpl' or 'ppl'")
        if file not in outputs:
            raise HTTPException(status_code=404, detail=f"no .{file} file in workdir")
        # ETag keyed on file mtime — the parser cache also keys on mtime,
        # so a 304 is consistent with the cached parse result.
        path = outputs[file]
        case_json = case_json_path(workdir)
        case_mtime_ns = case_json.stat().st_mtime_ns if case_json.is_file() else 0
        etag = _explorer_etag(
            path,
            kind="catalog",
            case_mtime_ns=case_mtime_ns if file == "ppl" else 0,
        )
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers={
                "ETag": etag,
                "Cache-Control": "private, max-age=0, must-revalidate",
            })
        try:
            if file == "tpl":
                cat = _explorer.tpl_catalog(_explorer.load_tpl(path))
            else:
                ppl = _explorer.load_ppl(path)
                cat = _explorer.ppl_catalog(ppl)
                try:
                    cat.update(
                        _explorer.ppl_system_catalog(
                            ppl,
                            _load_case_network(workdir),
                            _load_case_hydrate_curve(workdir),
                        )
                    )
                except Exception as exc:  # noqa: BLE001 — keep raw PPL browsing usable
                    cat["system_error"] = str(exc)
        except (ValueError, OSError) as exc:
            raise HTTPException(status_code=422, detail=f"parse error: {exc}")
        return JSONResponse(cat, headers={
            "ETag": etag,
            "Cache-Control": "private, max-age=0, must-revalidate",
        })

    @app.get("/cases/{slug:path}/{name}/explorer/comparables")
    async def case_explorer_comparables(
        slug: str,
        name: str,
        file: str = "ppl",
    ) -> Response:
        """List same-scope, same-topology cases for explorer overlays."""
        if file != "ppl":
            raise HTTPException(status_code=400, detail="file must be 'ppl'")
        workdir = _safe_workdir(slug, name)
        return JSONResponse(
            {
                "scope": slug or "(root)",
                "current": name,
                "cases": _comparable_case_entries(
                    slug=slug, name=name, workdir=workdir,
                ),
            },
            headers={"Cache-Control": "private, max-age=0, must-revalidate"},
        )

    @app.get("/cases/{slug:path}/{name}/explorer/groups")
    async def case_explorer_groups(
        slug: str,
        name: str,
        file: str = "ppl",
    ) -> Response:
        """List project-level calculation groups and plottable cases."""
        if file not in {"tpl", "ppl"}:
            raise HTTPException(status_code=400, detail="file must be 'tpl' or 'ppl'")
        workdir = _safe_workdir(slug, name)
        payload = _plot_group_payload(
            slug=slug,
            name=name,
            workdir=workdir,
            entries=_entries(),
            file=file,
        )
        return JSONResponse(
            payload,
            headers={"Cache-Control": "private, max-age=0, must-revalidate"},
        )

    @app.get("/cases/{slug:path}/{name}/explorer/lineage")
    async def case_explorer_lineage(
        slug: str,
        name: str,
    ) -> Response:
        """List physical sequence cases linked to the current case."""
        _safe_workdir(slug, name)
        payload = _lineage.lineage_payload(
            entries=_entries(),
            runs_root=runs_root_resolved,
            current_key=_case_key(slug, name),
        )
        return JSONResponse(
            payload,
            headers={"Cache-Control": "private, max-age=0, must-revalidate"},
        )

    @app.get("/cases/{slug:path}/{name}/explorer/sequence")
    async def case_explorer_sequence(
        slug: str,
        name: str,
        file: str,
        refs: str | None = None,
        vars: str | None = None,
        system_vars: str | None = None,
        kind: str = "trace",
        time: int = -1,
        point: int = 0,
        stitch: int = 1,
        max_points: int = 2000,
        agg: str = "lttb",
    ) -> Response:
        """Plot selected cases/groups as one explorer payload.

        Trend-like views (TPL trends and PPL traces) can be stitched by
        normalising each case to zero and appending it after the prior case.
        Profile-like views overlay the selected snapshots on their distance
        axes while carrying case/group metadata for colour and hover labels.
        """
        if file not in {"tpl", "ppl"}:
            raise HTTPException(status_code=400, detail="file must be 'tpl' or 'ppl'")
        if agg not in {"lttb", "stride", "none"}:
            raise HTTPException(status_code=400, detail="agg must be lttb|stride|none")
        if kind not in {"trace", "profile", "system-profile"}:
            raise HTTPException(
                status_code=400,
                detail="kind must be 'trace', 'profile', or 'system-profile'",
            )
        if file == "tpl" and kind != "trace":
            raise HTTPException(status_code=400, detail="TPL only supports kind='trace'")

        workdir = _safe_workdir(slug, name)
        current_key = _case_key(slug, name)
        ref_keys = [current_key]
        if refs is not None:
            ref_keys = [value.strip() for value in refs.split(",") if value.strip()]
        if not ref_keys:
            raise HTTPException(status_code=400, detail="refs list is empty")
        if len(ref_keys) > 80:
            raise HTTPException(status_code=400, detail="too many case refs selected")

        system_names: list[str] = []
        var_indices: list[int] = []
        tpl_descriptors: list[dict] = []
        ppl_descriptors: list[dict] = []
        current_outputs = _explorer.find_output_files(workdir)
        if file not in current_outputs:
            raise HTTPException(status_code=404, detail=f"current case has no .{file} file")
        if kind == "system-profile":
            if file != "ppl" or system_vars is None or vars is not None:
                raise HTTPException(
                    status_code=400,
                    detail="system-profile requires file=ppl and system_vars",
                )
            system_names = [s.strip() for s in system_vars.split(",") if s.strip()]
            if not system_names:
                raise HTTPException(status_code=400, detail="system_vars list is empty")
            try:
                current_signature = _network_topology_signature(_load_case_network(workdir))
            except (OSError, json.JSONDecodeError, ValueError, ValidationError) as exc:
                raise HTTPException(status_code=422, detail=f"network error: {exc}")
        else:
            if vars is None or system_vars is not None:
                raise HTTPException(status_code=400, detail="vars is required for this view")
            try:
                var_indices = [int(s) for s in vars.split(",") if s.strip() != ""]
            except ValueError:
                raise HTTPException(status_code=400, detail="vars must be comma-separated ints")
            if not var_indices:
                raise HTTPException(status_code=400, detail="vars list is empty")
            try:
                if file == "tpl":
                    current_tpl = _explorer.load_tpl(current_outputs["tpl"])
                    for index in var_indices:
                        if not 0 <= index < len(current_tpl.variables):
                            raise IndexError(f"var_index {index} out of range")
                        variable = current_tpl.variables[index]
                        tpl_descriptors.append(
                            {
                                "name": variable.name,
                                "location": variable.location,
                                "branch": variable.branch,
                            }
                        )
                else:
                    current_ppl = _explorer.load_ppl(current_outputs["ppl"])
                    for index in var_indices:
                        if not 0 <= index < len(current_ppl.variables):
                            raise IndexError(f"var_index {index} out of range")
                        variable = current_ppl.variables[index]
                        ppl_descriptors.append(
                            {
                                "name": variable.name,
                                "branch": variable.branch,
                                "location_type": variable.location_type,
                            }
                        )
            except (IndexError, ValueError, OSError) as exc:
                raise HTTPException(status_code=422, detail=f"current catalog error: {exc}")

        combined: dict = {
            "kind": "sequence",
            "file": file,
            "view_kind": kind,
            "x_label": "time [s]",
            "shared_x": None,
            "stitch": bool(stitch),
            "scope": slug or "(root)",
            "current": current_key,
            "cases": [],
            "segments": [],
            "traces": [],
            "notes": [],
            "y_ranges": {},
            "decimated": False,
            "n_total": 0,
            "n_returned": 0,
        }
        notes: list[str] = []
        cursor = 0.0
        seen: set[str] = set()

        if file == "ppl" and kind == "system-profile":
            case_sources: list[dict] = []
            timeline: list[dict] = []
            timeline_segments: list[dict] = []
            for key in ref_keys:
                if key in seen:
                    continue
                seen.add(key)
                try:
                    ref_slug, ref_name = _split_case_key(key)
                except ValueError as exc:
                    raise HTTPException(status_code=400, detail=str(exc))
                candidate_dir = _safe_workdir(ref_slug, ref_name)
                outputs = _explorer.find_output_files(candidate_dir)
                if "ppl" not in outputs:
                    notes.append(f"{key}: no .ppl file in workdir")
                    continue
                case_window = _case_time_window(candidate_dir)
                _, group_name, _ = _project_and_group(ref_slug)
                case_info = {
                    "key": key,
                    "slug": ref_slug,
                    "name": ref_name,
                    "group": group_name,
                    "label": f"{group_name} / {ref_name}",
                    "current": key == current_key,
                    "output_name": outputs["ppl"].name,
                }
                try:
                    network = _load_case_network(candidate_dir)
                    if _network_topology_signature(network) != current_signature:
                        notes.append(f"{key}: topology does not match current case")
                        continue
                    ppl = _explorer.load_ppl(outputs["ppl"])
                except (OSError, ValueError, ValidationError) as exc:
                    notes.append(f"{key}: {exc}")
                    continue
                case_pos = len(case_sources)
                case_sources.append(
                    {
                        "case": case_info,
                        "ppl": ppl,
                        "network": network,
                        "hydrate_curve": _load_case_hydrate_curve(candidate_dir),
                    }
                )
                combined["cases"].append(case_info)
                indices, times, segment_start, segment_end, used_window = _sequence_snapshot_axis(
                    ppl.time_s,
                    window=case_window,
                    cursor=cursor,
                    stitch=stitch,
                )
                timeline_segments.append(
                    {
                        "case_key": key,
                        "case_name": ref_name,
                        "group": group_name,
                        "x0": segment_start,
                        "x1": segment_end,
                    }
                )
                for local_index, t_abs in zip(indices, times, strict=False):
                    timeline.append(
                        {
                            "index": len(timeline),
                            "time_s": t_abs,
                            "case_key": key,
                            "case_name": ref_name,
                            "case_label": case_info["label"],
                            "group": group_name,
                            "case_pos": case_pos,
                            "case_time_index": local_index,
                        }
                    )
                if stitch and not used_window:
                    cursor = segment_end

            if timeline:
                timeline.sort(
                    key=lambda entry: (
                        float(entry["time_s"]),
                        int(entry["case_pos"]),
                        int(entry["case_time_index"]),
                    )
                )
                for timeline_index, entry in enumerate(timeline):
                    entry["index"] = timeline_index
                timeline_segments.sort(
                    key=lambda segment: (
                        float(segment.get("x0") or 0.0),
                        float(segment.get("x1") or 0.0),
                        str(segment.get("case_key") or ""),
                    )
                )
                timeline_indices_by_case: dict[int, list[int]] = {}
                for entry in timeline:
                    timeline_indices_by_case.setdefault(entry["case_pos"], []).append(
                        entry["case_time_index"]
                    )
                for case_pos, local_indices in timeline_indices_by_case.items():
                    source_for_range = case_sources[case_pos]
                    _merge_y_ranges(
                        combined["y_ranges"],
                        _explorer.ppl_system_profile_y_ranges(
                            source_for_range["ppl"],
                            source_for_range["network"],
                            system_names,
                            local_indices,
                            source_for_range["hydrate_curve"],
                        ),
                    )
                requested_index = len(timeline) - 1 if time < 0 else max(0, time)
                if requested_index >= len(timeline):
                    notes.append(
                        f"requested stitched snapshot index {time} exceeds available "
                        f"snapshots; used last index {len(timeline) - 1}."
                    )
                    requested_index = len(timeline) - 1
                snapshot = timeline[requested_index]
                source = case_sources[snapshot["case_pos"]]
                payload = _explorer.ppl_system_profile_batched(
                    source["ppl"],
                    source["network"],
                    system_names,
                    snapshot["case_time_index"],
                    source["hydrate_curve"],
                )
                combined["x_label"] = payload.get("x_label") or "distance along path [m]"
                combined["paths"] = payload.get("paths", [])
                for trace in payload.get("traces", []):
                    trace = dict(trace)
                    distance_x = trace.get("x") or []
                    trace["path_distance_m"] = distance_x
                    trace["case_key"] = snapshot["case_key"]
                    trace["case_name"] = snapshot["case_name"]
                    trace["case_label"] = snapshot["case_label"]
                    trace["group_name"] = snapshot["group"]
                    trace["name"] = f"{snapshot['case_label']} · {trace.get('name', '')}"
                    trace["title"] = (
                        f"{snapshot['case_label']} · {trace.get('title', '')}"
                    )
                    combined["traces"].append(trace)
                notes.extend(payload.get("notes", []))
                combined["n_total"] = len(timeline)
                combined["n_returned"] = len(combined["traces"])
                combined["timeline"] = {
                    "index": requested_index,
                    "n_snapshots": len(timeline),
                    "time_s": snapshot["time_s"],
                    "case_key": snapshot["case_key"],
                    "case_name": snapshot["case_name"],
                    "case_label": snapshot["case_label"],
                    "group": snapshot["group"],
                    "case_time_index": snapshot["case_time_index"],
                }
                combined["timeline_segments"] = timeline_segments
            else:
                combined["x_label"] = "distance along path [m]"
                combined["timeline"] = {
                    "index": 0,
                    "n_snapshots": 0,
                    "time_s": None,
                    "case_key": None,
                    "case_name": None,
                    "case_label": None,
                    "group": None,
                    "case_time_index": None,
                }
                combined["timeline_segments"] = timeline_segments
            combined["notes"] = sorted(set(notes))
            return JSONResponse(
                combined,
                headers={"Cache-Control": "private, max-age=0, must-revalidate"},
            )

        for key in ref_keys:
            if key in seen:
                continue
            seen.add(key)
            try:
                ref_slug, ref_name = _split_case_key(key)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc))
            candidate_dir = _safe_workdir(ref_slug, ref_name)
            outputs = _explorer.find_output_files(candidate_dir)
            if file not in outputs:
                notes.append(f"{key}: no .{file} file in workdir")
                continue
            case_window = _case_time_window(candidate_dir)
            _, group_name, _ = _project_and_group(ref_slug)
            case_info = {
                "key": key,
                "slug": ref_slug,
                "name": ref_name,
                "group": group_name,
                "label": f"{group_name} / {ref_name}",
                "current": key == current_key,
                "output_name": outputs[file].name,
            }
            combined["cases"].append(case_info)

            try:
                if file == "tpl":
                    tpl = _explorer.load_tpl(outputs["tpl"])
                    matched = [
                        _match_tpl_index(tpl, descriptor)
                        for descriptor in tpl_descriptors
                    ]
                    matched_indices = [index for index in matched if index is not None]
                    if not matched_indices:
                        notes.append(f"{key}: none of the selected TPL variables were found")
                        continue
                    payload = _explorer.tpl_series_batched(
                        tpl, matched_indices, max_points=max_points, agg=agg,
                    )
                    source_x = payload.get("shared_x") or []
                    source_start = float(tpl.time_s[0]) if tpl.time_s.size else 0.0
                    source_end = float(tpl.time_s[-1]) if tpl.time_s.size else source_start
                    x_out, keep_indices, segment_start, segment_end, used_window = _sequence_time_axis(
                        source_x,
                        source_start=source_start,
                        source_end=source_end,
                        cursor=cursor,
                        stitch=stitch,
                        window=case_window,
                    )
                    if keep_indices is not None:
                        _slice_sequence_payload(payload, keep_indices)
                    combined["segments"].append({
                        "case_key": key,
                        "case_name": ref_name,
                        "group": group_name,
                        "x0": segment_start,
                        "x1": segment_end,
                    })
                    for trace in payload.get("traces", []):
                        trace = dict(trace)
                        trace["x"] = x_out
                        trace["case_key"] = key
                        trace["case_name"] = ref_name
                        trace["case_label"] = case_info["label"]
                        trace["group_name"] = group_name
                        trace["name"] = f"{case_info['label']} · {trace.get('name', '')}"
                        trace["title"] = f"{case_info['label']} · {trace.get('title', '')}"
                        combined["traces"].append(trace)
                    combined["decimated"] = bool(combined["decimated"] or payload.get("decimated"))
                    combined["n_total"] += int(payload.get("n_total") or 0)
                    combined["n_returned"] += int(payload.get("n_returned") or 0)
                    if stitch and not used_window:
                        cursor = segment_end
                else:
                    ppl = _explorer.load_ppl(outputs["ppl"])
                    source_start = float(ppl.time_s[0]) if ppl.time_s.size else 0.0
                    source_end = float(ppl.time_s[-1]) if ppl.time_s.size else source_start
                    duration = max(0.0, source_end - source_start)
                    segment_start = cursor if stitch else source_start
                    segment_end = (cursor + duration) if stitch else source_end
                    if kind == "system-profile":
                        network = _load_case_network(candidate_dir)
                        if _network_topology_signature(network) != current_signature:
                            notes.append(f"{key}: topology does not match current case")
                            continue
                        t_idx = _profile_time_index_for_case(ppl.time_s, time, case_window)
                        payload = _explorer.ppl_system_profile_batched(
                            ppl,
                            network,
                            system_names,
                            t_idx,
                            _load_case_hydrate_curve(candidate_dir),
                        )
                        for trace in payload.get("traces", []):
                            distance_x = trace.get("x") or []
                            trace["path_distance_m"] = distance_x
                        payload["shared_x"] = None
                        combined["x_label"] = payload.get("x_label") or "distance along path [m]"
                        combined.setdefault("paths", payload.get("paths", []))
                    else:
                        matched = [
                            _match_ppl_index(ppl, descriptor)
                            for descriptor in ppl_descriptors
                        ]
                        matched_indices = [index for index in matched if index is not None]
                        if not matched_indices:
                            notes.append(f"{key}: none of the selected PPL variables were found")
                            continue
                        if kind == "profile":
                            t_idx = _profile_time_index_for_case(ppl.time_s, time, case_window)
                            payload = _explorer.ppl_profile_batched(
                                ppl, matched_indices, t_idx,
                            )
                            shared_distance = payload.get("shared_x")
                            for trace in payload.get("traces", []):
                                distance_x = trace.get("x") if "x" in trace else shared_distance
                                distance_x = distance_x or []
                                trace["profile_distance_m"] = distance_x
                                trace["x"] = distance_x
                            payload["shared_x"] = None
                            combined["x_label"] = payload.get("x_label") or "distance [m]"
                        else:
                            payload = _explorer.ppl_trace_batched(
                                ppl, matched_indices, point,
                                max_points=max_points,
                                agg=agg,
                            )
                            source_x = payload.get("shared_x") or []
                            x_out, keep_indices, segment_start, segment_end, used_window = _sequence_time_axis(
                                source_x,
                                source_start=source_start,
                                source_end=source_end,
                                cursor=cursor,
                                stitch=stitch,
                                window=case_window,
                            )
                            if keep_indices is not None:
                                _slice_sequence_payload(payload, keep_indices)
                            payload["shared_x"] = x_out
                            combined["segments"].append({
                                "case_key": key,
                                "case_name": ref_name,
                                "group": group_name,
                                "x0": segment_start,
                                "x1": segment_end,
                            })
                            combined["x_label"] = "stitched time [s]" if stitch else "time [s]"
                            if stitch and not used_window:
                                cursor = segment_end
                        combined["decimated"] = bool(combined["decimated"] or payload.get("decimated"))
                        combined["n_total"] += int(payload.get("n_total") or 0)
                        combined["n_returned"] += int(payload.get("n_returned") or 0)
                        _merge_y_ranges(combined["y_ranges"], payload.get("y_ranges"))

                    shared_x = payload.get("shared_x")
                    for trace in payload.get("traces", []):
                        trace = dict(trace)
                        if "x" not in trace and shared_x is not None:
                            trace["x"] = shared_x
                        trace["case_key"] = key
                        trace["case_name"] = ref_name
                        trace["case_label"] = case_info["label"]
                        trace["group_name"] = group_name
                        trace["name"] = f"{case_info['label']} · {trace.get('name', '')}"
                        trace["title"] = f"{case_info['label']} · {trace.get('title', '')}"
                        combined["traces"].append(trace)
                    notes.extend(payload.get("notes", []))
            except (IndexError, ValueError, OSError, ValidationError) as exc:
                notes.append(f"{key}: {exc}")

        if file == "tpl" or (file == "ppl" and kind == "trace"):
            combined["x_label"] = "stitched time [s]" if stitch else "time [s]"
        combined["notes"] = sorted(set(notes))
        return JSONResponse(
            combined,
            headers={"Cache-Control": "private, max-age=0, must-revalidate"},
        )

    @app.get("/cases/{slug:path}/{name}/explorer/compare")
    async def case_explorer_compare(
        slug: str,
        name: str,
        system_vars: str,
        cases: str | None = None,
        time: int = -1,
    ) -> Response:
        """Return system-profile traces overlaid across comparable cases."""
        workdir = _safe_workdir(slug, name)
        try:
            current_signature = _network_topology_signature(_load_case_network(workdir))
        except (OSError, json.JSONDecodeError, ValueError, ValidationError) as exc:
            raise HTTPException(status_code=422, detail=f"network error: {exc}")

        system_names = [s.strip() for s in system_vars.split(",") if s.strip()]
        if not system_names:
            raise HTTPException(status_code=400, detail="system_vars list is empty")
        case_names = [name]
        if cases is not None:
            case_names = [s.strip() for s in cases.split(",") if s.strip()]
            if not case_names:
                raise HTTPException(status_code=400, detail="cases list is empty")

        combined: dict = {
            "kind": "system-profile",
            "x_label": "distance along path [m]",
            "shared_x": None,
            "requested_time_index": time,
            "scope": slug or "(root)",
            "cases": [],
            "paths": [],
            "traces": [],
            "notes": [],
        }
        notes: list[str] = []
        seen_cases: set[str] = set()
        for case_name in case_names:
            if not case_name or "/" in case_name or "\\" in case_name:
                raise HTTPException(status_code=400, detail=f"invalid case name {case_name!r}")
            if case_name in seen_cases:
                continue
            seen_cases.add(case_name)
            candidate_dir = _safe_workdir(slug, case_name)
            try:
                candidate_network = _load_case_network(candidate_dir)
            except (OSError, json.JSONDecodeError, ValueError, ValidationError) as exc:
                raise HTTPException(status_code=422, detail=f"{case_name}: network error: {exc}")
            if _network_topology_signature(candidate_network) != current_signature:
                raise HTTPException(status_code=400, detail=f"{case_name}: topology does not match current case")
            outputs = _explorer.find_output_files(candidate_dir)
            if "ppl" not in outputs:
                raise HTTPException(status_code=404, detail=f"{case_name}: no .ppl file in workdir")
            try:
                ppl = _explorer.load_ppl(outputs["ppl"])
                if not ppl.time_s.size:
                    t_idx = 0
                elif time < 0:
                    t_idx = len(ppl.time_s) - 1
                elif time >= len(ppl.time_s):
                    t_idx = len(ppl.time_s) - 1
                    notes.append(
                        f"{case_name}: requested time index {time} exceeds available "
                        f"snapshots; used last index {t_idx}."
                    )
                else:
                    t_idx = time
                payload = _explorer.ppl_system_profile_batched(
                    ppl,
                    candidate_network,
                    system_names,
                    t_idx,
                    _load_case_hydrate_curve(candidate_dir),
                )
            except (IndexError, ValueError, OSError) as exc:
                raise HTTPException(status_code=422, detail=f"{case_name}: parse error: {exc}")
            if not combined["paths"]:
                combined["paths"] = payload.get("paths", [])
            combined["cases"].append(
                {
                    "name": case_name,
                    "slug": slug,
                    "label": case_name,
                    "current": case_name == name,
                    "ppl_name": outputs["ppl"].name,
                    "time_index": t_idx,
                    "time_s": float(ppl.time_s[t_idx]) if ppl.time_s.size else 0.0,
                }
            )
            for trace in payload.get("traces", []):
                trace = dict(trace)
                trace["case_name"] = case_name
                trace["case_label"] = case_name
                trace["name"] = f"{case_name} · {trace.get('name', '')}"
                trace["title"] = f"{case_name} · {trace.get('title', '')}"
                combined["traces"].append(trace)
            notes.extend(payload.get("notes", []))
        combined["notes"] = sorted(set(notes))
        return JSONResponse(
            combined,
            headers={"Cache-Control": "private, max-age=0, must-revalidate"},
        )

    @app.get("/cases/{slug:path}/{name}/explorer/data")
    async def case_explorer_data(
        slug: str,
        name: str,
        file: str,
        request: Request,
        var: int | None = None,
        vars: str | None = None,
        system_vars: str | None = None,
        kind: str = "trace",
        time: int = -1,
        point: int = 0,
        max_points: int = 2000,
        agg: str = "lttb",
    ) -> Response:
        """Return one or more variable series.

        Modes:
          * ``var=N`` — single-variable response (legacy).
          * ``vars=1,2,3`` — batched response with one envelope and
            (where possible) a shared x axis.

        ``max_points`` (default 2000) decimates trend/trace series
        server-side; pass ``0`` to disable. ``agg`` is ``lttb`` (default)
        or ``stride``. Profile snapshots (PPL ``kind=profile``) ignore
        decimation — they're already short.
        """
        workdir = _safe_workdir(slug, name)
        outputs = _explorer.find_output_files(workdir)
        if file not in {"tpl", "ppl"}:
            raise HTTPException(status_code=400, detail="file must be 'tpl' or 'ppl'")
        if file not in outputs:
            raise HTTPException(status_code=404, detail=f"no .{file} file in workdir")
        if agg not in {"lttb", "stride", "none"}:
            raise HTTPException(status_code=400, detail="agg must be lttb|stride|none")
        system_mode = file == "ppl" and kind == "system-profile"
        system_names: list[str] = []
        var_indices: list[int] = []
        if system_mode:
            if var is not None or vars is not None or system_vars is None:
                raise HTTPException(
                    status_code=400,
                    detail="system-profile requires only 'system_vars'",
                )
            system_names = [s.strip() for s in system_vars.split(",") if s.strip()]
            if not system_names:
                raise HTTPException(status_code=400, detail="system_vars list is empty")
        else:
            if system_vars is not None:
                raise HTTPException(
                    status_code=400,
                    detail="system_vars is only valid with kind=system-profile",
                )
            if (var is None) == (vars is None):
                raise HTTPException(
                    status_code=400,
                    detail="exactly one of 'var' or 'vars' must be supplied",
                )
            if vars is not None:
                try:
                    var_indices = [int(s) for s in vars.split(",") if s.strip() != ""]
                except ValueError:
                    raise HTTPException(status_code=400, detail="vars must be comma-separated ints")
                if not var_indices:
                    raise HTTPException(status_code=400, detail="vars list is empty")
            else:
                assert var is not None  # mypy
                var_indices = [var]
        batched = vars is not None

        path = outputs[file]
        case_json = case_json_path(workdir)
        case_mtime_ns = case_json.stat().st_mtime_ns if case_json.is_file() else 0
        etag = _explorer_etag(
            path,
            kind="data",
            file=file,
            var_indices=var_indices if not system_mode else system_names,
            kind2=kind,
            time=time,
            point=point,
            max_points=max_points,
            agg=agg,
            case_mtime_ns=case_mtime_ns if system_mode else 0,
        )
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers={
                "ETag": etag,
                "Cache-Control": "private, max-age=0, must-revalidate",
            })

        try:
            if file == "tpl":
                tpl = _explorer.load_tpl(path)
                if batched:
                    payload = _explorer.tpl_series_batched(
                        tpl, var_indices, max_points=max_points, agg=agg
                    )
                else:
                    payload = _explorer.tpl_series(
                        tpl, var_indices[0], max_points=max_points, agg=agg
                    )
            else:
                ppl = _explorer.load_ppl(path)
                if kind == "profile":
                    t_idx = time if time >= 0 else len(ppl.time_s) - 1
                    if batched:
                        payload = _explorer.ppl_profile_batched(
                            ppl, var_indices, t_idx
                        )
                    else:
                        payload = _explorer.ppl_profile(ppl, var_indices[0], t_idx)
                elif kind == "trace":
                    if batched:
                        payload = _explorer.ppl_trace_batched(
                            ppl, var_indices, point,
                            max_points=max_points, agg=agg,
                        )
                    else:
                        payload = _explorer.ppl_trace(
                            ppl, var_indices[0], point,
                            max_points=max_points, agg=agg,
                        )
                elif kind == "system-profile":
                    t_idx = time if time >= 0 else len(ppl.time_s) - 1
                    payload = _explorer.ppl_system_profile_batched(
                        ppl,
                        _load_case_network(workdir),
                        system_names,
                        t_idx,
                        _load_case_hydrate_curve(workdir),
                    )
                else:
                    raise HTTPException(
                        status_code=400,
                        detail="kind must be 'trace', 'profile', or 'system-profile'",
                    )
        except IndexError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except (ValueError, OSError, ValidationError) as exc:
            raise HTTPException(status_code=422, detail=f"parse error: {exc}")
        return JSONResponse(payload, headers={
            "ETag": etag,
            "Cache-Control": "private, max-age=0, must-revalidate",
        })

    @app.get("/cases/{slug:path}/{name}", response_class=HTMLResponse)
    async def case_detail(slug: str, name: str, request: Request) -> Response:
        # When slug is empty, the path resolution still routes here with slug=""
        workdir = _safe_workdir(slug, name)
        case_json = case_json_path(workdir)
        result_json = result_json_path(workdir)
        case_data = json.loads(case_json.read_text(encoding="utf-8"))
        result_data: dict | None = None
        # Network is rendered client-side by Cytoscape (lazy fetch from
        # /network/elements); per-branch profile SVG is fetched on click.
        # Validate up front so we can show a friendly error in the panel.
        spec_error: str | None = None
        try:
            CaseSpec.model_validate(case_data)
        except Exception as exc:  # noqa: BLE001 — surface validation errors in UI
            spec_error = f"{type(exc).__name__}: {exc}"
        if result_json.is_file():
            try:
                result_data = json.loads(result_json.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                result_data = {"status": "failed", "error": f"corrupt result.json: {exc}"}
        # Find the live log for the tail panel
        entry = find_case(runs_root_resolved, slug, name)
        files = _list_workdir_files(workdir)
        detail_project = _project_and_group(slug)[0]
        detail_key = _case_key(slug, name)
        results_href = None
        if detail_project:
            results_href = (
                f"/projects/{quote(detail_project, safe='')}/explorer"
                f"?seed={quote(detail_key, safe='')}"
            )
        scope_doc = None
        slug_parts = [part for part in slug.strip("/").split("/") if part]
        if len(slug_parts) >= 2:
            try:
                scope_doc = _reports.scope_primary_document(
                    runs_root_resolved, slug_parts[0], slug_parts[1]
                )
            except (_reports.ReportPathError, FileNotFoundError):
                scope_doc = None
        return templates.TemplateResponse(
            request,
            "case.html",
            {
                "slug": slug,
                "name": name,
                "project": detail_project,
                "results_href": results_href,
                "scope_doc": scope_doc,
                "workdir": str(workdir),
                "case_data": case_data,
                "result": result_data,
                "spec_error": spec_error,
                "entry": entry,
                "log_name": (entry.log_path.name if entry and entry.log_path else None),
                "files": files,
            },
        )

    @app.get("/cases/{slug:path}/{name}/tail")
    async def case_tail(slug: str, name: str) -> StreamingResponse:
        workdir = _safe_workdir(slug, name)
        # Pick the most recent log file
        entry = find_case(runs_root_resolved, slug, name)
        if entry is None or entry.log_path is None:
            # Stream a single message and close
            async def _empty():
                yield "event: idle\ndata: no log file yet\n\n"

            return StreamingResponse(_empty(), media_type="text/event-stream")

        async def _stream():
            async for chunk in tail_file(
                entry.log_path,
                until_path_exists=result_json_path(workdir),
            ):
                yield chunk

        return StreamingResponse(
            _stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.get("/healthz")
    async def healthz() -> dict:
        return {
            "status": "ok",
            "runs_root": str(runs_root_resolved),
            "runs_root_exists": runs_root_resolved.is_dir(),
        }

    # ------------------------------------------------------------------
    # Topology viewer (drag-to-save, regenerates PNG server-side)
    # ------------------------------------------------------------------
    def _topo_paths(project: str, basis_stem: str) -> tuple[Path, Path]:
        try:
            basis = _topo.basis_path(runs_root_resolved, project, basis_stem)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        png = _topo.default_png_path(runs_root_resolved, project, basis_stem)
        return basis, png

    @app.get("/topology", response_class=HTMLResponse)
    def topology_index(request: Request) -> Response:
        projects = _topo.find_projects(runs_root_resolved)
        return templates.TemplateResponse(
            request, "topology_index.html", {"projects": projects}
        )

    @app.get("/topology/{project}", response_class=HTMLResponse)
    def topology_page(
        request: Request, project: str, basis: str | None = None
    ) -> Response:
        bases = _topo.find_basis_files(runs_root_resolved, project)
        if not bases:
            raise HTTPException(status_code=404, detail="no basis files")
        stems = [b["stem"] for b in bases]
        chosen = basis if basis in stems else stems[0]
        png = _topo.default_png_path(runs_root_resolved, project, chosen)
        try:
            png_rel = str(png.relative_to(runs_root_resolved.parent))
        except ValueError:
            png_rel = str(png)
        return templates.TemplateResponse(
            request,
            "topology.html",
            {
                "project": project,
                "basis": chosen,
                "bases": stems,
                "png_rel": png_rel,
            },
        )

    @app.get("/topology/{project}/elements")
    def topology_elements(project: str, basis: str) -> Response:
        basis_path, png_path = _topo_paths(project, basis)
        try:
            payload = _topo.build_elements(basis_path, png_path)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        return JSONResponse(payload)

    @app.post("/topology/{project}/layout")
    async def topology_save_layout(
        project: str, basis: str, request: Request
    ) -> Response:
        basis_path, png_path = _topo_paths(project, basis)
        try:
            body = await request.json()
        except json.JSONDecodeError as exc:
            raise HTTPException(status_code=400, detail=f"invalid JSON: {exc}")
        nodes = body.get("nodes") if isinstance(body, dict) else None
        try:
            out = _topo.save_layout_and_render(basis_path, png_path, nodes or {})
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except (OSError, RuntimeError) as exc:
            raise HTTPException(status_code=500, detail=str(exc))
        return JSONResponse(out)

    @app.delete("/topology/{project}/layout")
    def topology_delete_layout(project: str, basis: str) -> Response:
        basis_path, png_path = _topo_paths(project, basis)
        layout = _topo.layout_path(png_path)
        if layout.is_file():
            layout.unlink()
        try:
            out = _topo._pt.render(basis_path, png_path, emit_html=False)
        except (OSError, RuntimeError) as exc:
            raise HTTPException(status_code=500, detail=str(exc))
        return JSONResponse({"png_mtime": out.stat().st_mtime})

    @app.get("/topology/{project}/png")
    def topology_png(project: str, basis: str) -> FileResponse:
        _, png_path = _topo_paths(project, basis)
        if not png_path.is_file():
            raise HTTPException(status_code=404, detail="png not yet rendered")
        return FileResponse(png_path, media_type="image/png")

    return app
