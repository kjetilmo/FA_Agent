"""Loaders for ``case.json`` / ``result.json`` and CSV side files.

Every per-study helper script starts by opening the same JSON files
and dict-walking into ``result["trends"][name]["path"]`` to find the
backing CSV. The four functions below collapse that into one-liners
and apply the path-resolution rule consistently: paths in
``result.json`` are stored *workspace-relative* (e.g.
``runs/blowdown-B/.../trend_pt_outlet_t.csv``) so they resolve
correctly when CWD is the workspace root, but the helper scripts
typically live under ``runs/<slug>/`` and pass an absolute case
directory in. This module accepts either, normalising via the case
directory.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pandas as pd


def load_case(case_dir: Path | str) -> dict[str, Any]:
    """Read ``<case_dir>/case.json`` and return the raw dict."""
    from fabot.workspace import case_json_path

    return json.loads(case_json_path(Path(case_dir)).read_text())


def load_result(case_dir: Path | str) -> dict[str, Any]:
    """Read ``<case_dir>/result.json`` and return the raw dict.

    Raises :class:`FileNotFoundError` when the run was interrupted
    before post-processing finished (callers usually treat that as
    "skip this case").
    """
    from fabot.workspace import result_json_path

    return json.loads(result_json_path(Path(case_dir)).read_text())


def _resolve_csv(case_dir: Path, ref: dict[str, Any]) -> Path:
    """Resolve an :class:`fabot.olga.case_runner.ArrayRef` ``path`` to an absolute file.

    ``run_case`` writes ArrayRef paths as workspace-relative strings.
    Resolve them by trying, in order:

    1. the literal path as-is (works when CWD is the workspace root),
    2. the basename inside ``case_dir`` (works from any CWD because
       all CSV side files live alongside ``result.json``).
    """
    raw = Path(ref["path"])
    if raw.is_file():
        return raw
    candidate = Path(case_dir) / raw.name
    if candidate.is_file():
        return candidate
    raise FileNotFoundError(
        f"Could not locate ArrayRef CSV for {ref.get('path')!r} "
        f"(tried {raw} and {candidate})."
    )


def read_trend(
    case_dir: Path | str, name: str, *, result: dict[str, Any] | None = None
) -> pd.DataFrame:
    """Load the trend CSV named ``name`` as a :class:`pandas.DataFrame`.

    ``result`` may be passed in to avoid a second JSON read when the
    caller already has it.
    """
    case_dir = Path(case_dir)
    if result is None:
        result = load_result(case_dir)
    refs = result.get("trends", {})
    if name not in refs:
        raise KeyError(
            f"trend {name!r} not in result.trends; available: {sorted(refs)}"
        )
    return pd.read_csv(_resolve_csv(case_dir, refs[name]))


def read_profile(
    case_dir: Path | str, name: str, *, result: dict[str, Any] | None = None
) -> pd.DataFrame:
    """Load the profile CSV named ``name`` as a :class:`pandas.DataFrame`.

    Steady-mode profile CSVs have columns ``(segment_index, <var>)``;
    transient-mode profile CSVs have ``(time_s, distance_m,
    pipe_index, <var>)`` — the caller should know which based on
    the case mode.
    """
    case_dir = Path(case_dir)
    if result is None:
        result = load_result(case_dir)
    refs = result.get("profiles", {})
    if name not in refs:
        raise KeyError(
            f"profile {name!r} not in result.profiles; available: {sorted(refs)}"
        )
    return pd.read_csv(_resolve_csv(case_dir, refs[name]))


def read_side_csv(case_dir: Path | str, filename: str) -> pd.DataFrame:
    """Read an arbitrary CSV side file under ``case_dir``.

    Used for things that are not ArrayRefs — e.g. the
    ``hydrate_margin_grid.csv`` written by the hydrate
    post-processor.
    """
    return pd.read_csv(Path(case_dir) / filename)


__all__ = [
    "load_case",
    "load_result",
    "read_trend",
    "read_profile",
    "read_side_csv",
]
