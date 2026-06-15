"""A single steady-state operating point at the network boundaries."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, model_validator


class OperatingPoint(BaseModel):
    """Boundary conditions for a single steady-state OLGA case.

    The simulator is given inlet pressure & temperature plus phase mass
    flow rates; outlet pressure is observed (or fixed, depending on
    boundary mode). All quantities are SI.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    p_inlet_pa: float = Field(gt=0.0, description="Inlet pressure [Pa].")
    p_outlet_pa: float = Field(gt=0.0, description="Outlet pressure [Pa].")
    t_inlet_C: float = Field(description="Inlet temperature [°C].")
    t_ambient_C: float = Field(description="Ambient temperature [°C] (default if segment has none).")
    mass_flow_gas_kg_s: float = Field(ge=0.0, description="Gas-phase mass flow at inlet [kg/s].")
    mass_flow_liquid_kg_s: float = Field(ge=0.0, description="Liquid-phase mass flow at inlet [kg/s].")
    water_cut: float = Field(default=0.0, ge=0.0, le=1.0, description="Water volume fraction of liquid [-].")

    @model_validator(mode="after")
    def _check_pressures_and_flow(self) -> OperatingPoint:
        if self.p_outlet_pa >= self.p_inlet_pa:
            raise ValueError(
                f"p_outlet_pa ({self.p_outlet_pa}) must be < p_inlet_pa ({self.p_inlet_pa})."
            )
        if self.mass_flow_gas_kg_s == 0.0 and self.mass_flow_liquid_kg_s == 0.0:
            raise ValueError("At least one of mass_flow_gas_kg_s / mass_flow_liquid_kg_s must be > 0.")
        return self

    @property
    def total_mass_flow_kg_s(self) -> float:
        return self.mass_flow_gas_kg_s + self.mass_flow_liquid_kg_s

    @property
    def gas_mass_fraction(self) -> float:
        total = self.total_mass_flow_kg_s
        return self.mass_flow_gas_kg_s / total if total > 0 else 0.0
