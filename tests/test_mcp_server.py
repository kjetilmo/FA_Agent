"""Smoke test for the MCP server wiring."""

from __future__ import annotations

import json
from pathlib import Path

import anyio

from fabot.mcp.server import build_server
from tests.conftest import single_branch_network_dict

DATA = Path(__file__).parent / "data"


def test_server_exposes_eight_tools() -> None:
    server = build_server()
    tools = anyio.run(server.list_tools)
    names = sorted(t.name for t in tools)
    assert names == [
        "check_numerics",
        "estimate_pressure_drop",
        "fetch_bathymetry",
        "identify_critical_points",
        "process_bathymetry",
        "read_array",
        "run_case",
        "run_chain",
        "run_profile",
        "run_wave",
        "scope_close",
        "scope_open",
        "scope_status",
        "validate_network",
        "wave_status",
        "wave_wait",
    ]


def test_run_case_tool_description_documents_schema() -> None:
    server = build_server()
    tools = anyio.run(server.list_tools)
    by_name = {t.name: t for t in tools}
    desc = by_name["run_case"].description or ""
    for token in ("network", "fluid_path", "sources", "scalars", "profiles", "trends"):
        assert token in desc


def test_check_numerics_tool_documents_verdict_shape() -> None:
    server = build_server()
    tools = anyio.run(server.list_tools)
    by_name = {t.name: t for t in tools}
    desc = by_name["check_numerics"].description or ""
    for token in (
        "case_dir",
        "verdict",
        "ok",
        "warn",
        "fail",
        "unknown",
        "walltime_per_simsec",
        "time_step_excerpt",
    ):
        assert token in desc, token


def test_check_numerics_tool_invokes_evaluate_numerics(tmp_path: Path) -> None:
    """End-to-end: register tool, call it via the MCP dispatch, verify
    it returns a NumericsHealth-shaped dict for a fake case dir."""
    (tmp_path / "case.out").write_text(
        "     ****************  NORMAL STOP IN EXECUTION  ****************\n\n"
        "  TIME STEP INFORMATION\n"
        "  *********************\n"
        "  NUMBER OF TIME STEPS:  10\n"
        "  RUN TIME STEP AGAIN:   0\n"
        "  AVERAGE TIME STEP:     1.0\n"
        "  MAXIMUM TIME STEP:     1.0 s\n"
        "  MINIMUM TIME STEP:     1.0 s\n"
        "  TOTAL SIMULATED TIME:  10.0 s\n"
        "\n"
        "  TIMING INFORMATION\n"
        "  *********************\n"
        "  TOTAL EXECUTION TIME:   0.5 s\n"
        "  SIMULATION TIME:        0.4 s\n",
        encoding="utf-8",
    )
    server = build_server()
    result = anyio.run(
        server.call_tool, "check_numerics", {"case_dir": str(tmp_path)}
    )
    # FastMCP returns a (content, structured) tuple from call_tool.
    structured = result[1] if isinstance(result, tuple) else result
    assert structured["verdict"] == "ok"
    assert structured["n_time_steps"] == 10
    assert "TIME STEP INFORMATION" in structured["time_step_excerpt"]


def test_wave_status_tool_documents_streaming_pattern() -> None:
    server = build_server()
    tools = anyio.run(server.list_tools)
    by_name = {t.name: t for t in tools}
    desc = by_name["wave_status"].description or ""
    for token in (
        "workdir",
        "queued",
        "running",
        "done",
        "failed",
        "all_done",
        "wave_status",
        "async",
    ):
        assert token in desc, token


def test_wave_status_tool_returns_structured_snapshot(tmp_path: Path) -> None:
    from fabot.olga.wave_runner import PlannedCase, write_manifest

    case_dir = tmp_path / "case-x"
    case_dir.mkdir()
    (case_dir / "case.json").write_text("{}", encoding="utf-8")
    (case_dir / "result.json").write_text(
        json.dumps({
            "name": "case-x",
            "status": "ok",
            "workdir": str(case_dir),
            "duration_s": 1.0,
            "kpis": {"arrival_pressure_bar": 33.0},
            "olga_messages": [],
        }),
        encoding="utf-8",
    )
    write_manifest(
        tmp_path, name="mcp-wave", kind="profile",
        cases=[PlannedCase(name="case-x", case_dir=str(case_dir))],
    )

    server = build_server()
    result = anyio.run(
        server.call_tool, "wave_status", {"workdir": str(tmp_path)}
    )
    structured = result[1] if isinstance(result, tuple) else result
    assert structured["all_done"] is True
    assert structured["n_done"] == 1
    assert structured["done"][0]["name"] == "case-x"
    assert structured["done"][0]["kpis"] == {"arrival_pressure_bar": 33.0}


def test_estimate_pressure_drop_tool_runs() -> None:
    server = build_server()
    case = {
        "name": "dw-smoke",
        "network": single_branch_network_dict(
            [{"length_m": 1000.0, "inner_diameter_m": 0.2}],
            {
                "inlet_mass_flow_kg_s": 10.0,
                "inlet_temperature_C": 20.0,
                "inlet_gas_mass_fraction": 0.5,
                "outlet_pressure_pa": 5.0e6,
            },
        ),
        "fluid_path": str(DATA / "mini.tab"),
    }
    arguments = {
        "case": case,
        "mixture_density_kg_m3": 1000.0,
        "mixture_viscosity_pa_s": 1.0e-3,
    }
    result = anyio.run(server.call_tool, "estimate_pressure_drop", arguments)
    # FastMCP returns a (content, structured) tuple; structured is the dict.
    if isinstance(result, tuple):
        structured = result[1]
    else:
        structured = result
    if isinstance(structured, str):
        structured = json.loads(structured)
    assert isinstance(structured, dict)
    assert structured["dp_total_pa"] > 0.0
    assert structured["dp_hydrostatic_pa"] == 0.0
    assert len(structured["per_segment"]) == 1
    assert structured["assumptions"]["mixture_density_kg_m3"] == 1000.0


def test_estimate_pressure_drop_tool_description_documents_assumptions() -> None:
    server = build_server()
    tools = anyio.run(server.list_tools)
    by_name = {t.name: t for t in tools}
    desc = by_name["estimate_pressure_drop"].description or ""
    for token in (
        "single-phase",
        "mixture_density_kg_m3",
        "mixture_viscosity_pa_s",
        "Swamee",
    ):
        assert token in desc


def test_scope_open_close_status_roundtrip_via_mcp(tmp_path: Path) -> None:
    server = build_server()
    runs_root = tmp_path / "runs"

    opened = anyio.run(
        server.call_tool,
        "scope_open",
        {
            "project": "demo",
            "scope": "study-a",
            "recipe": "A",
            "goal": "smoke",
            "runs_root": str(runs_root),
        },
    )
    opened_payload = opened[1] if isinstance(opened, tuple) else opened
    if isinstance(opened_payload, str):
        opened_payload = json.loads(opened_payload)
    assert opened_payload["status"] == "open"
    assert opened_payload["project"] == "demo"
    assert opened_payload["recipe"] == "A"
    assert (runs_root / "demo" / "project.json").is_file()
    assert (runs_root / "demo" / "study-a" / "scope.json").is_file()

    status = anyio.run(
        server.call_tool,
        "scope_status",
        {
            "project": "demo",
            "scope": "study-a",
            "runs_root": str(runs_root),
        },
    )
    status_payload = status[1] if isinstance(status, tuple) else status
    if isinstance(status_payload, str):
        status_payload = json.loads(status_payload)
    assert status_payload["status"] == "open"

    closed = anyio.run(
        server.call_tool,
        "scope_close",
        {
            "project": "demo",
            "scope": "study-a",
            "summary": "done",
            "runs_root": str(runs_root),
        },
    )
    closed_payload = closed[1] if isinstance(closed, tuple) else closed
    if isinstance(closed_payload, str):
        closed_payload = json.loads(closed_payload)
    assert closed_payload["status"] == "closed"
    assert closed_payload["summary"] == "done"
