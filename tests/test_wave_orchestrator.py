"""Smoke tests for :mod:`fabot.olga.wave_orchestrator`.

Exercises only the in-process surface — :class:`StubAdapter` stands
in for OLGA so the suite stays fast.
"""

from __future__ import annotations

import json
from pathlib import Path

from fabot.olga.case_runner import (
    BoundaryConditions,
    CaseSpec,
    PipeSpec,
    TrendRequest,
    make_single_branch_network,
)
from fabot.olga.stub_adapter import StubAdapter
from fabot.olga.wave_orchestrator import (
    WaveCaseEntry,
    WaveSpec,
    run_wave,
)
from fabot.workspace import find_case_json, find_lineage_json, find_result_json, lineage_json_path, open_scope

DATA = Path(__file__).parent / "data"


def _make_spec(name: str) -> CaseSpec:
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


def test_run_wave_serial_writes_manifest_and_results(tmp_path: Path) -> None:
    spec = WaveSpec(
        name="pilot",
        cases=[
            WaveCaseEntry(name="lo", case=_make_spec("lo")),
            WaveCaseEntry(name="hi", case=_make_spec("hi")),
        ],
    )
    wd = tmp_path / "wave"
    result = run_wave(spec, StubAdapter(), wd)

    assert result.status == "ok"
    assert result.n_ok == 2 and result.n_failed == 0
    assert (wd / "wave.manifest.json").is_file()
    for sub in ("lo", "hi"):
        assert find_case_json(wd / sub) is not None
        assert find_result_json(wd / sub) is not None
        # No canonical layout context here → manifest carries no project.
        manifest = json.loads((wd / "wave.manifest.json").read_text("utf-8"))
        assert manifest["project"] is None
        assert manifest["scope"] is None
        assert manifest["kind"] == "wave"


def test_run_wave_populates_layout_keys_under_canonical_layout(
    tmp_path: Path,
) -> None:
    runs_root = tmp_path / "runs"
    open_scope(runs_root, project="proj", scope="study-a", recipe="A")
    wd = runs_root / "proj" / "study-a" / "wave-1"

    spec = WaveSpec(
        name="wave-1",
        cases=[WaveCaseEntry(name="only", case=_make_spec("only"))],
    )
    result = run_wave(spec, StubAdapter(), wd)
    assert result.status == "ok"

    manifest = json.loads((wd / "wave.manifest.json").read_text("utf-8"))
    assert manifest["project"] == "proj"
    assert manifest["scope"] == "study-a"
    assert manifest["kind"] == "wave"

    lineage = json.loads(lineage_json_path(wd / "only").read_text("utf-8"))
    assert lineage["scope_key"] == "proj/study-a"
    assert lineage["wave_key"] == "proj/study-a/wave-1"


def test_run_wave_records_failures_without_raising(tmp_path: Path) -> None:
    class BoomAdapter(StubAdapter):
        def run_steady(self, *args, **kwargs):  # type: ignore[override]
            raise RuntimeError("opi blew up")

    spec = WaveSpec(
        name="boom",
        cases=[WaveCaseEntry(name="x", case=_make_spec("x"))],
    )
    wd = tmp_path / "wave"
    result = run_wave(spec, BoomAdapter(), wd)
    assert result.status == "failed"
    assert result.cases[0].status == "failed"
    assert "opi blew up" in (result.cases[0].error or "")
