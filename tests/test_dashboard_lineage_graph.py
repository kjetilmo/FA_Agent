"""Tests for project-level dashboard lineage graphs."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from fastapi.testclient import TestClient

from fabot.dashboard import lineage_graph
from fabot.dashboard.app import create_app
from fabot.dashboard.runs_index import clear_runs_cache, scan_runs
from tests.conftest import DATA, single_branch_network_dict


def _write_case(
    runs: Path,
    rel: str,
    *,
    start_s: float,
    end_s: float,
    restart_parent: str | None = None,
) -> str:
    workdir = runs.joinpath(*rel.split("/"))
    workdir.mkdir(parents=True)
    fake_tab = runs / "fake.tab"
    fake_tab.write_text('PVTTABLE LABEL="Fake"\n', encoding="utf-8")
    name = workdir.name
    case_data = {
        "name": name,
        "network": single_branch_network_dict(
            [{"length_m": 100.0, "inner_diameter_m": 0.2}],
            {
                "inlet_mass_flow_kg_s": 5.0,
                "inlet_temperature_C": 60.0,
                "outlet_pressure_pa": 5_000_000.0,
            },
        ),
        "fluid_path": str(fake_tab),
        "trends": [{"name": "p", "variable": "PT", "location": "outlet"}],
    }
    restart_file = str((workdir / f"{name}.rsw").resolve())
    result = {
        "name": name,
        "status": "ok",
        "workdir": str(workdir),
        "duration_s": 1.0,
        "mode": "steady" if "steady" in rel else "transient",
        "start_time_s": start_s,
        "end_time_s_absolute": end_s,
        "restart_file": restart_file,
        "restart_parent": restart_parent,
        "kpis": {},
    }
    (workdir / "case.json").write_text(json.dumps(case_data), encoding="utf-8")
    (workdir / "result.json").write_text(json.dumps(result), encoding="utf-8")
    (workdir / f"{name}.rsw").write_text("restart", encoding="utf-8")
    shutil.copy(DATA / "mini.tpl", workdir / f"{name}.tpl")
    return restart_file


def _lineage_runs(tmp_path: Path) -> Path:
    runs = tmp_path / "runs"
    base_rsw = _write_case(runs, "alpha/steady/base", start_s=0.0, end_s=100.0)
    cooldown_rsw = _write_case(
        runs,
        "alpha/cooldown/cd-1",
        start_s=100.0,
        end_s=200.0,
        restart_parent=base_rsw,
    )
    _write_case(
        runs,
        "alpha/startup/fast",
        start_s=200.0,
        end_s=300.0,
        restart_parent=cooldown_rsw,
    )
    _write_case(
        runs,
        "alpha/startup/slow",
        start_s=200.0,
        end_s=360.0,
        restart_parent=cooldown_rsw,
    )
    _write_case(runs, "beta/steady/base", start_s=0.0, end_s=10.0)
    return runs


def _graph(tmp_path: Path, seed: str = "alpha/startup/fast") -> dict:
    runs = _lineage_runs(tmp_path)
    clear_runs_cache()
    entries = scan_runs(runs, now=10_000.0)
    return lineage_graph.build_project_graph(
        entries=entries,
        runs_root=runs,
        project="alpha",
        seed_case_key=seed,
    )


def test_build_project_graph_infers_branching_restart_edges(tmp_path: Path) -> None:
    graph = _graph(tmp_path)
    node_keys = {node["key"] for node in graph["nodes"]}
    assert node_keys == {
        "alpha/steady/base",
        "alpha/cooldown/cd-1",
        "alpha/startup/fast",
        "alpha/startup/slow",
    }
    assert graph["roots"] == ["alpha/steady/base"]

    edges = {(edge["parent"], edge["child"]): edge for edge in graph["edges"]}
    assert ("alpha/steady/base", "alpha/cooldown/cd-1") in edges
    assert ("alpha/cooldown/cd-1", "alpha/startup/fast") in edges
    assert ("alpha/cooldown/cd-1", "alpha/startup/slow") in edges
    assert all(edge["continuity"] == "ok" for edge in edges.values())

    assert graph["default_selection"]["refs"] == [
        "alpha/steady/base",
        "alpha/cooldown/cd-1",
        "alpha/startup/fast",
    ]
    assert graph["default_selection"]["branch_points"] == [
        {
            "key": "alpha/cooldown/cd-1",
            "children": ["alpha/startup/fast", "alpha/startup/slow"],
        }
    ]
    assert "some lineage edges were inferred from result.json restart paths" in graph["notes"]


def test_branch_selection_returns_rooted_lanes(tmp_path: Path) -> None:
    graph = _graph(tmp_path)
    selection = lineage_graph.selection_from_graph(
        graph,
        mode="branches",
        selected_case_keys=["alpha/startup/fast", "alpha/startup/slow"],
    )
    assert selection["mode"] == "branches"
    assert selection["refs"] == [
        "alpha/steady/base",
        "alpha/cooldown/cd-1",
        "alpha/startup/fast",
        "alpha/startup/slow",
    ]
    assert [lane["refs"] for lane in selection["lanes"]] == [
        ["alpha/steady/base", "alpha/cooldown/cd-1", "alpha/startup/fast"],
        ["alpha/steady/base", "alpha/cooldown/cd-1", "alpha/startup/slow"],
    ]


def test_project_graph_api_and_case_deep_link(tmp_path: Path) -> None:
    """After the P5 sweep, project-level explorer routes are gone.
    The per-case explorer graph endpoint stays (it still consumes
    ``lineage_graph.build_project_graph``)."""
    runs = _lineage_runs(tmp_path)
    clear_runs_cache()
    client = TestClient(create_app(runs_root=runs))

    response = client.get("/cases/alpha/startup/fast/explorer/graph")
    assert response.status_code == 200
    assert response.json()["seed_case_key"] == "alpha/startup/fast"
