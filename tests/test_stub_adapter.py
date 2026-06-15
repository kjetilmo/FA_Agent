from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from fabot.olga.adapter import SteadyCase, TransientCase
from fabot.olga.stub_adapter import StubAdapter


def test_stub_steady_returns_well_formed_segments(
    tmp_path: Path, three_pipe_mb_network, mini_fluid
) -> None:
    case = SteadyCase(
        name="A",
        network=three_pipe_mb_network,
        fluid=mini_fluid,
    )
    res = StubAdapter().run_steady(case, workdir=tmp_path)
    seg = res.segments
    assert len(seg.segment_names) == 3
    assert seg.pressure_pa.shape == (3,)
    # Pressure decreases monotonically along the line
    assert np.all(np.diff(seg.pressure_pa) <= 0)
    # Inlet sentinel = max(2*p_outlet, p_outlet + 1e5); outlet = network's
    # PRESSURE node value (5e6 in the fixture).
    assert seg.outlet_pressure_pa == pytest.approx(5.0e6)
    p_inlet_sentinel = max(2.0 * 5.0e6, 5.0e6 + 1e5)
    assert seg.pressure_pa[0] == pytest.approx(p_inlet_sentinel)
    # Per-segment ΔP sums to total inlet→outlet pressure drop.
    total_dp = float(seg.pressure_drop_pa.sum())
    assert total_dp == pytest.approx(p_inlet_sentinel - 5.0e6)


def test_stub_transient_trends_have_consistent_shapes(
    tmp_path: Path, three_pipe_mb_network, mini_fluid
) -> None:
    case = TransientCase(
        name="T1",
        network=three_pipe_mb_network,
        fluid=mini_fluid,
        end_time_s=600.0,
    )
    res = StubAdapter().run_transient(case, workdir=tmp_path)
    assert {tr.variable for tr in res.trends} == {"PT", "TM"}
    pt = res.trend("PT")
    assert pt.time_s.shape == pt.values.shape
    assert pt.time_s[0] == 0.0
    assert pt.time_s[-1] == 600.0
