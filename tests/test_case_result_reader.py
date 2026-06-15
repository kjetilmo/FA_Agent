"""Tests for fabot.tools.case_result_reader — case/result/array CSV loaders."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest

from fabot.tools import case_result_reader as io


def _write_case_layout(tmp: Path) -> Path:
    case_dir = tmp / "study" / "case-A"
    case_dir.mkdir(parents=True)
    (case_dir / "case.json").write_text(json.dumps({"name": "case-A"}))
    # ArrayRef path uses a workspace-relative shape; we drop the CSV
    # alongside result.json so the basename-fallback kicks in.
    (case_dir / "trend_pt_outlet_t.csv").write_text(
        "time_s,PT\n0.0,5000000.0\n100.0,4900000.0\n"
    )
    (case_dir / "profile_t_along.csv").write_text(
        "segment_index,TM\n0,40.0\n1,35.0\n"
    )
    (case_dir / "result.json").write_text(json.dumps({
        "name": "case-A",
        "status": "ok",
        "scalars": {},
        "trends": {
            "p_out_t": {
                "path": "runs/study/case-A/trend_pt_outlet_t.csv",
                "columns": ["time_s", "PT"],
                "n_rows": 2,
                "preview": [],
            },
        },
        "profiles": {
            "t_along": {
                "path": "runs/study/case-A/profile_t_along.csv",
                "columns": ["segment_index", "TM"],
                "n_rows": 2,
                "preview": [],
            },
        },
    }))
    return case_dir


def test_load_case_round_trips(tmp_path: Path) -> None:
    cd = _write_case_layout(tmp_path)
    assert io.load_case(cd)["name"] == "case-A"


def test_load_result_round_trips(tmp_path: Path) -> None:
    cd = _write_case_layout(tmp_path)
    assert io.load_result(cd)["status"] == "ok"


def test_read_trend_finds_csv_via_basename_fallback(tmp_path: Path) -> None:
    """The ArrayRef path is workspace-relative; ``read_trend`` should
    still locate the CSV using its basename inside the case dir."""
    cd = _write_case_layout(tmp_path)
    df = io.read_trend(cd, "p_out_t")
    assert list(df.columns) == ["time_s", "PT"]
    assert len(df) == 2


def test_read_profile_finds_csv_via_basename_fallback(tmp_path: Path) -> None:
    cd = _write_case_layout(tmp_path)
    df = io.read_profile(cd, "t_along")
    assert "TM" in df.columns


def test_read_trend_unknown_name_raises(tmp_path: Path) -> None:
    cd = _write_case_layout(tmp_path)
    with pytest.raises(KeyError):
        io.read_trend(cd, "no-such-trend")


def test_read_side_csv(tmp_path: Path) -> None:
    cd = _write_case_layout(tmp_path)
    (cd / "extra.csv").write_text("a,b\n1,2\n")
    df = io.read_side_csv(cd, "extra.csv")
    assert df.iloc[0]["a"] == 1


def test_load_result_missing_file_raises(tmp_path: Path) -> None:
    case_dir = tmp_path / "no-result"
    case_dir.mkdir()
    (case_dir / "case.json").write_text("{}")
    with pytest.raises(FileNotFoundError):
        io.load_result(case_dir)
