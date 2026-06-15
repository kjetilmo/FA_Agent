"""Tests for fabot.tools.seabed_profile_builder — pipe-list → seabed reconstruction."""

from __future__ import annotations

import math

import numpy as np
import pytest

from fabot.olga.case_runner import PipeSpec
from fabot.tools import seabed_profile_builder as sb


def test_seabed_horizontal_line() -> None:
    pipes = [
        {"length_m": 1000.0, "inner_diameter_m": 0.2, "inclination_deg": 0.0},
        {"length_m": 500.0, "inner_diameter_m": 0.2, "inclination_deg": 0.0},
    ]
    profile = sb.seabed_from_pipes(pipes)
    np.testing.assert_allclose(profile.x_m, [0.0, 1000.0, 1500.0])
    np.testing.assert_allclose(profile.z_m, [0.0, 0.0, 0.0])
    assert profile.total_length_km == 1.5


def test_seabed_uphill_then_downhill() -> None:
    """5° uphill 1 km then 5° downhill 1 km — net Δz ≈ 0, but with the
    intermediate node ≈ +87 m above the inlet."""
    pipes = [
        {"length_m": 1000.0, "inner_diameter_m": 0.2, "inclination_deg": 5.0},
        {"length_m": 1000.0, "inner_diameter_m": 0.2, "inclination_deg": -5.0},
    ]
    profile = sb.seabed_from_pipes(pipes)
    assert profile.z_m[1] == pytest.approx(1000.0 * math.sin(math.radians(5.0)))
    assert profile.z_m[2] == pytest.approx(0.0, abs=1e-6)


def test_seabed_riser() -> None:
    """Vertical riser: x stays put, z jumps by length_m."""
    pipes = [
        {"length_m": 100.0, "inner_diameter_m": 0.2, "inclination_deg": 90.0},
    ]
    profile = sb.seabed_from_pipes(pipes)
    assert profile.x_m[1] == pytest.approx(0.0, abs=1e-9)
    assert profile.z_m[1] == pytest.approx(100.0)


def test_seabed_accepts_pipespec_objects() -> None:
    pipes = [
        PipeSpec(length_m=500.0, inner_diameter_m=0.20, inclination_deg=0.0),
        PipeSpec(length_m=500.0, inner_diameter_m=0.20, inclination_deg=2.0),
    ]
    profile = sb.seabed_from_pipes(pipes)
    assert profile.x_m.shape == (3,)
    assert profile.z_m[2] > profile.z_m[1]  # second segment goes uphill


def test_section_centres() -> None:
    pipes = [
        {"length_m": 1000.0, "inner_diameter_m": 0.2, "inclination_deg": 0.0},
        {"length_m": 1000.0, "inner_diameter_m": 0.2, "inclination_deg": 0.0},
    ]
    centres = sb.seabed_from_pipes(pipes).section_centres_m()
    np.testing.assert_allclose(centres, [500.0, 1500.0])


def test_slant_length_vs_horizontal_length() -> None:
    """A 45° pipe has slant length L but horizontal projection L/√2."""
    pipes = [
        {"length_m": 100.0, "inner_diameter_m": 0.2, "inclination_deg": 45.0},
    ]
    assert sb.slant_length_m(pipes) == 100.0
    profile = sb.seabed_from_pipes(pipes)
    assert profile.total_length_m == pytest.approx(100.0 / math.sqrt(2))


def test_max_inclination() -> None:
    pipes = [
        {"length_m": 100.0, "inner_diameter_m": 0.2, "inclination_deg": 5.0},
        {"length_m": 100.0, "inner_diameter_m": 0.2, "inclination_deg": -12.0},
        {"length_m": 100.0, "inner_diameter_m": 0.2, "inclination_deg": 3.0},
    ]
    assert sb.max_inclination_deg(pipes) == 12.0


def test_empty_pipes_raises() -> None:
    with pytest.raises(ValueError):
        sb.seabed_from_pipes([])
