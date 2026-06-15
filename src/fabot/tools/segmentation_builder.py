"""Discretisation helpers — pure functions, no Pydantic / emitter coupling.

Two responsibilities:

1. :func:`build_lsegment` — turn a builder-style intent
   (``target_length_m``, ``boundary_in_m``, ``boundary_out_m``,
   ``grading_factor``, ``pin_distances_m``) into an explicit list of
   per-segment lengths summing exactly to ``length_m``.
2. :func:`section_index_for_distance` — given a list of segment lengths
   and a distance from the pipe inlet, return the 1-based section index
   whose **inlet boundary** sits closest to that distance (or, when the
   distance lies on a boundary within ``snap_tolerance_m``, that exact
   boundary's section).

All distances are metres. All lists are inlet-to-outlet.
"""

from __future__ import annotations

import math
from collections.abc import Sequence


__all__ = [
    "build_lsegment",
    "graded_run",
    "section_index_for_distance",
    "boundaries_from_lsegment",
]


# ---------------------------------------------------------------------------
# Geometric grading
# ---------------------------------------------------------------------------


def graded_run(
    s_start: float,
    s_end: float,
    factor: float,
) -> tuple[float, ...]:
    """Geometric progression of segment lengths from ``s_start`` to ``s_end``.

    Returns the sequence (inclusive of both endpoints) where each entry
    is at most ``factor`` times the previous one. ``factor >= 1.0`` is
    required; pass ``s_end < s_start`` to grade *down*.

    Used as a building block by :func:`build_lsegment` for the
    refinement transitions at pipe inlets / outlets.
    """
    if factor < 1.0:
        raise ValueError(f"grading factor must be >= 1.0, got {factor}.")
    if s_start <= 0 or s_end <= 0:
        raise ValueError(
            f"segment lengths must be > 0 (s_start={s_start}, s_end={s_end})."
        )
    if math.isclose(s_start, s_end, rel_tol=1e-9):
        return (s_start,)
    if factor == 1.0:
        # No grading possible; degenerate to one entry.
        return (s_start,)
    out = [s_start]
    if s_end > s_start:
        cur = s_start
        while cur * factor < s_end:
            cur *= factor
            out.append(cur)
        out.append(s_end)
    else:
        cur = s_start
        while cur / factor > s_end:
            cur /= factor
            out.append(cur)
        out.append(s_end)
    return tuple(out)


# ---------------------------------------------------------------------------
# Builder
# ---------------------------------------------------------------------------


def _fill_uniform(length_m: float, target: float) -> list[float]:
    """Fill ``length_m`` with as-uniform-as-possible segments ≈ ``target``."""
    if length_m <= 0:
        return []
    n = max(1, int(round(length_m / target)))
    s = length_m / n
    return [s] * n


def _build_one_pin_span(
    span_length_m: float,
    boundary_in: float | None,
    boundary_out: float | None,
    target: float,
    factor: float,
    min_segment_m: float,
) -> list[float]:
    """Build segments filling exactly ``span_length_m``.

    Optionally start at ``boundary_in`` and/or end at ``boundary_out``,
    grading geometrically toward ``target`` in between, then filling the
    interior at ~``target``. Snaps to exact ``span_length_m`` by
    redistributing the residual into interior segments.
    """
    if span_length_m <= 0:
        raise ValueError(f"span_length_m must be > 0, got {span_length_m}.")
    if target <= 0:
        target = span_length_m
    target = min(target, span_length_m)

    head: list[float] = []
    tail: list[float] = []

    if boundary_in is not None and boundary_in < target:
        run = list(graded_run(boundary_in, target, factor))
        # drop trailing target — interior fill will provide it
        if math.isclose(run[-1], target, rel_tol=1e-6):
            run = run[:-1]
        head = run
    if boundary_out is not None and boundary_out < target:
        run = list(graded_run(target, boundary_out, factor))
        if math.isclose(run[0], target, rel_tol=1e-6):
            run = run[1:]
        tail = run

    # If head/tail alone overshoot the span, truncate proportionally.
    used = sum(head) + sum(tail)
    if used >= span_length_m:
        # Scale them down to fit; rare on real cases.
        scale = span_length_m / used
        scaled = [x * scale for x in head + tail]
        # Enforce min_segment_m by collapsing tiny entries into neighbours.
        return _enforce_min(scaled, min_segment_m)

    interior_length = span_length_m - used
    interior = _fill_uniform(interior_length, target)

    full = head + interior + tail
    # Snap exact: distribute residual into largest interior entry (or the
    # only entry).
    residual = span_length_m - sum(full)
    if abs(residual) > 1e-9:
        if interior:
            # Distribute proportionally over interior to preserve uniformity.
            total_int = sum(interior)
            for i in range(len(interior)):
                interior[i] += residual * (interior[i] / total_int)
            full = head + interior + tail
        else:
            full[-1] += residual

    return _enforce_min(full, min_segment_m)


def _enforce_min(segs: list[float], min_segment_m: float) -> list[float]:
    """Merge any segment shorter than ``min_segment_m`` into a neighbour.

    Preserves total length. Does not split — only merges. Returns a new
    list. If the result is empty (single tiny segment), returns the
    original sum as a single segment.
    """
    if not segs:
        return segs
    total = sum(segs)
    if total < min_segment_m:
        return [total]
    out: list[float] = []
    for s in segs:
        if s < min_segment_m and out:
            out[-1] += s
        elif s < min_segment_m and not out:
            # Stash; will merge into the next entry.
            out.append(s)
        else:
            if out and out[0] < min_segment_m and len(out) == 1:
                out[0] += s
            else:
                out.append(s)
    # Final pass: if last is too small, fold into previous.
    if len(out) >= 2 and out[-1] < min_segment_m:
        out[-2] += out[-1]
        out.pop()
    return out


def build_lsegment(
    length_m: float,
    *,
    target_length_m: float | None = None,
    boundary_in_m: float | None = None,
    boundary_out_m: float | None = None,
    grading_factor: float = 1.5,
    pin_distances_m: Sequence[float] = (),
    min_segment_m: float = 1.0,
) -> tuple[float, ...]:
    """Build an explicit ``LSEGMENT`` list from declared intent.

    Parameters
    ----------
    length_m
        Total pipe length [m]. The returned list sums to this exactly
        (within 1e-9 m).
    target_length_m
        Desired interior section length [m]. Defaults to ``length_m``
        (single segment) if not set and no other field is set.
    boundary_in_m, boundary_out_m
        Optional finer section length at the inlet / outlet end. The
        builder grades geometrically from this length up to
        ``target_length_m`` over a few segments.
    grading_factor
        Geometric ratio between adjacent graded segments. Default 1.5.
        Must be ≥ 1.0.
    pin_distances_m
        Distances from the inlet that **must** sit on a segment boundary.
        Each pin splits the pipe into spans; the builder applies the
        boundary refinement / target-length rule independently within
        each span. Pins must be strictly inside ``(0, length_m)`` and
        spaced apart by at least ``min_segment_m``.
    min_segment_m
        Minimum permitted segment length. Tiny segments produced by
        snapping or by aggressive pinning are merged into neighbours.

    Returns
    -------
    tuple[float, ...]
        Per-segment lengths inlet-to-outlet, summing to ``length_m``.
    """
    if length_m <= 0:
        raise ValueError(f"length_m must be > 0, got {length_m}.")
    if grading_factor < 1.0:
        raise ValueError(
            f"grading_factor must be >= 1.0, got {grading_factor}."
        )

    pins = sorted(float(p) for p in pin_distances_m)
    for p in pins:
        if not (0 < p < length_m):
            raise ValueError(
                f"pin_distances_m: {p} must be strictly inside (0, {length_m})."
            )
    for a, b in zip(pins, pins[1:]):
        if (b - a) < min_segment_m:
            raise ValueError(
                f"pin_distances_m: {a} and {b} are closer than "
                f"min_segment_m={min_segment_m}."
            )

    target = target_length_m if target_length_m is not None else length_m

    # Build span boundaries: 0, pin_1, ..., pin_k, length_m
    boundaries = [0.0, *pins, length_m]

    # For each span, decide which end (if any) gets a refinement.
    # - First span: boundary_in_m at its inlet (the pipe inlet);
    #   no refinement at its outlet (which is either a pin or the
    #   pipe outlet — pins are not boundary refinements per se).
    # - Last span: boundary_out_m at its outlet.
    # - Pins are 'sharp': no automatic refinement on either side. The
    #   user can request it by setting boundary_in/out on the pipe
    #   spec, which only applies at the pipe ends.
    out: list[float] = []
    n_spans = len(boundaries) - 1
    for i in range(n_spans):
        span_len = boundaries[i + 1] - boundaries[i]
        b_in = boundary_in_m if i == 0 else None
        b_out = boundary_out_m if i == n_spans - 1 else None
        out.extend(
            _build_one_pin_span(
                span_len, b_in, b_out, target, grading_factor, min_segment_m,
            )
        )

    # Final integrity check.
    s = sum(out)
    if not math.isclose(s, length_m, abs_tol=1e-6, rel_tol=1e-9):
        # Should not happen — _build_one_pin_span snaps each span exactly.
        residual = length_m - s
        if out:
            out[-1] += residual
    return tuple(out)


# ---------------------------------------------------------------------------
# Section index lookup
# ---------------------------------------------------------------------------


def boundaries_from_lsegment(lsegment_m: Sequence[float]) -> tuple[float, ...]:
    """Cumulative boundary positions ``[0, l1, l1+l2, ..., total]``."""
    out = [0.0]
    cum = 0.0
    for s in lsegment_m:
        cum += float(s)
        out.append(cum)
    return tuple(out)


def section_index_for_distance(
    lsegment_m: Sequence[float],
    distance_m: float,
    *,
    snap_tolerance_m: float = 1.0,
) -> int:
    """Return the 1-based section index containing ``distance_m``.

    Conventions:

    * ``distance_m == 0``           → section 1 (inlet of section 1).
    * ``distance_m == sum(lsegs)``  → section ``N`` (outlet of last).
    * If ``distance_m`` lies within ``snap_tolerance_m`` of an interior
      boundary, returns the index of the section whose **inlet** is that
      boundary (i.e. the downstream side).

    Raises
    ------
    ValueError
        If ``distance_m`` is outside ``[0, total]``.
    """
    if not lsegment_m:
        raise ValueError("lsegment_m must be non-empty.")
    boundaries = boundaries_from_lsegment(lsegment_m)
    total = boundaries[-1]
    if distance_m < -snap_tolerance_m or distance_m > total + snap_tolerance_m:
        raise ValueError(
            f"distance {distance_m} outside pipe length [0, {total}]."
        )
    # Snap to bounded range.
    d = max(0.0, min(total, distance_m))
    n = len(lsegment_m)
    if d <= boundaries[0] + snap_tolerance_m:
        return 1
    if d >= boundaries[-1] - snap_tolerance_m:
        return n
    for i in range(1, n):
        # boundaries[i] is the boundary between section i and section i+1.
        # If d is on it (within tol), prefer the downstream side.
        if abs(d - boundaries[i]) <= snap_tolerance_m:
            return i + 1
        if boundaries[i - 1] < d < boundaries[i]:
            return i
    return n
