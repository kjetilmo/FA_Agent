import pytest
from pydantic import ValidationError

from fabot.domain import Network, OperatingPoint, PipeSegment


def _seg(name: str = "S1", **overrides: float) -> PipeSegment:
    base = dict(
        name=name,
        length_m=1000.0,
        inner_diameter_m=0.20,
        wall_thickness_m=0.012,
        roughness_m=4.5e-5,
        inclination_deg=2.0,
        u_value_W_m2K=5.0,
        ambient_temperature_C=4.0,
    )
    base.update(overrides)
    return PipeSegment(**base)  # type: ignore[arg-type]


class TestPipeSegment:
    def test_basic_geometry(self) -> None:
        s = _seg()
        assert s.outer_diameter_m == pytest.approx(0.224)
        assert s.cross_section_area_m2 == pytest.approx(0.031416, rel=1e-3)
        assert s.elevation_change_m == pytest.approx(1000.0 * 0.0348994, rel=1e-3)

    def test_wall_thicker_than_diameter_rejected(self) -> None:
        with pytest.raises(ValidationError):
            _seg(wall_thickness_m=0.30)

    def test_inclination_bounds(self) -> None:
        with pytest.raises(ValidationError):
            _seg(inclination_deg=120.0)

    def test_frozen(self) -> None:
        s = _seg()
        with pytest.raises(ValidationError):
            s.length_m = 50.0  # type: ignore[misc]


class TestNetwork:
    def test_total_length_and_iter(self) -> None:
        net = Network(
            name="line", segments=(_seg("A", length_m=500.0), _seg("B", length_m=1500.0))
        )
        assert net.total_length_m == 2000.0
        assert len(net) == 2
        assert [s.name for s in net] == ["A", "B"]

    def test_duplicate_names_rejected(self) -> None:
        with pytest.raises(ValidationError):
            Network(name="bad", segments=(_seg("X"), _seg("X")))

    def test_must_have_at_least_one_segment(self) -> None:
        with pytest.raises(ValidationError):
            Network(name="empty", segments=())


class TestOperatingPoint:
    def _op(self, **overrides: float) -> OperatingPoint:
        base = dict(
            p_inlet_pa=1.5e7,
            p_outlet_pa=5.0e6,
            t_inlet_C=60.0,
            t_ambient_C=4.0,
            mass_flow_gas_kg_s=2.0,
            mass_flow_liquid_kg_s=8.0,
        )
        base.update(overrides)
        return OperatingPoint(**base)  # type: ignore[arg-type]

    def test_total_and_fraction(self) -> None:
        op = self._op()
        assert op.total_mass_flow_kg_s == 10.0
        assert op.gas_mass_fraction == pytest.approx(0.2)

    def test_outlet_must_be_below_inlet(self) -> None:
        with pytest.raises(ValidationError):
            self._op(p_outlet_pa=2.0e7)

    def test_zero_flow_rejected(self) -> None:
        with pytest.raises(ValidationError):
            self._op(mass_flow_gas_kg_s=0.0, mass_flow_liquid_kg_s=0.0)
