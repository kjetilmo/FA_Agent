"""Tests for the fabot CLI."""

from __future__ import annotations

import io
import json
import sys
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace

import pytest

from fabot import cli
from fabot.olga.lineage import (
    LINEAGE_FILENAME,
    SEQUENCE_MANIFEST_FILENAME,
    read_case_lineage,
    read_sequence_manifest,
)
from fabot.olga.stub_adapter import StubAdapter
from fabot.workspace import find_case_json, find_lineage_json, find_result_json
from tests.conftest import single_branch_network_dict

DATA = Path(__file__).parent / "data"


def _case_payload(tmp_path: Path) -> dict:
    pipes = [
        {"length_m": 500.0, "inner_diameter_m": 0.20},
        {
            "length_m": 1000.0,
            "inner_diameter_m": 0.20,
            "inclination_deg": 2.0,
        },
    ]
    boundary = {
        "inlet_mass_flow_kg_s": 5.0,
        "inlet_temperature_C": 60.0,
        "inlet_gas_mass_fraction": 0.2,
        "outlet_pressure_pa": 5.0e6,
    }
    return {
        "name": "cli-case",
        "network": single_branch_network_dict(pipes, boundary),
        "fluid_path": str(DATA / "mini.tab"),
    }


# ---------------------------------------------------------------------------
# argparse plumbing
# ---------------------------------------------------------------------------


def test_parser_lists_eight_subcommands() -> None:
    parser = cli.build_parser()
    sub = next(a for a in parser._actions if a.dest == "command")
    assert set(sub.choices.keys()) == {
        "run-case",
        "estimate-pressure-drop",
        "process-bathymetry",
        "fetch-bathymetry",
        "read-array",
        "run-chain",
        "run-wave",
        "scope-open",
        "scope-close",
        "scope-status",
        "relevance-status",
        "relevance-set",
        "relevance-audit",
        "identify-critical",
        "run-profile",
        "validate-network",
        "continue-case",
        "check-numerics",
        "wave-status",
        "wave-wait",
        "log-usage",
        "lessons-index",
    }


def test_lessons_index_surfaces_implementation_followups(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    runs = tmp_path / "runs"
    project = runs / "proj"
    project.mkdir(parents=True)
    (project / "lessons-learned.md").write_text(
        "# Project Lessons\n\n"
        "## Engineering Lessons\n\n"
        "A routine thermal conclusion that should stay in the report.\n\n"
        "## Reusable Ideas / Improvements\n\n"
        "- Add a dashboard check for missing lineage sidecars.\n\n"
        "## Open Follow-Ups\n\n"
        "- Migrate the restart-file quirk into an instruction pack.\n",
        encoding="utf-8",
    )
    scope = project / "scope-a"
    scope.mkdir()
    (scope / "lessons-learned.md").write_text(
        "# Scope Lessons\n\n"
        "## Engineering Lessons\n\n"
        "Do not use untargeted nonzero restart ramps on multi-source cases.\n",
        encoding="utf-8",
    )
    args = SimpleNamespace(
        runs_root=str(runs),
        focus="implementation",
        max_chars=200,
        max_snippets_per_file=10,
        out="-",
    )

    rc = cli._cmd_lessons_index(args)

    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["n_documents"] == 2
    all_text = "\n".join(
        snippet["text"]
        for document in payload["documents"]
        for snippet in document["snippets"]
    )
    assert "dashboard check" in all_text
    assert "instruction pack" in all_text
    assert "untargeted nonzero restart ramps" in all_text
    assert "routine thermal conclusion" not in all_text


# ---------------------------------------------------------------------------
# run-case (with stub adapter to avoid live OLGA)
# ---------------------------------------------------------------------------


def test_run_case_writes_result_json(tmp_path: Path) -> None:
    case_path = tmp_path / "case.json"
    case_path.write_text(json.dumps(_case_payload(tmp_path)))
    workdir = tmp_path / "wd"
    args = SimpleNamespace(case_path=str(case_path), workdir=str(workdir), out="auto")

    rc = cli._cmd_run_case(args, adapter=StubAdapter())

    assert rc == 0
    result_path = find_result_json(workdir)
    assert result_path is not None and result_path.exists()
    payload = json.loads(result_path.read_text())
    assert payload["status"] == "ok"
    assert payload["name"] == "cli-case"
    assert "kpis" in payload


def test_run_case_returns_nonzero_on_failure(tmp_path: Path) -> None:
    bad = _case_payload(tmp_path)
    # Force a failure path: invalid fluid_path raises CaseSpec validation.
    bad["fluid_path"] = str(tmp_path / "missing.tab")
    case_path = tmp_path / "case.json"
    case_path.write_text(json.dumps(bad))
    args = SimpleNamespace(
        case_path=str(case_path),
        workdir=str(tmp_path / "wd"),
        out="auto",
    )
    with pytest.raises(ValueError):
        cli._cmd_run_case(args, adapter=StubAdapter())


def test_continue_case_creates_sibling_continuation(tmp_path: Path) -> None:
    """P1.3b: continue-case must restart from the original .rsw and
    write a new result.json into a sibling -cont/ directory without
    touching the original case dir."""
    # 1. Build + run the original case via the run-case handler. The
    #    continue-case handler reads case.json from src_dir, so the
    #    workdir and the case.json directory must match.
    src_dir = tmp_path / "wd"
    src_dir.mkdir()
    case_path = src_dir / "case.json"
    case_path.write_text(json.dumps(_case_payload(tmp_path)))
    cli._cmd_run_case(
        SimpleNamespace(case_path=str(case_path), workdir=str(src_dir),
                        out="auto"),
        adapter=StubAdapter(),
    )
    src_result_path = find_result_json(src_dir)
    assert src_result_path is not None
    src_result_before = json.loads(src_result_path.read_text())
    src_mtime_before = src_result_path.stat().st_mtime

    # 2. Continue it with --extra-time-s 7200.
    args = SimpleNamespace(
        case_dir=str(src_dir),
        extra_time_s=7200.0,
        workdir=None,
        out="auto",
    )
    rc = cli._cmd_continue_case(args, adapter=StubAdapter())
    assert rc == 0

    # 3. Continuation lands at <src_dir>-cont/.
    cont_dir = tmp_path / "wd-cont"
    cont_case_path = find_case_json(cont_dir)
    cont_result_path = find_result_json(cont_dir)
    assert cont_case_path is not None
    assert cont_result_path is not None
    cont_spec = json.loads(cont_case_path.read_text())
    assert cont_spec["name"].endswith("-cont")
    assert cont_spec["end_time_s"] == 7200.0
    assert cont_spec["restart_from"] is not None
    # Continuation must be transient (no STEADYSTATE re-seed).
    assert cont_spec["transient"] is not None

    # 4. Continuation lineage explicitly records the parent UID + snapshot.
    assert find_lineage_json(cont_dir) is not None
    lineage = read_case_lineage(cont_dir)
    assert lineage.case_key == "wd-cont"
    assert lineage.parent_case_uid == src_result_before.get("case_uid")
    assert lineage.parent_snapshot_id is not None
    assert lineage.restart_file is not None
    assert lineage.start_time_s == src_result_before["end_time_s_absolute"]
    assert lineage.status == "ok"

    manifest_path = tmp_path / SEQUENCE_MANIFEST_FILENAME
    assert manifest_path.is_file()
    manifest = read_sequence_manifest(tmp_path)
    assert manifest.status == "ok"
    assert [case.case_key for case in manifest.cases] == ["wd", "wd-cont"]
    assert manifest.cases[0].confidence == "inferred"
    assert manifest.cases[1].confidence == "explicit"

    # 5. Original case dir is untouched.
    assert find_lineage_json(src_dir) is None
    src_result_after = json.loads(src_result_path.read_text())
    assert src_result_after == src_result_before
    assert src_result_path.stat().st_mtime == src_mtime_before


# ---------------------------------------------------------------------------
# estimate-pressure-drop
# ---------------------------------------------------------------------------


def test_estimate_pressure_drop_writes_to_stdout(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    case_path = tmp_path / "case.json"
    case_path.write_text(json.dumps(_case_payload(tmp_path)))
    args = SimpleNamespace(case_path=str(case_path), rho=1000.0, mu=1.0e-3, out="-")

    rc = cli._cmd_estimate_pressure_drop(args)

    assert rc == 0
    out = capsys.readouterr().out
    payload = json.loads(out)
    assert payload["dp_total_pa"] > 0.0
    assert len(payload["per_segment"]) == 2
    assert payload["assumptions"]["mixture_density_kg_m3"] == 1000.0


def test_estimate_pressure_drop_writes_to_file(tmp_path: Path) -> None:
    case_path = tmp_path / "case.json"
    case_path.write_text(json.dumps(_case_payload(tmp_path)))
    out_path = tmp_path / "estimate.json"
    args = SimpleNamespace(case_path=str(case_path), rho=1000.0, mu=1.0e-3, out=str(out_path))

    cli._cmd_estimate_pressure_drop(args)

    payload = json.loads(out_path.read_text())
    assert payload["dp_total_pa"] > 0.0


# ---------------------------------------------------------------------------
# validate-network
# ---------------------------------------------------------------------------


def test_validate_network_ok(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    case_path = tmp_path / "case.json"
    case_path.write_text(json.dumps(_case_payload(tmp_path)))
    args = SimpleNamespace(case_path=str(case_path), out="-")
    rc = cli._cmd_validate_network(args)
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["summary"]["n_branches"] >= 1
    assert payload["summary"]["total_length_m"] > 0


def test_validate_network_reports_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    bad = {"name": "bad", "fluid_path": "missing.tab"}  # missing network
    case_path = tmp_path / "bad.json"
    case_path.write_text(json.dumps(bad))
    args = SimpleNamespace(case_path=str(case_path), out="-")
    rc = cli._cmd_validate_network(args)
    assert rc == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["errors"]


# ---------------------------------------------------------------------------
# process-bathymetry
# ---------------------------------------------------------------------------


def test_process_bathymetry_round_trip(tmp_path: Path) -> None:
    inp = {
        "distance_m": [0, 100, 200, 300, 400, 500, 600, 700, 800, 900, 1000],
        "elevation_m": [-150, -150, -148, -145, -147, -150, -152, -155, -158, -160, -161],
        "segment_target_length_m": 250,
    }
    inp_path = tmp_path / "bath.json"
    inp_path.write_text(json.dumps(inp))
    out_path = tmp_path / "out.json"
    args = SimpleNamespace(input_path=str(inp_path), out=str(out_path))

    rc = cli._cmd_process_bathymetry(args)

    assert rc == 0
    payload = json.loads(out_path.read_text())
    assert payload["n_segments"] == len(payload["pipes"]) > 0
    assert payload["total_length_m"] > 0
    for pipe in payload["pipes"]:
        assert pipe["length_m"] > 0
        assert pipe["inner_diameter_m"] > 0


def test_process_bathymetry_rejects_missing_keys(tmp_path: Path) -> None:
    inp_path = tmp_path / "bad.json"
    inp_path.write_text(json.dumps({"distance_m": [0, 1]}))
    args = SimpleNamespace(input_path=str(inp_path), out="-")
    with pytest.raises(ValueError, match="distance_m and elevation_m"):
        cli._cmd_process_bathymetry(args)


# ---------------------------------------------------------------------------
# fetch-bathymetry
# ---------------------------------------------------------------------------


class _StubSampler:
    source = "stub:cli-test"

    def sample(self, lons, lats):
        import numpy as np
        return -100.0 - 0.001 * np.arange(lons.size, dtype=float)


def test_fetch_bathymetry_round_trip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "fabot.cli.build_sampler",
        lambda backend, **_: _StubSampler(),
    )
    inp = {
        "waypoints": [
            {"longitude_deg": 0.0, "latitude_deg": 60.0},
            {"longitude_deg": 0.05, "latitude_deg": 60.0},
        ],
        "spacing_m": 500.0,
        "backend": "opentopodata",
    }
    inp_path = tmp_path / "wp.json"
    inp_path.write_text(json.dumps(inp))
    out_path = tmp_path / "fetched.json"
    args = SimpleNamespace(input_path=str(inp_path), out=str(out_path))

    rc = cli._cmd_fetch_bathymetry(args)

    assert rc == 0
    payload = json.loads(out_path.read_text())
    assert set(payload.keys()) == {"process_bathymetry_input", "meta"}
    assert payload["meta"]["source"] == "stub:cli-test"
    assert payload["meta"]["requested_spacing_m"] == 500.0
    chain_in = payload["process_bathymetry_input"]
    assert len(chain_in["distance_m"]) == len(chain_in["elevation_m"]) > 2

    # Chain straight into process-bathymetry (the whole point).
    chain_path = tmp_path / "chain.json"
    chain_path.write_text(json.dumps(chain_in))
    pb_out = tmp_path / "pb.json"
    rc2 = cli._cmd_process_bathymetry(
        SimpleNamespace(input_path=str(chain_path), out=str(pb_out))
    )
    assert rc2 == 0
    assert json.loads(pb_out.read_text())["n_segments"] > 0


def test_fetch_bathymetry_rejects_short_waypoints(tmp_path: Path) -> None:
    inp_path = tmp_path / "bad.json"
    inp_path.write_text(
        json.dumps({"waypoints": [{"longitude_deg": 0.0, "latitude_deg": 0.0}]})
    )
    args = SimpleNamespace(input_path=str(inp_path), out="-")
    with pytest.raises(ValueError, match="at least 2"):
        cli._cmd_fetch_bathymetry(args)


def test_fetch_bathymetry_unknown_backend(tmp_path: Path) -> None:
    inp_path = tmp_path / "bad.json"
    inp_path.write_text(
        json.dumps(
            {
                "waypoints": [
                    {"longitude_deg": 0.0, "latitude_deg": 60.0},
                    {"longitude_deg": 0.01, "latitude_deg": 60.0},
                ],
                "backend": "nope",
            }
        )
    )
    args = SimpleNamespace(input_path=str(inp_path), out="-")
    with pytest.raises(ValueError, match="unknown backend"):
        cli._cmd_fetch_bathymetry(args)


# ---------------------------------------------------------------------------
# read-array
# ---------------------------------------------------------------------------


def test_read_array_pages_csv_rows(tmp_path: Path) -> None:
    csv_path = tmp_path / "trend.csv"
    csv_path.write_text("time_s,PT\n0.0,1.0e7\n10.0,9.99e6\n20.0,9.98e6\n", encoding="utf-8")
    args = SimpleNamespace(path=str(csv_path), start=1, count=10, out="-")
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = cli._cmd_read_array(args)
    assert rc == 0
    payload = json.loads(buf.getvalue())
    assert payload["columns"] == ["time_s", "PT"]
    assert payload["n_rows"] == 3
    assert payload["start"] == 1
    assert payload["rows"] == [[10.0, 9.99e6], [20.0, 9.98e6]]


def test_read_array_missing_file_raises(tmp_path: Path) -> None:
    args = SimpleNamespace(path=str(tmp_path / "nope.csv"), start=0, count=10, out="-")
    with pytest.raises(FileNotFoundError):
        cli._cmd_read_array(args)


# ---------------------------------------------------------------------------
# run-chain
# ---------------------------------------------------------------------------


def test_run_chain_writes_chain_result_json(tmp_path: Path) -> None:
    cooldown = {
        **_case_payload(tmp_path),
        "name": "cooldown",
        "end_time_s": 600.0,
        "transient": {
            "schedule": [
                {"time_s": 0.0},
                {"time_s": 600.0, "inlet_mass_flow_kg_s": 0.0},
            ]
        },
    }
    chain_payload = {
        "name": "smoke-chain",
        "cases": [_case_payload(tmp_path) | {"name": "seed"}, cooldown],
    }
    chain_path = tmp_path / "chain.json"
    chain_path.write_text(json.dumps(chain_payload))
    workdir_root = tmp_path / "wd"
    args = SimpleNamespace(
        chain_path=str(chain_path),
        workdir_root=str(workdir_root),
        out="auto",
    )
    rc = cli._cmd_run_chain(args, adapter=StubAdapter())
    assert rc == 0
    result_path = workdir_root / "chain_result.json"
    assert result_path.exists()
    payload = json.loads(result_path.read_text())
    assert payload["status"] == "ok"
    assert payload["chain_end_time_s"] == 600.0 + 600.0
    assert len(payload["cases"]) == 2
    # Auto-wired restart parent on the second case.
    assert payload["cases"][1]["restart_parent"] == payload["cases"][0]["restart_file"]


# ---------------------------------------------------------------------------
# top-level main()
# ---------------------------------------------------------------------------


def test_main_surfaces_errors_as_json_on_stderr(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli.main([
        "read-array",
        str(tmp_path / "missing.csv"),
    ])
    assert rc == 2
    err = capsys.readouterr().err
    payload = json.loads(err)
    assert payload["error"] == "FileNotFoundError"
    assert "missing.csv" in payload["message"]


# ---------------------------------------------------------------------------
# check-numerics
# ---------------------------------------------------------------------------


_OUT_TAIL_FOR_CLI = """\
     ****************  NORMAL STOP IN EXECUTION  ****************



  TIME STEP INFORMATION
  *********************

  NUMBER OF TIME STEPS:  100
  RUN TIME STEP AGAIN:   0
  AVERAGE TIME STEP:     1.0000
  MAXIMUM TIME STEP:     1.0000 s
  MINIMUM TIME STEP:     1.0000 s
  TOTAL SIMULATED TIME: 100.0000 s


  TIMING INFORMATION
  *********************

  TOTAL EXECUTION TIME:   1.0000 s
  SIMULATION TIME:        0.5000 s
"""


def test_check_numerics_writes_numerics_json_in_case_dir(tmp_path: Path) -> None:
    case_dir = tmp_path / "case-1"
    case_dir.mkdir()
    (case_dir / "case.out").write_text(_OUT_TAIL_FOR_CLI, encoding="utf-8")

    args = SimpleNamespace(case_dir=str(case_dir), out="auto")
    rc = cli._cmd_check_numerics(args)

    assert rc == 0
    out = case_dir / "numerics.json"
    assert out.exists()
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["verdict"] == "ok"
    assert payload["n_time_steps"] == 100
    assert "TIME STEP INFORMATION" in payload["time_step_excerpt"]


def test_check_numerics_streams_to_stdout(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    case_dir = tmp_path / "case-2"
    case_dir.mkdir()
    (case_dir / "case.out").write_text(_OUT_TAIL_FOR_CLI, encoding="utf-8")

    rc = cli.main(["check-numerics", str(case_dir), "--out", "-"])

    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["verdict"] == "ok"
    assert payload["walltime_per_simsec"] == pytest.approx(0.01)


def test_check_numerics_rejects_missing_dir(tmp_path: Path) -> None:
    args = SimpleNamespace(case_dir=str(tmp_path / "nope"), out="-")
    with pytest.raises(FileNotFoundError):
        cli._cmd_check_numerics(args)


def test_check_numerics_unknown_when_dir_has_no_logs(tmp_path: Path) -> None:
    case_dir = tmp_path / "empty"
    case_dir.mkdir()
    args = SimpleNamespace(case_dir=str(case_dir), out="auto")
    rc = cli._cmd_check_numerics(args)
    assert rc == 0
    payload = json.loads((case_dir / "numerics.json").read_text(encoding="utf-8"))
    assert payload["verdict"] == "unknown"


# ---------------------------------------------------------------------------
# wave-status
# ---------------------------------------------------------------------------


def test_wave_status_cli_streams_status_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from fabot.olga.wave_runner import PlannedCase, write_manifest

    case_dir = tmp_path / "case-1"
    case_dir.mkdir()
    (case_dir / "case.json").write_text("{}", encoding="utf-8")
    (case_dir / "result.json").write_text(
        json.dumps({
            "name": "case-1",
            "status": "ok",
            "workdir": str(case_dir),
            "duration_s": 0.5,
            "kpis": {"arrival_pressure_bar": 42.0},
            "olga_messages": [],
        }),
        encoding="utf-8",
    )
    write_manifest(
        tmp_path, name="w", kind="profile",
        cases=[PlannedCase(name="case-1", case_dir=str(case_dir))],
    )

    rc = cli.main(["wave-status", str(tmp_path)])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["all_done"] is True
    assert payload["n_done"] == 1
    assert payload["done"][0]["kpis"] == {"arrival_pressure_bar": 42.0}


def test_wave_status_cli_rejects_missing_workdir(tmp_path: Path) -> None:
    args = SimpleNamespace(workdir=str(tmp_path / "nope"), out="-")
    with pytest.raises(FileNotFoundError):
        cli._cmd_wave_status(args)


def test_wave_status_cli_surfaces_missing_manifest_as_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc = cli.main(["wave-status", str(tmp_path)])
    assert rc == 2
    err = json.loads(capsys.readouterr().err)
    assert err["error"] == "FileNotFoundError"


def test_scope_open_close_status_cli_roundtrip(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    runs_root = tmp_path / "runs"

    rc = cli.main([
        "scope-open",
        "--project", "demo",
        "--scope", "study-a",
        "--recipe", "A",
        "--goal", "smoke",
        "--runs-root", str(runs_root),
    ])
    assert rc == 0
    opened = json.loads(capsys.readouterr().out)
    assert opened["status"] == "open"
    assert opened["project"] == "demo"
    assert (runs_root / "demo" / "project.json").is_file()
    assert (runs_root / "demo" / "study-a" / "scope.json").is_file()

    rc = cli.main([
        "scope-status",
        "--project", "demo",
        "--scope", "study-a",
        "--runs-root", str(runs_root),
    ])
    assert rc == 0
    assert json.loads(capsys.readouterr().out)["status"] == "open"

    rc = cli.main([
        "scope-close",
        "--project", "demo",
        "--scope", "study-a",
        "--summary", "done",
        "--runs-root", str(runs_root),
    ])
    assert rc == 0
    closed = json.loads(capsys.readouterr().out)
    assert closed["status"] == "closed"
    assert closed["summary"] == "done"


def test_scope_status_cli_missing_scope_returns_nonzero(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc = cli.main([
        "scope-status",
        "--project", "ghost",
        "--scope", "nope",
        "--runs-root", str(tmp_path),
    ])
    assert rc == 1
    assert "no scope.json" in capsys.readouterr().err


def test_relevance_cli_status_defaults_to_current(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc = cli.main([
        "relevance-status",
        "--key", "demo/study-a",
        "--runs-root", str(tmp_path / "runs"),
    ])

    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["level"] == "scope"
    assert payload["state"] == "current"
    assert payload["key"] == "demo/study-a"


def test_relevance_cli_set_roundtrip_and_audit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    runs_root = tmp_path / "runs"
    rc = cli.main([
        "relevance-set",
        "--key", "demo/study-a/wave-1",
        "--state", "superseded",
        "--tag", "pilot",
        "--reason", "wave-2 accepted",
        "--superseded-by", "demo/study-a/wave-2",
        "--updated-by", "pytest",
        "--runs-root", str(runs_root),
    ])
    assert rc == 0
    written = json.loads(capsys.readouterr().out)
    assert written["level"] == "wave"
    assert written["state"] == "superseded"
    assert written["tags"] == ["pilot"]

    rc = cli.main([
        "relevance-status",
        "--key", "demo/study-a/wave-1",
        "--runs-root", str(runs_root),
    ])
    assert rc == 0
    assert json.loads(capsys.readouterr().out)["superseded_by"] == [
        "demo/study-a/wave-2"
    ]

    rc = cli.main([
        "relevance-audit",
        "--project", "demo",
        "--runs-root", str(runs_root),
    ])
    assert rc == 0
    audit = json.loads(capsys.readouterr().out)
    assert audit["status"] == "ok"
    assert audit["n_hidden"] == 1
