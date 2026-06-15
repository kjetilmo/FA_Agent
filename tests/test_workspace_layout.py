"""Phase 1 workspace-layout tests: manifests, validator, scope lifecycle."""

from __future__ import annotations

from pathlib import Path

import pytest

from fabot.workspace import (
    LayoutError,
    ProjectManifest,
    RelevanceRecord,
    ScopeManifest,
    ScopeStateError,
    WorkspaceLayout,
    audit_relevance,
    close_scope,
    default_relevance,
    is_hidden_state,
    open_scope,
    read_project_manifest,
    read_relevance,
    read_scope_manifest,
    relevance_path_for_key,
    scope_status,
    split_relevance_key,
    update_relevance,
    write_project_manifest,
    write_relevance,
    write_scope_manifest,
)
from fabot.workspace.layout import validate_segment


# ---------------------------------------------------------------------------
# Segment validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("good", ["alpha", "alpha-beta", "v2", "Tyrving",
                                  "stage1_seek-steady", "wave-c.v2"])
def test_validate_segment_accepts_safe_names(good: str) -> None:
    assert validate_segment(good, kind="x") == good


@pytest.mark.parametrize("bad", ["", ".", "..", "has space", "a/b",
                                 "-leading-hyphen", ".dotfile", "back\\slash"])
def test_validate_segment_rejects_unsafe_names(bad: str) -> None:
    with pytest.raises(LayoutError):
        validate_segment(bad, kind="x")


# ---------------------------------------------------------------------------
# WorkspaceLayout.for_case_dir — strict 4-level matcher
# ---------------------------------------------------------------------------


def test_for_case_dir_accepts_canonical_path(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    case = runs / "proj" / "scope" / "wave" / "case"
    case.mkdir(parents=True)
    layout = WorkspaceLayout.for_case_dir(case, runs_root=runs)
    assert (layout.project, layout.scope, layout.wave, layout.case) == (
        "proj", "scope", "wave", "case"
    )
    assert layout.case_key == "proj/scope/wave/case"
    assert layout.scope_dir == runs / "proj" / "scope"
    assert layout.is_scratch is False


def test_for_case_dir_rejects_shallow_path(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    case = runs / "proj" / "scope" / "case"   # 3 levels
    case.mkdir(parents=True)
    with pytest.raises(LayoutError, match="depth 3"):
        WorkspaceLayout.for_case_dir(case, runs_root=runs)


def test_for_case_dir_rejects_deep_path(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    case = runs / "proj" / "scope" / "wave" / "sub" / "case"   # 5 levels
    case.mkdir(parents=True)
    with pytest.raises(LayoutError, match="depth 5"):
        WorkspaceLayout.for_case_dir(case, runs_root=runs)


def test_for_case_dir_rejects_path_outside_runs_root(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    runs.mkdir()
    other = tmp_path / "elsewhere" / "p" / "s" / "w" / "c"
    other.mkdir(parents=True)
    with pytest.raises(LayoutError, match="not under runs_root"):
        WorkspaceLayout.for_case_dir(other, runs_root=runs)


def test_for_case_dir_rejects_unsafe_segment(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    case = runs / "proj" / "sc ope" / "wave" / "case"   # space in scope
    case.mkdir(parents=True)
    with pytest.raises(LayoutError, match="invalid scope"):
        WorkspaceLayout.for_case_dir(case, runs_root=runs)


def test_for_new_case_round_trips(tmp_path: Path) -> None:
    layout = WorkspaceLayout.for_new_case(
        runs_root=tmp_path / "runs",
        project="p", scope="s", wave="w", case="c",
    )
    layout.case_dir.mkdir(parents=True)
    again = WorkspaceLayout.for_case_dir(layout.case_dir, runs_root=tmp_path / "runs")
    assert again == layout


def test_for_case_dir_recognises_scratch(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    case = runs / "_scratch" / "abc123" / "smoke" / "case"
    case.mkdir(parents=True)
    layout = WorkspaceLayout.for_case_dir(case, runs_root=runs)
    assert layout.is_scratch is True


# ---------------------------------------------------------------------------
# Manifest round-trips
# ---------------------------------------------------------------------------


def test_project_manifest_round_trip(tmp_path: Path) -> None:
    manifest = ProjectManifest(name="proj", description="hello")
    write_project_manifest(tmp_path, manifest)
    again = read_project_manifest(tmp_path)
    assert again.name == "proj"
    assert again.description == "hello"
    assert again.schema_version == 1


def test_project_manifest_rejects_unknown_field() -> None:
    import pydantic

    with pytest.raises(pydantic.ValidationError):
        ProjectManifest(name="p", bogus="x")  # type: ignore[call-arg]


def test_scope_manifest_round_trip(tmp_path: Path) -> None:
    manifest = ScopeManifest(
        project="p", name="s", recipe="A",
        fence_root=str(tmp_path),
    )
    write_scope_manifest(tmp_path, manifest)
    again = read_scope_manifest(tmp_path)
    assert again.project == "p"
    assert again.name == "s"
    assert again.status == "open"
    assert again.closed_at is None


# ---------------------------------------------------------------------------
# Relevance sidecars
# ---------------------------------------------------------------------------


def test_relevance_key_parser_accepts_scope_and_wave_keys() -> None:
    assert split_relevance_key("proj/study") == ("scope", "proj", "study", None)
    assert split_relevance_key("proj/study/wave-1") == (
        "wave", "proj", "study", "wave-1"
    )


def test_relevance_key_parser_rejects_invalid_shape() -> None:
    with pytest.raises(ValueError, match="relevance key"):
        split_relevance_key("proj")
    with pytest.raises(LayoutError):
        split_relevance_key("proj/study/bad wave")


def test_missing_relevance_defaults_to_current(tmp_path: Path) -> None:
    record = read_relevance(tmp_path / "runs", "proj/study")
    assert record == default_relevance("proj/study")
    assert record.level == "scope"
    assert record.state == "current"
    assert record.hidden_by_default is False


def test_relevance_round_trip_and_atomic_write(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    record = RelevanceRecord(
        level="wave",
        key="proj/study/wave-a",
        state="superseded",
        tags=("pilot", "pilot", ""),
        reason="wave-b is the accepted bracket",
        superseded_by=("proj/study/wave-b",),
        updated_by="test",
    )
    target = write_relevance(runs, record)
    assert target == relevance_path_for_key(runs, "proj/study/wave-a")
    assert list(target.parent.glob("*.tmp")) == []

    again = read_relevance(runs, "proj/study/wave-a")
    assert again.state == "superseded"
    assert again.tags == ("pilot",)
    assert again.hidden_by_default is True
    assert is_hidden_state(again.state)


def test_update_relevance_preserves_unspecified_fields(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    first = update_relevance(
        runs,
        "proj/study",
        state="reference",
        tags=["basis"],
        reason="baseline for comparisons",
    )
    second = update_relevance(runs, "proj/study", state="archived")
    assert second.tags == first.tags
    assert second.reason == first.reason
    assert second.state == "archived"


def test_relevance_audit_flags_hidden_items_without_context(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    update_relevance(runs, "proj/study", state="superseded")

    audit = audit_relevance(runs, "proj")

    assert audit.status == "warn"
    assert audit.n_records == 1
    assert audit.n_hidden == 1
    codes = {issue.code for issue in audit.issues}
    assert "hidden-without-reason" in codes
    assert "superseded-without-target" in codes


# ---------------------------------------------------------------------------
# Scope lifecycle
# ---------------------------------------------------------------------------


def test_open_scope_creates_project_and_scope_manifests(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    manifest = open_scope(runs, project="p", scope="s", recipe="A",
                          goal="arrival pressure feasibility")
    assert (runs / "p" / "project.json").is_file()
    assert (runs / "p" / "s" / "scope.json").is_file()
    assert manifest.status == "open"
    assert manifest.recipe == "A"


def test_open_scope_is_idempotent_when_already_open(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    first = open_scope(runs, project="p", scope="s")
    second = open_scope(runs, project="p", scope="s")
    assert first == second


def test_open_scope_refuses_to_reopen_closed(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    open_scope(runs, project="p", scope="s")
    close_scope(runs, project="p", scope="s")
    with pytest.raises(ScopeStateError, match="closed"):
        open_scope(runs, project="p", scope="s")


def test_open_scope_reopens_with_explicit_flag(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    open_scope(runs, project="p", scope="s")
    close_scope(runs, project="p", scope="s")
    re = open_scope(runs, project="p", scope="s", reopen=True)
    assert re.status == "open"
    assert re.closed_at is None


def test_close_scope_writes_summary(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    open_scope(runs, project="p", scope="s")
    closed = close_scope(runs, project="p", scope="s",
                         summary="all good")
    assert closed.status == "closed"
    assert closed.summary == "all good"
    assert closed.closed_at is not None


def test_close_scope_refuses_unknown_scope(tmp_path: Path) -> None:
    with pytest.raises(ScopeStateError, match="no scope.json"):
        close_scope(tmp_path / "runs", project="p", scope="s")


def test_scope_status_returns_none_for_unknown(tmp_path: Path) -> None:
    assert scope_status(tmp_path / "runs", project="p", scope="s") is None


def test_scope_status_returns_manifest_when_open(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    open_scope(runs, project="p", scope="s", goal="test")
    status = scope_status(runs, project="p", scope="s")
    assert status is not None
    assert status.goal == "test"


# ---------------------------------------------------------------------------
# CaseLineage v2 — new fields are optional but round-trip
# ---------------------------------------------------------------------------


def test_case_lineage_v2_accepts_scope_and_wave_keys() -> None:
    from fabot.olga.lineage import CaseLineage

    row = CaseLineage(
        sequence_id="seq-x",
        sequence_label="x",
        sequence_root="/tmp",
        case_key="c",
        case_dir="/tmp/c",
        case_index=0,
        start_time_s=0.0,
        scope_key="p/s",
        wave_key="p/s/w",
    )
    assert row.schema_version == 4
    assert row.scope_key == "p/s"
    assert row.wave_key == "p/s/w"


def test_case_lineage_v2_round_trip_via_json() -> None:
    from fabot.olga.lineage import CaseLineage

    row = CaseLineage(
        sequence_id="seq-x", sequence_label="x", sequence_root="/tmp",
        case_key="c", case_dir="/tmp/c", case_index=0,
        start_time_s=0.0, scope_key="p/s", wave_key="p/s/w",
    )
    again = CaseLineage.model_validate_json(row.model_dump_json())
    assert again == row


# ---------------------------------------------------------------------------
# CaseLineage v3 — UID lineage edges
# ---------------------------------------------------------------------------


def test_case_lineage_v3_uid_fields_default_none() -> None:
    from fabot.olga.lineage import CaseLineage

    row = CaseLineage(
        sequence_id="seq-x", sequence_label="x", sequence_root="/tmp",
        case_key="c", case_dir="/tmp/c", case_index=0,
        start_time_s=0.0, scope_key="p/s", wave_key="p/s/w",
    )
    assert row.case_uid is None
    assert row.parent_case_uid is None
    assert row.parent_snapshot_id is None


def test_case_lineage_v3_accepts_uid_edges() -> None:
    from fabot.olga.lineage import CaseLineage

    row = CaseLineage(
        sequence_id="seq-x", sequence_label="x", sequence_root="/tmp",
        case_key="child", case_dir="/tmp/child", case_index=1,
        start_time_s=3600.0, end_time_s_absolute=7200.0,
        scope_key="p/s", wave_key="p/s/w",
        case_uid="ABCDEFGHJKMN",
        parent_case_uid="PQRSTVWXYZ23",
        parent_snapshot_id="snap-t3600s",
    )
    again = CaseLineage.model_validate_json(row.model_dump_json())
    assert again == row
    assert again.case_uid == "ABCDEFGHJKMN"
    assert again.parent_case_uid == "PQRSTVWXYZ23"
    assert again.parent_snapshot_id == "snap-t3600s"


def test_case_lineage_v3_uid_parent_requires_snapshot_id() -> None:
    import pytest

    from fabot.olga.lineage import CaseLineage

    with pytest.raises(ValueError, match="parent_case_uid.*parent_snapshot_id"):
        CaseLineage(
            sequence_id="seq-x", sequence_label="x", sequence_root="/tmp",
            case_key="c", case_dir="/tmp/c", case_index=1,
            start_time_s=0.0, scope_key="p/s",
            wave_key="p/s/w", parent_case_uid="PQRSTVWXYZ23",
        )
    with pytest.raises(ValueError, match="parent_case_uid.*parent_snapshot_id"):
        CaseLineage(
            sequence_id="seq-x", sequence_label="x", sequence_root="/tmp",
            case_key="c", case_dir="/tmp/c", case_index=1,
            start_time_s=0.0, scope_key="p/s",
            wave_key="p/s/w", parent_snapshot_id="snap-t3600s",
        )


def test_case_lineage_v3_mirrors_case_uid_from_result(tmp_path: Path) -> None:
    """``lineage_from_result`` should pull case_uid off the result automatically."""
    from types import SimpleNamespace

    from fabot.domain import Branch, EndpointRef, MultiBranchNetwork, Node, PipeSegment, Connection
    from fabot.olga.lineage import lineage_from_result

    net = MultiBranchNetwork(
        name="n",
        branches=(Branch(name="t", pipes=(PipeSegment(name="p1", length_m=100.0,
            inner_diameter_m=0.2, wall_thickness_m=0.012, roughness_m=4.6e-5,
            inclination_deg=0.0, u_value_W_m2K=5.0, ambient_temperature_C=4.0),)),),
        nodes=(Node(name="i", kind="closed"),
               Node(name="o", kind="pressure", pressure_pa=5e6,
                    temperature_C=20.0, gas_mass_fraction=1.0)),
        connections=(
            Connection(node="i", endpoints=(EndpointRef(branch="t", terminal="inlet"),)),
            Connection(node="o", endpoints=(EndpointRef(branch="t", terminal="outlet"),)),
        ),
        sources=(),
    )
    result = SimpleNamespace(
        case_uid="ABCDEFGHJKMN",
        restart_file=None,
        start_time_s=0.0,
        end_time_s_absolute=600.0,
        status="ok",
    )
    case_dir = tmp_path / "c"
    case_dir.mkdir()
    row = lineage_from_result(
        sequence_id="seq", sequence_label="s", sequence_root=tmp_path,
        case_key="c", case_dir=case_dir, case_index=0, case_name="c",
        result=result, network=net,
        scope_key="p/s", wave_key="p/s/w",
    )
    assert row.case_uid == "ABCDEFGHJKMN"


# ---------------------------------------------------------------------------
# WaveManifest v2 — new project/scope fields round-trip
# ---------------------------------------------------------------------------


def test_wave_manifest_v2_carries_project_scope(tmp_path: Path) -> None:
    from fabot.olga.wave_runner import (
        PlannedCase, read_manifest, write_manifest,
    )

    cases = [PlannedCase(name="c1", case_dir=str(tmp_path / "c1"))]
    write_manifest(
        tmp_path, name="w", kind="wave", cases=cases,
        project="p", scope="s",
    )
    m = read_manifest(tmp_path)
    assert m.project == "p"
    assert m.scope == "s"
    assert m.schema_version == 2
    assert m.kind == "wave"


def test_wave_manifest_legacy_compat_no_project_scope(tmp_path: Path) -> None:
    """Existing callers (chain/profile) that don't pass project/scope
    still produce a valid manifest with the new fields set to None."""
    from fabot.olga.wave_runner import (
        PlannedCase, read_manifest, write_manifest,
    )

    cases = [PlannedCase(name="c1", case_dir=str(tmp_path / "c1"))]
    write_manifest(tmp_path, name="w", kind="chain", cases=cases)
    m = read_manifest(tmp_path)
    assert m.project is None
    assert m.scope is None
