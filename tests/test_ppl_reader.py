from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from fabot.tools.ppl_reader import parse_ppl

DATA = Path(__file__).parent / "data"
EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


@pytest.mark.skipif(
    not (EXAMPLES / "BasicCase" / "BasicCase.ppl").is_file(),
    reason="BasicCase.ppl sample missing.",
)
def test_parse_ppl_basiccase_sample() -> None:
    data = parse_ppl(EXAMPLES / "BasicCase" / "BasicCase.ppl")
    # Single branch with 10 sections (11 boundary positions: 0..400 m).
    assert len(data.branches) == 1
    branch = data.branches[0]
    assert branch.n_sections == 10
    assert branch.boundary_distance_m[0] == 0.0
    assert branch.boundary_distance_m[-1] == 400.0
    # Catalog includes both BOUNDARY-typed (e.g. QG) and SECTION-typed (PT, TM).
    names = [v.name for v in data.variables]
    assert "PT" in names and "TM" in names and "HOL" in names
    pt = data.variables[data.variable_index("PT")]
    assert pt.location_type == "SECTION"
    assert pt.unit == "PA"
    # PT has shape (n_times, n_sections); HOL likewise.
    pt_block = data.values[data.variable_index("PT")]
    hol_block = data.values[data.variable_index("HOL")]
    assert pt_block.shape[1] == 10
    assert hol_block.shape[1] == 10
    assert pt_block.shape[0] == data.time_s.size
    # Final-step pressures decrease monotonically along the line.
    last_pt = pt_block[-1]
    assert np.all(np.diff(last_pt) <= 0)


def test_parse_ppl_multibranch_branch_routing() -> None:
    """Multi-branch .ppl correctly populates the branch field on variables."""
    data = parse_ppl(DATA / "multibranch.ppl")
    assert len(data.branches) == 2
    assert {b.name for b in data.branches} == {"A", "B"}
    # Each variable carries its branch.
    pts = [v for v in data.variables if v.name == "PT"]
    assert len(pts) == 2
    assert {v.branch for v in pts} == {"A", "B"}
    # And the per-time blocks have shape (n_times, n_sections).
    pt_a_idx = next(i for i, v in enumerate(data.variables) if v.name == "PT" and v.branch == "A")
    pt_b_idx = next(i for i, v in enumerate(data.variables) if v.name == "PT" and v.branch == "B")
    assert data.values[pt_a_idx].shape == (2, 2)
    assert data.values[pt_b_idx].shape == (2, 2)
    np.testing.assert_allclose(data.values[pt_a_idx][0], [1.0e7, 9.5e6])
    np.testing.assert_allclose(data.values[pt_b_idx][0], [9.0e6, 8.5e6])
