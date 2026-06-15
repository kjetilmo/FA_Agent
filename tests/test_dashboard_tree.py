"""Tests for :mod:`fabot.dashboard.tree`."""

from __future__ import annotations

import json
from pathlib import Path

from fabot.dashboard.tree import build_tree
from fabot.olga.case_runner import (
    BoundaryConditions,
    CaseSpec,
    PipeSpec,
    TrendRequest,
    make_single_branch_network,
)
from fabot.olga.stub_adapter import StubAdapter
from fabot.olga.wave_orchestrator import WaveCaseEntry, WaveSpec, run_wave
from fabot.workspace import (
    case_json_path,
    lineage_json_path,
    mint_case_uid,
    open_scope,
    result_json_path,
    update_relevance,
)

DATA = Path(__file__).parent / "data"


def _spec(name: str) -> CaseSpec:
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
    )


def test_build_tree_empty_root(tmp_path: Path) -> None:
    tree = build_tree(tmp_path / "missing")
    assert tree.projects == {}
    assert tree.scopes == {}
    assert tree.waves == {}
    assert tree.cases_by_uid == {}
    assert tree.unanchored == []
    assert tree.children_by_uid == {}


def test_build_tree_indexes_canonical_layout(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    open_scope(runs, project="proj", scope="study", recipe="A")
    wd = runs / "proj" / "study" / "wave-1"
    spec = WaveSpec(
        name="wave-1",
        cases=[
            WaveCaseEntry(name="lo", case=_spec("lo")),
            WaveCaseEntry(name="hi", case=_spec("hi")),
        ],
    )
    result = run_wave(spec, StubAdapter(), wd)
    assert result.status == "ok"

    tree = build_tree(runs)

    # Project / scope / wave nodes built from manifests.
    assert set(tree.projects) == {"proj"}
    assert tree.projects["proj"].scope_keys == ["proj/study"]
    assert set(tree.scopes) == {"proj/study"}
    assert tree.scopes["proj/study"].recipe == "A"
    assert tree.scopes["proj/study"].status == "open"
    assert tree.scopes["proj/study"].relevance.state == "current"
    assert tree.scopes["proj/study"].wave_keys == ["proj/study/wave-1"]
    assert set(tree.waves) == {"proj/study/wave-1"}
    wave = tree.waves["proj/study/wave-1"]
    assert wave.kind == "wave"
    assert wave.project == "proj"
    assert wave.relevance.state == "current"

    # Two UID-tagged cases discovered and indexed.
    assert len(tree.cases_by_uid) == 2
    assert len(wave.case_uids) == 2
    assert wave.legacy_case_dirs == []
    for uid, node in tree.cases_by_uid.items():
        assert node.case_uid == uid
        assert node.project == "proj"
        assert node.scope == "study"
        assert node.wave == "wave-1"
        assert node.status == "ok"
        assert node.has_lineage is True
        assert uid in wave.case_uids
    assert tree.unanchored == []


def test_build_tree_reverse_lineage_map(tmp_path: Path) -> None:
    """A child case with `parent_case_uid` set shows up in
    `children_by_uid` under that parent."""
    runs = tmp_path / "runs"
    open_scope(runs, project="proj", scope="study")
    wave_dir = runs / "proj" / "study" / "w"
    parent_dir = wave_dir / "parent"
    child_dir = wave_dir / "child"
    parent_dir.mkdir(parents=True)
    child_dir.mkdir(parents=True)

    parent_uid = mint_case_uid()
    child_uid = mint_case_uid()

    # Minimal case.json payloads — the tree builder only reads case_uid
    # off the filename + result/lineage, not the spec contents.
    case_json_path(parent_dir, uid=parent_uid).write_text(
        json.dumps({"case_uid": parent_uid, "name": "parent"}), encoding="utf-8"
    )
    case_json_path(child_dir, uid=child_uid).write_text(
        json.dumps({"case_uid": child_uid, "name": "child"}), encoding="utf-8"
    )
    # Result.json so status comes out as "ok".
    for d, uid in ((parent_dir, parent_uid), (child_dir, child_uid)):
        result_json_path(d, uid=uid).write_text(
            json.dumps({"status": "ok"}), encoding="utf-8"
        )
    # Child lineage points at parent.
    lineage_json_path(child_dir, uid=child_uid).write_text(
        json.dumps(
            {
                "schema_version": 3,
                "sequence_id": "seq",
                "sequence_label": "seq",
                "sequence_root": str(wave_dir),
                "case_key": "proj/study/w/child",
                "case_dir": str(child_dir),
                "case_index": 1,
                "start_time_s": 0.0,
                "case_uid": child_uid,
                "parent_case_uid": parent_uid,
                "parent_snapshot_id": "snap-t3600s",
            }
        ),
        encoding="utf-8",
    )

    tree = build_tree(runs)
    assert parent_uid in tree.cases_by_uid
    assert child_uid in tree.cases_by_uid
    assert tree.cases_by_uid[child_uid].parent_case_uid == parent_uid
    assert tree.cases_by_uid[child_uid].parent_snapshot_id == "snap-t3600s"
    assert tree.children_by_uid == {parent_uid: [child_uid]}


def test_build_tree_unanchored_when_no_project_manifest(tmp_path: Path) -> None:
    """A case dir sitting outside the canonical layout (no project.json
    / scope.json above it) lands in :attr:`unanchored`."""
    runs = tmp_path / "runs"
    stray = runs / "loose" / "case-a"
    stray.mkdir(parents=True)
    uid = mint_case_uid()
    case_json_path(stray, uid=uid).write_text(
        json.dumps({"case_uid": uid, "name": "case-a"}), encoding="utf-8"
    )

    tree = build_tree(runs)
    assert tree.projects == {}
    # UID still indexed globally even when unanchored.
    assert uid in tree.cases_by_uid
    assert tree.cases_by_uid[uid].project is None
    assert len(tree.unanchored) == 1
    assert tree.unanchored[0].name == "case-a"


def test_build_tree_legacy_case_without_uid_under_canonical_wave(
    tmp_path: Path,
) -> None:
    """A pre-4A.6 case dir (bare ``case.json``, no UID) under a canonical
    wave shows up in the wave's :attr:`WaveNode.legacy_case_dirs` and
    also in :attr:`WorkspaceTree.unanchored`."""
    runs = tmp_path / "runs"
    open_scope(runs, project="proj", scope="study")
    wave_dir = runs / "proj" / "study" / "wave-legacy"
    case_dir = wave_dir / "old"
    case_dir.mkdir(parents=True)
    (case_dir / "case.json").write_text(
        json.dumps({"name": "old"}), encoding="utf-8"
    )

    tree = build_tree(runs)
    wave_key = "proj/study/wave-legacy"
    assert wave_key in tree.waves
    wave = tree.waves[wave_key]
    assert wave.case_uids == []
    assert wave.legacy_case_dirs == [str(case_dir)]
    assert tree.cases_by_uid == {}
    assert len(tree.unanchored) == 1
    assert tree.unanchored[0].case_uid is None
    assert tree.unanchored[0].project == "proj"


def test_build_tree_attaches_explicit_relevance(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    open_scope(runs, project="proj", scope="study")
    update_relevance(
        runs,
        "proj/study",
        state="reference",
        tags=["basis"],
        reason="validated reference scope",
    )
    update_relevance(
        runs,
        "proj/study/wave-a",
        state="superseded",
        reason="wave-b accepted",
        superseded_by=["proj/study/wave-b"],
    )

    tree = build_tree(runs)

    assert tree.scopes["proj/study"].relevance.state == "reference"
    assert tree.scopes["proj/study"].relevance.tags == ("basis",)
    assert tree.waves["proj/study/wave-a"].relevance.hidden_by_default is True
    assert tree.waves["proj/study/wave-a"].relevance.superseded_by == (
        "proj/study/wave-b",
    )


def test_build_tree_status_reflects_result_payload(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    open_scope(runs, project="proj", scope="study")
    wave_dir = runs / "proj" / "study" / "w"
    queued_dir = wave_dir / "queued"
    failed_dir = wave_dir / "failed"
    queued_dir.mkdir(parents=True)
    failed_dir.mkdir(parents=True)
    uid_q = mint_case_uid()
    uid_f = mint_case_uid()
    case_json_path(queued_dir, uid=uid_q).write_text(
        json.dumps({"case_uid": uid_q, "name": "queued"}), encoding="utf-8"
    )
    case_json_path(failed_dir, uid=uid_f).write_text(
        json.dumps({"case_uid": uid_f, "name": "failed"}), encoding="utf-8"
    )
    result_json_path(failed_dir, uid=uid_f).write_text(
        json.dumps({"status": "failed", "error": "boom"}), encoding="utf-8"
    )

    tree = build_tree(runs)
    assert tree.cases_by_uid[uid_q].status == "queued"
    assert tree.cases_by_uid[uid_f].status == "failed"


def test_build_tree_ignores_cache_dirs(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    open_scope(runs, project="proj", scope="study")
    cache_dir = runs / "proj" / "study" / "__pycache__"
    cache_dir.mkdir(parents=True)

    tree = build_tree(runs)

    assert "proj/study/__pycache__" not in tree.waves
    assert "__pycache__" not in tree.scopes["proj/study"].wave_keys
