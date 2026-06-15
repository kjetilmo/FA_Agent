"""As-built bathymetry processing.

Three pure-NumPy primitives that turn a raw seabed survey into a list
of :class:`fabot.olga.case_runner.PipeSpec` ready to drop into ``run_case``:

1. :func:`smooth` — rolling-mean low-pass over a fixed *horizontal*
   window. Drops the below-segment-resolution wiggles a real lay-vessel
   would average out.
2. :func:`resample` — interpolate the smoothed profile onto evenly
   spaced horizontal nodes ~ ``segment_length_m`` apart.
3. :func:`as_built_pipes` — emit one :class:`PipeSpec` per segment,
   with ``length_m`` = slant length and ``inclination_deg`` =
   ``atan2(dz, dx)`` in degrees.

:func:`process_bathymetry` runs all three with sensible defaults.
Synthetic raw-data generation is **not** part of this module — it is
not generally useful and lives in ``scripts/synthetic_tieback.py``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from fabot.olga.case_runner import PipeSpec


@dataclass(frozen=True)
class RawBathymetry:
    """Distance / elevation samples along the seabed (both in metres)."""

    distance_m: np.ndarray
    elevation_m: np.ndarray

    def __post_init__(self) -> None:
        if self.distance_m.shape != self.elevation_m.shape:
            raise ValueError(
                f"distance/elevation length mismatch: "
                f"{self.distance_m.shape} vs {self.elevation_m.shape}."
            )
        if self.distance_m.ndim != 1 or self.distance_m.size < 2:
            raise ValueError("distance_m must be 1-D with at least 2 samples.")
        if np.any(np.diff(self.distance_m) <= 0):
            raise ValueError("distance_m must be strictly increasing.")


# ---------------------------------------------------------------------------
# Smoothing
# ---------------------------------------------------------------------------


def smooth(raw: RawBathymetry, *, window_m: float = 100.0) -> RawBathymetry:
    """Rolling-mean low-pass over a fixed *horizontal* window.

    Assumes evenly-spaced samples in ``raw.distance_m``. The window is
    centred and the edges are handled with reflection so the smoothed
    series has the same length as the input.
    """
    if window_m <= 0:
        raise ValueError("window_m must be > 0.")
    step = float(raw.distance_m[1] - raw.distance_m[0])
    n_window = max(1, int(round(window_m / step)))
    if n_window <= 1:
        return raw
    pad = n_window // 2
    padded = np.pad(raw.elevation_m, pad, mode="reflect")
    kernel = np.ones(n_window) / n_window
    smoothed_full = np.convolve(padded, kernel, mode="same")
    smoothed = smoothed_full[pad : pad + raw.elevation_m.size]
    return RawBathymetry(distance_m=raw.distance_m.copy(), elevation_m=smoothed)


# ---------------------------------------------------------------------------
# Resampling -> as-built segments
# ---------------------------------------------------------------------------


def resample(
    profile: RawBathymetry,
    *,
    segment_length_m: float,
    forced_nodes_m: tuple[float, ...] = (),
    min_segment_m: float | None = None,
) -> RawBathymetry:
    """Resample to evenly-spaced *horizontal* nodes ~ ``segment_length_m`` apart.

    Returns the node series (one more node than segments). Linear
    interpolation in elevation between the input samples.

    ``forced_nodes_m`` is an optional tuple of horizontal distances
    (relative to ``profile.distance_m[0]``) that **must** appear as
    nodes in the output. Default-spaced nodes within ``min_segment_m``
    of any forced node are dropped, then the forced nodes are inserted
    in sorted order. Elevation is interpolated at each forced node from
    the input profile. Default ``min_segment_m`` is ``0.25 *
    segment_length_m``.

    Use this to align pipe-slice boundaries with anchor distances
    (e.g. a valve at "@1200m" from the branch inlet) so that slant
    length and elevation change are computed against the exact
    anchor chainage.
    """
    if segment_length_m <= 0:
        raise ValueError("segment_length_m must be > 0.")
    if min_segment_m is None:
        min_segment_m = 0.25 * segment_length_m
    total = float(profile.distance_m[-1] - profile.distance_m[0])
    n_seg = max(1, int(round(total / segment_length_m)))
    base = np.linspace(profile.distance_m[0], profile.distance_m[-1], n_seg + 1)

    if forced_nodes_m:
        x0 = float(profile.distance_m[0])
        x1 = float(profile.distance_m[-1])
        forced_abs = sorted(x0 + float(d) for d in forced_nodes_m)
        for fd in forced_abs:
            if not (x0 < fd < x1):
                raise ValueError(
                    f"forced_nodes_m: {fd - x0} must be strictly inside "
                    f"(0, {x1 - x0})."
                )
        # Drop base nodes within min_segment_m of any forced node (excluding
        # the two endpoints which we always keep).
        keep_mask = np.ones_like(base, dtype=bool)
        for i in range(1, len(base) - 1):
            for fd in forced_abs:
                if abs(base[i] - fd) < min_segment_m:
                    keep_mask[i] = False
                    break
        merged = np.concatenate([base[keep_mask], np.asarray(forced_abs)])
        merged = np.unique(np.sort(merged))
        nodes = merged
    else:
        nodes = base

    elev = np.interp(nodes, profile.distance_m, profile.elevation_m)
    return RawBathymetry(distance_m=nodes, elevation_m=elev)


def as_built_pipes(
    nodes: RawBathymetry,
    *,
    inner_diameter_m: float = 0.2032,
    wall_thickness_m: float = 0.012,
    roughness_m: float = 5e-5,
    u_value_W_m2K: float = 2.5,
    ambient_temperature_C: float = 4.0,
) -> tuple[PipeSpec, ...]:
    """Turn a resampled node series into one PipeSpec per segment.

    Each segment's ``length_m`` is the slant length between consecutive
    nodes; ``inclination_deg`` = ``atan2(dz, dx)`` in degrees.
    """
    d = nodes.distance_m
    z = nodes.elevation_m
    pipes: list[PipeSpec] = []
    for i in range(d.size - 1):
        dx = float(d[i + 1] - d[i])
        dz = float(z[i + 1] - z[i])
        length = math.hypot(dx, dz)
        incl = math.degrees(math.atan2(dz, dx))
        pipes.append(
            PipeSpec(
                length_m=length,
                inner_diameter_m=inner_diameter_m,
                wall_thickness_m=wall_thickness_m,
                roughness_m=roughness_m,
                inclination_deg=incl,
                u_value_W_m2K=u_value_W_m2K,
                ambient_temperature_C=ambient_temperature_C,
            )
        )
    return tuple(pipes)


# ---------------------------------------------------------------------------
# One-shot processing
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ProcessedBathymetry:
    """Result of :func:`process_bathymetry`.

    Carries the as-built pipes and the smoothed / resampled profiles
    so callers can show the LLM what the geometry looks like.
    """

    pipes: tuple[PipeSpec, ...]
    smoothed: RawBathymetry
    as_built_nodes: RawBathymetry


def process_bathymetry(
    raw: RawBathymetry,
    *,
    inner_diameter_m: float = 0.2032,
    wall_thickness_m: float = 0.012,
    roughness_m: float = 5e-5,
    u_value_W_m2K: float = 2.5,
    ambient_temperature_C: float = 4.0,
    smoothing_window_m: float = 100.0,
    segment_target_length_m: float = 200.0,
    forced_nodes_m: tuple[float, ...] = (),
) -> ProcessedBathymetry:
    """Smooth -> resample -> emit PipeSpecs.

    ``forced_nodes_m`` is forwarded to :func:`resample` to align slice
    boundaries with anchor distances. See that function's docstring.
    """
    smoothed = smooth(raw, window_m=smoothing_window_m)
    nodes = resample(
        smoothed,
        segment_length_m=segment_target_length_m,
        forced_nodes_m=forced_nodes_m,
    )
    pipes = as_built_pipes(
        nodes,
        inner_diameter_m=inner_diameter_m,
        wall_thickness_m=wall_thickness_m,
        roughness_m=roughness_m,
        u_value_W_m2K=u_value_W_m2K,
        ambient_temperature_C=ambient_temperature_C,
    )
    return ProcessedBathymetry(pipes=pipes, smoothed=smoothed, as_built_nodes=nodes)


__all__ = [
    "ProcessedBathymetry",
    "RawBathymetry",
    "as_built_pipes",
    "process_bathymetry",
    "resample",
    "smooth",
]
