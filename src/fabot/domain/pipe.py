"""Pipe segment: the atomic geometry/insulation unit of a network."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, model_validator


class PipeSegment(BaseModel):
    """A single pipe segment, mirroring an OLGA pipe / branch element.

    All quantities are SI. Inclination is measured from horizontal:
    +90° = vertical up, -90° = vertical down, 0° = horizontal.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    length_m: float = Field(gt=0.0, description="Segment length [m].")
    inner_diameter_m: float = Field(gt=0.0, description="Inner diameter [m].")
    wall_thickness_m: float = Field(gt=0.0, description="Pipe wall thickness [m].")
    roughness_m: float = Field(ge=0.0, description="Absolute roughness [m].")
    inclination_deg: float = Field(ge=-90.0, le=90.0, description="Inclination from horizontal [deg].")
    u_value_W_m2K: float = Field(ge=0.0, description="Overall heat transfer coefficient [W/(m²·K)].")
    ambient_temperature_C: float = Field(description="Ambient temperature surrounding the segment [°C].")
    section_length_m: float | None = Field(
        default=None,
        gt=0.0,
        description=(
            "Target OLGA section length [m]. ``None`` ⇒ default 100 m rule "
            "applied at emit time."
        ),
    )
    discretisation: object | None = Field(
        default=None,
        description=(
            "Optional ``fabot.olga.case_runner.Discretisation`` carrying explicit "
            "LSEGMENT / NSEGMENT or builder fields. Typed as ``object`` to "
            "avoid a domain→case import cycle; emitter consumes it directly."
        ),
    )

    @model_validator(mode="after")
    def _check_geometry(self) -> PipeSegment:
        if self.wall_thickness_m >= self.inner_diameter_m:
            raise ValueError(
                f"wall_thickness_m ({self.wall_thickness_m}) must be smaller than "
                f"inner_diameter_m ({self.inner_diameter_m})."
            )
        return self

    @property
    def outer_diameter_m(self) -> float:
        return self.inner_diameter_m + 2.0 * self.wall_thickness_m

    @property
    def cross_section_area_m2(self) -> float:
        from math import pi

        return pi * 0.25 * self.inner_diameter_m**2

    @property
    def elevation_change_m(self) -> float:
        from math import radians, sin

        return self.length_m * sin(radians(self.inclination_deg))
