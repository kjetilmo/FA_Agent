"""Reconstruct the seabed profile from a list of pipes.

The inverse of :mod:`fabot.tools.bathymetry_smoother.as_built_pipes`. Used by every
study that overlays bathymetry under a TM/HOL profile (cooldown,
sine-bathy, blowdown). Currently hand-rolled in three different
``plot.py`` files with slightly different conventions; this is the
single source of truth.

Inputs are accepted as either a list of :class:`fabot.olga.case_runner.PipeSpec`
objects or a list of plain dicts (as deserialised from ``case.json``)
— so the caller does not need to round-trip through Pydantic.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Iterable

import numpy as np


@dataclass(frozen=True)
class SeabedProfile:
    """Seabed nodes ``(x, z)`` in metres along the line.

    ``x[0] == 0`` (inlet at origin); ``z[0] == 0`` (datum at inlet,
    convention from :mod:`fabot.tools.bathymetry_smoother`). One node per pipe
    boundary, so ``len(x) == len(pipes) + 1``.
    """

    x_m: np.ndarray
    z_m: np.ndarray

    @property
    def total_length_m(self) -> float:
        return float(self.x_m[-1])

    @property
    def total_length_km(self) -> float:
        return self.total_length_m / 1000.0

    def section_centres_m(self) -> np.ndarray:
        """Mid-point of each pipe along the seabed (n_pipes,)."""
        return 0.5 * (self.x_m[:-1] + self.x_m[1:])


def _pipe_attr(pipe: Any, key: str) -> float:
    """Read ``key`` from either a Pydantic PipeSpec or a plain dict."""
    if isinstance(pipe, dict):
        return float(pipe[key])
    return float(getattr(pipe, key))


def seabed_from_pipes(pipes: Iterable[Any]) -> SeabedProfile:
    """Build the ``(x, z)`` seabed walk from a list of pipes.

    Each pipe contributes one segment of horizontal length
    ``length_m · cos(θ)`` and vertical change
    ``length_m · sin(θ)`` where ``θ = inclination_deg``. The result
    has one more node than there are pipes.

    Sign convention matches :mod:`fabot.tools.bathymetry_smoother`: positive
    ``inclination_deg`` is uphill (z increases downstream).
    """
    pipes = list(pipes)
    if not pipes:
        raise ValueError("seabed_from_pipes: pipes list is empty.")
    x = [0.0]
    z = [0.0]
    for p in pipes:
        L = _pipe_attr(p, "length_m")
        theta = math.radians(_pipe_attr(p, "inclination_deg"))
        x.append(x[-1] + L * math.cos(theta))
        z.append(z[-1] + L * math.sin(theta))
    return SeabedProfile(x_m=np.asarray(x), z_m=np.asarray(z))


def slant_length_m(pipes: Iterable[Any]) -> float:
    """Sum of ``length_m`` over the pipes — the as-built line length.

    Differs from ``SeabedProfile.total_length_m`` (which is the
    *horizontal* projection) for any line with non-zero inclinations.
    The slant length is what most reports cite.
    """
    return sum(_pipe_attr(p, "length_m") for p in pipes)


def max_inclination_deg(pipes: Iterable[Any]) -> float:
    """Largest absolute inclination over all pipes, degrees.

    Useful for the Playbook B sanity check on bathymetry processing
    (max inclination > 30° usually indicates a survey-units problem).
    """
    return max(abs(_pipe_attr(p, "inclination_deg")) for p in pipes)


__all__ = [
    "SeabedProfile",
    "seabed_from_pipes",
    "slant_length_m",
    "max_inclination_deg",
]
