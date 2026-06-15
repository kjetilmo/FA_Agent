"""Lightweight fluid-model references (PVT-table or parametric blackoil).

There are two concrete fluid models in v2:

* :class:`TabFluid` — references an OLGA-compatible ``.tab`` file on
  disk. Selected by ``OPTIONS FLOWMODEL=OLGAHD`` + ``FILES PVTFILE=…``.
* :class:`BlackOilFluid` — parametric. Selected by
  ``OPTIONS COMPOSITIONAL=BLACKOIL, FLOWMODEL=OLGAHD`` and the
  ``BLACKOILCOMPONENT`` / ``BLACKOILFEED`` library block. Verified
  against ``opi.exe`` for both PHASE=OIL (medium oil) and PHASE=GAS
  (gas/condensate); see ``.github/instructions/fa-olga-reference.instructions.md``.

The full PVT lookup is implemented in :mod:`fabot.tools` (``.tab`` only).
These domain entities keep just enough information to identify and
emit the fluid into a genkey.

Downstream code dispatches on ``fluid.kind`` (``"tab"`` or
``"blackoil"``) — both classes carry that field and a ``label`` field.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator


class TabFluid(BaseModel):
    """Reference to an OLGA-compatible PVT table and its key descriptors."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["tab"] = "tab"
    label: str = Field(min_length=1, description="Human-readable fluid label (matches PVTTABLE LABEL).")
    pvt_table_path: Path = Field(description="Absolute path to the .tab file.")
    std_gas_density_kg_m3: float | None = Field(default=None, gt=0.0)
    std_oil_density_kg_m3: float | None = Field(default=None, gt=0.0)
    std_water_density_kg_m3: float | None = Field(default=None, gt=0.0)
    gor_Sm3_Sm3: float | None = Field(default=None, ge=0.0)
    water_cut: float | None = Field(default=None, ge=0.0, le=1.0)

    @field_validator("pvt_table_path")
    @classmethod
    def _resolve(cls, value: Path) -> Path:
        return Path(value).expanduser().resolve()


class BlackOilFluid(BaseModel):
    """Parametric blackoil fluid for OLGA's native COMPOSITIONAL=BLACKOIL mode.

    All densities are specific gravities at standard conditions
    (water = 1000 kg/m³, air = 1.2256 kg/m³). GOR is volumetric at
    standard conditions (Sm³ gas / Sm³ oil). The ``regime`` tag drives
    the OLGA SOURCE ``PHASE`` keyword (``OIL`` for oil-dominated feeds,
    ``GAS`` for gas/condensate); it does not change the underlying
    PVT correlations.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["blackoil"] = "blackoil"
    label: str = Field(
        min_length=1,
        description="Feed label written to BLACKOILFEED LABEL and BRANCH FLUID.",
    )
    regime: Literal["oil", "gas_condensate"] = Field(
        description=(
            "Selects the SOURCE PHASE keyword: 'oil' → PHASE=OIL "
            "(FEEDSTDFLOW interpreted as oil Sm³/s); 'gas_condensate' "
            "→ PHASE=GAS (FEEDSTDFLOW interpreted as gas Sm³/s)."
        ),
    )
    oil_specific_gravity: float = Field(
        gt=0.0, le=1.5, description="Oil SG at SC, water = 1.0. Typical 0.7–0.95."
    )
    gas_specific_gravity: float = Field(
        gt=0.0, le=2.0, description="Gas SG at SC, air = 1.0. Typical 0.55–0.85."
    )
    gor_Sm3_Sm3: float = Field(
        ge=0.0,
        description=(
            "Gas-oil ratio (Sm³ gas / Sm³ oil). Oil regime: 50–500 typical. "
            "Gas/condensate regime: 1000–10000+ typical (CGR = 1/GOR)."
        ),
    )
    co2_mole_fraction: float = Field(
        default=0.0, ge=0.0, le=1.0,
        description="CO₂ mole fraction in the gas component (0 if unknown).",
    )
    n2_mole_fraction: float = Field(
        default=0.0, ge=0.0, le=1.0,
        description="N₂ mole fraction in the gas component (0 if unknown).",
    )
    water_specific_gravity: float = Field(
        default=1.0, gt=0.0, le=1.3,
        description="Water/brine SG at SC. Defaults to fresh water (1.0).",
    )
    water_cut: float = Field(
        default=0.0, ge=0.0, lt=1.0,
        description=(
            "Water-cut as volumetric fraction at SC. 0 = no produced "
            "water (default). Strict <1 — pure water is out of scope."
        ),
    )

    # --- Helpers used by the source-flow conversion --------------------

    @property
    def rho_oil_sc_kg_m3(self) -> float:
        """Oil density at standard conditions [kg/m³]."""
        return self.oil_specific_gravity * 999.014

    @property
    def rho_gas_sc_kg_m3(self) -> float:
        """Gas density at standard conditions [kg/m³]."""
        return self.gas_specific_gravity * 1.2256

    @property
    def rho_water_sc_kg_m3(self) -> float:
        """Water density at standard conditions [kg/m³]."""
        return self.water_specific_gravity * 999.014

    def feed_std_flow_Sm3_s(self, mass_flow_kg_s: float) -> float:
        """Convert a mass flow into FEEDSTDFLOW for the regime's reference phase.

        OLGA's blackoil ``SOURCE`` keyword takes ``FEEDSTDFLOW`` in
        volumetric standard-condition units of the phase named by
        ``PHASE`` — Sm³/s of oil for ``regime='oil'``, Sm³/s of gas
        for ``regime='gas_condensate'``. Recombination uses the
        feed's GOR + water cut + standard densities.

        For the gas/condensate regime ``GOR`` must be > 0 (otherwise
        the recombined feed has no gas component to define a
        gas-volumetric basis).
        """
        rho_o = self.rho_oil_sc_kg_m3
        rho_g = self.rho_gas_sc_kg_m3
        rho_w = self.rho_water_sc_kg_m3
        wc = self.water_cut
        # Sm³ water per Sm³ oil at SC.
        wor = wc / (1.0 - wc) if wc > 0.0 else 0.0
        if self.regime == "oil":
            m_per_vsc_oil = rho_o + self.gor_Sm3_Sm3 * rho_g + wor * rho_w
            return mass_flow_kg_s / m_per_vsc_oil
        # gas_condensate
        if self.gor_Sm3_Sm3 <= 0.0:
            raise ValueError(
                "BlackOilFluid.regime='gas_condensate' requires gor_Sm3_Sm3 > 0 "
                "(GOR is the basis for the gas-volumetric standard flow)."
            )
        cgr = 1.0 / self.gor_Sm3_Sm3  # Sm³ oil / Sm³ gas
        wgr = wor * cgr               # Sm³ water / Sm³ gas
        m_per_vsc_gas = rho_g + cgr * rho_o + wgr * rho_w
        return mass_flow_kg_s / m_per_vsc_gas


# Discriminated union — downstream code accepts both, dispatches on
# ``kind``. ``Fluid`` is exposed as a type alias so existing imports of
# ``from fabot.domain import Fluid`` continue to work as a type hint.
Fluid = Annotated[Union[TabFluid, BlackOilFluid], Field(discriminator="kind")]


__all__ = ["Fluid", "TabFluid", "BlackOilFluid"]
