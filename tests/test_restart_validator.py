"""Tests for :mod:`fabot.olga.restart_validator`."""

from __future__ import annotations

from pathlib import Path

import pytest

from fabot.olga.case_runner import (
    BoundaryConditions,
    CaseSpec,
    PipeSpec,
    TrendRequest,
    TransientSpec,
    TransientStep,
    make_single_branch_network,
    run_case,
)
from fabot.olga.restart_validator import (
    CrossProjectRestartError,
    RestartStateError,
    validate_restart_parent_project,
    verify_restart_state,
)
from fabot.olga.stub_adapter import StubAdapter
from fabot.workspace import open_scope

DATA = Path(__file__).parent / "data"


def _transient_spec(name: str, *, restart_from: Path | None) -> CaseSpec:
    return CaseSpec(
        name=name,
        network=make_single_branch_network(
            (PipeSpec(length_m=500.0, inner_diameter_m=0.2),),
            BoundaryConditions(
                inlet_mass_flow_kg_s=5.0,
                inlet_temperature_C=60.0,
                inlet_gas_mass_fraction=0.2,
                outlet_pressure_pa=5.0e6,
            ),
        ),
        fluid_path=DATA / "mini.tab",
        trends=(
            TrendRequest(name="p_in", variable="PT", location="inlet"),
            TrendRequest(name="p_out", variable="PT", location="outlet"),
        ),
        end_time_s=60.0,
        transient=TransientSpec(
            schedule=(TransientStep(time_s=0.0, inlet_mass_flow_kg_s=5.0),)
        ),
        restart_from=restart_from,
        start_time_s=0.0 if restart_from is None else 3600.0,
    )


def _make_canonical_case_dir(
    tmp_path: Path, *, project: str, scope: str, wave: str, case: str
) -> Path:
    runs = tmp_path / "runs"
    open_scope(runs, project=project, scope=scope)
    case_dir = runs / project / scope / wave / case
    case_dir.mkdir(parents=True)
    return case_dir


def test_validator_noop_when_no_restart(tmp_path: Path) -> None:
    spec = _transient_spec("a", restart_from=None)
    # No exception even when workdir is uncanonical.
    validate_restart_parent_project(spec, tmp_path / "anywhere")


def test_validator_noop_when_child_outside_canonical_layout(
    tmp_path: Path,
) -> None:
    parent_case_dir = _make_canonical_case_dir(
        tmp_path, project="proj-a", scope="s", wave="w", case="parent"
    )
    rsw = parent_case_dir / "parent.rsw"
    rsw.write_bytes(b"")
    spec = _transient_spec("child", restart_from=rsw)
    # Child workdir is just tmp_path — no canonical layout → silent.
    validate_restart_parent_project(spec, tmp_path / "ad-hoc")


def test_validator_noop_when_parent_outside_canonical_layout(
    tmp_path: Path,
) -> None:
    child_dir = _make_canonical_case_dir(
        tmp_path, project="proj-a", scope="s", wave="w", case="child"
    )
    rsw = tmp_path / "stray" / "thing.rsw"
    rsw.parent.mkdir(parents=True)
    rsw.write_bytes(b"")
    spec = _transient_spec("child", restart_from=rsw)
    validate_restart_parent_project(spec, child_dir)


def test_validator_accepts_same_project_restart(tmp_path: Path) -> None:
    parent_dir = _make_canonical_case_dir(
        tmp_path, project="proj-a", scope="s", wave="w1", case="parent"
    )
    rsw = parent_dir / "parent.rsw"
    rsw.write_bytes(b"")
    # Child is in same project, different scope+wave — allowed.
    child_dir = _make_canonical_case_dir(
        tmp_path, project="proj-a", scope="s2", wave="w2", case="child"
    )
    spec = _transient_spec("child", restart_from=rsw)
    validate_restart_parent_project(spec, child_dir)


def test_validator_refuses_cross_project_restart(tmp_path: Path) -> None:
    parent_dir = _make_canonical_case_dir(
        tmp_path, project="proj-a", scope="s", wave="w", case="parent"
    )
    rsw = parent_dir / "parent.rsw"
    rsw.write_bytes(b"")
    child_dir = _make_canonical_case_dir(
        tmp_path, project="proj-b", scope="s", wave="w", case="child"
    )
    spec = _transient_spec("child", restart_from=rsw)
    with pytest.raises(CrossProjectRestartError) as exc:
        validate_restart_parent_project(spec, child_dir)
    assert "proj-a" in str(exc.value)
    assert "proj-b" in str(exc.value)


def test_run_case_refuses_cross_project_restart(tmp_path: Path) -> None:
    """End-to-end: ``run_case`` itself refuses before the adapter runs."""
    parent_dir = _make_canonical_case_dir(
        tmp_path, project="proj-a", scope="s", wave="w", case="parent"
    )
    rsw = parent_dir / "parent.rsw"
    rsw.write_bytes(b"")
    child_dir = _make_canonical_case_dir(
        tmp_path, project="proj-b", scope="s", wave="w", case="child"
    )
    spec = _transient_spec("child", restart_from=rsw)
    with pytest.raises(CrossProjectRestartError):
        run_case(spec, StubAdapter(), child_dir)


def test_verify_restart_state_requires_result_sidecar(tmp_path: Path) -> None:
    case_dir = tmp_path / "case"
    case_dir.mkdir()
    with pytest.raises(RestartStateError, match="no result.json"):
        verify_restart_state(case_dir)


def test_verify_restart_state_rejects_copied_parent_rsw(
    tmp_path: Path,
) -> None:
    case_dir = tmp_path / "case"
    case_dir.mkdir()
    (case_dir / "parent.rsw").write_bytes(b"parent")
    (case_dir / "child.rsw").write_bytes(b"child")
    (case_dir / "result.json").write_text(
        '{"name":"child","status":"ok","restart_file":"parent.rsw"}',
        encoding="utf-8",
    )

    with pytest.raises(RestartStateError, match="case-produced restart file"):
        verify_restart_state(case_dir)


def test_verify_restart_state_rejects_lineage_mismatch(
    tmp_path: Path,
) -> None:
    case_dir = tmp_path / "case"
    case_dir.mkdir()
    (case_dir / "child.rsw").write_bytes(b"child")
    (case_dir / "other.rsw").write_bytes(b"other")
    (case_dir / "result.json").write_text(
        '{"name":"child","status":"ok","case_uid":"A",'
        '"restart_file":"child.rsw"}',
        encoding="utf-8",
    )
    (case_dir / "lineage.json").write_text(
        '{"case_uid":"A","restart_file":"other.rsw"}',
        encoding="utf-8",
    )

    with pytest.raises(RestartStateError, match="lineage.restart_file"):
        verify_restart_state(case_dir)
