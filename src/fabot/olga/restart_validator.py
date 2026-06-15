"""Cross-project restart validator (Phase 4A.8).

When a case is launched with :attr:`fabot.olga.case_runner.CaseSpec.restart_from`
pointing at a parent ``.rsw`` file, the parent and child *should* live
under the same project. Restarting across projects mixes simulation
states from unrelated basis files (different fluid, different topology,
different physics envelope) and is almost always a misconfiguration
rather than intent.

This module enforces that rule at runner entry: if both the child's
workdir and the parent's case dir resolve to canonical layouts and the
projects differ, raise :class:`CrossProjectRestartError`. When either
side fails to resolve to a canonical layout (scratch runs, ad-hoc
tmp_path tests, pre-4A.6 legacy cases), the validator stays silent —
nothing to compare against.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fabot.olga.case_runner import CaseSpec
from fabot.workspace import find_lineage_json, find_result_json, try_resolve_layout


class CrossProjectRestartError(RuntimeError):
    """A case attempts to restart from a parent in a different project."""


class RestartStateError(RuntimeError):
    """A restart-producing case has inconsistent on-disk sidecars."""


def _payload_from_result_sidecar(case_dir: Path) -> dict[str, Any]:
    result_path = find_result_json(case_dir)
    if result_path is None:
        raise RestartStateError(
            f"no result.json in {case_dir}; cannot verify restart state"
        )
    try:
        payload = json.loads(result_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        raise RestartStateError(
            f"cannot read restart source result sidecar {result_path}: {exc}"
        ) from exc
    if not isinstance(payload, dict):
        raise RestartStateError(f"result sidecar {result_path} is not a JSON object")
    return payload


def _resolve_recorded_path(case_dir: Path, raw: object) -> Path:
    if not isinstance(raw, str) or not raw.strip():
        raise RestartStateError(
            f"source case has no usable restart_file (.rsw); got {raw!r}"
        )
    p = Path(raw)
    candidates = [p] if p.is_absolute() else [case_dir / p, p]
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    raise RestartStateError(
        f"source case restart_file does not exist on disk: {raw!r}"
    )


def verify_restart_state(
    case_dir: Path | str,
    *,
    result_payload: dict[str, Any] | None = None,
    expected_case_name: str | None = None,
) -> Path:
    """Verify that a finished case can safely seed a downstream restart.

    The verifier checks the result sidecar, the physical ``.rsw`` file,
    the expected OLGA output name (``<case-name>.rsw``), and the optional
    lineage sidecar. It returns the resolved restart path on success.
    """
    case_dir = Path(case_dir).resolve()
    payload = result_payload or _payload_from_result_sidecar(case_dir)

    status = payload.get("status")
    if status != "ok":
        raise RestartStateError(
            f"source case status is {status!r}; only ok cases can seed restarts"
        )

    case_name = expected_case_name or payload.get("name")
    if not isinstance(case_name, str) or not case_name:
        raise RestartStateError("source result has no case name")

    rsw_path = _resolve_recorded_path(case_dir, payload.get("restart_file"))
    if rsw_path.parent != case_dir:
        raise RestartStateError(
            f"restart_file {rsw_path} is outside source case dir {case_dir}"
        )
    expected_rsw = case_dir / f"{case_name}.rsw"
    if expected_rsw.is_file() and rsw_path != expected_rsw.resolve():
        raise RestartStateError(
            f"result.restart_file points at {rsw_path.name!r}, but the "
            f"case-produced restart file is {expected_rsw.name!r}. This "
            "usually means a copied parent .rsw was recorded instead of "
            "the child run's output."
        )
    if rsw_path.parent == case_dir and rsw_path.name != expected_rsw.name:
        raise RestartStateError(
            f"restart_file {rsw_path.name!r} does not match expected "
            f"case output {expected_rsw.name!r}"
        )

    lineage_path = find_lineage_json(case_dir)
    if lineage_path is not None:
        try:
            lineage = json.loads(lineage_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            raise RestartStateError(
                f"cannot read restart source lineage sidecar {lineage_path}: {exc}"
            ) from exc
        if isinstance(lineage, dict):
            lineage_rsw = lineage.get("restart_file")
            if lineage_rsw:
                lineage_path_resolved = _resolve_recorded_path(case_dir, lineage_rsw)
                if lineage_path_resolved != rsw_path:
                    raise RestartStateError(
                        "lineage.restart_file does not match "
                        f"result.restart_file ({lineage_path_resolved} != {rsw_path})"
                    )
            result_uid = payload.get("case_uid")
            lineage_uid = lineage.get("case_uid")
            if result_uid and lineage_uid and result_uid != lineage_uid:
                raise RestartStateError(
                    f"lineage.case_uid {lineage_uid!r} does not match "
                    f"result.case_uid {result_uid!r}"
                )

    return rsw_path


def validate_restart_parent_project(
    spec: CaseSpec, workdir: Path | str
) -> None:
    """Refuse cross-project restarts.

    No-op when:

    - ``spec.restart_from`` is unset (no restart to validate).
    - The child workdir does not sit in a canonical layout.
    - The parent ``.rsw`` does not sit inside a canonical case dir.
    - Both sides resolve and the projects match.

    Raises :class:`CrossProjectRestartError` only when both sides resolve
    cleanly and the project segments differ.
    """
    if spec.restart_from is None:
        return

    child_layout = try_resolve_layout(Path(workdir))
    if child_layout is None:
        return

    parent_case_dir = Path(spec.restart_from).parent
    parent_layout = try_resolve_layout(parent_case_dir)
    if parent_layout is None:
        return

    if child_layout.project != parent_layout.project:
        raise CrossProjectRestartError(
            f"restart_from points at a case in project "
            f"{parent_layout.project!r} ({parent_layout.case_key}) but "
            f"the child case is being launched in project "
            f"{child_layout.project!r} ({child_layout.case_key}). "
            f"Cross-project restart is refused — restart-state continuity "
            f"requires the same project basis."
        )


__all__ = [
    "CrossProjectRestartError",
    "RestartStateError",
    "validate_restart_parent_project",
    "verify_restart_state",
]
