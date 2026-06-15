"""Reference fluid presets — parametric blackoil fluids ready to drop into a CaseSpec.

These are screening-level defaults. For design-of-record studies use a
measured PVT table (TabFluid) sourced from PVTsim / Multiflash.

Each factory returns a fully-validated :class:`BlackOilFluid`. Callers
may pass ``label=...`` to rename the feed; all other parameters can
also be overridden via keyword arguments.
"""

from __future__ import annotations

from typing import Any

from fabot.domain.fluid import BlackOilFluid


def light_gas_condensate(
    label: str = "LightGasCondensate",
    **overrides: Any,
) -> BlackOilFluid:
    """Light gas/condensate, γ_g ≈ 0.7, GOR ≈ 8000 Sm³/Sm³ (CGR ≈ 125 Sm³/Sm³).

    Representative of a North-Sea wet-gas line. ``regime='gas_condensate'``
    → SOURCE PHASE=GAS.
    """
    defaults: dict[str, Any] = dict(
        label=label,
        regime="gas_condensate",
        oil_specific_gravity=0.78,
        gas_specific_gravity=0.70,
        gor_Sm3_Sm3=8000.0,
        co2_mole_fraction=0.02,
        n2_mole_fraction=0.01,
    )
    defaults.update(overrides)
    return BlackOilFluid.model_validate(defaults)


def medium_blackoil(
    label: str = "MediumBlackoil",
    **overrides: Any,
) -> BlackOilFluid:
    """Medium oil, ≈ 30 °API, γ_g ≈ 0.75, GOR ≈ 150 Sm³/Sm³.

    Representative of a typical North-Sea / GoM oil-development tieback.
    ``regime='oil'`` → SOURCE PHASE=OIL.
    """
    defaults: dict[str, Any] = dict(
        label=label,
        regime="oil",
        oil_specific_gravity=0.876,  # 30 °API → 0.876 SG (γ = 141.5/(131.5+°API))
        gas_specific_gravity=0.75,
        gor_Sm3_Sm3=150.0,
    )
    defaults.update(overrides)
    return BlackOilFluid.model_validate(defaults)


def heavy_oil(
    label: str = "HeavyOil",
    **overrides: Any,
) -> BlackOilFluid:
    """Heavy crude, ≈ 18 °API, low GOR ≈ 30 Sm³/Sm³.

    Representative of heavy / extra-heavy oil developments. ``regime='oil'``
    → SOURCE PHASE=OIL.

    Reminder: the simplified blackoil model does **not** capture
    non-Newtonian rheology — for heavy-oil studies that hinge on
    viscosity, use a measured ``.tab`` instead.
    """
    defaults: dict[str, Any] = dict(
        label=label,
        regime="oil",
        oil_specific_gravity=0.946,  # 18 °API → 0.946 SG
        gas_specific_gravity=0.70,
        gor_Sm3_Sm3=30.0,
    )
    defaults.update(overrides)
    return BlackOilFluid.model_validate(defaults)


__all__ = [
    "heavy_oil",
    "light_gas_condensate",
    "medium_blackoil",
]
