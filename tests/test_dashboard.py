"""Tests for the spectator dashboard."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from fabot.dashboard.eta_estimator import estimate_progress
from fabot.dashboard.network_view import render_network
from fabot.dashboard.process_monitor import is_olga_process_name
from fabot.dashboard.runs_index import find_case, scan_runs
from tests.conftest import single_branch_network_dict


# ---------------------------------------------------------------------------
# Fixture: a synthetic runs/ tree exercising every status path.
# ---------------------------------------------------------------------------


@pytest.fixture()
def runs_tree(tmp_path: Path) -> Path:
    runs = tmp_path / "runs"
    runs.mkdir()

    def _case_json() -> str:
        return json.dumps(
            {
                "name": "x",
                "network": single_branch_network_dict(
                    [{"length_m": 100.0, "inner_diameter_m": 0.2}],
                    {
                        "inlet_mass_flow_kg_s": 5.0,
                        "inlet_temperature_C": 60.0,
                        "outlet_pressure_pa": 5_000_000.0,
                    },
                ),
                "fluid_path": str(tmp_path / "fake.tab"),
                "trends": [{"name": "p", "variable": "PT", "location": "outlet"}],
            }
        )

    # Slug "alpha" with 4 cases
    alpha = runs / "alpha"
    alpha.mkdir()

    # ok case
    ok = alpha / "case-ok"
    ok.mkdir()
    (ok / "case.json").write_text(_case_json())
    (ok / "result.json").write_text(
        json.dumps(
            {
                "name": "case-ok",
                "status": "ok",
                "workdir": str(ok),
                "duration_s": 12.5,
                "mode": "steady",
                "kpis": {"arrival_pressure_pa": 4_900_000.0},
            }
        )
    )

    # failed case (explicit)
    fail = alpha / "case-fail"
    fail.mkdir()
    (fail / "case.json").write_text(_case_json())
    (fail / "result.json").write_text(
        json.dumps(
            {
                "name": "case-fail",
                "status": "failed",
                "workdir": str(fail),
                "duration_s": 3.0,
                "mode": "steady",
                "error": "boom",
            }
        )
    )

    # running case (fresh log, no result.json)
    run = alpha / "case-run"
    run.mkdir()
    (run / "case.json").write_text(_case_json())
    log = run / "case-run.olgalog"
    log.write_text("OLGA running...\n")
    # Touch to "now"
    now = time.time()
    import os
    os.utime(log, (now, now))

    # queued case (no log, no result.json)
    q = alpha / "case-queued"
    q.mkdir()
    (q / "case.json").write_text(_case_json())

    # Slug at the root level
    root_only = runs / "lonely-case"
    root_only.mkdir()
    (root_only / "case.json").write_text(_case_json())

    return runs


# ---------------------------------------------------------------------------
# runs_index
# ---------------------------------------------------------------------------


def test_scan_runs_classifies_each_case(runs_tree: Path) -> None:
    entries = scan_runs(runs_tree)
    by_name = {e.name: e for e in entries}
    assert by_name["case-ok"].status == "ok"
    assert by_name["case-ok"].slug == "alpha"
    assert by_name["case-ok"].duration_s == 12.5
    assert by_name["case-ok"].mode == "steady"

    assert by_name["case-fail"].status == "failed"
    assert by_name["case-fail"].error == "boom"

    assert by_name["case-run"].status == "running"
    assert by_name["case-run"].log_path is not None

    assert by_name["case-queued"].status == "queued"
    assert by_name["lonely-case"].slug == ""


def test_scan_runs_marks_stale_log_as_failed(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    case = runs / "stale" / "x"
    case.mkdir(parents=True)
    (case / "case.json").write_text("{}")
    log = case / "x.olgalog"
    log.write_text("dead\n")
    import os
    old = time.time() - 600
    os.utime(log, (old, old))
    [entry] = scan_runs(runs, stale_after_s=90)
    assert entry.status == "failed"
    assert entry.error and "idle" in entry.error


def test_scan_runs_detects_resubmit_in_flight(tmp_path: Path) -> None:
    """A fresh OLGA log newer than a prior result.json => running."""
    import os

    runs = tmp_path / "runs"
    case = runs / "alpha" / "case-resub"
    case.mkdir(parents=True)
    (case / "case.json").write_text("{}")
    result = case / "result.json"
    result.write_text(
        json.dumps(
            {
                "name": "case-resub",
                "status": "ok",
                "workdir": str(case),
                "duration_s": 5.0,
                "mode": "steady",
            }
        )
    )
    # Stamp result.json into the past, log into the present.
    now = time.time()
    os.utime(result, (now - 120, now - 120))
    log = case / "case-resub.olgalog"
    log.write_text("OLGA running again...\n")
    os.utime(log, (now, now))

    [entry] = scan_runs(runs, stale_after_s=90)
    assert entry.status == "running"
    assert entry.log_path is not None
    # finished_at / duration_s from the stale result.json must NOT
    # be propagated while a resubmit is in flight.
    assert entry.finished_at is None
    assert entry.duration_s is None


def test_scan_runs_marks_stale_resubmit_as_failed(tmp_path: Path) -> None:
    """Resubmit log newer than result.json but idle past threshold => failed."""
    import os

    runs = tmp_path / "runs"
    case = runs / "alpha" / "case-resub-dead"
    case.mkdir(parents=True)
    (case / "case.json").write_text("{}")
    result = case / "result.json"
    result.write_text(
        json.dumps(
            {
                "name": "case-resub-dead",
                "status": "ok",
                "workdir": str(case),
                "duration_s": 5.0,
                "mode": "steady",
            }
        )
    )
    now = time.time()
    os.utime(result, (now - 1200, now - 1200))
    log = case / "case-resub-dead.olgalog"
    log.write_text("started, then died\n")
    os.utime(log, (now - 600, now - 600))

    [entry] = scan_runs(runs, stale_after_s=90)
    assert entry.status == "failed"
    assert entry.error and "resubmit" in entry.error
    assert "stale" in entry.error


def test_scan_runs_keeps_completed_case_ok_when_log_predates_result(
    tmp_path: Path,
) -> None:
    """Regression: a normal completed case with log older than result.json stays ok."""
    import os

    runs = tmp_path / "runs"
    case = runs / "alpha" / "case-done"
    case.mkdir(parents=True)
    (case / "case.json").write_text("{}")
    log = case / "case-done.olgalog"
    log.write_text("done\n")
    result = case / "result.json"
    result.write_text(
        json.dumps(
            {
                "name": "case-done",
                "status": "ok",
                "workdir": str(case),
                "duration_s": 7.0,
                "mode": "steady",
            }
        )
    )
    now = time.time()
    os.utime(log, (now - 60, now - 60))
    os.utime(result, (now - 30, now - 30))

    [entry] = scan_runs(runs, stale_after_s=90)
    assert entry.status == "ok"
    assert entry.duration_s == 7.0


def test_find_case_returns_none_when_missing(runs_tree: Path) -> None:
    assert find_case(runs_tree, "alpha", "no-such-case") is None
    entry = find_case(runs_tree, "alpha", "case-ok")
    assert entry is not None
    assert entry.status == "ok"


def test_scan_runs_cache_invalidates_on_mtime_change(tmp_path: Path) -> None:
    """Phase 1.1: classification cache reissues when on-disk state changes."""
    import os

    from fabot.dashboard.runs_index import clear_runs_cache

    clear_runs_cache()
    runs = tmp_path / "runs"
    case = runs / "alpha" / "case-x"
    case.mkdir(parents=True)
    (case / "case.json").write_text("{}")

    [entry] = scan_runs(runs)
    assert entry.status == "queued"

    # Drop a result.json — the cache must invalidate via result-mtime change.
    (case / "result.json").write_text(
        json.dumps({"name": "case-x", "status": "ok", "duration_s": 1.0})
    )
    # Force the mtime to be newer than the cached entry (FS resolution can
    # leave it equal on fast machines).
    now = time.time() + 1.0
    os.utime(case / "result.json", (now, now))
    [entry2] = scan_runs(runs)
    assert entry2.status == "ok"


# ---------------------------------------------------------------------------
# eta
# ---------------------------------------------------------------------------


def test_estimate_progress_uses_sibling_median(runs_tree: Path) -> None:
    entries = scan_runs(runs_tree)
    running = next(e for e in entries if e.status == "running")
    progress = estimate_progress(running, entries)
    assert progress.expected_s == pytest.approx(12.5)  # only ok sibling
    assert progress.eta_s is not None
    assert 0.0 <= progress.fraction <= 0.99


def test_estimate_progress_returns_blank_for_non_running(runs_tree: Path) -> None:
    entries = scan_runs(runs_tree)
    ok = next(e for e in entries if e.status == "ok")
    progress = estimate_progress(ok, entries)
    assert progress.expected_s is None
    assert progress.eta_s is None
    assert progress.fraction == 0.0


def test_estimate_progress_falls_back_to_workspace_median(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    # one running case in slug A, one ok case in slug B → fall back to B's median
    a = runs / "A" / "live"
    a.mkdir(parents=True)
    (a / "case.json").write_text("{}")
    log = a / "live.olgalog"
    log.write_text("x")
    import os
    now = time.time()
    os.utime(log, (now, now))

    b = runs / "B" / "done"
    b.mkdir(parents=True)
    (b / "case.json").write_text("{}")
    (b / "result.json").write_text(
        json.dumps({"name": "done", "status": "ok", "workdir": str(b), "duration_s": 30.0})
    )

    entries = scan_runs(runs)
    running = next(e for e in entries if e.status == "running")
    progress = estimate_progress(running, entries)
    assert progress.expected_s == pytest.approx(30.0)


def test_estimate_progress_prefers_olga_ticker(tmp_path: Path) -> None:
    """A live ``% of simulation completed`` ticker drives the bar
    directly, even with no completed siblings for a baseline."""
    runs = tmp_path / "runs"
    live = runs / "A" / "transient"
    live.mkdir(parents=True)
    (live / "case.json").write_text("{}")
    log = live / "transient.live.log"
    log.write_text(
        "Elapsed simulation-time is now: 0.0 S ( 0.0% of simulation completed )\n"
        "Elapsed simulation-time is now: 1.0 H ( 60.0% of simulation completed )\n"
    )
    import os

    now = time.time()
    os.utime(log, (now, now))

    entries = scan_runs(runs)
    running = next(e for e in entries if e.status == "running")
    progress = estimate_progress(running, entries)
    assert progress.source == "olga"
    assert progress.olga_pct == 60.0
    assert progress.fraction == pytest.approx(0.60)
    # ETA extrapolated from observed rate is non-negative.
    assert progress.eta_s is not None and progress.eta_s >= 0.0


def test_read_olga_progress_pct_tail(tmp_path: Path) -> None:
    from fabot.dashboard.eta_estimator import read_olga_progress_pct

    assert read_olga_progress_pct(None) is None
    missing = tmp_path / "nope.log"
    assert read_olga_progress_pct(missing) is None

    log = tmp_path / "case.live.log"
    log.write_text(
        "warming up\n"
        "Elapsed simulation-time is now: 30 MIN ( 25.0% of simulation completed )\n"
    )
    assert read_olga_progress_pct(log) == 25.0


# ---------------------------------------------------------------------------
# network SVG
# ---------------------------------------------------------------------------


def _spec(tmp_path: Path):
    from fabot.olga.case_runner import (
        BoundaryConditions,
        CaseSpec,
        PipeSpec,
        TrendRequest,
        ValveSpec,
        ValveStep,
        make_single_branch_network,
    )

    fake_tab = tmp_path / "fake.tab"
    fake_tab.write_text('PVTTABLE LABEL="Fake"\n')
    pipes = (
        PipeSpec(length_m=500.0, inner_diameter_m=0.20, inclination_deg=-1.0, u_value_W_m2K=2.5),
        PipeSpec(length_m=1500.0, inner_diameter_m=0.20, inclination_deg=0.5, u_value_W_m2K=5.0),
        PipeSpec(length_m=200.0, inner_diameter_m=0.15, inclination_deg=85.0, u_value_W_m2K=8.0),
    )
    return CaseSpec(
        name="demo",
        network=make_single_branch_network(
            pipes,
            BoundaryConditions(
                inlet_mass_flow_kg_s=5.0,
                inlet_temperature_C=60.0,
                outlet_pressure_pa=5_000_000.0,
            ),
        ),
        fluid_path=fake_tab,
        trends=(TrendRequest(name="p_out", variable="PT", location="outlet"),),
        valves=(
            ValveSpec(
                location="outlet",
                schedule=(ValveStep(time_s=0.0, opening=1.0), ValveStep(time_s=60.0, opening=0.0)),
            ),
        ),
    )


def test_render_network_emits_svg(tmp_path: Path) -> None:
    svg = render_network(_spec(tmp_path))
    assert svg.startswith("<svg")
    assert svg.endswith("</svg>")
    # Three pipes, each rendered as a <line>
    assert svg.count('<g class="pipe"') == 3
    # Source and sink markers present
    assert 'class="marker source"' in svg
    assert 'class="marker sink"' in svg
    # Valve marker present
    assert 'class="marker valve"' in svg
    # Tooltip text contains pipe info
    assert "PIPE-1" in svg


# ---------------------------------------------------------------------------
# FastAPI integration
# ---------------------------------------------------------------------------


def test_app_index_renders(runs_tree: Path) -> None:
    """The index page renders the canonical project/scope/wave/case tree.

    ``runs_tree`` is a legacy (unanchored) fixture; the Phase 4B tree
    deliberately hides unanchored cases, so we layer one canonical
    project on top of it for this assertion.
    """
    from fastapi.testclient import TestClient

    from fabot.dashboard.app import create_app
    from fabot.olga.case_runner import (
        BoundaryConditions,
        CaseSpec,
        PipeSpec,
        TrendRequest,
        make_single_branch_network,
    )
    from fabot.olga.stub_adapter import StubAdapter
    from fabot.olga.wave_orchestrator import WaveCaseEntry, WaveSpec, run_wave
    from fabot.workspace import open_scope

    data = Path(__file__).parent / "data"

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
            fluid_path=data / "mini.tab",
            trends=(
                TrendRequest(name="p_in", variable="PT", location="inlet"),
                TrendRequest(name="p_out", variable="PT", location="outlet"),
            ),
        )

    open_scope(runs_tree, project="alpha-proj", scope="study", recipe="A",
               goal="arrival pressure feasibility")
    wave_dir = runs_tree / "alpha-proj" / "study" / "wave-1"
    spec = WaveSpec(
        name="wave-1",
        cases=[
            WaveCaseEntry(name="case-lo", case=_spec("case-lo")),
            WaveCaseEntry(name="case-hi", case=_spec("case-hi")),
        ],
    )
    run_wave(spec, StubAdapter(), wave_dir)

    client = TestClient(create_app(runs_root=runs_tree))
    resp = client.get("/")
    assert resp.status_code == 200
    body = resp.text
    # Tree shows project, scope, wave, and both anchored cases.
    assert "alpha-proj" in body
    assert "study" in body
    assert "wave-1" in body
    assert "case-lo" in body
    assert "case-hi" in body
    assert 'data-tree-key="project:alpha-proj"' in body
    assert 'data-tree-key="scope:alpha-proj/study"' in body
    assert 'data-tree-key="wave:alpha-proj/study/wave-1"' in body
    assert 'class="tree-case-table"' in body
    assert '<th scope="col" class="tree-col-status">Status</th>' in body
    assert '<th scope="col" class="tree-col-progress">Progress</th>' in body
    assert 'class="tree-header"' in body
    assert 'class="tree-heading-count tree-col-queued">Queued</span>' in body
    assert 'class="tree-count tree-col-total tree-total"' in body
    assert 'href="/cases/alpha-proj/study/wave-1/case-lo"' in body
    assert 'class="status status-ok"' in body
    assert "fabot.simulations.tree:" in body
    # Live OLGA processes panel still present.
    assert "Live OLGA processes" in body


def test_app_running_panel_shows_unanchored_case(tmp_path: Path) -> None:
    """A running case that is NOT anchored in the tree still shows in
    the In-flight panel, with an OLGA-ticker progress bar."""
    from fastapi.testclient import TestClient

    from fabot.dashboard.app import create_app

    runs = tmp_path / "runs"
    # No project.json/scope.json/wave.manifest.json → unanchored.
    live = runs / "loose-case"
    live.mkdir(parents=True)
    (live / "case.json").write_text("{}")
    log = live / "loose-case.live.log"
    log.write_text(
        "Elapsed simulation-time is now: 1.0 H ( 73.0% of simulation completed )\n"
    )
    import os

    now = time.time()
    os.utime(log, (now, now))

    client = TestClient(create_app(runs_root=runs))
    resp = client.get("/running")
    assert resp.status_code == 200
    body = resp.text
    assert "loose-case" in body
    assert "73%" in body
    # And the index hosts the panel.
    index = client.get("/")
    assert "In flight" in index.text


def test_app_tree_partial(runs_tree: Path) -> None:
    """`/tree` returns the tree fragment for htmx auto-refresh."""
    from fastapi.testclient import TestClient

    from fabot.dashboard.app import create_app

    client = TestClient(create_app(runs_root=runs_tree))
    resp = client.get("/tree")
    assert resp.status_code == 200
    # Empty canonical layout → empty-state message, no <table>.
    assert "tree-panel" in resp.text or "No projects yet" in resp.text


def test_app_tree_hides_superseded_wave_by_default(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from fabot.dashboard.app import create_app
    from fabot.workspace import (
        case_json_path,
        mint_case_uid,
        open_scope,
        result_json_path,
        update_relevance,
    )

    runs = tmp_path / "runs"
    open_scope(runs, project="demo", scope="study")
    for wave_name, case_name in (("wave-current", "visible-case"), ("wave-old", "old-case")):
        case_dir = runs / "demo" / "study" / wave_name / case_name
        case_dir.mkdir(parents=True)
        uid = mint_case_uid()
        case_json_path(case_dir, uid=uid).write_text(
            json.dumps({"case_uid": uid, "name": case_name}), encoding="utf-8"
        )
        result_json_path(case_dir, uid=uid).write_text(
            json.dumps({"status": "ok"}), encoding="utf-8"
        )
    update_relevance(
        runs,
        "demo/study/wave-old",
        state="superseded",
        reason="wave-current accepted",
        superseded_by=["demo/study/wave-current"],
    )

    client = TestClient(create_app(runs_root=runs))
    default = client.get("/tree")
    assert default.status_code == 200
    assert "visible-case" in default.text
    assert "old-case" not in default.text
    assert "1 stale/archive item hidden" in default.text

    archive = client.get("/tree?show_stale=1")
    assert archive.status_code == 200
    assert "old-case" in archive.text
    assert "superseded" in archive.text
    assert "demo/study/wave-current" in archive.text


def test_app_case_detail_uses_real_case_json(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from fabot.olga.case_runner import (
        BoundaryConditions,
        CaseSpec,
        PipeSpec,
        TrendRequest,
        make_single_branch_network,
    )
    from fabot.dashboard.app import create_app

    runs = tmp_path / "runs"
    case_dir = runs / "demo" / "c1"
    case_dir.mkdir(parents=True)
    fake_tab = tmp_path / "fake.tab"
    fake_tab.write_text('PVTTABLE LABEL="Fake"\n')
    spec = CaseSpec(
        name="c1",
        network=make_single_branch_network(
            (PipeSpec(length_m=1000.0, inner_diameter_m=0.20, inclination_deg=0.0),),
            BoundaryConditions(
                inlet_mass_flow_kg_s=5.0,
                inlet_temperature_C=60.0,
                outlet_pressure_pa=5_000_000.0,
            ),
        ),
        fluid_path=fake_tab,
        trends=(TrendRequest(name="p", variable="PT", location="outlet"),),
    )
    (case_dir / "case.json").write_text(spec.model_dump_json())

    client = TestClient(create_app(runs_root=runs))
    resp = client.get("/cases/demo/c1")
    assert resp.status_code == 200
    # Network panel is rendered client-side via Cytoscape; the page
    # references the lazy elements endpoint and a Cytoscape container.
    assert "/network/elements" in resp.text
    assert 'id="case-cy"' in resp.text
    # The per-branch profile SVG endpoint also responds.
    svg_resp = client.get("/cases/demo/c1/network.svg")
    assert svg_resp.status_code == 200
    assert "<svg" in svg_resp.text
    # case.json is no longer rendered inline — users download it via
    # the Files panel for inspection.
    assert "mass_flow_kg_s" not in resp.text


def test_app_rejects_path_traversal(runs_tree: Path) -> None:
    from fastapi.testclient import TestClient

    from fabot.dashboard.app import create_app

    client = TestClient(create_app(runs_root=runs_tree))
    # FastAPI normalises the URL — but we still resolve and check.
    resp = client.get("/cases/..%2f..%2fetc/passwd")
    assert resp.status_code in {400, 404}


def test_app_case_files_listing_and_download(runs_tree: Path) -> None:
    """Files panel exposes workdir artifacts; download route serves them."""
    from fastapi.testclient import TestClient

    from fabot.dashboard.app import create_app

    # Drop a fake genkey + log into the existing ok case.
    case_dir = runs_tree / "alpha" / "case-ok"
    (case_dir / "case-ok.genkey").write_text("FILES\n  PVTFILE = 'foo.tab'\nENDFILES\n")
    (case_dir / "case-ok.log").write_text("normal stop in execution\n")

    client = TestClient(create_app(runs_root=runs_tree))

    # Detail page lists the genkey with a download link
    page = client.get("/cases/alpha/case-ok")
    assert page.status_code == 200
    assert "case-ok.genkey" in page.text
    assert "/cases/alpha/case-ok/files/case-ok.genkey" in page.text

    # Download route returns the file contents
    dl = client.get("/cases/alpha/case-ok/files/case-ok.genkey")
    assert dl.status_code == 200
    assert "PVTFILE" in dl.text
    assert dl.headers["content-type"].startswith("text/plain")

    # Path-traversal in filename is rejected
    bad = client.get("/cases/alpha/case-ok/files/..%2f..%2fetc%2fpasswd")
    assert bad.status_code in {400, 404}

    # Missing file → 404
    missing = client.get("/cases/alpha/case-ok/files/does-not-exist.genkey")
    assert missing.status_code == 404


def test_app_healthz(runs_tree: Path) -> None:
    from fastapi.testclient import TestClient

    from fabot.dashboard.app import create_app

    client = TestClient(create_app(runs_root=runs_tree))
    resp = client.get("/healthz")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["runs_root_exists"] is True


# ---------------------------------------------------------------------------
# process_monitor name matcher
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    [
        "opi.exe",
        "OPI.EXE",
        "Olga-2025.1.2.exe",
        "Olga-2026.3.0.exe",
        "OlgaIntSim-2025.1.2.exe",
        "OlgaOpc-2025.1.2.exe",
        "olgaengine-2030.1.exe",
    ],
)
def test_is_olga_process_name_matches(name: str) -> None:
    assert is_olga_process_name(name)


@pytest.mark.parametrize(
    "name",
    ["", "python.exe", "notepad.exe", "olgafake.txt", "myolga.exe", "opicore.exe"],
)
def test_is_olga_process_name_rejects(name: str) -> None:
    assert not is_olga_process_name(name)
