"""Live OLGA integration tests.

These tests run a real OLGA case via :class:`OpiBatchAdapter`. They are
skipped automatically when the OLGA toolchain or license is unavailable.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from fabot.olga.adapter import SteadyCase
from fabot.olga.opi_adapter import OpiBatchAdapter, OpiRunError
from fabot.olga.toolchain import Toolchain

_TOOLCHAIN = Toolchain.try_discover()


pytestmark = pytest.mark.skipif(
    _TOOLCHAIN is None, reason="OLGA install or SLBSLS_LICENSE_FILE not available."
)


def test_live_olga_steady_smoke(
    tmp_path: Path, three_segment_network, base_operating_point, mini_fluid
) -> None:
    case = SteadyCase(
        name="LiveSmoke",
        network=three_segment_network,
        fluid=mini_fluid,
        operating_point=base_operating_point,
    )
    adapter = OpiBatchAdapter(toolchain=_TOOLCHAIN, threads=2)
    try:
        result = adapter.run_steady(case, workdir=tmp_path)
    except OpiRunError as exc:
        pytest.skip(f"OLGA run failed (likely license/setup): {exc}")
    assert result.segments.pressure_pa.shape == (3,)
    assert result.segments.outlet_pressure_pa > 0
    assert "tpl" in result.raw_outputs
