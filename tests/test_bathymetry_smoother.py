"""Tests for fabot.tools.bathymetry_smoother."""

from __future__ import annotations

import math

import numpy as np
import pytest

from fabot.tools.bathymetry_smoother import (
    RawBathymetry,
    as_built_pipes,
    process_bathymetry,
    resample,
    smooth,
)


def _ramp_with_noise(
    *, total_length_m: float, step_m: float, amp: float, seed: int
) -> RawBathymetry:
    """Helper: distance grid + sinusoid + small white noise (deterministic)."""
    n = int(round(total_length_m / step_m)) + 1
    d = np.linspace(0.0, total_length_m, n)
    rng = np.random.default_rng(seed)
    z = 30.0 * np.sin(2 * np.pi * d / 3000.0) + amp * rng.standard_normal(n)
    return RawBathymetry(distance_m=d, elevation_m=z)


def test_raw_validates_inputs() -> None:
    with pytest.raises(ValueError):
        RawBathymetry(
            distance_m=np.array([0.0, 1.0]),
            elevation_m=np.array([0.0, 1.0, 2.0]),
        )
    with pytest.raises(ValueError):
        RawBathymetry(
            distance_m=np.array([0.0, 0.0, 1.0]),
            elevation_m=np.array([0.0, 1.0, 2.0]),
        )


def test_smooth_reduces_high_frequency_variance() -> None:
    raw = _ramp_with_noise(
        total_length_m=4000.0, step_m=20.0, amp=2.5, seed=0
    )
    smoothed = smooth(raw, window_m=200.0)
    assert smoothed.distance_m.shape == raw.distance_m.shape
    assert np.std(smoothed.elevation_m - raw.elevation_m) > 0.5
    # Long sine survives roughly intact.
    assert smoothed.elevation_m.max() == pytest.approx(
        raw.elevation_m.max(), abs=5.0
    )


def test_resample_produces_n_plus_one_nodes() -> None:
    raw = _ramp_with_noise(
        total_length_m=2000.0, step_m=20.0, amp=0.0, seed=0
    )
    nodes = resample(raw, segment_length_m=200.0)
    assert nodes.distance_m.size == 11  # 10 segments
    assert nodes.distance_m[0] == pytest.approx(0.0)
    assert nodes.distance_m[-1] == pytest.approx(2000.0)


def test_as_built_pipes_have_consistent_geometry() -> None:
    nodes = RawBathymetry(
        distance_m=np.array([0.0, 100.0, 200.0]),
        elevation_m=np.array([0.0, 10.0, 0.0]),
    )
    pipes = as_built_pipes(nodes, inner_diameter_m=0.2)
    assert len(pipes) == 2
    assert pipes[0].length_m == pytest.approx(math.hypot(100.0, 10.0))
    assert pipes[0].inclination_deg == pytest.approx(
        math.degrees(math.atan2(10.0, 100.0))
    )
    assert pipes[1].inclination_deg == pytest.approx(
        math.degrees(math.atan2(-10.0, 100.0))
    )


def test_process_bathymetry_end_to_end() -> None:
    raw = _ramp_with_noise(
        total_length_m=2000.0, step_m=20.0, amp=2.5, seed=0
    )
    result = process_bathymetry(
        raw,
        smoothing_window_m=100.0,
        segment_target_length_m=200.0,
    )
    assert len(result.pipes) == 10
    assert result.as_built_nodes.distance_m.size == 11
    assert result.smoothed.distance_m.size == raw.distance_m.size
    # First/last node anchors preserved.
    assert result.as_built_nodes.distance_m[0] == pytest.approx(0.0)
    assert result.as_built_nodes.distance_m[-1] == pytest.approx(2000.0)


# ---------------------------------------------------------------------------
# resample with forced nodes (anchor alignment)
# ---------------------------------------------------------------------------

import math
import numpy as np
from fabot.tools.bathymetry_smoother import RawBathymetry, resample


def test_resample_forced_nodes_appear_exactly():
    raw = RawBathymetry(
        distance_m=np.linspace(0.0, 5000.0, 51),
        elevation_m=np.zeros(51),
    )
    out = resample(raw, segment_length_m=500.0, forced_nodes_m=(1200.0, 3700.0))
    for f in (1200.0, 3700.0):
        assert any(math.isclose(d, f, abs_tol=1e-6) for d in out.distance_m)


def test_resample_forced_nodes_drop_neighbours():
    raw = RawBathymetry(
        distance_m=np.linspace(0.0, 1000.0, 101),
        elevation_m=np.zeros(101),
    )
    out = resample(raw, segment_length_m=100.0, forced_nodes_m=(120.0,),
                   min_segment_m=50.0)
    # Default would put nodes at 100, 200; node 100 is 20 m from 120 -> dropped.
    assert not any(math.isclose(d, 100.0, abs_tol=1e-6) for d in out.distance_m)
    assert any(math.isclose(d, 120.0, abs_tol=1e-6) for d in out.distance_m)


def test_resample_forced_nodes_out_of_range_rejected():
    import pytest
    raw = RawBathymetry(
        distance_m=np.linspace(0.0, 1000.0, 11),
        elevation_m=np.zeros(11),
    )
    with pytest.raises(ValueError):
        resample(raw, segment_length_m=100.0, forced_nodes_m=(1500.0,))
