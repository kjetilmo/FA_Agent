from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from fabot.tools.tpl_reader import parse_tpl

DATA = Path(__file__).parent / "data"


def test_parse_tpl_round_trip() -> None:
    data = parse_tpl(DATA / "mini.tpl")
    assert data.title == "MiniCase"
    assert data.project == "fabot"
    assert len(data.variables) == 2
    pt = data.variables[0]
    assert pt.name == "PT"
    assert pt.location == "FP_PIPELINE:PIPE-1:1"
    assert pt.unit == "PA"
    assert data.time_s.tolist() == [0.0, 10.0, 20.0]
    np.testing.assert_allclose(data.column("PT", location="FP_PIPELINE:PIPE-1:1"), [1.0e7, 1.1e7, 1.2e7])
    np.testing.assert_allclose(data.column("TM", location="FP_PIPELINE:PIPE-1:1"), [60.0, 58.0, 56.0])


def test_unknown_variable_raises() -> None:
    data = parse_tpl(DATA / "mini.tpl")
    with pytest.raises(KeyError):
        data.column("NOPE")


def test_parse_tpl_multibranch_branch_field() -> None:
    """Multi-branch .tpl populates TplVariable.branch and routes by branch."""
    data = parse_tpl(DATA / "multibranch.tpl")
    assert len(data.variables) == 4
    branches = {v.branch for v in data.variables}
    assert branches == {"A", "B"}
    # Locations are now branch:pipe:section colon-joined.
    pt_a = data.variables[0]
    assert pt_a.name == "PT"
    assert pt_a.branch == "A"
    assert pt_a.location == "A:PIPE-1:1"
    assert pt_a.unit == "PA"
    pt_b = data.variables[2]
    assert pt_b.branch == "B"
    assert pt_b.location == "B:PIPE-1:1"
    # Time series matrix has both branches' columns side by side.
    assert data.values.shape == (2, 4)
    np.testing.assert_allclose(data.column("PT", location="A:PIPE-1:1"), [1.0e7, 1.1e7])
    np.testing.assert_allclose(data.column("PT", location="B:PIPE-1:1"), [9.0e6, 9.1e6])
