"""Source state: the resolved inlet boundary attached to a network branch.

These types are the **domain-side** counterpart of the user-facing
``fabot.olga.network_builder.SourceSpec`` family. They are what the OLGA
emitter (Phase 12.3) consumes — the spec layer (Phase 12.1) is
LLM-facing JSON; the domain layer is what the rest of the codebase
threads through.

Three source kinds are supported, mirroring the spec discriminator:

- ``MASSFLOW`` — signed mass-flow boundary. Negative value = sink
  (in-line withdrawal). Carries ``temperature_C`` and
  ``gas_mass_fraction``; for negative flow the temperature / GMF are
  irrelevant but kept for round-trip symmetry.
- ``PRESSUREDRIVEN`` — linear inflow (IPR) boundary:
  ``q = PI · (P_res − P_well)``. Productivity index is in
  ``kg/s/Pa``; reservoir pressure in Pa.
- ``INFLOWRELATION`` — explicit table mapping bottom-hole pressure
  to mass flow. Both arrays must be the same length and strictly
  monotonic in ``pressure_pa``.

All three carry a ``location`` resolved to a ``(branch, pipe_index,
section)`` tuple so the genkey emitter can pin the source to the
right OLGA flowpath / pipe / section without re-parsing strings.
"""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, ConfigDict, Field, model_validator


class SourceKind(str, Enum):
    """The three boundary types supported in v2."""

    MASSFLOW = "massflow"
    PRESSUREDRIVEN = "pressuredriven"
    INFLOWRELATION = "inflowrelation"


class ResolvedSourceLocation(BaseModel):
    """Domain-side resolved location for a source.

    Mirrors :class:`fabot.olga.network_builder.ResolvedLocation` but carries
    only the fields the OLGA emitter needs (no pipe label string —
    the emitter rebuilds it from ``branch_name`` and ``pipe_index``).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    branch_name: str = Field(min_length=1)
    pipe_index: int = Field(ge=1)
    section: int = Field(ge=1)


class SourceState(BaseModel):
    """Resolved inlet boundary for one source.

    The shape is a flat carrier — the discriminator is :attr:`kind`,
    and only the fields relevant to that kind are required. Every
    other field is optional. Validators enforce the per-kind contract
    so the emitter can trust whatever ``kind`` says is set.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    kind: SourceKind
    location: ResolvedSourceLocation

    # Common to all kinds — composition the source injects.
    temperature_C: float | None = None
    gas_mass_fraction: float | None = Field(default=None, ge=0.0, le=1.0)

    # MASSFLOW
    mass_flow_kg_s: float | None = None

    # PRESSUREDRIVEN
    reservoir_pressure_pa: float | None = Field(default=None, gt=0.0)
    productivity_index_kg_s_per_pa: float | None = Field(default=None, gt=0.0)

    # INFLOWRELATION
    pressure_pa_table: tuple[float, ...] | None = None
    mass_flow_kg_s_table: tuple[float, ...] | None = None

    # Optional override of which BLACKOILFEED this source injects.
    # ``None`` ⇒ the case's primary fluid label (back-compat). When set,
    # must match either the primary fluid or one of
    # ``CaseSpec.extra_fluids``. Only meaningful in blackoil mode; the
    # ``.tab`` path ignores it (single PVT table, no feed library).
    feed_label: str | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def _check_kind_fields(self) -> SourceState:
        if self.kind is SourceKind.MASSFLOW:
            if self.mass_flow_kg_s is None:
                raise ValueError(
                    f"source '{self.name}': kind=MASSFLOW requires mass_flow_kg_s."
                )
            if self.temperature_C is None or self.gas_mass_fraction is None:
                raise ValueError(
                    f"source '{self.name}': kind=MASSFLOW requires "
                    "temperature_C and gas_mass_fraction."
                )
        elif self.kind is SourceKind.PRESSUREDRIVEN:
            if self.reservoir_pressure_pa is None:
                raise ValueError(
                    f"source '{self.name}': kind=PRESSUREDRIVEN requires "
                    "reservoir_pressure_pa."
                )
            if self.productivity_index_kg_s_per_pa is None:
                raise ValueError(
                    f"source '{self.name}': kind=PRESSUREDRIVEN requires "
                    "productivity_index_kg_s_per_pa."
                )
            if self.temperature_C is None or self.gas_mass_fraction is None:
                raise ValueError(
                    f"source '{self.name}': kind=PRESSUREDRIVEN requires "
                    "temperature_C and gas_mass_fraction."
                )
        elif self.kind is SourceKind.INFLOWRELATION:
            if self.pressure_pa_table is None or self.mass_flow_kg_s_table is None:
                raise ValueError(
                    f"source '{self.name}': kind=INFLOWRELATION requires "
                    "pressure_pa_table and mass_flow_kg_s_table."
                )
            if len(self.pressure_pa_table) != len(self.mass_flow_kg_s_table):
                raise ValueError(
                    f"source '{self.name}': INFLOWRELATION tables must have "
                    f"equal length (got {len(self.pressure_pa_table)} vs "
                    f"{len(self.mass_flow_kg_s_table)})."
                )
            if len(self.pressure_pa_table) < 2:
                raise ValueError(
                    f"source '{self.name}': INFLOWRELATION needs at least 2 "
                    "(P, q) points."
                )
            ps = self.pressure_pa_table
            if not all(ps[i] < ps[i + 1] for i in range(len(ps) - 1)):
                raise ValueError(
                    f"source '{self.name}': INFLOWRELATION pressure_pa_table "
                    "must be strictly increasing."
                )
            if any(p <= 0 for p in ps):
                raise ValueError(
                    f"source '{self.name}': INFLOWRELATION pressures must be "
                    "positive."
                )
            if self.temperature_C is None or self.gas_mass_fraction is None:
                raise ValueError(
                    f"source '{self.name}': kind=INFLOWRELATION requires "
                    "temperature_C and gas_mass_fraction."
                )
        return self

    @property
    def is_sink(self) -> bool:
        """True when this source is acting as a sink (negative MASSFLOW)."""
        return (
            self.kind is SourceKind.MASSFLOW
            and self.mass_flow_kg_s is not None
            and self.mass_flow_kg_s < 0.0
        )


__all__ = [
    "ResolvedSourceLocation",
    "SourceKind",
    "SourceState",
]
