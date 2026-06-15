"""Tests for the chain runner — restart wiring, timeline, stitching."""

from __future__ import annotations

import csv
from pathlib import Path

import pytest

from fabot.olga.case_runner import (
    BoundaryConditions,
    CaseSpec,
    PipeSpec,
    TransientSpec,
    TransientStep,
    TrendRequest,
    make_single_branch_network,
)
from fabot.olga.chain_runner import ChainResult, ChainSpec, run_chain
from fabot.olga.lineage import (
    LINEAGE_FILENAME,
    SEQUENCE_MANIFEST_FILENAME,
    read_case_lineage,
    read_sequence_manifest,
)
from fabot.olga.stub_adapter import StubAdapter
from fabot.workspace import find_case_json, find_lineage_json, find_result_json

DATA = Path(__file__).parent / "data"


def _bc() -> BoundaryConditions:
    return BoundaryConditions(
        inlet_mass_flow_kg_s=5.0,
        inlet_temperature_C=60.0,
        inlet_gas_mass_fraction=0.2,
        outlet_pressure_pa=5.0e6,
    )


def _pipes() -> tuple[PipeSpec, ...]:
    return (
        PipeSpec(length_m=500.0, inner_diameter_m=0.20),
        PipeSpec(length_m=1000.0, inner_diameter_m=0.20, inclination_deg=2.0),
    )


def _steady(name: str = "seed") -> CaseSpec:
    return CaseSpec(
        name=name,
        network=make_single_branch_network(_pipes(), _bc()),
        fluid_path=DATA / "mini.tab",
        end_time_s=300.0,
        trends=(TrendRequest(name="p_in_t", variable="PT", location="inlet"),),
    )


def _transient(name: str, *, end_time_s: float = 600.0) -> CaseSpec:
    return CaseSpec(
        name=name,
        network=make_single_branch_network(_pipes(), _bc()),
        fluid_path=DATA / "mini.tab",
        end_time_s=end_time_s,
        trends=(TrendRequest(name="p_in_t", variable="PT", location="inlet"),),
        transient=TransientSpec(
            schedule=(
                TransientStep(time_s=0.0),
                TransientStep(time_s=end_time_s, inlet_mass_flow_kg_s=0.0),
            )
        ),
    )


def test_chain_rejects_non_transient_after_first() -> None:
    with pytest.raises(ValueError):
        ChainSpec(cases=(_steady("a"), _steady("b")))


def test_chain_rejects_topology_mismatch() -> None:
    """Restart-driven chains require identical topology across cases."""
    seed = _steady("seed")
    # Build a transient case with a *different* pipe length — same shape,
    # different geometry.
    different_pipes = (
        PipeSpec(length_m=750.0, inner_diameter_m=0.20),  # was 500
        PipeSpec(length_m=1000.0, inner_diameter_m=0.20, inclination_deg=2.0),
    )
    bad = CaseSpec(
        name="bad",
        network=make_single_branch_network(different_pipes, _bc()),
        fluid_path=DATA / "mini.tab",
        end_time_s=600.0,
        trends=(TrendRequest(name="p_in_t", variable="PT", location="inlet"),),
        transient=TransientSpec(
            schedule=(TransientStep(time_s=0.0),
                      TransientStep(time_s=600.0, inlet_mass_flow_kg_s=0.0)),
        ),
    )
    with pytest.raises(ValueError, match="topology"):
        ChainSpec(cases=(seed, bad))


def test_chain_runs_and_wires_restart(tmp_path: Path) -> None:
    chain = ChainSpec(
        name="cool-then-warm",
        cases=(_steady("seed"), _transient("cooldown", end_time_s=600.0)),
    )
    result = run_chain(chain, StubAdapter(), tmp_path)

    assert isinstance(result, ChainResult)
    assert result.status == "ok"
    assert len(result.cases) == 2

    seed, cool = result.cases
    # Seed run: standalone, end at its own end_time.
    assert seed.start_time_s == 0.0
    assert seed.end_time_s_absolute == 300.0
    assert seed.restart_file is not None
    assert seed.restart_parent is None

    # Child run: auto-wired to consume the seed's .rsw.
    assert cool.restart_parent == seed.restart_file
    assert cool.start_time_s == 300.0
    assert cool.end_time_s_absolute == 900.0
    assert result.chain_end_time_s == 900.0

    # Per-case metadata files (regression for Phase-12 chain.py fix):
    # the dashboard's runs_index walks for case.json + result.json under
    # each subdir, so without these files chain cases were invisible.
    for sub in result.cases:
        sub_wd = Path(sub.workdir)
        assert find_case_json(sub_wd) is not None, (
            f"chain subdir {sub_wd} missing case.json"
        )
        assert find_result_json(sub_wd) is not None, (
            f"chain subdir {sub_wd} missing result.json"
        )
        assert find_lineage_json(sub_wd) is not None, (
            f"chain subdir {sub_wd} missing lineage.json"
        )

    manifest_path = tmp_path / SEQUENCE_MANIFEST_FILENAME
    assert manifest_path.is_file()
    manifest = read_sequence_manifest(tmp_path)
    assert manifest.status == "ok"
    assert manifest.sequence_label == "cool-then-warm"
    assert manifest.chain_end_time_s == 900.0
    assert [case.case_key for case in manifest.cases] == [
        "00-seed",
        "01-cooldown",
    ]

    seed_lineage = read_case_lineage(Path(seed.workdir))
    cool_lineage = read_case_lineage(Path(cool.workdir))
    assert seed_lineage.parent_case_uid is None
    assert seed_lineage.parent_snapshot_id is None
    assert seed_lineage.restart_file == seed.restart_file
    assert seed_lineage.start_time_s == 0.0
    assert cool_lineage.parent_case_uid == seed_lineage.case_uid
    assert cool_lineage.parent_snapshot_id is not None
    assert cool_lineage.restart_file == cool.restart_file
    assert cool_lineage.start_time_s == seed.end_time_s_absolute
    assert cool_lineage.end_time_s_absolute == cool.end_time_s_absolute
    assert cool_lineage.topology_signature == seed_lineage.topology_signature


def test_chain_writes_stitched_trend_csv(tmp_path: Path) -> None:
    chain = ChainSpec(
        name="stitch",
        cases=(_transient("a", end_time_s=300.0), _transient("b", end_time_s=600.0)),
    )
    result = run_chain(chain, StubAdapter(), tmp_path)
    assert result.status == "ok"
    # The stub adapter does not produce a .tpl, so per-case trend CSVs are
    # empty (run_case writes a header-only CSV with note 'no .tpl produced.').
    # The chain runner still creates a stitched_trend_<name>.csv at the root
    # for any trend name common to every case — header only in that case.
    assert "p_in_t" in result.stitched_trends
    ref = result.stitched_trends["p_in_t"]
    assert Path(ref.path).is_file()
    with Path(ref.path).open() as fh:
        reader = csv.reader(fh)
        header = next(reader)
        rows = list(reader)
    assert header == ["time_s", "case_index", "PT"]
    # Rows may be empty under the stub; what matters is that the file was
    # created with the right header and the ArrayRef columns line up.
    assert ref.columns == ("time_s", "case_index", "PT")
    assert ref.n_rows == len(rows)


def test_chain_stops_on_failure(tmp_path: Path) -> None:
    class FailSecond(StubAdapter):
        _calls = {"n": 0}

        def run_transient(self, case, *, workdir):  # type: ignore[override]
            self._calls["n"] += 1
            if self._calls["n"] >= 2:
                raise RuntimeError("simulated OLGA failure")
            return super().run_transient(case, workdir=workdir)

    chain = ChainSpec(
        cases=(_transient("a"), _transient("b"), _transient("c")),
    )
    result = run_chain(chain, FailSecond(), tmp_path)
    assert result.status == "failed"
    # Two cases attempted; the second is the failure.
    assert len(result.cases) == 2
    assert result.cases[0].status == "ok"
    assert result.cases[1].status == "failed"
    manifest = read_sequence_manifest(tmp_path)
    assert manifest.status == "failed"
    assert [case.status for case in manifest.cases] == ["ok", "failed"]
    assert find_lineage_json(Path(result.cases[1].workdir)) is not None


def test_chain_refuses_to_autowire_missing_parent_restart(
    tmp_path: Path,
) -> None:
    from dataclasses import replace

    class NoRestartAdapter(StubAdapter):
        def run_steady(self, case, *, workdir):  # type: ignore[override]
            result = super().run_steady(case, workdir=workdir)
            return replace(result, raw_outputs={})

    chain = ChainSpec(
        name="broken-restart",
        cases=(_steady("seed"), _transient("child", end_time_s=600.0)),
    )

    result = run_chain(chain, NoRestartAdapter(), tmp_path)

    assert result.status == "failed"
    assert [case.status for case in result.cases] == ["ok", "failed"]
    assert "restart continuity" in (result.cases[1].error or "")
    assert "restart_file" in (result.cases[1].error or "")


def test_chain_explicit_fields_are_preserved(tmp_path: Path) -> None:
    """If the user explicitly sets restart_from / start_time_s on a child
    case, the auto-wiring must not overwrite them."""
    rsw = tmp_path / "external.rsw"
    rsw.write_bytes(b"")
    explicit_child = CaseSpec(
        name="child",
        network=make_single_branch_network(_pipes(), _bc()),
        fluid_path=DATA / "mini.tab",
        end_time_s=120.0,
        restart_from=rsw,
        start_time_s=10_000.0,
        transient=TransientSpec(
            schedule=(TransientStep(time_s=0.0),)
        ),
    )
    chain = ChainSpec(cases=(_transient("seed", end_time_s=60.0), explicit_child))
    result = run_chain(chain, StubAdapter(), tmp_path)
    assert result.status == "ok"
    child = result.cases[1]
    # User's explicit values win over the chain's auto-wiring.
    assert child.restart_parent == str(rsw.resolve())
    assert child.start_time_s == 10_000.0
    assert child.end_time_s_absolute == 10_000.0 + 120.0


def test_stitch_trends_concatenates_in_absolute_time(tmp_path: Path) -> None:
    """Direct test of the stitching helper with handcrafted per-case CSVs
    so we can verify the timeline assembly without depending on a real
    .tpl from OLGA (the stub adapter doesn't produce one)."""
    from fabot.olga.case_runner import ArrayRef, CaseResult
    from fabot.olga.chain_runner import _stitch_trends

    # Case 0: 0, 100, 200 s
    csv_a = tmp_path / "trend_p_in_t_a.csv"
    csv_a.write_text("time_s,PT\n0.0,1.0e7\n100.0,0.99e7\n200.0,0.98e7\n")
    # Case 1: 200, 300, 400 s — first sample coincides with case 0's last
    # and must be deduplicated.
    csv_b = tmp_path / "trend_p_in_t_b.csv"
    csv_b.write_text("time_s,PT\n200.0,0.98e7\n300.0,0.97e7\n400.0,0.96e7\n")

    def _ref(p: Path, n: int) -> ArrayRef:
        return ArrayRef(path=str(p), columns=("time_s", "PT"), n_rows=n, preview=())

    case_a = CaseResult(
        name="a", status="ok", workdir=str(tmp_path), duration_s=0.0,
        mode="transient", trends={"p_in_t": _ref(csv_a, 3)},
        start_time_s=0.0, end_time_s_absolute=200.0,
    )
    case_b = CaseResult(
        name="b", status="ok", workdir=str(tmp_path), duration_s=0.0,
        mode="transient", trends={"p_in_t": _ref(csv_b, 3)},
        start_time_s=200.0, end_time_s_absolute=400.0,
    )
    out_root = tmp_path / "out"
    out_root.mkdir()
    stitched = _stitch_trends([case_a, case_b], out_root)
    assert "p_in_t" in stitched
    ref = stitched["p_in_t"]
    with Path(ref.path).open() as fh:
        reader = csv.reader(fh)
        header = next(reader)
        rows = list(reader)
    assert header == ["time_s", "case_index", "PT"]
    times = [float(r[0]) for r in rows]
    cases = [int(r[1]) for r in rows]
    # 5 rows, not 6: the join sample at t=200 from case 1 was dropped.
    assert len(rows) == 5
    assert times == [0.0, 100.0, 200.0, 300.0, 400.0]
    assert cases == [0, 0, 0, 1, 1]


def test_stitch_trends_dedups_accumulating_restart_csvs(tmp_path: Path) -> None:
    """Real-OLGA behaviour: every transient restart **appends** to the
    trend ``.tpl``, so case N's per-case CSV contains the full chain
    history up to its end. The stitcher must drop the duplicated prior
    history and assign each kept row to the case that produced it.
    """
    from fabot.olga.case_runner import ArrayRef, CaseResult
    from fabot.olga.chain_runner import _stitch_trends

    # Case 0 (steady seed) — independent file [0..200].
    csv_a = tmp_path / "trend_p_in_t_a.csv"
    csv_a.write_text("time_s,PT\n0.0,1.0e7\n100.0,0.99e7\n200.0,0.98e7\n")
    # Case 1 — accumulating: contains case 0's data PLUS its own.
    csv_b = tmp_path / "trend_p_in_t_b.csv"
    csv_b.write_text(
        "time_s,PT\n0.0,1.0e7\n100.0,0.99e7\n200.0,0.98e7\n"
        "300.0,0.97e7\n400.0,0.96e7\n"
    )
    # Case 2 — accumulates everything again [0..600].
    csv_c = tmp_path / "trend_p_in_t_c.csv"
    csv_c.write_text(
        "time_s,PT\n0.0,1.0e7\n100.0,0.99e7\n200.0,0.98e7\n"
        "300.0,0.97e7\n400.0,0.96e7\n500.0,0.95e7\n600.0,0.94e7\n"
    )

    def _ref(p: Path, n: int) -> ArrayRef:
        return ArrayRef(path=str(p), columns=("time_s", "PT"), n_rows=n, preview=())

    case_a = CaseResult(
        name="a", status="ok", workdir=str(tmp_path), duration_s=0.0,
        mode="steady", trends={"p_in_t": _ref(csv_a, 3)},
        start_time_s=0.0, end_time_s_absolute=200.0,
    )
    case_b = CaseResult(
        name="b", status="ok", workdir=str(tmp_path), duration_s=0.0,
        mode="transient", trends={"p_in_t": _ref(csv_b, 5)},
        start_time_s=200.0, end_time_s_absolute=400.0,
    )
    case_c = CaseResult(
        name="c", status="ok", workdir=str(tmp_path), duration_s=0.0,
        mode="transient", trends={"p_in_t": _ref(csv_c, 7)},
        start_time_s=400.0, end_time_s_absolute=600.0,
    )

    out_root = tmp_path / "out"
    out_root.mkdir()
    stitched = _stitch_trends([case_a, case_b, case_c], out_root)
    ref = stitched["p_in_t"]
    with Path(ref.path).open() as fh:
        reader = csv.reader(fh)
        next(reader)  # header
        rows = list(reader)
    times = [float(r[0]) for r in rows]
    cases = [int(r[1]) for r in rows]
    # 7 rows, not 15 (3+5+7): the duplicated history from cases B and C
    # is dropped; each kept row is attributed to the case that produced it.
    assert times == [0.0, 100.0, 200.0, 300.0, 400.0, 500.0, 600.0]
    assert cases == [0, 0, 0, 1, 1, 2, 2]


def test_stitch_profiles_rebases_per_case_local_time(tmp_path: Path) -> None:
    """Legacy profile CSVs with case-local time are rebased."""
    from fabot.olga.case_runner import ArrayRef, CaseResult
    from fabot.olga.chain_runner import _stitch_profiles

    # Case 0 transient: 2 snapshots at local t = 0, 200.
    csv_a = tmp_path / "profile_t_a.csv"
    csv_a.write_text(
        "time_s,distance_m,pipe_index,TM\n"
        "0.0,50.0,1,40.0\n"
        "0.0,150.0,1,38.0\n"
        "200.0,50.0,1,30.0\n"
        "200.0,150.0,1,28.0\n"
    )
    # Case 1 transient: 2 snapshots at local t = 0, 300; absolute should
    # land at 200 and 500 after rebase by start_time_s = 200.
    csv_b = tmp_path / "profile_t_b.csv"
    csv_b.write_text(
        "time_s,distance_m,pipe_index,TM\n"
        "0.0,50.0,1,30.0\n"
        "0.0,150.0,1,28.0\n"
        "300.0,50.0,1,20.0\n"
        "300.0,150.0,1,18.0\n"
    )

    def _ref(p: Path, n: int) -> ArrayRef:
        return ArrayRef(
            path=str(p),
            columns=("time_s", "distance_m", "pipe_index", "TM"),
            n_rows=n,
            preview=(),
        )

    case_a = CaseResult(
        name="a", status="ok", workdir=str(tmp_path), duration_s=0.0,
        mode="transient", profiles={"t_along": _ref(csv_a, 4)},
        start_time_s=0.0, end_time_s_absolute=200.0,
    )
    case_b = CaseResult(
        name="b", status="ok", workdir=str(tmp_path), duration_s=0.0,
        mode="transient", profiles={"t_along": _ref(csv_b, 4)},
        start_time_s=200.0, end_time_s_absolute=500.0,
    )

    out_root = tmp_path / "out"
    out_root.mkdir()
    stitched = _stitch_profiles([case_a, case_b], out_root)
    ref = stitched["t_along"]
    with Path(ref.path).open() as fh:
        reader = csv.reader(fh)
        header = next(reader)
        rows = list(reader)
    assert header == ["time_s", "distance_m", "pipe_index", "case_index", "TM"]
    times = sorted({float(r[0]) for r in rows})
    # Case 0 snapshots stay at 0, 200; case 1 snapshots rebase to 200, 500.
    assert times == [0.0, 200.0, 500.0]
    # Per-row check: case 1's rows carry case_index = 1 and absolute time.
    case_b_rows = [r for r in rows if r[3] == "1"]
    assert {float(r[0]) for r in case_b_rows} == {200.0, 500.0}


def test_stitch_profiles_keeps_absolute_time_and_branch_column(tmp_path: Path) -> None:
    """Current profile CSVs already carry absolute `.ppl` timestamps.

    Multi-branch CSVs also include a ``branch`` column before the value;
    the stitcher must preserve it and append ``case_index`` without
    shifting the value column.
    """
    from fabot.olga.case_runner import ArrayRef, CaseResult
    from fabot.olga.chain_runner import _stitch_profiles

    csv_a = tmp_path / "profile_t_a.csv"
    csv_a.write_text(
        "time_s,distance_m,pipe_index,branch,TM\n"
        "200.0,50.0,1,1,30.0\n"
        "200.0,150.0,1,2,28.0\n"
    )
    csv_b = tmp_path / "profile_t_b.csv"
    csv_b.write_text(
        "time_s,distance_m,pipe_index,branch,TM\n"
        "200.0,50.0,1,1,30.0\n"
        "500.0,50.0,1,1,20.0\n"
    )

    def _ref(p: Path, n: int) -> ArrayRef:
        return ArrayRef(
            path=str(p),
            columns=("time_s", "distance_m", "pipe_index", "branch", "TM"),
            n_rows=n,
            preview=(),
        )

    case_a = CaseResult(
        name="a", status="ok", workdir=str(tmp_path), duration_s=0.0,
        mode="transient", profiles={"t_along": _ref(csv_a, 2)},
        start_time_s=0.0, end_time_s_absolute=200.0,
    )
    case_b = CaseResult(
        name="b", status="ok", workdir=str(tmp_path), duration_s=0.0,
        mode="transient", profiles={"t_along": _ref(csv_b, 2)},
        start_time_s=200.0, end_time_s_absolute=500.0,
    )

    out_root = tmp_path / "out"
    out_root.mkdir()
    stitched = _stitch_profiles([case_a, case_b], out_root)
    with Path(stitched["t_along"].path).open() as fh:
        reader = csv.reader(fh)
        header = next(reader)
        rows = list(reader)

    assert header == [
        "time_s", "distance_m", "pipe_index", "branch", "case_index", "TM"
    ]
    assert sorted({float(r[0]) for r in rows}) == [200.0, 500.0]
    assert rows[-1] == ["500.0", "50.0", "1", "1", "1", "20.0"]

