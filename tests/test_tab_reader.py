from pathlib import Path

import numpy as np
import pytest

from fabot.tools.tab_reader import parse_tab

DATA = Path(__file__).parent / "data"


@pytest.fixture(scope="module")
def mini_table():
    return parse_tab(DATA / "mini.tab")


class TestTabParser:
    def test_metadata_extracted(self, mini_table) -> None:
        assert mini_table.label == "MiniFluid"
        assert mini_table.phase == "TWO"
        assert mini_table.metadata["STDGASDENSITY"] == pytest.approx(0.9)
        assert mini_table.metadata["GOR"] == pytest.approx(100.0)

    def test_grids(self, mini_table) -> None:
        np.testing.assert_allclose(mini_table.pressure_pa, [1e5, 1e6, 1e7])
        np.testing.assert_allclose(mini_table.temperature_K, [273.15, 323.15, 373.15])
        assert mini_table.columns == ("ROG", "ROHL", "VISG", "VISHL")

    def test_data_shape_and_corner_values(self, mini_table) -> None:
        # data shape: (n_p, n_t, n_cols-2) = (3, 3, 4)
        assert mini_table.data.shape == (3, 3, 4)
        assert mini_table.column("ROG")[0, 0] == pytest.approx(1.20)
        assert mini_table.column("ROHL")[2, 2] == pytest.approx(830.0)

    def test_interpolator_at_grid_points(self, mini_table) -> None:
        rog = mini_table.interpolator("ROG")
        # Exact grid point
        assert rog((1e6, 323.15)) == pytest.approx(10.5)
        # Bilinear midpoint between (1e5, 273.15)=1.20 and (1e6, 273.15)=12.0
        # Note: linear interpolation in P here; midpoint pressure 5.5e5 → 6.6
        assert rog((5.5e5, 273.15)) == pytest.approx(6.6, rel=1e-6)

    def test_in_range(self, mini_table) -> None:
        assert mini_table.in_range(5e6, 320.0)
        assert not mini_table.in_range(2e7, 320.0)

    def test_unknown_column_raises(self, mini_table) -> None:
        with pytest.raises(KeyError):
            mini_table.column("NOPE")
