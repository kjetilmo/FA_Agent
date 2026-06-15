"""Tests for the dashboard results explorer (.tpl / .ppl plotting)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from fabot.dashboard import explorer
from fabot.olga.lineage import (
    CaseLineage,
    SequenceManifest,
    write_case_lineage,
    write_sequence_manifest,
)
from fabot.olga.network_builder import NetworkSpec
from fabot.tools.hydrate_evaluator import DEFAULT_NO_MEG_CURVE
from fabot.workspace import update_relevance
from tests.conftest import single_branch_network_dict

DATA = Path(__file__).parent / "data"


def _manifold_network_dict() -> dict:
    pipe_a = {"length_m": 2000.0, "inner_diameter_m": 0.2}
    pipe_b = {"length_m": 1500.0, "inner_diameter_m": 0.2}
    pipe_trunk = {"length_m": 3000.0, "inner_diameter_m": 0.3}
    return {
        "branches": [
            {"name": "A", "pipes": [pipe_a]},
            {"name": "B", "pipes": [pipe_b]},
            {"name": "trunk", "pipes": [pipe_trunk]},
        ],
        "nodes": [
            {"name": "A_in", "kind": "closed"},
            {"name": "B_in", "kind": "closed"},
            {"name": "manifold", "kind": "junction"},
            {"name": "host", "kind": "pressure", "pressure_pa": 8e6, "temperature_C": 25.0},
        ],
        "connections": [
            {"node": "A_in", "endpoints": [{"branch": "A", "terminal": "inlet"}]},
            {"node": "B_in", "endpoints": [{"branch": "B", "terminal": "inlet"}]},
            {"node": "manifold", "endpoints": [
                {"branch": "A", "terminal": "outlet"},
                {"branch": "B", "terminal": "outlet"},
                {"branch": "trunk", "terminal": "inlet"},
            ]},
            {"node": "host", "endpoints": [{"branch": "trunk", "terminal": "outlet"}]},
        ],
        "sources": [
            {
                "kind": "massflow", "name": "wellA", "location": "BRANCH-A:PIPE-1",
                "mass_flow_kg_s": 8.0, "temperature_C": 70.0,
            },
            {
                "kind": "massflow", "name": "wellB", "location": "BRANCH-B:PIPE-1",
                "mass_flow_kg_s": 6.0, "temperature_C": 65.0,
            },
        ],
    }


def _write_manifold_ppl(path: Path) -> None:
    path.write_text(
        """'OLGA 2025.1.2'
'PROJECT'
'fabot'
'TITLE'
'ManifoldPpl'
'AUTHOR'
'fabot'
'DATE'
'2026-05-15'
BRANCH
'A'
2
0.0 1000.0 2000.0
0.0 0.0 0.0
BRANCH
'B'
2
0.0 750.0 1500.0
0.0 0.0 0.0
BRANCH
'trunk'
3
0.0 1000.0 2000.0 3000.0
0.0 0.0 0.0 0.0
CATALOG
6
PT 'SECTION:' 'BRANCH:' 'A' '(PA)' 'Pressure'
TM 'SECTION:' 'BRANCH:' 'A' '(C)' 'Fluid temperature'
PT 'SECTION:' 'BRANCH:' 'B' '(PA)' 'Pressure'
TM 'SECTION:' 'BRANCH:' 'B' '(C)' 'Fluid temperature'
PT 'SECTION:' 'BRANCH:' 'trunk' '(PA)' 'Pressure'
TM 'SECTION:' 'BRANCH:' 'trunk' '(C)' 'Fluid temperature'
TIME SERIES  ' (S) '
0.0
1.0e7 9.5e6
60.0 58.0
1.1e7 1.05e7
55.0 54.0
9.0e6 8.0e6 7.0e6
57.0 50.0 45.0
""",
        encoding="utf-8",
    )


@pytest.fixture()
def explorer_runs(tmp_path: Path) -> Path:
    """A runs/ tree with a single case carrying both .tpl and .ppl outputs."""
    runs = tmp_path / "runs"
    case_dir = runs / "alpha" / "case-ok"
    case_dir.mkdir(parents=True)
    fake_tab = tmp_path / "fake.tab"
    fake_tab.write_text('PVTTABLE LABEL="Fake"\n')
    case_data = {
        "name": "case-ok",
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
    (case_dir / "case.json").write_text(json.dumps(case_data))
    (case_dir / "result.json").write_text(
        json.dumps({"name": "case-ok", "status": "ok", "workdir": str(case_dir),
                    "duration_s": 1.0, "mode": "steady", "kpis": {}})
    )
    # Drop sample .tpl + .ppl from the test data dir.
    shutil.copy(DATA / "mini.tpl", case_dir / "case-ok.tpl")
    shutil.copy(DATA / "multibranch.ppl", case_dir / "case-ok.ppl")
    return runs


def _write_plottable_case(case_dir: Path, case_name: str, fluid_path: Path) -> None:
    case_dir.mkdir(parents=True)
    case_data = {
        "name": case_name,
        "network": single_branch_network_dict(
            [{"length_m": 100.0, "inner_diameter_m": 0.2}],
            {
                "inlet_mass_flow_kg_s": 5.0,
                "inlet_temperature_C": 60.0,
                "outlet_pressure_pa": 5_000_000.0,
            },
        ),
        "fluid_path": str(fluid_path),
        "trends": [{"name": "p", "variable": "PT", "location": "outlet"}],
    }
    (case_dir / "case.json").write_text(json.dumps(case_data))
    (case_dir / "result.json").write_text(
        json.dumps(
            {
                "name": case_name,
                "status": "ok",
                "workdir": str(case_dir),
                "duration_s": 1.0,
                "mode": "steady",
                "kpis": {},
            }
        )
    )
    shutil.copy(DATA / "mini.tpl", case_dir / f"{case_name}.tpl")
    shutil.copy(DATA / "multibranch.ppl", case_dir / f"{case_name}.ppl")


# ---------------------------------------------------------------------------
# Helper-level tests
# ---------------------------------------------------------------------------


def test_find_output_files_picks_largest_when_duplicates(tmp_path: Path) -> None:
    workdir = tmp_path / "wd"
    workdir.mkdir()
    older = workdir / "old.tpl"
    older.write_text("x" * 10)
    newer = workdir / "new.tpl"
    shutil.copy(DATA / "mini.tpl", newer)
    out = explorer.find_output_files(workdir)
    assert out["tpl"].name == "new.tpl"


def test_find_output_files_skips_zero_byte(tmp_path: Path) -> None:
    workdir = tmp_path / "wd"
    workdir.mkdir()
    (workdir / "stub.tpl").write_text("")
    assert "tpl" not in explorer.find_output_files(workdir)


def test_tpl_catalog_and_series() -> None:
    data = explorer.load_tpl(DATA / "mini.tpl")
    cat = explorer.tpl_catalog(data)
    assert cat["kind"] == "tpl"
    assert cat["n_times"] == 3
    assert len(cat["variables"]) == 2
    assert cat["variables"][0]["name"] == "PT"
    assert "PT" in cat["variables"][0]["label"]

    series = explorer.tpl_series(data, 0)
    assert series["kind"] == "trace"
    assert series["x"] == [0.0, 10.0, 20.0]
    assert series["y"] == [1.0e7, 1.1e7, 1.2e7]
    assert series["name"] == "PT"


def test_ppl_catalog_carries_distance_and_branches() -> None:
    data = explorer.load_ppl(DATA / "multibranch.ppl")
    cat = explorer.ppl_catalog(data)
    assert cat["kind"] == "ppl"
    assert {b["name"] for b in cat["branches"]} == {"A", "B"}
    pt_a = next(v for v in cat["variables"] if v["name"] == "PT" and v["branch"] == "A")
    assert pt_a["n_points"] == 2
    # Phase 1.3: variables reference the branch + location_kind instead of
    # carrying a duplicated copy of the distance array.
    assert pt_a["location_kind"] == "section"
    assert pt_a["branch_index"] is not None
    branch = cat["branches"][pt_a["branch_index"]]
    assert branch["name"] == "A"
    assert len(branch["section_centre_m"]) == pt_a["n_points"]
    assert "distance_m" not in pt_a


def test_ppl_profile_and_trace() -> None:
    data = explorer.load_ppl(DATA / "multibranch.ppl")
    cat = explorer.ppl_catalog(data)
    pt_a_idx = next(v["index"] for v in cat["variables"] if v["name"] == "PT" and v["branch"] == "A")

    prof = explorer.ppl_profile(data, pt_a_idx, time_index=0)
    assert prof["kind"] == "profile"
    assert prof["x_label"] == "distance [m]"
    assert prof["y"] == [1.0e7, 9.5e6]

    trace = explorer.ppl_trace(data, pt_a_idx, point_index=0)
    assert trace["kind"] == "trace"
    assert trace["x_label"] == "time [s]"
    assert len(trace["y"]) == cat["n_times"]


def test_explorer_index_errors_are_clean() -> None:
    data = explorer.load_tpl(DATA / "mini.tpl")
    with pytest.raises(IndexError):
        explorer.tpl_series(data, 99)
    ppl = explorer.load_ppl(DATA / "multibranch.ppl")
    with pytest.raises(IndexError):
        explorer.ppl_profile(ppl, 0, time_index=999)
    with pytest.raises(IndexError):
        explorer.ppl_trace(ppl, 0, point_index=999)


# ---------------------------------------------------------------------------
# HTTP-level tests
# ---------------------------------------------------------------------------


def test_explorer_page_renders(explorer_runs: Path) -> None:
    from fastapi.testclient import TestClient

    from fabot.dashboard.app import create_app

    client = TestClient(create_app(runs_root=explorer_runs))
    resp = client.get("/cases/alpha/case-ok/explorer")
    assert resp.status_code == 200
    body = resp.text
    assert "Output inspector" in body
    assert "case-ok.tpl" in body
    assert "case-ok.ppl" in body
    assert "plotly" in body.lower()
    assert 'id="case-color-block"' in body
    assert 'id="reset-case-colors"' in body
    assert "manualTraceColors" in body
    assert "traceColorKey(record)" in body
    assert "convertSegments(payload.segments" in body
    assert "Lineage tree" not in body
    assert "system profile (topology)" not in body


def test_results_index_shows_scope_data_and_thumbnail(explorer_runs: Path) -> None:
    from fastapi.testclient import TestClient

    from fabot.dashboard.app import create_app

    client = TestClient(create_app(runs_root=explorer_runs))
    resp = client.get("/results")

    assert resp.status_code == 200
    body = resp.text
    assert "Available Data" in body
    assert "case-ok" in body
    assert "trends" in body
    assert "profiles" in body
    assert "system profiles" in body
    assert "/cases/alpha/case-ok/topology.svg" in body
    assert "/cases/alpha/case-ok/network.svg" not in body
    assert "/projects/alpha/explorer?seed=alpha%2Fcase-ok" in body
    assert "<th>queued</th>" not in body
    assert "<th>running</th>" not in body
    assert "<th>failed</th>" not in body

    svg = client.get("/cases/alpha/case-ok/topology.svg")
    assert svg.status_code == 200
    assert svg.headers["content-type"].startswith("image/svg+xml")
    assert "Topology map" in svg.text
    assert "distance along flowpath" not in svg.text


def test_results_index_hides_superseded_wave_by_default(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from fabot.dashboard.app import create_app

    runs = tmp_path / "runs"
    fake_tab = tmp_path / "fake.tab"
    fake_tab.write_text('PVTTABLE LABEL="Fake"\n')
    _write_plottable_case(runs / "alpha" / "arrival" / "wave-current" / "case-current", "case-current", fake_tab)
    _write_plottable_case(runs / "alpha" / "arrival" / "wave-old" / "case-old", "case-old", fake_tab)
    update_relevance(
        runs,
        "alpha/arrival/wave-old",
        state="superseded",
        reason="wave-current accepted",
        superseded_by=["alpha/arrival/wave-current"],
    )
    client = TestClient(create_app(runs_root=runs))

    default = client.get("/results")
    assert default.status_code == 200
    assert "case-current" in default.text
    assert "case-old" not in default.text
    assert "1 stale/archive result case hidden" in default.text

    archive = client.get("/results?show_stale=1")
    assert archive.status_code == 200
    assert "Hide stale/archive" in archive.text
    assert "2 .tpl" in archive.text
    assert "2 .ppl" in archive.text

    hidden_seed = client.get("/projects/alpha/explorer?seed=alpha%2Farrival%2Fwave-old%2Fcase-old")
    assert hidden_seed.status_code == 400

    explicit_archive_seed = client.get(
        "/projects/alpha/explorer?seed=alpha%2Farrival%2Fwave-old%2Fcase-old&show_stale=1"
    )
    assert explicit_archive_seed.status_code == 200
    assert 'var seedKey = "alpha/arrival/wave-old/case-old"' in explicit_archive_seed.text


def test_project_explorer_seed_route_renders(explorer_runs: Path) -> None:
    from fastapi.testclient import TestClient

    from fabot.dashboard.app import create_app

    client = TestClient(create_app(runs_root=explorer_runs))
    resp = client.get("/projects/alpha/explorer?seed=alpha%2Fcase-ok")

    assert resp.status_code == 200
    body = resp.text
    assert "Results explorer" in body
    assert "profiles along timeline" not in body
    assert "point traces" in body
    assert "system profiles" in body
    assert 'id="y-scale-static" checked' in body
    assert 'id="case-color-list"' in body
    assert "assignTraceColors(results)" in body
    assert "generatedTraceColor(index)" in body
    assert "activeColorTraces.length + \" trace(s)\"" in body
    assert 'var explorerScope = "project"' in body
    assert 'var graphBase = "/cases/alpha/case-ok/explorer"' in body


def test_project_explorer_without_seed_selects_plottable_case(explorer_runs: Path) -> None:
    from fastapi.testclient import TestClient

    from fabot.dashboard.app import create_app

    client = TestClient(create_app(runs_root=explorer_runs))
    resp = client.get("/projects/alpha/explorer")

    assert resp.status_code == 200
    assert "Results explorer" in resp.text
    assert 'var seedKey = "alpha/case-ok"' in resp.text


def test_project_explorer_missing_project_returns_404(explorer_runs: Path) -> None:
    from fastapi.testclient import TestClient

    from fabot.dashboard.app import create_app

    client = TestClient(create_app(runs_root=explorer_runs))
    resp = client.get("/projects/missing/explorer")

    assert resp.status_code == 404


def test_explorer_catalog_endpoint(explorer_runs: Path) -> None:
    from fastapi.testclient import TestClient

    from fabot.dashboard.app import create_app

    client = TestClient(create_app(runs_root=explorer_runs))
    tpl = client.get("/cases/alpha/case-ok/explorer/catalog?file=tpl")
    assert tpl.status_code == 200
    cat = tpl.json()
    assert cat["kind"] == "tpl"
    assert any(v["name"] == "PT" for v in cat["variables"])

    ppl = client.get("/cases/alpha/case-ok/explorer/catalog?file=ppl")
    assert ppl.status_code == 200
    cat = ppl.json()
    assert cat["kind"] == "ppl"
    assert cat["branches"]


def test_explorer_data_endpoint_tpl(explorer_runs: Path) -> None:
    from fastapi.testclient import TestClient

    from fabot.dashboard.app import create_app

    client = TestClient(create_app(runs_root=explorer_runs))
    resp = client.get("/cases/alpha/case-ok/explorer/data?file=tpl&var=0")
    assert resp.status_code == 200
    d = resp.json()
    assert d["kind"] == "trace"
    assert d["x"] == [0.0, 10.0, 20.0]


def test_explorer_data_endpoint_ppl_profile_and_trace(explorer_runs: Path) -> None:
    from fastapi.testclient import TestClient

    from fabot.dashboard.app import create_app

    client = TestClient(create_app(runs_root=explorer_runs))
    prof = client.get("/cases/alpha/case-ok/explorer/data?file=ppl&var=0&kind=profile&time=0")
    assert prof.status_code == 200
    assert prof.json()["kind"] == "profile"

    trace = client.get("/cases/alpha/case-ok/explorer/data?file=ppl&var=0&kind=trace&point=0")
    assert trace.status_code == 200
    assert trace.json()["kind"] == "trace"


def test_explorer_rejects_bad_inputs(explorer_runs: Path) -> None:
    from fastapi.testclient import TestClient

    from fabot.dashboard.app import create_app

    client = TestClient(create_app(runs_root=explorer_runs))
    # Bad file kind
    r = client.get("/cases/alpha/case-ok/explorer/catalog?file=zzz")
    assert r.status_code == 400
    # Missing variable index
    r = client.get("/cases/alpha/case-ok/explorer/data?file=tpl&var=999")
    assert r.status_code == 404
    # Bad kind on ppl
    r = client.get("/cases/alpha/case-ok/explorer/data?file=ppl&var=0&kind=zzz")
    assert r.status_code == 400


def test_explorer_handles_missing_outputs(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from fabot.dashboard.app import create_app

    runs = tmp_path / "runs"
    case_dir = runs / "demo" / "empty"
    case_dir.mkdir(parents=True)
    fake_tab = tmp_path / "f.tab"
    fake_tab.write_text("PVTTABLE\n")
    case_data = {
        "name": "empty",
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
    (case_dir / "case.json").write_text(json.dumps(case_data))

    client = TestClient(create_app(runs_root=runs))
    page = client.get("/cases/demo/empty/explorer")
    assert page.status_code == 200
    assert "No" in page.text and ".tpl" in page.text
    cat = client.get("/cases/demo/empty/explorer/catalog?file=tpl")
    assert cat.status_code == 404


# ---------------------------------------------------------------------------
# Phase 1.2 — vectorised _to_list
# ---------------------------------------------------------------------------


def test_to_list_passes_finite_values_through() -> None:
    import numpy as np

    out = explorer._to_list(np.array([1.0, 2.0, 3.0]))
    assert out == [1.0, 2.0, 3.0]


def test_to_list_replaces_non_finite_with_none() -> None:
    import numpy as np

    out = explorer._to_list(np.array([1.0, float("nan"), float("inf"), -0.5]))
    assert out == [1.0, None, None, -0.5]


# ---------------------------------------------------------------------------
# Phase 2.1 — server-side decimation (LTTB / stride)
# ---------------------------------------------------------------------------


def test_decimate_noop_when_below_max_points() -> None:
    import numpy as np

    x = np.linspace(0, 1, 100)
    y = np.sin(x)
    x_d, y_d, n_total, n_returned = explorer._decimate(x, y, max_points=500, agg="lttb")
    assert n_total == 100 and n_returned == 100
    assert x_d is x  # no copy

    x_d, y_d, n_total, n_returned = explorer._decimate(x, y, max_points=0, agg="lttb")
    assert n_returned == n_total

    x_d, y_d, n_total, n_returned = explorer._decimate(x, y, max_points=10, agg="none")
    assert n_returned == n_total


def test_decimate_lttb_keeps_endpoints_and_peaks() -> None:
    import numpy as np

    n = 5000
    x = np.linspace(0, 10.0, n)
    y = np.sin(x * 4.0)
    # Inject a sharp spike that LTTB should preserve.
    y[1234] = 1e3
    x_d, y_d, n_total, n_returned = explorer._decimate(x, y, max_points=200, agg="lttb")
    assert n_total == n
    assert n_returned <= 200
    assert n_returned >= 100
    # Endpoints survive.
    assert x_d[0] == x[0]
    assert x_d[-1] == x[-1]
    # The peak survives (within one LTTB bucket).
    assert float(y_d.max()) >= 1e3 - 1e-6


def test_decimate_stride_includes_last_sample() -> None:
    import numpy as np

    n = 1000
    x = np.linspace(0, 1, n)
    y = x.copy()
    x_d, y_d, n_total, n_returned = explorer._decimate(x, y, max_points=100, agg="stride")
    assert n_total == n
    assert x_d[0] == x[0]
    assert x_d[-1] == x[-1]
    assert n_returned <= 101


def test_tpl_series_decimates_when_requested() -> None:
    data = explorer.load_tpl(DATA / "mini.tpl")
    # mini.tpl only has 3 points; decimation is a no-op.
    series = explorer.tpl_series(data, 0, max_points=2, agg="lttb")
    # 3 points <= floor(...) ⇒ either kept whole or LTTB hits its n_out<3 fast path.
    assert series["n_total"] == 3
    assert series["n_returned"] == 3
    assert series["decimated"] is False


# ---------------------------------------------------------------------------
# Phase 2.2 — batched ?vars= endpoint
# ---------------------------------------------------------------------------


def test_tpl_series_batched_shares_x() -> None:
    data = explorer.load_tpl(DATA / "mini.tpl")
    payload = explorer.tpl_series_batched(data, [0, 1])
    assert payload["kind"] == "batch"
    assert payload["shared_x"] == [0.0, 10.0, 20.0]
    assert len(payload["traces"]) == 2
    # Per-trace records carry only y + metadata, no x.
    for t in payload["traces"]:
        assert "x" not in t
        assert "y" in t and len(t["y"]) == 3


def test_ppl_trace_batched_shares_x() -> None:
    data = explorer.load_ppl(DATA / "multibranch.ppl")
    cat = explorer.ppl_catalog(data)
    indices = [v["index"] for v in cat["variables"] if v["name"] == "PT"][:2]
    payload = explorer.ppl_trace_batched(data, indices, point_index=0)
    assert payload["kind"] == "batch"
    assert payload["shared_x"] is not None
    assert len(payload["traces"]) == len(indices)


def test_ppl_profile_batched_no_shared_x_across_branches() -> None:
    data = explorer.load_ppl(DATA / "multibranch.ppl")
    cat = explorer.ppl_catalog(data)
    # One PT variable per branch — distance arrays differ.
    pt_a = next(v["index"] for v in cat["variables"] if v["name"] == "PT" and v["branch"] == "A")
    pt_b = next(v["index"] for v in cat["variables"] if v["name"] == "PT" and v["branch"] == "B")
    payload = explorer.ppl_profile_batched(data, [pt_a, pt_b], time_index=0)
    if payload["shared_x"] is None:
        # Each trace carries its own x.
        for t in payload["traces"]:
            assert "x" in t
    else:
        # Same fixture happens to have identical distance arrays — fine,
        # then no per-trace x is needed.
        for t in payload["traces"]:
            assert "x" not in t


def test_ppl_system_profile_stitches_source_to_outlet_paths(tmp_path: Path) -> None:
    ppl_path = tmp_path / "manifold.ppl"
    _write_manifold_ppl(ppl_path)
    data = explorer.load_ppl(ppl_path)
    network = NetworkSpec.model_validate(_manifold_network_dict())

    catalog = explorer.ppl_system_catalog(data, network)
    assert [p["branches"] for p in catalog["system_paths"]] == [
        ["A", "trunk"],
        ["B", "trunk"],
    ]
    assert [v["name"] for v in catalog["system_variables"]][:2] == ["PT", "TM"]
    assert catalog["system_variables"][-1]["name"] == "HYDRATE_MARGIN"

    payload = explorer.ppl_system_profile_batched(data, network, ["PT"], time_index=0)

    assert payload["kind"] == "system-profile"
    assert len(payload["traces"]) == 2
    a_trace, b_trace = payload["traces"]
    assert a_trace["path_name"] == "wellA -> host"
    assert b_trace["path_name"] == "wellB -> host"
    assert a_trace["x"] == [500.0, 1500.0, 2500.0, 3500.0, 4500.0]
    assert b_trace["x"] == [375.0, 1125.0, 2000.0, 3000.0, 4000.0]
    assert a_trace["y"] == [1.0e7, 9.5e6, 9.0e6, 8.0e6, 7.0e6]
    assert payload["y_ranges"]["PA"] == [7.0e6, 1.1e7]
    assert a_trace["point_branch"] == ["A", "A", "trunk", "trunk", "trunk"]
    assert a_trace["local_distance_m"] == [500.0, 1500.0, 500.0, 1500.0, 2500.0]


def test_ppl_system_profile_can_plot_hydrate_margin(tmp_path: Path) -> None:
    ppl_path = tmp_path / "manifold.ppl"
    _write_manifold_ppl(ppl_path)
    data = explorer.load_ppl(ppl_path)
    network = NetworkSpec.model_validate(_manifold_network_dict())

    catalog = explorer.ppl_system_catalog(data, network, DEFAULT_NO_MEG_CURVE)
    assert catalog["system_variables"][-1]["name"] == "HYDRATE_MARGIN"
    assert catalog["system_variables"][-1]["label"] == "Hydrate margin [C]"

    payload = explorer.ppl_system_profile_batched(
        data,
        network,
        ["HYDRATE_MARGIN"],
        time_index=0,
        hydrate_curve=DEFAULT_NO_MEG_CURVE,
    )

    assert payload["kind"] == "system-profile"
    assert len(payload["traces"]) == 2
    a_trace = payload["traces"][0]
    assert a_trace["variable"] == "HYDRATE_MARGIN"
    assert a_trace["name"] == "Hydrate margin"
    assert a_trace["unit"] == "C"
    assert payload["y_ranges"]["C"] == pytest.approx([25.0, 37.5])
    assert a_trace["y"] == pytest.approx([
        37.5,
        35.9166666667,
        35.3333333333,
        29.1666666667,
        25.0,
    ])


def test_explorer_data_endpoint_batched(explorer_runs: Path) -> None:
    from fastapi.testclient import TestClient

    from fabot.dashboard.app import create_app

    client = TestClient(create_app(runs_root=explorer_runs))
    resp = client.get(
        "/cases/alpha/case-ok/explorer/data?file=tpl&vars=0,1"
    )
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["kind"] == "batch"
    assert payload["shared_x"] == [0.0, 10.0, 20.0]
    assert len(payload["traces"]) == 2


def test_explorer_data_endpoint_system_profile(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from fabot.dashboard.app import create_app

    runs = tmp_path / "runs"
    case_dir = runs / "alpha" / "case-ok"
    case_dir.mkdir(parents=True)
    fake_tab = tmp_path / "fake.tab"
    fake_tab.write_text('PVTTABLE LABEL="Fake"\n')
    (case_dir / "case.json").write_text(json.dumps({
        "name": "case-ok",
        "network": _manifold_network_dict(),
        "fluid_path": str(fake_tab),
        "hydrate_curve": DEFAULT_NO_MEG_CURVE.model_dump(),
    }))
    _write_manifold_ppl(case_dir / "case-ok.ppl")

    client = TestClient(create_app(runs_root=runs))
    cat_resp = client.get("/cases/alpha/case-ok/explorer/catalog?file=ppl")
    assert cat_resp.status_code == 200
    cat = cat_resp.json()
    assert [p["branches"] for p in cat["system_paths"]] == [
        ["A", "trunk"],
        ["B", "trunk"],
    ]
    assert any(v["name"] == "PT" for v in cat["system_variables"])
    assert any(v["name"] == "HYDRATE_MARGIN" for v in cat["system_variables"])

    data_resp = client.get(
        "/cases/alpha/case-ok/explorer/data"
        "?file=ppl&kind=system-profile&system_vars=PT&time=0"
    )
    assert data_resp.status_code == 200
    payload = data_resp.json()
    assert payload["kind"] == "system-profile"
    assert len(payload["traces"]) == 2
    assert payload["traces"][0]["path_name"] == "wellA -> host"

    margin_resp = client.get(
        "/cases/alpha/case-ok/explorer/data"
        "?file=ppl&kind=system-profile&system_vars=HYDRATE_MARGIN&time=0"
    )
    assert margin_resp.status_code == 200
    margin_payload = margin_resp.json()
    assert margin_payload["traces"][0]["variable"] == "HYDRATE_MARGIN"
    assert margin_payload["traces"][0]["y"][0] == pytest.approx(37.5)


def test_explorer_comparables_preserve_scope_hierarchy(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from fabot.dashboard.app import create_app

    runs = tmp_path / "runs"
    fake_tab = tmp_path / "fake.tab"
    fake_tab.write_text('PVTTABLE LABEL="Fake"\n')

    def write_case(rel: str, *, network: dict | None = None, ppl: bool = True) -> None:
        case_dir = runs.joinpath(*rel.split("/"))
        case_dir.mkdir(parents=True)
        (case_dir / "case.json").write_text(json.dumps({
            "name": case_dir.name,
            "network": network or _manifold_network_dict(),
            "fluid_path": str(fake_tab),
        }))
        if ppl:
            _write_manifold_ppl(case_dir / f"{case_dir.name}.ppl")

    write_case("alpha/cooldown/case-a")
    write_case("alpha/cooldown/case-b")
    write_case("alpha/cooldown/no-ppl", ppl=False)
    write_case("alpha/cooldown/other-topology", network=single_branch_network_dict(
        [{"length_m": 100.0, "inner_diameter_m": 0.2}],
        {
            "inlet_mass_flow_kg_s": 5.0,
            "inlet_temperature_C": 60.0,
            "outlet_pressure_pa": 5_000_000.0,
        },
    ))
    write_case("alpha/restart/case-c")

    client = TestClient(create_app(runs_root=runs))
    resp = client.get("/cases/alpha/cooldown/case-a/explorer/comparables?file=ppl")

    assert resp.status_code == 200
    payload = resp.json()
    assert payload["scope"] == "alpha/cooldown"
    assert [case["name"] for case in payload["cases"]] == ["case-a", "case-b"]
    assert payload["cases"][0]["current"] is True
    assert payload["cases"][1]["current"] is False


def test_explorer_compare_endpoint_overlays_same_scope_cases(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from fabot.dashboard.app import create_app

    runs = tmp_path / "runs"
    fake_tab = tmp_path / "fake.tab"
    fake_tab.write_text('PVTTABLE LABEL="Fake"\n')
    for case_name in ("case-a", "case-b"):
        case_dir = runs / "alpha" / "cooldown" / case_name
        case_dir.mkdir(parents=True)
        (case_dir / "case.json").write_text(json.dumps({
            "name": case_name,
            "network": _manifold_network_dict(),
            "fluid_path": str(fake_tab),
        }))
        _write_manifold_ppl(case_dir / f"{case_name}.ppl")

    client = TestClient(create_app(runs_root=runs))
    resp = client.get(
        "/cases/alpha/cooldown/case-a/explorer/compare"
        "?cases=case-a,case-b&system_vars=PT&time=0"
    )

    assert resp.status_code == 200
    payload = resp.json()
    assert payload["kind"] == "system-profile"
    assert [case["name"] for case in payload["cases"]] == ["case-a", "case-b"]
    assert len(payload["traces"]) == 4
    assert payload["traces"][0]["case_name"] == "case-a"
    assert payload["traces"][0]["name"] == "case-a · PT"
    assert payload["traces"][2]["case_name"] == "case-b"


def test_explorer_compare_rejects_mismatched_topology(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from fabot.dashboard.app import create_app

    runs = tmp_path / "runs"
    fake_tab = tmp_path / "fake.tab"
    fake_tab.write_text('PVTTABLE LABEL="Fake"\n')
    case_a = runs / "alpha" / "cooldown" / "case-a"
    case_a.mkdir(parents=True)
    (case_a / "case.json").write_text(json.dumps({
        "name": "case-a",
        "network": _manifold_network_dict(),
        "fluid_path": str(fake_tab),
    }))
    _write_manifold_ppl(case_a / "case-a.ppl")
    case_b = runs / "alpha" / "cooldown" / "case-b"
    case_b.mkdir(parents=True)
    (case_b / "case.json").write_text(json.dumps({
        "name": "case-b",
        "network": single_branch_network_dict(
            [{"length_m": 100.0, "inner_diameter_m": 0.2}],
            {
                "inlet_mass_flow_kg_s": 5.0,
                "inlet_temperature_C": 60.0,
                "outlet_pressure_pa": 5_000_000.0,
            },
        ),
        "fluid_path": str(fake_tab),
    }))
    _write_manifold_ppl(case_b / "case-b.ppl")

    client = TestClient(create_app(runs_root=runs))
    resp = client.get(
        "/cases/alpha/cooldown/case-a/explorer/compare"
        "?cases=case-a,case-b&system_vars=PT&time=0"
    )

    assert resp.status_code == 400
    assert "topology does not match" in resp.json()["detail"]


def test_explorer_groups_list_project_calculation_groups(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from fabot.dashboard.app import create_app

    runs = tmp_path / "runs"
    fake_tab = tmp_path / "fake.tab"
    fake_tab.write_text('PVTTABLE LABEL="Fake"\n')
    network = single_branch_network_dict(
        [{"length_m": 100.0, "inner_diameter_m": 0.2}],
        {
            "inlet_mass_flow_kg_s": 5.0,
            "inlet_temperature_C": 60.0,
            "outlet_pressure_pa": 5_000_000.0,
        },
    )
    for rel in ("alpha/steady/base", "alpha/cooldown/cd-1", "alpha/blowdown/bd-1"):
        case_dir = runs.joinpath(*rel.split("/"))
        case_dir.mkdir(parents=True)
        (case_dir / "case.json").write_text(json.dumps({
            "name": case_dir.name,
            "network": network,
            "fluid_path": str(fake_tab),
        }))
        shutil.copy(DATA / "mini.tpl", case_dir / f"{case_dir.name}.tpl")

    client = TestClient(create_app(runs_root=runs))
    resp = client.get("/cases/alpha/steady/base/explorer/groups?file=tpl")

    assert resp.status_code == 200
    payload = resp.json()
    assert payload["project"] == "alpha"
    assert payload["current_group"] == "steady"
    assert [group["name"] for group in payload["groups"]] == [
        "steady",
        "cooldown",
        "blowdown",
    ]
    assert {case["key"] for case in payload["cases"]} == {
        "alpha/steady/base",
        "alpha/cooldown/cd-1",
        "alpha/blowdown/bd-1",
    }


def test_explorer_lineage_endpoint_uses_explicit_sidecars(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from fabot.dashboard.app import create_app

    runs = tmp_path / "runs"
    fake_tab = tmp_path / "fake.tab"
    fake_tab.write_text('PVTTABLE LABEL="Fake"\n')
    network = single_branch_network_dict(
        [{"length_m": 100.0, "inner_diameter_m": 0.2}],
        {
            "inlet_mass_flow_kg_s": 5.0,
            "inlet_temperature_C": 60.0,
            "outlet_pressure_pa": 5_000_000.0,
        },
    )
    steady_dir = runs / "alpha" / "steady" / "base"
    cooldown_dir = runs / "alpha" / "cooldown" / "cd-1"
    restart_file = steady_dir / "base.rsw"
    sequence_root = runs / "alpha"
    rows = []
    for index, (case_dir, status, start, end) in enumerate(
        ((steady_dir, "steady", 0.0, 300.0), (cooldown_dir, "cooldown", 300.0, 900.0))
    ):
        case_dir.mkdir(parents=True)
        (case_dir / "case.json").write_text(json.dumps({
            "name": case_dir.name,
            "network": network,
            "fluid_path": str(fake_tab),
        }))
        (case_dir / "result.json").write_text(json.dumps({
            "name": case_dir.name,
            "status": "ok",
            "workdir": str(case_dir),
            "duration_s": 1.0,
            "mode": "transient" if index else "steady",
            "restart_file": str(case_dir / f"{case_dir.name}.rsw"),
            "restart_parent": str(restart_file) if index else None,
            "start_time_s": start,
            "end_time_s_absolute": end,
        }))
        row = CaseLineage(
            sequence_id="seq-alpha",
            sequence_label="steady-cooldown",
            sequence_root=str(sequence_root.resolve()),
            case_key=f"{status}/{case_dir.name}",
            case_dir=str(case_dir.resolve()),
            case_index=index,
            stage=status,
            case_uid=f"UID{index:09d}AB",
            parent_case_uid="UID000000000AB" if index else None,
            parent_snapshot_id="snap-rsw-base" if index else None,
            restart_file=str(case_dir / f"{case_dir.name}.rsw"),
            start_time_s=start,
            end_time_s_absolute=end,
            status="ok",
        )
        write_case_lineage(case_dir, row)
        rows.append(row)
    write_sequence_manifest(
        sequence_root,
        SequenceManifest(
            sequence_id="seq-alpha",
            sequence_label="steady-cooldown",
            sequence_root=str(sequence_root.resolve()),
            status="ok",
            chain_end_time_s=900.0,
            cases=tuple(rows),
        ),
    )

    client = TestClient(create_app(runs_root=runs))
    resp = client.get("/cases/alpha/cooldown/cd-1/explorer/lineage")

    assert resp.status_code == 200
    payload = resp.json()
    assert payload["available"] is True
    assert payload["sequence"]["confidence"] == "explicit"
    assert payload["sequence"]["status"] == "ok"
    assert payload["refs"] == ["alpha/steady/base", "alpha/cooldown/cd-1"]
    assert [case["stage"] for case in payload["cases"]] == ["steady", "cooldown"]
    assert payload["cases"][1]["parent_case_uid"] == "UID000000000AB"
    assert payload["cases"][1]["parent_snapshot_id"] == "snap-rsw-base"
    assert payload["cases"][1]["parent_case_key"] == "alpha/steady/base"


def test_explorer_lineage_endpoint_infers_legacy_restart_links(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from fabot.dashboard.app import create_app

    runs = tmp_path / "runs"
    fake_tab = tmp_path / "fake.tab"
    fake_tab.write_text('PVTTABLE LABEL="Fake"\n')
    network = single_branch_network_dict(
        [{"length_m": 100.0, "inner_diameter_m": 0.2}],
        {
            "inlet_mass_flow_kg_s": 5.0,
            "inlet_temperature_C": 60.0,
            "outlet_pressure_pa": 5_000_000.0,
        },
    )
    steady_dir = runs / "alpha" / "steady" / "base"
    cooldown_dir = runs / "alpha" / "cooldown" / "cd-1"
    restart_file = steady_dir / "base.rsw"
    for index, (case_dir, start, end) in enumerate(
        ((steady_dir, 0.0, 300.0), (cooldown_dir, 300.0, 900.0))
    ):
        case_dir.mkdir(parents=True)
        (case_dir / "case.json").write_text(json.dumps({
            "name": case_dir.name,
            "network": network,
            "fluid_path": str(fake_tab),
        }))
        (case_dir / "result.json").write_text(json.dumps({
            "name": case_dir.name,
            "status": "ok",
            "workdir": str(case_dir),
            "duration_s": 1.0,
            "mode": "transient" if index else "steady",
            "restart_file": str(restart_file if index == 0 else case_dir / "cd-1.rsw"),
            "restart_parent": str(restart_file) if index else None,
            "start_time_s": start,
            "end_time_s_absolute": end,
        }))

    client = TestClient(create_app(runs_root=runs))
    resp = client.get("/cases/alpha/cooldown/cd-1/explorer/lineage")

    assert resp.status_code == 200
    payload = resp.json()
    assert payload["available"] is True
    assert payload["sequence"]["confidence"] == "inferred"
    assert payload["refs"] == ["alpha/steady/base", "alpha/cooldown/cd-1"]
    assert payload["cases"][1]["parent_case_key"] == "alpha/steady/base"
    assert payload["notes"] == [
        "lineage inferred from result.json restart_file/restart_parent"
    ]


def test_explorer_sequence_stitches_trends_across_groups(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from fabot.dashboard.app import create_app

    runs = tmp_path / "runs"
    fake_tab = tmp_path / "fake.tab"
    fake_tab.write_text('PVTTABLE LABEL="Fake"\n')
    network = single_branch_network_dict(
        [{"length_m": 100.0, "inner_diameter_m": 0.2}],
        {
            "inlet_mass_flow_kg_s": 5.0,
            "inlet_temperature_C": 60.0,
            "outlet_pressure_pa": 5_000_000.0,
        },
    )
    for rel in ("alpha/steady/base", "alpha/cooldown/cd-1"):
        case_dir = runs.joinpath(*rel.split("/"))
        case_dir.mkdir(parents=True)
        (case_dir / "case.json").write_text(json.dumps({
            "name": case_dir.name,
            "network": network,
            "fluid_path": str(fake_tab),
        }))
        shutil.copy(DATA / "mini.tpl", case_dir / f"{case_dir.name}.tpl")

    client = TestClient(create_app(runs_root=runs))
    resp = client.get(
        "/cases/alpha/steady/base/explorer/sequence"
        "?file=tpl&vars=0&refs=alpha/steady/base,alpha/cooldown/cd-1&stitch=1"
    )

    assert resp.status_code == 200
    payload = resp.json()
    assert payload["kind"] == "sequence"
    assert payload["x_label"] == "stitched time [s]"
    assert [case["key"] for case in payload["cases"]] == [
        "alpha/steady/base",
        "alpha/cooldown/cd-1",
    ]
    assert len(payload["traces"]) == 2
    assert payload["traces"][0]["x"] == [0.0, 10.0, 20.0]
    assert payload["traces"][1]["x"] == [20.0, 30.0, 40.0]
    assert payload["traces"][1]["group_name"] == "cooldown"
    assert payload["segments"] == [
        {"case_key": "alpha/steady/base", "case_name": "base", "group": "steady", "x0": 0.0, "x1": 20.0},
        {"case_key": "alpha/cooldown/cd-1", "case_name": "cd-1", "group": "cooldown", "x0": 20.0, "x1": 40.0},
    ]


def test_explorer_sequence_filters_accumulated_restart_trends(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from fabot.dashboard.app import create_app

    runs = tmp_path / "runs"
    fake_tab = tmp_path / "fake.tab"
    fake_tab.write_text('PVTTABLE LABEL="Fake"\n')
    network = single_branch_network_dict(
        [{"length_m": 100.0, "inner_diameter_m": 0.2}],
        {
            "inlet_mass_flow_kg_s": 5.0,
            "inlet_temperature_C": 60.0,
            "outlet_pressure_pa": 5_000_000.0,
        },
    )
    cases = [
        (
            "alpha/steady/base",
            0.0,
            20.0,
            "0.0 1.0E7 60.0\n10.0 1.1E7 58.0\n20.0 1.2E7 56.0\n",
        ),
        (
            "alpha/cooldown/cd-1",
            20.0,
            40.0,
            "0.0 1.0E7 60.0\n10.0 1.1E7 58.0\n20.0 1.2E7 56.0\n"
            "30.0 1.3E7 54.0\n40.0 1.4E7 52.0\n",
        ),
    ]
    for rel, start, end, rows in cases:
        case_dir = runs.joinpath(*rel.split("/"))
        case_dir.mkdir(parents=True)
        (case_dir / "case.json").write_text(json.dumps({
            "name": case_dir.name,
            "network": network,
            "fluid_path": str(fake_tab),
        }))
        (case_dir / "result.json").write_text(json.dumps({
            "name": case_dir.name,
            "status": "ok",
            "workdir": str(case_dir),
            "duration_s": 1.0,
            "mode": "transient",
            "start_time_s": start,
            "end_time_s_absolute": end,
        }))
        (case_dir / f"{case_dir.name}.tpl").write_text(
            "'OLGA 2025.1.2'\n'PROJECT'\n'fabot'\n'TITLE'\n'Accum'\n"
            "'AUTHOR'\n'fabot'\n'DATE'\n'2026-05-18'\nCATALOG\n2\n"
            "'PT:FP_PIPELINE:PIPE-1:1' 'PA' 'Pressure'\n"
            "'TM:FP_PIPELINE:PIPE-1:1' 'C' 'Fluid temperature'\n"
            "TIME SERIES\n" + rows,
            encoding="utf-8",
        )

    client = TestClient(create_app(runs_root=runs))
    resp = client.get(
        "/cases/alpha/steady/base/explorer/sequence"
        "?file=tpl&vars=1&refs=alpha/steady/base,alpha/cooldown/cd-1&stitch=1"
    )

    assert resp.status_code == 200
    payload = resp.json()
    assert len(payload["traces"]) == 2
    assert payload["traces"][0]["x"] == [0.0, 10.0, 20.0]
    assert payload["traces"][1]["x"] == [20.0, 30.0, 40.0]
    assert payload["traces"][1]["y"] == [56.0, 54.0, 52.0]


def test_explorer_sequence_stitches_ppl_profiles_on_timeline(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from fabot.dashboard.app import create_app

    runs = tmp_path / "runs"
    fake_tab = tmp_path / "fake.tab"
    fake_tab.write_text('PVTTABLE LABEL="Fake"\n')
    network = single_branch_network_dict(
        [{"length_m": 100.0, "inner_diameter_m": 0.2}],
        {
            "inlet_mass_flow_kg_s": 5.0,
            "inlet_temperature_C": 60.0,
            "outlet_pressure_pa": 5_000_000.0,
        },
    )
    for rel in ("alpha/steady/base", "alpha/cooldown/cd-1"):
        case_dir = runs.joinpath(*rel.split("/"))
        case_dir.mkdir(parents=True)
        (case_dir / "case.json").write_text(json.dumps({
            "name": case_dir.name,
            "network": network,
            "fluid_path": str(fake_tab),
        }))
        shutil.copy(DATA / "multibranch.ppl", case_dir / f"{case_dir.name}.ppl")

    client = TestClient(create_app(runs_root=runs))
    resp = client.get(
        "/cases/alpha/steady/base/explorer/sequence"
        "?file=ppl&kind=profile&vars=0"
        "&refs=alpha/steady/base,alpha/cooldown/cd-1&time=0&stitch=1"
    )

    assert resp.status_code == 200
    payload = resp.json()
    assert payload["kind"] == "sequence"
    assert payload["view_kind"] == "profile"
    assert payload["x_label"] == "distance [m]"
    assert len(payload["traces"]) == 2
    assert payload["traces"][0]["x"] == [50.0, 150.0]
    assert payload["traces"][1]["x"] == [50.0, 150.0]
    assert payload["traces"][0]["profile_distance_m"] == [50.0, 150.0]
    assert payload["segments"] == []


def test_explorer_sequence_overlays_system_profiles_across_groups(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from fabot.dashboard.app import create_app

    runs = tmp_path / "runs"
    fake_tab = tmp_path / "fake.tab"
    fake_tab.write_text('PVTTABLE LABEL="Fake"\n')
    for rel in ("alpha/cooldown/cd-1", "alpha/blowdown/bd-1"):
        case_dir = runs.joinpath(*rel.split("/"))
        case_dir.mkdir(parents=True)
        (case_dir / "case.json").write_text(json.dumps({
            "name": case_dir.name,
            "network": _manifold_network_dict(),
            "fluid_path": str(fake_tab),
        }))
        _write_manifold_ppl(case_dir / f"{case_dir.name}.ppl")

    client = TestClient(create_app(runs_root=runs))
    resp = client.get(
        "/cases/alpha/cooldown/cd-1/explorer/sequence"
        "?file=ppl&kind=system-profile&system_vars=PT"
        "&refs=alpha/cooldown/cd-1,alpha/blowdown/bd-1&time=0"
    )

    assert resp.status_code == 200
    payload = resp.json()
    assert payload["kind"] == "sequence"
    assert payload["view_kind"] == "system-profile"
    assert payload["x_label"] == "distance along path [m]"
    assert payload["timeline"]["index"] == 0
    assert payload["timeline"]["n_snapshots"] == 2
    assert len(payload["traces"]) == 2
    assert payload["traces"][0]["case_key"] == "alpha/cooldown/cd-1"
    assert payload["traces"][0]["group_name"] == "cooldown"
    assert payload["traces"][0]["point_branch"] == ["A", "A", "trunk", "trunk", "trunk"]

    resp = client.get(
        "/cases/alpha/cooldown/cd-1/explorer/sequence"
        "?file=ppl&kind=system-profile&system_vars=PT"
        "&refs=alpha/cooldown/cd-1,alpha/blowdown/bd-1&time=1"
    )
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["timeline"]["index"] == 1
    assert payload["traces"][0]["case_key"] == "alpha/blowdown/bd-1"
    assert payload["traces"][0]["group_name"] == "blowdown"


def test_explorer_sequence_system_profile_sorts_reversed_refs_by_timeline(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from fabot.dashboard.app import create_app

    runs = tmp_path / "runs"
    fake_tab = tmp_path / "fake.tab"
    fake_tab.write_text('PVTTABLE LABEL="Fake"\n')
    cases = [
        ("alpha/cooldown/cd-1", 0.0, 20.0),
        ("alpha/blowdown/bd-1", 20.0, 40.0),
    ]
    for rel, start, end in cases:
        case_dir = runs.joinpath(*rel.split("/"))
        case_dir.mkdir(parents=True)
        (case_dir / "case.json").write_text(json.dumps({
            "name": case_dir.name,
            "network": _manifold_network_dict(),
            "fluid_path": str(fake_tab),
        }))
        (case_dir / "result.json").write_text(json.dumps({
            "name": case_dir.name,
            "status": "ok",
            "workdir": str(case_dir),
            "duration_s": 1.0,
            "mode": "transient",
            "start_time_s": start,
            "end_time_s_absolute": end,
        }))
        _write_manifold_ppl(case_dir / f"{case_dir.name}.ppl")

    client = TestClient(create_app(runs_root=runs))
    reversed_refs = "alpha/blowdown/bd-1,alpha/cooldown/cd-1"
    resp = client.get(
        "/cases/alpha/cooldown/cd-1/explorer/sequence"
        "?file=ppl&kind=system-profile&system_vars=PT"
        f"&refs={reversed_refs}&time=0"
    )

    assert resp.status_code == 200
    payload = resp.json()
    assert payload["timeline"]["index"] == 0
    assert payload["timeline"]["time_s"] == 0.0
    assert payload["timeline"]["case_key"] == "alpha/cooldown/cd-1"
    assert payload["traces"][0]["case_key"] == "alpha/cooldown/cd-1"
    assert payload["y_ranges"]["PA"] == [7.0e6, 1.1e7]
    assert [segment["case_key"] for segment in payload["timeline_segments"]] == [
        "alpha/cooldown/cd-1",
        "alpha/blowdown/bd-1",
    ]

    resp = client.get(
        "/cases/alpha/cooldown/cd-1/explorer/sequence"
        "?file=ppl&kind=system-profile&system_vars=PT"
        f"&refs={reversed_refs}&time=1"
    )
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["timeline"]["index"] == 1
    assert payload["timeline"]["time_s"] == 20.0
    assert payload["timeline"]["case_key"] == "alpha/blowdown/bd-1"
    assert payload["traces"][0]["case_key"] == "alpha/blowdown/bd-1"


def test_explorer_sequence_system_profile_hydrate_margin(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from fabot.dashboard.app import create_app

    runs = tmp_path / "runs"
    fake_tab = tmp_path / "fake.tab"
    fake_tab.write_text('PVTTABLE LABEL="Fake"\n')
    for rel in ("alpha/cooldown/cd-1", "alpha/blowdown/bd-1"):
        case_dir = runs.joinpath(*rel.split("/"))
        case_dir.mkdir(parents=True)
        (case_dir / "case.json").write_text(json.dumps({
            "name": case_dir.name,
            "network": _manifold_network_dict(),
            "fluid_path": str(fake_tab),
            "hydrate_curve": DEFAULT_NO_MEG_CURVE.model_dump(),
        }))
        _write_manifold_ppl(case_dir / f"{case_dir.name}.ppl")

    client = TestClient(create_app(runs_root=runs))
    resp = client.get(
        "/cases/alpha/cooldown/cd-1/explorer/sequence"
        "?file=ppl&kind=system-profile&system_vars=HYDRATE_MARGIN"
        "&refs=alpha/cooldown/cd-1,alpha/blowdown/bd-1&time=1"
    )

    assert resp.status_code == 200
    payload = resp.json()
    assert payload["timeline"]["index"] == 1
    assert payload["timeline"]["n_snapshots"] == 2
    assert len(payload["traces"]) == 2
    assert payload["traces"][0]["case_key"] == "alpha/blowdown/bd-1"
    assert payload["traces"][0]["variable"] == "HYDRATE_MARGIN"
    assert payload["y_ranges"]["C"] == pytest.approx([25.0, 37.5])
    assert payload["traces"][0]["y"][0] == pytest.approx(37.5)


def test_explorer_data_endpoint_var_xor_vars(explorer_runs: Path) -> None:
    from fastapi.testclient import TestClient

    from fabot.dashboard.app import create_app

    client = TestClient(create_app(runs_root=explorer_runs))
    # Both supplied → 400
    r = client.get("/cases/alpha/case-ok/explorer/data?file=tpl&var=0&vars=0,1")
    assert r.status_code == 400
    # Neither → 400
    r = client.get("/cases/alpha/case-ok/explorer/data?file=tpl")
    assert r.status_code == 400
    # Bad agg → 400
    r = client.get("/cases/alpha/case-ok/explorer/data?file=tpl&var=0&agg=bogus")
    assert r.status_code == 400


# ---------------------------------------------------------------------------
# Phase 1.4 — ETag / 304 on explorer endpoints
# ---------------------------------------------------------------------------


def test_explorer_catalog_returns_etag_and_304(explorer_runs: Path) -> None:
    from fastapi.testclient import TestClient

    from fabot.dashboard.app import create_app

    client = TestClient(create_app(runs_root=explorer_runs))
    r1 = client.get("/cases/alpha/case-ok/explorer/catalog?file=tpl")
    assert r1.status_code == 200
    etag = r1.headers.get("etag")
    assert etag and etag.startswith('W/"')
    # Same etag → 304 with no body.
    r2 = client.get(
        "/cases/alpha/case-ok/explorer/catalog?file=tpl",
        headers={"if-none-match": etag},
    )
    assert r2.status_code == 304
    assert r2.headers.get("etag") == etag


def test_explorer_data_returns_etag(explorer_runs: Path) -> None:
    from fastapi.testclient import TestClient

    from fabot.dashboard.app import create_app

    client = TestClient(create_app(runs_root=explorer_runs))
    r1 = client.get("/cases/alpha/case-ok/explorer/data?file=tpl&vars=0,1")
    assert r1.status_code == 200
    etag = r1.headers.get("etag")
    assert etag
    r2 = client.get(
        "/cases/alpha/case-ok/explorer/data?file=tpl&vars=0,1",
        headers={"if-none-match": etag},
    )
    assert r2.status_code == 304
    # Different params → different etag.
    r3 = client.get(
        "/cases/alpha/case-ok/explorer/data?file=tpl&vars=0",
        headers={"if-none-match": etag},
    )
    assert r3.status_code == 200
    assert r3.headers.get("etag") != etag
