"""Tests for dashboard report/document viewing."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from fabot.dashboard.app import create_app
from fabot.workspace import open_scope, update_relevance

_PNG_1X1 = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000a49444154789c6360000002000150a0f53a0000000049454e44ae426082"
)


@pytest.fixture()
def report_runs(tmp_path: Path) -> Path:
    runs = tmp_path / "runs"
    open_scope(
        runs,
        project="proj",
        scope="arrival",
        recipe="A",
        goal="arrival pressure feasibility",
        description="Synthetic report project",
    )
    open_scope(
        runs,
        project="proj",
        scope="draft-scope",
        recipe="F",
        goal="draft design plan",
    )

    project = runs / "proj"
    (project / "plots").mkdir()
    (project / "plots" / "topology.png").write_bytes(_PNG_1X1)
    (project / "README.md").write_text(
        "# Project README\n\nSee [lessons](lessons-learned.md).\n",
        encoding="utf-8",
    )
    (project / "lessons-learned.md").write_text(
        "# Lessons Learned\n\n- Reuse the dashboard report viewer.\n",
        encoding="utf-8",
    )
    (project / "report.md").write_text(
        "# Project Report\n\n"
        "[Lessons](lessons-learned.md)\n\n"
        "| Scope | Headline |\n"
        "|---|---|\n"
        "| [arrival](arrival/report.md) | pass |\n\n"
        "![Topology](plots/topology.png)\n",
        encoding="utf-8",
    )

    scope = project / "arrival"
    (scope / "plots").mkdir()
    (scope / "plots" / "case-arrival.png").write_bytes(_PNG_1X1)
    (scope / "report.md").write_text(
        "# Arrival Report\n\n"
        "[Program](../report.md)\n\n"
        "| Case | Arrival P [bar] |\n"
        "|---|---|\n"
        "| `case-a` | 92.1 |\n\n"
        "![Case plot](plots/case-arrival.png)\n",
        encoding="utf-8",
    )
    wave = scope / "wave-1"
    (wave / "plots").mkdir(parents=True)
    (wave / "plots" / "wave.png").write_bytes(_PNG_1X1)
    (wave / "arrival-wave-digest.md").write_text(
        "# Arrival Wave Digest\n\n"
        "See the [scope report](../report.md).\n\n"
        "![Wave plot](plots/wave.png)\n",
        encoding="utf-8",
    )
    (wave / "arrival-wave-summary.md").write_text(
        "# Arrival Wave Summary\n\nAll cases passed.\n",
        encoding="utf-8",
    )
    (wave / "arrival-wave-summary.csv").write_text(
        "case,rate_kg_s,t_out_C,water_cut_pct\n"
        "base,5,55.2,0\n"
        "high-rate,10,61.4,0\n"
        "wet-base,5,53.1,80\n",
        encoding="utf-8",
    )

    draft = project / "draft-scope"
    (draft / "plan.md").write_text("# Draft Scope Plan\n\nNo report yet.\n", encoding="utf-8")
    return runs


def test_reports_index_lists_project_scope_and_missing_report(report_runs: Path) -> None:
    client = TestClient(create_app(runs_root=report_runs))

    resp = client.get("/reports")

    assert resp.status_code == 200
    body = resp.text
    assert "proj" in body
    assert "Synthetic report project" in body
    assert "arrival" in body
    assert "draft-scope" in body
    assert "report not published" in body
    assert '/reports/proj/docs/arrival/report.md' in body
    assert '/reports/proj/docs/arrival/wave-1/arrival-wave-digest.md' in body
    assert '/reports/proj/docs/arrival/wave-1/arrival-wave-summary.md' in body
    assert "Arrival Wave Digest" in body
    assert '/reports/proj/docs/draft-scope/plan.md' in body


def test_project_report_renders_markdown_tables_and_rewrites_links(report_runs: Path) -> None:
    client = TestClient(create_app(runs_root=report_runs))

    resp = client.get("/reports/proj")

    assert resp.status_code == 200
    body = resp.text
    assert "Project Report" in body
    assert "<table" in body
    assert 'href="/reports/proj/docs/lessons-learned.md"' in body
    assert 'href="/reports/proj/docs/arrival/report.md"' in body
    assert 'href="/reports/proj/docs/arrival/wave-1/arrival-wave-digest.md"' in body
    assert 'src="/reports/proj/artifacts/plots/topology.png"' in body


def test_scope_report_rewrites_parent_and_scope_image_links(report_runs: Path) -> None:
    client = TestClient(create_app(runs_root=report_runs))

    resp = client.get("/reports/proj/docs/arrival/report.md")

    assert resp.status_code == 200
    body = resp.text
    assert "Arrival Report" in body
    assert 'href="/reports/proj"' in body
    assert 'src="/reports/proj/artifacts/arrival/plots/case-arrival.png"' in body


def test_nested_wave_report_renders_and_rewrites_links(report_runs: Path) -> None:
    client = TestClient(create_app(runs_root=report_runs))

    resp = client.get("/reports/proj/docs/arrival/wave-1/arrival-wave-digest.md")

    assert resp.status_code == 200
    body = resp.text
    assert "Arrival Wave Digest" in body
    assert 'href="/reports/proj/docs/arrival/report.md"' in body
    assert 'src="/reports/proj/artifacts/arrival/wave-1/plots/wave.png"' in body


def test_nested_wave_report_exposes_adjacent_plot_assets(report_runs: Path) -> None:
    client = TestClient(create_app(runs_root=report_runs))

    resp = client.get("/reports/proj/docs/arrival/wave-1/arrival-wave-digest.md")

    assert resp.status_code == 200
    body = resp.text
    assert "https://cdn.plot.ly/plotly-2.35.2.min.js" in body
    assert 'data-plot-url="/reports/proj/plot-data/arrival/wave-1/arrival-wave-summary.csv"' in body
    assert 'src="/reports/proj/artifacts/arrival/wave-1/plots/wave.png"' in body


def test_reports_index_hides_superseded_wave_docs_by_default(report_runs: Path) -> None:
    update_relevance(
        report_runs,
        "proj/arrival/wave-1",
        state="superseded",
        reason="wave-2 accepted",
        superseded_by=["proj/arrival/wave-2"],
    )
    client = TestClient(create_app(runs_root=report_runs))

    default = client.get("/reports")
    assert default.status_code == 200
    assert "Arrival Wave Digest" not in default.text
    assert "Arrival Wave Summary" not in default.text
    assert "stale/archive report item" in default.text

    archive = client.get("/reports?show_stale=1")
    assert archive.status_code == 200
    assert "Arrival Wave Digest" in archive.text
    assert "Arrival Wave Summary" in archive.text

    direct = client.get("/reports/proj/docs/arrival/wave-1/arrival-wave-digest.md")
    assert direct.status_code == 200
    assert "Arrival Wave Digest" in direct.text
    assert "wave superseded" in direct.text
    assert "wave-2 accepted" in direct.text
    assert "proj/arrival/wave-2" in direct.text


def test_reports_index_hides_archived_scope_by_default(report_runs: Path) -> None:
    update_relevance(
        report_runs,
        "proj/draft-scope",
        state="archived",
        reason="planning scratchpad replaced by arrival scope",
    )
    client = TestClient(create_app(runs_root=report_runs))

    default = client.get("/reports")
    assert default.status_code == 200
    assert "draft-scope" not in default.text
    assert "stale/archive report item" in default.text

    archive = client.get("/reports?show_stale=1")
    assert archive.status_code == 200
    assert "draft-scope" in archive.text
    assert "archived" in archive.text

    direct = client.get("/reports/proj/docs/draft-scope/plan.md")
    assert direct.status_code == 200
    assert "Draft Scope Plan" in direct.text
    assert "scope archived" in direct.text
    assert "planning scratchpad replaced by arrival scope" in direct.text


def test_report_plot_data_serves_csv_for_plotly(report_runs: Path) -> None:
    client = TestClient(create_app(runs_root=report_runs))

    resp = client.get("/reports/proj/plot-data/arrival/wave-1/arrival-wave-summary.csv")

    assert resp.status_code == 200
    payload = resp.json()
    assert payload["title"] == "Arrival Wave Summary"
    assert payload["row_count"] == 3
    assert {column["name"] for column in payload["columns"]} == {
        "case",
        "rate_kg_s",
        "t_out_C",
        "water_cut_pct",
    }
    numeric = {column["name"]: column["numeric"] for column in payload["columns"]}
    assert numeric["case"] is False
    assert numeric["rate_kg_s"] is True
    assert payload["rows"][0]["rate_kg_s"] == 5.0


def test_report_plot_data_rejects_non_csv_and_traversal(report_runs: Path) -> None:
    client = TestClient(create_app(runs_root=report_runs))

    non_csv = client.get("/reports/proj/plot-data/arrival/wave-1/arrival-wave-digest.md")
    assert non_csv.status_code == 400

    bad = client.get("/reports/proj/plot-data/..%2f..%2fpyproject.toml")
    assert bad.status_code in {400, 404}


def test_report_artifact_serves_images_and_rejects_traversal(report_runs: Path) -> None:
    client = TestClient(create_app(runs_root=report_runs))

    image = client.get("/reports/proj/artifacts/plots/topology.png")
    assert image.status_code == 200
    assert image.headers["content-type"].startswith("image/png")
    assert image.content.startswith(b"\x89PNG")

    bad = client.get("/reports/proj/artifacts/..%2f..%2fpyproject.toml")
    assert bad.status_code in {400, 404}


def test_tree_and_case_surfaces_include_report_links(report_runs: Path) -> None:
    from fabot.olga.case_runner import (
        BoundaryConditions,
        CaseSpec,
        PipeSpec,
        TrendRequest,
        make_single_branch_network,
    )
    from fabot.olga.stub_adapter import StubAdapter
    from fabot.olga.wave_orchestrator import WaveCaseEntry, WaveSpec, run_wave

    data = Path(__file__).parent / "data"

    spec = CaseSpec(
        name="case-a",
        network=make_single_branch_network(
            (PipeSpec(length_m=100.0, inner_diameter_m=0.2),),
            BoundaryConditions(
                inlet_mass_flow_kg_s=5.0,
                inlet_temperature_C=60.0,
                outlet_pressure_pa=5.0e6,
            ),
        ),
        fluid_path=data / "mini.tab",
        trends=(TrendRequest(name="p", variable="PT", location="outlet"),),
    )
    run_wave(
        WaveSpec(name="wave-1", cases=[WaveCaseEntry(name="case-a", case=spec)]),
        StubAdapter(),
        report_runs / "proj" / "arrival" / "wave-1",
    )

    client = TestClient(create_app(runs_root=report_runs))
    index = client.get("/")
    assert index.status_code == 200
    assert 'href="/reports/proj"' in index.text
    assert 'href="/reports/proj/docs/arrival/report.md"' in index.text

    case = client.get("/cases/proj/arrival/wave-1/case-a")
    assert case.status_code == 200
    assert "open scope report" in case.text
    assert 'href="/reports/proj/docs/arrival/report.md"' in case.text

    report = client.get("/reports/proj/docs/arrival/report.md")
    assert report.status_code == 200
    assert 'href="/cases/proj/arrival/wave-1/case-a/explorer"' in report.text