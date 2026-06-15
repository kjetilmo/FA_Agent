"""Filename helpers for per-case sidecar JSON files.

Each case dir under ``runs/<project>/<scope>/<wave>/<case>/`` stores
three sidecars: the input ``CaseSpec`` (``case.json``), the runner
output ``CaseResult`` (``result.json``), and the lineage record
(``lineage.json``). Starting with Phase 4A.6 these are written with
the owning case's stable UID embedded in the filename:

    case.<uid>.json
    result.<uid>.json
    lineage.<uid>.json

The UID makes filenames globally unique across the workspace, which
lets downstream tools (the dashboard tree builder, restart-edge
validator, exporters) identify the owning case without re-reading
file contents. Writers always emit the UID-tagged form via
:func:`case_json_path` / :func:`result_json_path` /
:func:`lineage_json_path` with an explicit ``uid``. Readers call the
same helpers without a UID; they glob the UID-tagged form and fall
back to the legacy bare name (``case.json``) for pre-4A.6 runs that
the user hasn't wiped yet.

There is at most one UID-tagged sidecar of each kind per case dir. If
stale ``result.<uid>.json`` or ``lineage.<uid>.json`` files are left
behind by a retry, readers use the current case sidecar's UID as a
tiebreaker; otherwise ambiguous multiples raise
:class:`AmbiguousCaseFilesError` so corrupted layouts surface loudly
rather than silently picking one.
"""

from __future__ import annotations

import json
from pathlib import Path

from fabot.workspace.uid import is_valid_uid


__all__ = [
    "AmbiguousCaseFilesError",
    "case_json_path",
    "result_json_path",
    "lineage_json_path",
    "find_case_json",
    "find_result_json",
    "find_lineage_json",
    "is_legacy_case_dir",
]


class AmbiguousCaseFilesError(RuntimeError):
    """Multiple UID-tagged sidecars of the same kind exist in one case dir."""


def _uid_from_filename(path: Path, *, stem: str) -> str | None:
    parts = path.name.split(".")
    if len(parts) != 3 or parts[0] != stem or parts[2] != "json":
        return None
    uid = parts[1]
    return uid if is_valid_uid(uid) else None


def _uid_from_payload(path: Path) -> str | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    uid = payload.get("case_uid") if isinstance(payload, dict) else None
    return uid if isinstance(uid, str) and is_valid_uid(uid) else None


def _current_case_uid(case_dir: Path) -> str | None:
    case_matches = sorted(case_dir.glob("case.*.json"))
    if len(case_matches) == 1:
        uid = _uid_from_filename(case_matches[0], stem="case")
        if uid is not None:
            return uid
    if len(case_matches) > 1:
        return None
    legacy_case = case_dir / "case.json"
    if legacy_case.is_file():
        return _uid_from_payload(legacy_case)
    return None


def _match_current_case_uid(
    case_dir: Path, *, stem: str, matches: list[Path]
) -> Path | None:
    if stem == "case":
        return None
    uid = _current_case_uid(case_dir)
    if uid is None:
        return None
    current = [p for p in matches if p.name == f"{stem}.{uid}.json"]
    if len(current) == 1:
        return current[0]
    return None


def _resolve(case_dir: Path, *, stem: str, uid: str | None) -> Path:
    """Return the canonical path for a sidecar.

    When ``uid`` is given, returns the UID-tagged path unconditionally
    (suitable for writing). When ``uid`` is ``None`` (read mode), prefers
    an existing UID-tagged file in the directory; if none is found,
    falls back to the legacy bare-name path so pre-4A.6 case dirs
    remain readable.
    """
    if uid is not None:
        return case_dir / f"{stem}.{uid}.json"
    matches = sorted(case_dir.glob(f"{stem}.*.json"))
    if len(matches) > 1:
        current = _match_current_case_uid(case_dir, stem=stem, matches=matches)
        if current is not None:
            return current
        raise AmbiguousCaseFilesError(
            f"multiple {stem}.*.json sidecars in {case_dir}: "
            f"{[m.name for m in matches]}"
        )
    if matches:
        return matches[0]
    return case_dir / f"{stem}.json"


def case_json_path(case_dir: Path, *, uid: str | None = None) -> Path:
    """Path to the ``case.json`` sidecar (read or write)."""
    return _resolve(Path(case_dir), stem="case", uid=uid)


def result_json_path(case_dir: Path, *, uid: str | None = None) -> Path:
    """Path to the ``result.json`` sidecar (read or write)."""
    return _resolve(Path(case_dir), stem="result", uid=uid)


def lineage_json_path(case_dir: Path, *, uid: str | None = None) -> Path:
    """Path to the ``lineage.json`` sidecar (read or write)."""
    return _resolve(Path(case_dir), stem="lineage", uid=uid)


def find_case_json(case_dir: Path) -> Path | None:
    """Return the existing ``case.json`` sidecar, or ``None``.

    Convenience wrapper around :func:`case_json_path` that returns
    ``None`` instead of a non-existent path. Use this in code paths
    that must distinguish "no case dir yet" from "case dir exists".
    """
    p = case_json_path(Path(case_dir))
    return p if p.is_file() else None


def find_result_json(case_dir: Path) -> Path | None:
    p = result_json_path(Path(case_dir))
    return p if p.is_file() else None


def find_lineage_json(case_dir: Path) -> Path | None:
    p = lineage_json_path(Path(case_dir))
    return p if p.is_file() else None


def is_legacy_case_dir(case_dir: Path) -> bool:
    """Return ``True`` if ``case_dir`` is a pre-Phase-4A.6 case dir.

    A *legacy* case dir contains a bare ``case.json`` and no
    UID-tagged ``case.<uid>.json`` sibling. Such cases predate the
    UID-tagged sidecar convention and are bucketed as *Unanchored* in
    the workspace tree: their identity cannot be cross-referenced
    through the UID index because no UID was ever minted. The library
    deliberately does **not** synthesise a UID and rewrite the file —
    that would forge identity for a case the runner never tagged.
    """
    case_dir = Path(case_dir)
    if not (case_dir / "case.json").is_file():
        return False
    return not any(case_dir.glob("case.*.json"))
