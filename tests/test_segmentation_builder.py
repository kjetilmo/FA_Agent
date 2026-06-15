"""Unit tests for ``fabot.tools.segmentation_builder``."""

from __future__ import annotations

import math

import pytest

from fabot.tools.segmentation_builder import (
    boundaries_from_lsegment,
    build_lsegment,
    graded_run,
    section_index_for_distance,
)


# ---------------------------------------------------------------------------
# graded_run
# ---------------------------------------------------------------------------


def test_graded_run_up():
    seq = graded_run(10.0, 50.0, 1.5)
    assert seq[0] == 10.0
    assert seq[-1] == 50.0
    # monotonically increasing, ratio <= factor
    for a, b in zip(seq, seq[1:]):
        assert a < b
        assert b / a <= 1.5 + 1e-9


def test_graded_run_down():
    seq = graded_run(50.0, 10.0, 1.5)
    assert seq[0] == 50.0
    assert seq[-1] == 10.0
    for a, b in zip(seq, seq[1:]):
        assert a > b
        assert a / b <= 1.5 + 1e-9


def test_graded_run_equal():
    assert graded_run(20.0, 20.0, 1.5) == (20.0,)


def test_graded_run_invalid_factor():
    with pytest.raises(ValueError):
        graded_run(10.0, 50.0, 0.9)


# ---------------------------------------------------------------------------
# build_lsegment
# ---------------------------------------------------------------------------


def _check_sums_to(segs, total):
    assert math.isclose(sum(segs), total, abs_tol=1e-6, rel_tol=1e-9)


def test_build_lsegment_uniform_default():
    """No fields set ⇒ single segment of full length."""
    segs = build_lsegment(1000.0)
    assert segs == (1000.0,)


def test_build_lsegment_target_only():
    segs = build_lsegment(1000.0, target_length_m=100.0)
    _check_sums_to(segs, 1000.0)
    assert len(segs) == 10
    assert all(math.isclose(s, 100.0, rel_tol=1e-9) for s in segs)


def test_build_lsegment_boundary_in():
    segs = build_lsegment(
        1000.0, target_length_m=100.0, boundary_in_m=10.0, grading_factor=1.5,
    )
    _check_sums_to(segs, 1000.0)
    # First segment is the inlet refinement
    assert math.isclose(segs[0], 10.0, rel_tol=1e-6)
    # Adjacent ratio at the boundary must respect the factor
    for a, b in zip(segs, segs[1:]):
        assert max(a, b) / min(a, b) <= 1.5 + 1e-6


def test_build_lsegment_boundary_both_ends():
    segs = build_lsegment(
        500.0,
        target_length_m=50.0,
        boundary_in_m=5.0,
        boundary_out_m=10.0,
        grading_factor=1.5,
    )
    _check_sums_to(segs, 500.0)
    assert math.isclose(segs[0], 5.0, rel_tol=1e-6)
    assert math.isclose(segs[-1], 10.0, rel_tol=1e-6)


def test_build_lsegment_with_pin():
    segs = build_lsegment(
        2000.0,
        target_length_m=100.0,
        boundary_in_m=10.0,
        pin_distances_m=(1200.0,),
        grading_factor=1.5,
    )
    _check_sums_to(segs, 2000.0)
    boundaries = boundaries_from_lsegment(segs)
    # Pin must be a boundary
    assert any(math.isclose(b, 1200.0, abs_tol=1e-6) for b in boundaries)


def test_build_lsegment_multiple_pins():
    segs = build_lsegment(
        3000.0,
        target_length_m=100.0,
        pin_distances_m=(500.0, 1500.0, 2400.0),
    )
    _check_sums_to(segs, 3000.0)
    boundaries = boundaries_from_lsegment(segs)
    for pin in (500.0, 1500.0, 2400.0):
        assert any(math.isclose(b, pin, abs_tol=1e-6) for b in boundaries)


def test_build_lsegment_pin_out_of_range():
    with pytest.raises(ValueError):
        build_lsegment(1000.0, pin_distances_m=(0.0,))
    with pytest.raises(ValueError):
        build_lsegment(1000.0, pin_distances_m=(1000.0,))
    with pytest.raises(ValueError):
        build_lsegment(1000.0, pin_distances_m=(1500.0,))


def test_build_lsegment_pins_too_close():
    with pytest.raises(ValueError):
        build_lsegment(
            1000.0, pin_distances_m=(500.0, 500.5), min_segment_m=1.0,
        )


def test_build_lsegment_short_pipe():
    """Pipe shorter than target ⇒ single segment."""
    segs = build_lsegment(50.0, target_length_m=100.0)
    _check_sums_to(segs, 50.0)
    assert len(segs) == 1


def test_build_lsegment_invalid_length():
    with pytest.raises(ValueError):
        build_lsegment(0.0)
    with pytest.raises(ValueError):
        build_lsegment(-100.0)


def test_build_lsegment_invalid_grading():
    with pytest.raises(ValueError):
        build_lsegment(1000.0, target_length_m=100.0, grading_factor=0.5)


# ---------------------------------------------------------------------------
# section_index_for_distance
# ---------------------------------------------------------------------------


def test_section_index_uniform():
    # 10 segments of 100 m. Use tight snap tolerance so the test pins
    # the *containment* semantics (not the snap-to-nearest behaviour).
    segs = (100.0,) * 10
    tol = 1e-6
    assert section_index_for_distance(segs, 0.0, snap_tolerance_m=tol) == 1
    assert section_index_for_distance(segs, 50.0, snap_tolerance_m=tol) == 1
    assert section_index_for_distance(segs, 99.0, snap_tolerance_m=tol) == 1
    # On a boundary ⇒ downstream side
    assert section_index_for_distance(segs, 100.0, snap_tolerance_m=tol) == 2
    assert section_index_for_distance(segs, 250.0, snap_tolerance_m=tol) == 3
    assert section_index_for_distance(segs, 1000.0, snap_tolerance_m=tol) == 10


def test_section_index_out_of_range():
    segs = (100.0, 100.0)
    with pytest.raises(ValueError):
        section_index_for_distance(segs, -10.0)
    with pytest.raises(ValueError):
        section_index_for_distance(segs, 250.0)


def test_section_index_snap_tolerance():
    segs = (100.0, 100.0, 100.0)
    # Within 1 m of boundary at 100 m ⇒ snaps to section 2
    assert section_index_for_distance(segs, 100.5, snap_tolerance_m=1.0) == 2
    assert section_index_for_distance(segs, 99.5, snap_tolerance_m=1.0) == 2


def test_boundaries_from_lsegment():
    assert boundaries_from_lsegment([10.0, 20.0, 30.0]) == (0.0, 10.0, 30.0, 60.0)
