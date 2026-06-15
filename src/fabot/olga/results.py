"""Result schemas returned by OLGA adapters."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from fabot.olga.log_reader import LogSummary


@dataclass(frozen=True)
class SegmentResults:
    """Per-segment steady-state values along the network."""

    segment_names: tuple[str, ...]
    pressure_pa: np.ndarray  # inlet pressure of each segment
    temperature_K: np.ndarray  # inlet temperature of each segment
    liquid_holdup: np.ndarray  # mean holdup per segment
    pressure_drop_pa: np.ndarray  # ΔP per segment
    temperature_drop_K: np.ndarray  # ΔT per segment
    outlet_pressure_pa: float
    outlet_temperature_K: float

    def __post_init__(self) -> None:
        n = len(self.segment_names)
        for name, arr in (
            ("pressure_pa", self.pressure_pa),
            ("temperature_K", self.temperature_K),
            ("liquid_holdup", self.liquid_holdup),
            ("pressure_drop_pa", self.pressure_drop_pa),
            ("temperature_drop_K", self.temperature_drop_K),
        ):
            if arr.shape != (n,):
                raise ValueError(f"{name} must have shape ({n},); got {arr.shape}.")


@dataclass(frozen=True)
class SteadyResult:
    """A single steady-state OLGA run."""

    case_name: str
    segments: SegmentResults
    workdir: Path
    log_path: Path | None = None
    raw_outputs: dict[str, Path] = field(default_factory=dict)
    log_summary: LogSummary = field(default_factory=LogSummary)


@dataclass(frozen=True)
class TrendSeries:
    """A single OLGA trend-data variable as a time series."""

    variable: str
    unit: str
    time_s: np.ndarray
    values: np.ndarray
    pipe: str | None = None
    section: int | None = None

    def __post_init__(self) -> None:
        if self.time_s.shape != self.values.shape:
            raise ValueError(
                f"time/value length mismatch: {self.time_s.shape} vs {self.values.shape}."
            )


@dataclass(frozen=True)
class ProfileSnapshot:
    """An OLGA profile-data snapshot at one time step."""

    variable: str
    unit: str
    time_s: float
    pipe: str
    section_distance_m: np.ndarray
    values: np.ndarray


@dataclass(frozen=True)
class TransientResult:
    """A transient OLGA run with trend + profile data."""

    case_name: str
    trends: tuple[TrendSeries, ...]
    profiles: tuple[ProfileSnapshot, ...]
    workdir: Path
    log_path: Path | None = None
    raw_outputs: dict[str, Path] = field(default_factory=dict)
    log_summary: LogSummary = field(default_factory=LogSummary)

    def trend(self, variable: str) -> TrendSeries:
        for t in self.trends:
            if t.variable.upper() == variable.upper():
                return t
        raise KeyError(f"Trend variable {variable!r} not found.")
