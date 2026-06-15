"""Results-explorer helpers for the dashboard.

Wraps :func:`fabot.tools.tpl_reader.parse_tpl` and
:func:`fabot.tools.ppl_reader.parse_ppl` with a small mtime-keyed cache
and JSON-serialisable views the browser can consume directly. Two
output kinds are supported:

* `.tpl` (trends) — one time series per variable.
* `.ppl` (profiles) — per-variable matrix shape ``(n_times, n_points)``.
  Two views are exposed: a *trace* (values vs time at a chosen
  section/boundary point) and a *profile snapshot* (values vs distance
  at a chosen time index).

The browser-side explorer uses Plotly via CDN; this module only
returns plain numbers.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import numpy as np

from fabot.olga.network_builder import NetworkSpec
from fabot.tools.hydrate_evaluator import HydrateCurve
from fabot.tools.ppl_reader import PplBranch, PplData, PplVariable, parse_ppl
from fabot.tools.tpl_reader import TplData, TplVariable, parse_tpl
from fabot.tools.topology_paths import (
    source_to_pressure_paths,
    topology_paths_catalog,
)

HYDRATE_MARGIN_NAME = "HYDRATE_MARGIN"
HYDRATE_MARGIN_LABEL = "Hydrate margin"


# ---------------------------------------------------------------------------
# File discovery
# ---------------------------------------------------------------------------


def find_output_files(workdir: Path) -> dict[str, Path]:
    """Locate the case's `.tpl` and `.ppl` outputs in ``workdir``.

    Returns a dict that may have keys ``"tpl"`` and ``"ppl"``. Picks the
    largest matching file in the workdir (skipping zero-byte stubs);
    OLGA writes one of each per run, but if an earlier run left
    leftovers we want the most-recently-completed pair.
    """
    out: dict[str, Path] = {}
    for suffix, key in ((".tpl", "tpl"), (".ppl", "ppl")):
        candidates = [p for p in workdir.glob(f"*{suffix}") if p.is_file() and p.stat().st_size > 0]
        if not candidates:
            continue
        candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        out[key] = candidates[0]
    return out


# ---------------------------------------------------------------------------
# mtime-keyed parser cache (so repeated catalog/data fetches are cheap)
# ---------------------------------------------------------------------------


@lru_cache(maxsize=32)
def _cached_tpl(path_str: str, mtime_ns: int) -> TplData:  # noqa: ARG001
    return parse_tpl(path_str)


@lru_cache(maxsize=32)
def _cached_ppl(path_str: str, mtime_ns: int) -> PplData:  # noqa: ARG001
    return parse_ppl(path_str)


def load_tpl(path: Path) -> TplData:
    return _cached_tpl(str(path), path.stat().st_mtime_ns)


def load_ppl(path: Path) -> PplData:
    return _cached_ppl(str(path), path.stat().st_mtime_ns)


# ---------------------------------------------------------------------------
# Catalog (variable list) builders
# ---------------------------------------------------------------------------


def tpl_catalog(data: TplData) -> dict:
    """JSON-serialisable variable catalog for a `.tpl` file."""
    variables: list[dict] = []
    for i, v in enumerate(data.variables):
        variables.append(
            {
                "index": i,
                "name": v.name,
                "location": v.location,
                "branch": v.branch,
                "unit": v.unit,
                "description": v.description,
                "label": _tpl_label(v),
            }
        )
    return {
        "kind": "tpl",
        "title": data.title,
        "project": data.project,
        "n_times": int(data.time_s.size),
        "t_min_s": float(data.time_s[0]) if data.time_s.size else 0.0,
        "t_max_s": float(data.time_s[-1]) if data.time_s.size else 0.0,
        "variables": variables,
    }


def ppl_catalog(data: PplData) -> dict:
    """JSON-serialisable variable catalog for a `.ppl` file.

    Carries per-branch geometry once under ``branches``; each variable
    references its branch via ``branch_index`` plus ``location_kind``
    (``"boundary"`` or ``"section"``) so the browser can index into the
    branch's ``boundary_distance_m`` / ``section_centre_m`` array
    instead of receiving a duplicated copy.
    """
    branch_lookup = {b.name: i for i, b in enumerate(data.branches)}
    branches_payload = []
    for b in data.branches:
        branches_payload.append(
            {
                "name": b.name,
                "n_sections": int(b.n_sections),
                "boundary_distance_m": _to_list(b.boundary_distance_m),
                "section_centre_m": _to_list(b.section_centre_m),
            }
        )

    variables: list[dict] = []
    for i, v in enumerate(data.variables):
        block = data.values.get(i)
        n_points = int(block.shape[1]) if block is not None and block.ndim == 2 else 0
        # Resolve branch index (fall back to first branch when name unknown
        # and at least one branch exists).
        if v.branch and v.branch in branch_lookup:
            branch_index: int | None = branch_lookup[v.branch]
        elif data.branches:
            branch_index = 0
        else:
            branch_index = None
        location_kind = (
            "boundary" if v.location_type.upper() == "BOUNDARY" else "section"
        )
        variables.append(
            {
                "index": i,
                "name": v.name,
                "branch": v.branch,
                "branch_index": branch_index,
                "location_type": v.location_type,
                "location_kind": location_kind,
                "unit": v.unit,
                "description": v.description,
                "n_points": n_points,
                "label": _ppl_label(v),
            }
        )
    return {
        "kind": "ppl",
        "title": data.title,
        "project": data.project,
        "n_times": int(data.time_s.size),
        "time_s": _to_list(data.time_s),
        "branches": branches_payload,
        "variables": variables,
    }


def ppl_system_catalog(
    data: PplData,
    network: NetworkSpec,
    hydrate_curve: HydrateCurve | None = None,
) -> dict:
    """Topology-derived system-profile catalog for a `.ppl` file."""
    paths = source_to_pressure_paths(network)
    return {
        "system_paths": topology_paths_catalog(paths),
        "system_variables": _system_variables(data, paths, hydrate_curve),
    }


# ---------------------------------------------------------------------------
# Data fetchers
# ---------------------------------------------------------------------------


def tpl_series(
    data: TplData,
    var_index: int,
    *,
    max_points: int = 0,
    agg: str = "lttb",
) -> dict:
    """Return one trend variable as a JSON time series.

    ``max_points`` (>0) enables server-side decimation; ``agg`` chooses
    the algorithm (``"lttb"`` preserves visual peaks, ``"stride"`` is
    plain N-th-point sampling).
    """
    if not 0 <= var_index < len(data.variables):
        raise IndexError(f"var_index {var_index} out of range (have {len(data.variables)} variables)")
    v = data.variables[var_index]
    y = data.values[:, var_index]
    x_d, y_d, n_total, n_returned = _decimate(data.time_s, y, max_points, agg)
    return {
        "kind": "trace",
        "x": _to_list(x_d),
        "y": _to_list(y_d),
        "x_label": "time [s]",
        "y_label": _y_label(v.name, v.unit),
        "title": _tpl_label(v),
        "name": v.name,
        "unit": v.unit,
        "location": v.location,
        "branch": v.branch,
        "n_total": n_total,
        "n_returned": n_returned,
        "decimated": n_returned < n_total,
    }


def ppl_trace(
    data: PplData,
    var_index: int,
    point_index: int,
    *,
    max_points: int = 0,
    agg: str = "lttb",
) -> dict:
    """Values vs time at one section/boundary point."""
    block = _ppl_block(data, var_index)
    if not 0 <= point_index < block.shape[1]:
        raise IndexError(
            f"point_index {point_index} out of range (have {block.shape[1]} points)"
        )
    v = data.variables[var_index]
    branch = _branch_for_variable(data, v)
    distance = _distance_axis(branch, v)
    point_distance = float(distance[point_index]) if point_index < len(distance) else float("nan")
    x_d, y_d, n_total, n_returned = _decimate(
        data.time_s, block[:, point_index], max_points, agg
    )
    return {
        "kind": "trace",
        "x": _to_list(x_d),
        "y": _to_list(y_d),
        "x_label": "time [s]",
        "y_label": _y_label(v.name, v.unit),
        "title": f"{_ppl_label(v)} @ {point_distance:.1f} m",
        "name": v.name,
        "unit": v.unit,
        "branch": v.branch,
        "point_index": point_index,
        "point_distance_m": point_distance,
        "n_total": n_total,
        "n_returned": n_returned,
        "decimated": n_returned < n_total,
    }


def ppl_profile(data: PplData, var_index: int, time_index: int) -> dict:
    """Values vs distance at one time snapshot."""
    block = _ppl_block(data, var_index)
    if not 0 <= time_index < block.shape[0]:
        raise IndexError(
            f"time_index {time_index} out of range (have {block.shape[0]} snapshots)"
        )
    v = data.variables[var_index]
    branch = _branch_for_variable(data, v)
    distance = _distance_axis(branch, v)
    n_pts = block.shape[1]
    if len(distance) != n_pts:
        distance = list(distance)[:n_pts]
    t = float(data.time_s[time_index]) if data.time_s.size else 0.0
    return {
        "kind": "profile",
        "x": _to_list(distance),
        "y": _to_list(block[time_index, :]),
        "x_label": "distance [m]",
        "y_label": _y_label(v.name, v.unit),
        "title": f"{_ppl_label(v)} @ t = {t:.1f} s",
        "name": v.name,
        "unit": v.unit,
        "branch": v.branch,
        "time_index": time_index,
        "time_s": t,
    }


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _ppl_block(data: PplData, var_index: int) -> np.ndarray:
    if not 0 <= var_index < len(data.variables):
        raise IndexError(
            f"var_index {var_index} out of range (have {len(data.variables)} variables)"
        )
    block = data.values.get(var_index)
    if block is None or block.ndim != 2:
        raise ValueError(f"variable {var_index} has no 2-D values block")
    return block


def _ppl_branch_by_name(data: PplData, name: str) -> PplBranch | None:
    for branch in data.branches:
        if branch.name.lower() == name.lower():
            return branch
    if len(data.branches) == 1:
        return data.branches[0]
    return None


def _ppl_branch_length_m(branch: PplBranch) -> float:
    if branch.boundary_distance_m.size:
        return float(branch.boundary_distance_m[-1])
    return 0.0


def _ppl_var_index_for_branch_name(
    data: PplData,
    name: str,
    branch_name: str,
) -> int | None:
    """Return a profile-variable index, preferring SECTION over BOUNDARY."""
    name_u = name.upper()
    branch_u = branch_name.upper()
    boundary_fallback: int | None = None
    branchless_fallback: int | None = None
    for i, variable in enumerate(data.variables):
        if variable.name.upper() != name_u:
            continue
        v_branch = (variable.branch or "").upper()
        if v_branch == branch_u:
            if variable.location_type.upper() == "SECTION":
                return i
            if boundary_fallback is None:
                boundary_fallback = i
        elif not v_branch and branchless_fallback is None:
            branchless_fallback = i
    return boundary_fallback if boundary_fallback is not None else branchless_fallback


def _system_variables(
    data: PplData,
    paths,
    hydrate_curve: HydrateCurve | None = None,
) -> list[dict]:
    path_branches = {branch.lower() for path in paths for branch in path.branches}
    seen: set[str] = set()
    out: list[dict] = []
    for variable in data.variables:
        if path_branches and variable.branch and variable.branch.lower() not in path_branches:
            continue
        name = variable.name.upper()
        if name in seen:
            continue
        seen.add(name)
        label = name if not variable.unit else f"{name} [{variable.unit}]"
        out.append({"name": name, "unit": variable.unit, "label": label})
    if _can_compute_hydrate_margin(data, path_branches):
        description = "TM minus hydrate-formation temperature at PT."
        if hydrate_curve is None:
            description += " Requires selected cases to define hydrate_curve."
        out.append(
            {
                "name": HYDRATE_MARGIN_NAME,
                "unit": "C",
                "label": f"{HYDRATE_MARGIN_LABEL} [C]",
                "description": description,
            }
        )
    return out


def _canonical_system_name(value: str) -> str:
    name = value.strip().upper()
    token = name.replace(" ", "_").replace("-", "_")
    if token in {HYDRATE_MARGIN_NAME, "HYDRATEMARGIN"}:
        return HYDRATE_MARGIN_NAME
    return name


def _system_label(name: str) -> str:
    if name == HYDRATE_MARGIN_NAME:
        return HYDRATE_MARGIN_LABEL
    return name


def _unique_upper(values: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for value in values:
        name = _canonical_system_name(value)
        if not name or name in seen:
            continue
        seen.add(name)
        out.append(name)
    return out


def _can_compute_hydrate_margin(data: PplData, path_branches: set[str]) -> bool:
    branches = [branch.name for branch in data.branches]
    if path_branches:
        branches = [name for name in branches if name.lower() in path_branches]
    return any(
        _ppl_var_index_for_branch_name(data, "PT", branch_name) is not None
        and _ppl_var_index_for_branch_name(data, "TM", branch_name) is not None
        for branch_name in branches
    )


def _branch_for_variable(data: PplData, v: PplVariable) -> PplBranch | None:
    if v.branch:
        for b in data.branches:
            if b.name == v.branch:
                return b
    return data.branches[0] if data.branches else None


def _distance_axis(branch: PplBranch | None, v: PplVariable) -> list[float] | np.ndarray:
    if branch is None:
        return []
    if v.location_type.upper() == "BOUNDARY":
        return branch.boundary_distance_m
    return branch.section_centre_m


def _tpl_label(v: TplVariable) -> str:
    parts = [v.name]
    loc = v.location or v.branch
    if loc:
        parts.append(f"@ {loc}")
    if v.unit:
        parts.append(f"[{v.unit}]")
    return " ".join(parts)


def _ppl_label(v: PplVariable) -> str:
    parts = [v.name]
    if v.branch:
        parts.append(f"@ {v.branch}")
    if v.unit:
        parts.append(f"[{v.unit}]")
    return " ".join(parts)


def _y_label(name: str, unit: str) -> str:
    return f"{name} [{unit}]" if unit else name


def _to_list(arr) -> list[float]:
    """NumPy-array → list[float], replacing non-finite values with ``None`` for JSON.

    Vectorised: skips the per-element Python loop when every value is
    finite (the common case), and only allocates an object array when
    NaN/inf actually appears.
    """
    a = np.asarray(arr, dtype=float)
    if a.size == 0:
        return []
    finite = np.isfinite(a)
    if bool(finite.all()):
        return a.tolist()
    obj = a.astype(object)
    obj[~finite] = None
    return obj.tolist()


# ---------------------------------------------------------------------------
# Decimation (Phase 2.1) — server-side downsampling for trend plots
# ---------------------------------------------------------------------------


def _decimate(
    x: np.ndarray,
    y: np.ndarray,
    max_points: int,
    agg: str,
) -> tuple[np.ndarray, np.ndarray, int, int]:
    """Downsample ``(x, y)`` to at most ``max_points`` samples.

    Returns ``(x_out, y_out, n_total, n_returned)``. ``max_points <= 0``
    or ``agg == "none"`` bypasses decimation entirely.
    """
    n_total = int(x.shape[0])
    if max_points <= 0 or agg == "none" or n_total <= max_points:
        return x, y, n_total, n_total
    if agg == "stride":
        step = int(np.ceil(n_total / max_points))
        idx = np.arange(0, n_total, step, dtype=np.int64)
        # Always keep the last sample so the right edge of the plot is correct.
        if idx[-1] != n_total - 1:
            idx = np.append(idx, n_total - 1)
        return x[idx], y[idx], n_total, int(idx.size)
    # Default: LTTB (Largest-Triangle-Three-Buckets).
    x_out, y_out = _lttb(x, y, max_points)
    return x_out, y_out, n_total, int(x_out.size)


def _lttb(x: np.ndarray, y: np.ndarray, n_out: int) -> tuple[np.ndarray, np.ndarray]:
    """Largest-Triangle-Three-Buckets downsampling.

    Preserves visual peaks much better than plain stride. Non-finite
    ``y`` samples are treated as zero for the triangle-area metric so
    the bucket selection stays well-defined; the original ``y`` values
    (NaN/inf preserved) are returned.

    Reference: Steinarsson, *Downsampling Time Series for Visual
    Representation*, 2013.
    """
    n = int(x.shape[0])
    if n_out >= n or n_out < 3:
        return x, y
    x_f = x.astype(np.float64, copy=False)
    y_f = y.astype(np.float64, copy=False)
    # NaN/inf replaced with 0 only for the area metric.
    y_metric = np.where(np.isfinite(y_f), y_f, 0.0)

    # Bucket boundaries for the n_out-2 middle buckets (first + last samples
    # are always kept).
    bucket_size = (n - 2) / (n_out - 2)
    sampled_idx = np.empty(n_out, dtype=np.int64)
    sampled_idx[0] = 0
    sampled_idx[-1] = n - 1

    a = 0  # index of the previously selected point
    for i in range(n_out - 2):
        # Average point of the next bucket
        next_start = int(np.floor((i + 1) * bucket_size)) + 1
        next_end = int(np.floor((i + 2) * bucket_size)) + 1
        next_end = min(next_end, n)
        if next_start >= next_end:
            avg_x = float(x_f[next_end - 1])
            avg_y = float(y_metric[next_end - 1])
        else:
            avg_x = float(x_f[next_start:next_end].mean())
            avg_y = float(y_metric[next_start:next_end].mean())
        # Current bucket
        cur_start = int(np.floor(i * bucket_size)) + 1
        cur_end = int(np.floor((i + 1) * bucket_size)) + 1
        cur_end = min(cur_end, n)
        if cur_start >= cur_end:
            sampled_idx[i + 1] = cur_start
            a = cur_start
            continue
        ax = float(x_f[a])
        ay = float(y_metric[a])
        # Triangle area (×2; constant factor doesn't change argmax).
        areas = np.abs(
            (ax - avg_x) * (y_metric[cur_start:cur_end] - ay)
            - (ax - x_f[cur_start:cur_end]) * (avg_y - ay)
        )
        chosen = cur_start + int(np.argmax(areas))
        sampled_idx[i + 1] = chosen
        a = chosen

    return x[sampled_idx], y[sampled_idx]


# ---------------------------------------------------------------------------
# Batched series (Phase 2.2) — N variables in one response
# ---------------------------------------------------------------------------


def tpl_series_batched(
    data: TplData,
    var_indices: list[int],
    *,
    max_points: int = 0,
    agg: str = "lttb",
) -> dict:
    """Batched TPL trend response.

    All TPL variables share the same time axis, so ``shared_x`` is
    always populated and individual traces carry only ``y`` + metadata.
    """
    if not var_indices:
        return {
            "kind": "batch",
            "x_label": "time [s]",
            "shared_x": [],
            "traces": [],
            "n_total": int(data.time_s.shape[0]),
            "n_returned": 0,
            "decimated": False,
        }
    nvars = len(data.variables)
    for idx in var_indices:
        if not 0 <= idx < nvars:
            raise IndexError(
                f"var_index {idx} out of range (have {nvars} variables)"
            )
    # Decimate once on the time axis (using the first variable's y for the
    # area metric is good enough — peaks across variables tend to align,
    # and the goal is just a visually-faithful x grid).
    first_y = data.values[:, var_indices[0]]
    x_d, _, n_total, n_returned = _decimate(data.time_s, first_y, max_points, agg)
    decimated = n_returned < n_total
    if decimated:
        # Re-slice each variable on the same indices LTTB picked. We need the
        # indices, so re-run by index lookup: pick the indices back out of x_d.
        # Cheap because n_returned is small.
        idx_map = _indices_for(data.time_s, x_d)
    else:
        idx_map = None
    traces: list[dict] = []
    for idx in var_indices:
        v = data.variables[idx]
        y = data.values[:, idx]
        y_out = y if idx_map is None else y[idx_map]
        traces.append(
            {
                "var_index": idx,
                "name": v.name,
                "unit": v.unit,
                "location": v.location,
                "branch": v.branch,
                "y_label": _y_label(v.name, v.unit),
                "title": _tpl_label(v),
                "y": _to_list(y_out),
            }
        )
    return {
        "kind": "batch",
        "x_label": "time [s]",
        "shared_x": _to_list(x_d),
        "traces": traces,
        "n_total": n_total,
        "n_returned": n_returned,
        "decimated": decimated,
    }


def ppl_trace_batched(
    data: PplData,
    var_indices: list[int],
    point_index: int,
    *,
    max_points: int = 0,
    agg: str = "lttb",
) -> dict:
    """Batched PPL trace response (values vs time at a fixed point).

    Shares the time axis across all returned variables (same source).
    """
    if not var_indices:
        return {
            "kind": "batch",
            "x_label": "time [s]",
            "shared_x": [],
            "traces": [],
            "n_total": int(data.time_s.shape[0]),
            "n_returned": 0,
            "decimated": False,
        }
    # Validate up front and grab the column blocks.
    columns: list[tuple[int, np.ndarray]] = []
    for idx in var_indices:
        block = _ppl_block(data, idx)
        if not 0 <= point_index < block.shape[1]:
            raise IndexError(
                f"point_index {point_index} out of range (have {block.shape[1]} points)"
            )
        columns.append((idx, block[:, point_index]))
    first_y = columns[0][1]
    x_d, _, n_total, n_returned = _decimate(data.time_s, first_y, max_points, agg)
    decimated = n_returned < n_total
    idx_map = _indices_for(data.time_s, x_d) if decimated else None
    traces: list[dict] = []
    for idx, col in columns:
        v = data.variables[idx]
        branch = _branch_for_variable(data, v)
        distance = _distance_axis(branch, v)
        point_distance = (
            float(distance[point_index]) if point_index < len(distance) else float("nan")
        )
        y_out = col if idx_map is None else col[idx_map]
        traces.append(
            {
                "var_index": idx,
                "name": v.name,
                "unit": v.unit,
                "branch": v.branch,
                "location": v.branch,
                "y_label": _y_label(v.name, v.unit),
                "title": f"{_ppl_label(v)} @ {point_distance:.1f} m",
                "point_index": point_index,
                "point_distance_m": point_distance,
                "y": _to_list(y_out),
            }
        )
    return {
        "kind": "batch",
        "x_label": "time [s]",
        "shared_x": _to_list(x_d),
        "traces": traces,
        "n_total": n_total,
        "n_returned": n_returned,
        "decimated": decimated,
    }


def ppl_profile_batched(
    data: PplData,
    var_indices: list[int],
    time_index: int,
) -> dict:
    """Batched PPL profile response (values vs distance at a fixed time).

    Profile snapshots are short (~100 pts/branch) so no decimation is
    applied. Distance axes can differ between branches; ``shared_x`` is
    populated only when every requested variable's distance array
    matches.
    """
    if not var_indices:
        return {
            "kind": "batch",
            "x_label": "distance [m]",
            "shared_x": None,
            "traces": [],
        }
    distances: list[list[float] | np.ndarray] = []
    rows: list[dict] = []
    y_ranges: dict[str, list[float]] = {}
    for idx in var_indices:
        block = _ppl_block(data, idx)
        if not 0 <= time_index < block.shape[0]:
            raise IndexError(
                f"time_index {time_index} out of range (have {block.shape[0]} snapshots)"
            )
        v = data.variables[idx]
        _merge_y_range(y_ranges, v.unit, block)
        branch = _branch_for_variable(data, v)
        distance = _distance_axis(branch, v)
        n_pts = block.shape[1]
        if len(distance) != n_pts:
            distance = list(distance)[:n_pts]
        distances.append(distance)
        t = float(data.time_s[time_index]) if data.time_s.size else 0.0
        rows.append(
            {
                "var_index": idx,
                "name": v.name,
                "unit": v.unit,
                "branch": v.branch,
                "location": v.branch,
                "y_label": _y_label(v.name, v.unit),
                "title": f"{_ppl_label(v)} @ t = {t:.1f} s",
                "time_index": time_index,
                "time_s": t,
                "y": _to_list(block[time_index, :]),
                "_distance": distance,
            }
        )
    # Detect shared distance axis across all requested variables.
    first = np.asarray(distances[0], dtype=float)
    shared = all(
        np.array_equal(first, np.asarray(d, dtype=float)) for d in distances[1:]
    )
    if shared:
        shared_x: list[float] | None = _to_list(first)
        for r in rows:
            r.pop("_distance", None)
    else:
        shared_x = None
        for r in rows:
            r["x"] = _to_list(r.pop("_distance"))
    return {
        "kind": "batch",
        "x_label": "distance [m]",
        "shared_x": shared_x,
        "traces": rows,
        "y_ranges": y_ranges,
    }


def ppl_system_profile_batched(
    data: PplData,
    network: NetworkSpec,
    variable_names: list[str],
    time_index: int,
    hydrate_curve: HydrateCurve | None = None,
) -> dict:
    """Stitch branch-local `.ppl` profiles into topology paths.

    Returns one trace for each ``(source-to-pressure path, variable)`` pair.
    X axes are cumulative distance from that path's first branch inlet, so
    paths that share a downstream trunk intentionally repeat the trunk values.
    """
    if data.time_s.size and not 0 <= time_index < int(data.time_s.size):
        raise IndexError(
            f"time_index {time_index} out of range (have {data.time_s.size} snapshots)"
        )
    paths = source_to_pressure_paths(network)
    requested = _unique_upper(variable_names)
    traces: list[dict] = []
    notes: list[str] = []
    t = float(data.time_s[time_index]) if data.time_s.size else 0.0
    if HYDRATE_MARGIN_NAME in requested and hydrate_curve is None:
        notes.append("hydrate margin requested but this case has no hydrate curve")
        requested = [name for name in requested if name != HYDRATE_MARGIN_NAME]

    for path_index, path in enumerate(paths):
        path_spans = {span.branch.lower(): span for span in path.spans}
        for variable in requested:
            x_vals: list[float] = []
            y_vals: list[float] = []
            local_x: list[float] = []
            point_branches: list[str] = []
            spans: list[dict] = []
            unit = ""
            offset = 0.0
            for branch_name in path.branches:
                ppl_branch = _ppl_branch_by_name(data, branch_name)
                if ppl_branch is None:
                    notes.append(
                        f"path {path.name}: branch {branch_name!r} not present in .ppl"
                    )
                    continue
                branch_len = _ppl_branch_length_m(ppl_branch)
                idx = _ppl_var_index_for_branch_name(data, variable, branch_name)
                path_span = path_spans.get(branch_name.lower())
                spans.append(
                    {
                        "branch": branch_name,
                        "inlet_node": path_span.inlet_node if path_span else "",
                        "outlet_node": path_span.outlet_node if path_span else "",
                        "x0_m": offset,
                        "x1_m": offset + branch_len,
                    }
                )
                if idx is None:
                    if variable == HYDRATE_MARGIN_NAME and hydrate_curve is not None:
                        idx_pt = _ppl_var_index_for_branch_name(data, "PT", branch_name)
                        idx_tm = _ppl_var_index_for_branch_name(data, "TM", branch_name)
                        if idx_pt is None or idx_tm is None:
                            notes.append(
                                f"path {path.name}: hydrate margin requires PT and TM on branch {branch_name!r}"
                            )
                            offset += branch_len
                            continue
                        pt_var = data.variables[idx_pt]
                        tm_var = data.variables[idx_tm]
                        pt_block = _ppl_block(data, idx_pt)
                        tm_block = _ppl_block(data, idx_tm)
                        if not 0 <= time_index < min(pt_block.shape[0], tm_block.shape[0]):
                            raise IndexError(
                                f"time_index {time_index} out of range "
                                f"(have {min(pt_block.shape[0], tm_block.shape[0])} snapshots)"
                            )
                        distance = np.asarray(_distance_axis(ppl_branch, tm_var), dtype=float)
                        n_pts = min(distance.size, pt_block.shape[1], tm_block.shape[1])
                        y_segment = np.asarray(tm_block[time_index, :n_pts], dtype=float) - hydrate_curve.temperature_at(
                            np.asarray(pt_block[time_index, :n_pts], dtype=float) / 1e5
                        )
                        unit = "C"
                    else:
                        notes.append(
                            f"path {path.name}: variable {variable!r} missing on branch {branch_name!r}"
                        )
                        offset += branch_len
                        continue
                else:
                    v = data.variables[idx]
                    unit = unit or v.unit
                    block = _ppl_block(data, idx)
                    if not 0 <= time_index < block.shape[0]:
                        raise IndexError(
                            f"time_index {time_index} out of range (have {block.shape[0]} snapshots)"
                        )
                    distance = np.asarray(_distance_axis(ppl_branch, v), dtype=float)
                    n_pts = min(distance.size, block.shape[1])
                    y_segment = np.asarray(block[time_index, :n_pts], dtype=float)
                if n_pts:
                    x_vals.extend((offset + distance[:n_pts]).tolist())
                    y_vals.extend(y_segment[:n_pts].tolist())
                    local_x.extend(distance[:n_pts].tolist())
                    point_branches.extend([branch_name] * n_pts)
                offset += branch_len
            if not x_vals:
                continue
            display_name = _system_label(variable)
            traces.append(
                {
                    "name": display_name,
                    "unit": unit,
                    "variable": variable,
                    "path_index": path_index,
                    "path_name": path.name,
                    "branch_sequence": list(path.branches),
                    "source_names": list(path.source_names),
                    "location": path.name,
                    "branch": path.name,
                    "time_index": time_index,
                    "time_s": t,
                    "x": _to_list(np.asarray(x_vals, dtype=float)),
                    "y": _to_list(np.asarray(y_vals, dtype=float)),
                    "local_distance_m": _to_list(np.asarray(local_x, dtype=float)),
                    "point_branch": point_branches,
                    "spans": spans,
                    "x_label": "distance along path [m]",
                    "y_label": _y_label(display_name, unit),
                    "title": f"{display_name} · {path.name} @ t = {t:.1f} s",
                }
            )
    return {
        "kind": "system-profile",
        "x_label": "distance along path [m]",
        "shared_x": None,
        "time_index": time_index,
        "time_s": t,
        "paths": topology_paths_catalog(paths),
        "traces": traces,
        "notes": sorted(set(notes)),
        "y_ranges": ppl_system_profile_y_ranges(
            data,
            network,
            variable_names,
            hydrate_curve=hydrate_curve,
        ),
    }


def ppl_system_profile_y_ranges(
    data: PplData,
    network: NetworkSpec,
    variable_names: list[str],
    time_indices: list[int] | None = None,
    hydrate_curve: HydrateCurve | None = None,
) -> dict[str, list[float]]:
    """Finite y-ranges for topology-stitched system-profile variables.

    The dashboard uses this to keep profile snapshot axes fixed while the
    snapshot slider moves. Ranges are returned in the source units used by the
    trace payload, keyed by unit string.
    """
    paths = source_to_pressure_paths(network)
    requested = _unique_upper(variable_names)
    if HYDRATE_MARGIN_NAME in requested and hydrate_curve is None:
        requested = [name for name in requested if name != HYDRATE_MARGIN_NAME]
    if time_indices is None:
        time_sel: slice | list[int] = slice(None)
    else:
        n_times = int(data.time_s.size)
        time_sel = sorted({i for i in time_indices if 0 <= i < n_times})
        if not time_sel:
            return {}

    ranges: dict[str, list[float]] = {}
    for path in paths:
        for variable in requested:
            for branch_name in path.branches:
                idx = _ppl_var_index_for_branch_name(data, variable, branch_name)
                if idx is not None:
                    block = _ppl_block(data, idx)
                    _merge_y_range(ranges, data.variables[idx].unit, block[time_sel, :])
                    continue
                if variable != HYDRATE_MARGIN_NAME or hydrate_curve is None:
                    continue
                idx_pt = _ppl_var_index_for_branch_name(data, "PT", branch_name)
                idx_tm = _ppl_var_index_for_branch_name(data, "TM", branch_name)
                if idx_pt is None or idx_tm is None:
                    continue
                pt_block = _ppl_block(data, idx_pt)
                tm_block = _ppl_block(data, idx_tm)
                n_times = min(pt_block.shape[0], tm_block.shape[0])
                if isinstance(time_sel, list):
                    valid_times = [i for i in time_sel if i < n_times]
                    if not valid_times:
                        continue
                    pt_values = pt_block[valid_times, :]
                    tm_values = tm_block[valid_times, :]
                else:
                    pt_values = pt_block[:n_times, :]
                    tm_values = tm_block[:n_times, :]
                n_cols = min(pt_values.shape[1], tm_values.shape[1])
                margin = np.asarray(tm_values[:, :n_cols], dtype=float) - hydrate_curve.temperature_at(
                    np.asarray(pt_values[:, :n_cols], dtype=float) / 1e5
                )
                _merge_y_range(ranges, "C", margin)
    return ranges


def _merge_y_range(ranges: dict[str, list[float]], unit: str, values) -> None:
    arr = np.asarray(values, dtype=float)
    if arr.size == 0:
        return
    finite = arr[np.isfinite(arr)]
    if finite.size == 0:
        return
    lo = float(np.nanmin(finite))
    hi = float(np.nanmax(finite))
    key = unit or ""
    if key in ranges:
        ranges[key][0] = min(ranges[key][0], lo)
        ranges[key][1] = max(ranges[key][1], hi)
    else:
        ranges[key] = [lo, hi]


def _indices_for(full: np.ndarray, sub: np.ndarray) -> np.ndarray:
    """Return indices into ``full`` matching the values in ``sub`` (in order).

    Used to re-slice peer variables after LTTB has chosen a downsampled
    grid on the first variable. Time axes are monotonically increasing
    in OLGA outputs, so ``np.searchsorted`` is exact.
    """
    return np.searchsorted(full, sub)
