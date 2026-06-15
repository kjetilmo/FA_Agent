"""Tests for the streaming wave control: manifest + status query."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from fabot.olga.stub_adapter import StubAdapter
from fabot.tools.profile_builder import ProductionProfile, run_profile
from fabot.workspace import find_result_json
from fabot.olga.wave_runner import (
    MANIFEST_FILENAME,
    PlannedCase,
    WaveManifest,
    WaveStatus,
    WaveWaitResult,
    read_manifest,
    wave_status,
    wave_wait,
    write_manifest,
)
from tests.test_profile_builder import _base_case, _three_point_profile


# ---------------------------------------------------------------------------
# Manifest I/O
# ---------------------------------------------------------------------------


def test_write_and_read_manifest_round_trip(tmp_path: Path) -> None:
    cases = [
        PlannedCase(name="alpha", case_dir=str(tmp_path / "alpha")),
        PlannedCase(name="beta", case_dir=str(tmp_path / "beta")),
    ]
    target = write_manifest(
        tmp_path, name="my-wave", kind="profile", cases=cases
    )

    assert target == tmp_path / MANIFEST_FILENAME
    assert target.is_file()

    restored = read_manifest(tmp_path)
    assert isinstance(restored, WaveManifest)
    assert restored.name == "my-wave"
    assert restored.kind == "profile"
    assert restored.workdir == str(tmp_path)
    assert [c.name for c in restored.cases] == ["alpha", "beta"]
    assert restored.pid is not None and restored.pid > 0


def test_write_manifest_is_atomic_no_tmp_left_behind(tmp_path: Path) -> None:
    write_manifest(
        tmp_path, name="w", kind="chain",
        cases=[PlannedCase(name="c", case_dir=str(tmp_path / "c"))],
    )
    leftovers = list(tmp_path.glob("*.tmp"))
    assert leftovers == []


def test_read_manifest_missing_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        read_manifest(tmp_path)


# ---------------------------------------------------------------------------
# wave_status — purely manifest + on-disk classification
# ---------------------------------------------------------------------------


def _write_case(case_dir: Path, *, with_result: bool, status: str = "ok",
                kpis: dict | None = None,
                numerics_verdict: str | None = None,
                physical_verdict: str | None = None,
                messages: list[str] | None = None) -> None:
    case_dir.mkdir(parents=True, exist_ok=True)
    (case_dir / "case.json").write_text("{}", encoding="utf-8")
    if not with_result:
        return
    payload: dict = {
        "name": case_dir.name,
        "status": status,
        "workdir": str(case_dir),
        "duration_s": 1.23,
        "mode": "steady",
        "kpis": kpis or {},
        "olga_messages": messages or [],
    }
    if numerics_verdict is not None:
        payload["numerics_health"] = {"verdict": numerics_verdict}
    if physical_verdict is not None:
        payload["physical_validity"] = {"verdict": physical_verdict}
    if status == "failed":
        payload["error"] = "boom"
    (case_dir / "result.json").write_text(
        json.dumps(payload), encoding="utf-8"
    )


def test_wave_status_classifies_queued_done_failed(tmp_path: Path) -> None:
    cases = [
        PlannedCase(name="a", case_dir=str(tmp_path / "a")),
        PlannedCase(name="b", case_dir=str(tmp_path / "b")),
        PlannedCase(name="c", case_dir=str(tmp_path / "c")),
    ]
    write_manifest(tmp_path, name="w", kind="profile", cases=cases)

    # a: not started, b: ok, c: failed
    _write_case(tmp_path / "b", with_result=True, status="ok",
                kpis={"arrival_pressure_bar": 50.0},
                numerics_verdict="ok",
                physical_verdict="warn",
                messages=["WARNING something"])
    _write_case(tmp_path / "c", with_result=True, status="failed",
                numerics_verdict="fail")

    status = wave_status(tmp_path)
    assert isinstance(status, WaveStatus)
    assert status.n_total == 3
    assert status.n_queued == 1
    assert status.n_done == 1
    assert status.n_failed == 1
    assert status.n_running == 0
    assert status.all_done is False  # 'a' still queued

    assert [s.name for s in status.queued] == ["a"]
    assert [s.name for s in status.done] == ["b"]
    assert [s.name for s in status.failed] == ["c"]

    b_snap = status.done[0]
    assert b_snap.kpis == {"arrival_pressure_bar": 50.0}
    assert b_snap.numerics_verdict == "ok"
    assert b_snap.physical_verdict == "warn"
    assert b_snap.olga_messages == ["WARNING something"]
    assert b_snap.duration_s == 1.23

    c_snap = status.failed[0]
    assert c_snap.numerics_verdict == "fail"
    assert c_snap.error == "boom"


def test_wave_status_all_done_when_every_case_terminal(tmp_path: Path) -> None:
    cases = [
        PlannedCase(name="a", case_dir=str(tmp_path / "a")),
        PlannedCase(name="b", case_dir=str(tmp_path / "b")),
    ]
    write_manifest(tmp_path, name="w", kind="profile", cases=cases)
    _write_case(tmp_path / "a", with_result=True, status="ok")
    _write_case(tmp_path / "b", with_result=True, status="failed")
    status = wave_status(tmp_path)
    assert status.all_done is True
    assert status.n_queued == 0
    assert status.n_running == 0


def test_wave_status_running_detected_from_fresh_log(tmp_path: Path) -> None:
    """An OLGA log file newer than ``stale_after_s`` and no result.json
    yet must be classified as ``running``."""
    cases = [PlannedCase(name="a", case_dir=str(tmp_path / "a"))]
    write_manifest(tmp_path, name="w", kind="chain", cases=cases)

    case_dir = tmp_path / "a"
    case_dir.mkdir()
    (case_dir / "case.json").write_text("{}", encoding="utf-8")
    log = case_dir / "case.live.log"
    log.write_text("Elapsed simulation-time is now: 1.0 H ( 50.0% ... )\n",
                   encoding="utf-8")
    # Force a fresh mtime so the runs-index classifier sees it as live.
    now = time.time()
    import os
    os.utime(log, (now, now))

    status = wave_status(tmp_path)
    assert status.n_running == 1
    assert status.running[0].name == "a"
    assert status.all_done is False


def test_wave_status_caps_olga_messages_to_five(tmp_path: Path) -> None:
    cases = [PlannedCase(name="a", case_dir=str(tmp_path / "a"))]
    write_manifest(tmp_path, name="w", kind="profile", cases=cases)
    _write_case(
        tmp_path / "a",
        with_result=True,
        status="ok",
        messages=[f"WARNING line {i}" for i in range(20)],
    )
    snap = wave_status(tmp_path).done[0]
    assert len(snap.olga_messages) == 5
    assert snap.olga_messages[0] == "WARNING line 0"
    assert snap.olga_messages[-1] == "WARNING line 4"


def test_wave_status_missing_manifest_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        wave_status(tmp_path)


# ---------------------------------------------------------------------------
# Integration with run_profile / run_chain
# ---------------------------------------------------------------------------


def test_run_profile_writes_wave_manifest(tmp_path: Path) -> None:
    profile = _three_point_profile()
    result = run_profile(profile, _base_case(), StubAdapter(), tmp_path)
    # All three stub points succeed.
    assert result.n_ok == 3

    manifest = read_manifest(tmp_path)
    assert manifest.kind == "profile"
    # Profile name (from _three_point_profile) carries the wave name.
    assert manifest.name == profile.name
    assert {c.name for c in manifest.cases} == {p.name for p in profile.points}
    # Each planned case_dir matches the actual on-disk dir.
    for planned in manifest.cases:
        assert Path(planned.case_dir).is_dir()
        assert find_result_json(Path(planned.case_dir)) is not None

    # And wave_status against the same workdir reports all done.
    status = wave_status(tmp_path)
    assert status.all_done is True
    assert status.n_done == 3
    assert status.n_failed == 0


def test_run_chain_writes_wave_manifest(tmp_path: Path) -> None:
    """Smoke-test the manifest hook in run_chain via a single-case chain."""
    from fabot.olga.chain_runner import ChainSpec, run_chain

    base = _base_case()
    base["name"] = "chain-step-1"
    spec = ChainSpec.model_validate({"name": "my-chain", "cases": [base]})
    result = run_chain(spec, StubAdapter(), tmp_path)
    assert result.status == "ok"

    manifest = read_manifest(tmp_path)
    assert manifest.kind == "chain"
    assert manifest.name == "my-chain"
    assert len(manifest.cases) == 1
    # Chain case dirs use the ``<i:02d>-<name>`` prefix.
    assert manifest.cases[0].case_dir.endswith("00-chain-step-1")

    status = wave_status(tmp_path)
    assert status.all_done is True
    assert status.n_done == 1


# ---------------------------------------------------------------------------
# wave_wait — long-poll wrapper around wave_status
# ---------------------------------------------------------------------------


def _two_case_manifest(tmp_path: Path) -> None:
    cases = [
        PlannedCase(name="a", case_dir=str(tmp_path / "a")),
        PlannedCase(name="b", case_dir=str(tmp_path / "b")),
    ]
    write_manifest(tmp_path, name="w", kind="profile", cases=cases)
    # Both case dirs exist (queued) but no result.json yet.
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    (tmp_path / "a" / "case.json").write_text("{}", encoding="utf-8")
    (tmp_path / "b" / "case.json").write_text("{}", encoding="utf-8")


def test_wave_wait_returns_immediately_when_already_all_done(tmp_path: Path) -> None:
    cases = [PlannedCase(name="a", case_dir=str(tmp_path / "a"))]
    write_manifest(tmp_path, name="w", kind="profile", cases=cases)
    _write_case(tmp_path / "a", with_result=True, status="ok")

    t0 = time.monotonic()
    result = wave_wait(tmp_path, until="next-case", timeout_s=10.0)
    elapsed = time.monotonic() - t0

    assert isinstance(result, WaveWaitResult)
    assert result.reason == "all_done"
    assert result.status.all_done is True
    assert result.new_terminal == 0  # no new transitions during the wait
    assert elapsed < 1.0  # did not actually sleep


def test_wave_wait_timeout_zero_is_non_blocking_snapshot(tmp_path: Path) -> None:
    _two_case_manifest(tmp_path)

    t0 = time.monotonic()
    result = wave_wait(tmp_path, until="next-case", timeout_s=0.0)
    elapsed = time.monotonic() - t0

    assert result.reason == "timeout"
    assert result.new_terminal == 0
    assert result.status.n_queued == 2
    assert elapsed < 0.5


def test_wave_wait_returns_on_next_case_progress(tmp_path: Path) -> None:
    import threading

    _two_case_manifest(tmp_path)

    def _drop_result_after(delay_s: float) -> None:
        time.sleep(delay_s)
        _write_case(tmp_path / "a", with_result=True, status="ok",
                    kpis={"arrival_pressure_bar": 42.0},
                    numerics_verdict="ok")

    t = threading.Thread(target=_drop_result_after, args=(0.3,))
    t.start()
    try:
        result = wave_wait(
            tmp_path, until="next-case",
            timeout_s=5.0, poll_interval_s=0.1,
        )
    finally:
        t.join()

    assert result.reason == "progress"
    assert result.new_terminal == 1
    assert result.status.n_done == 1
    assert result.status.n_queued == 1
    assert result.elapsed_s >= 0.3


def test_wave_wait_until_all_done_waits_for_every_case(tmp_path: Path) -> None:
    import threading

    _two_case_manifest(tmp_path)

    def _drop_results() -> None:
        time.sleep(0.2)
        _write_case(tmp_path / "a", with_result=True, status="ok")
        time.sleep(0.2)
        _write_case(tmp_path / "b", with_result=True, status="failed")

    t = threading.Thread(target=_drop_results)
    t.start()
    try:
        result = wave_wait(
            tmp_path, until="all-done",
            timeout_s=5.0, poll_interval_s=0.1,
        )
    finally:
        t.join()

    assert result.reason == "all_done"
    assert result.new_terminal == 2
    assert result.status.all_done is True
    assert result.status.n_done == 1
    assert result.status.n_failed == 1


def test_wave_wait_times_out_when_no_progress(tmp_path: Path) -> None:
    _two_case_manifest(tmp_path)

    t0 = time.monotonic()
    result = wave_wait(
        tmp_path, until="next-case",
        timeout_s=0.4, poll_interval_s=0.1,
    )
    elapsed = time.monotonic() - t0

    assert result.reason == "timeout"
    assert result.new_terminal == 0
    assert result.status.n_queued == 2
    # Honoured the deadline (give a generous upper bound for CI noise).
    assert 0.3 <= elapsed < 2.0


def test_wave_wait_missing_manifest_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        wave_wait(tmp_path)


def test_wave_wait_rejects_negative_timeout(tmp_path: Path) -> None:
    _two_case_manifest(tmp_path)
    with pytest.raises(ValueError):
        wave_wait(tmp_path, timeout_s=-1.0)


def test_wave_wait_rejects_non_positive_poll_interval(tmp_path: Path) -> None:
    _two_case_manifest(tmp_path)
    with pytest.raises(ValueError):
        wave_wait(tmp_path, poll_interval_s=0.0)
