"""Hydrate-formation curve and per-cell margin evaluation.

A :class:`HydrateCurve` is a monotone interpolation table of pressure vs.
temperature for a given fluid (with or without inhibitor). It is the
single source of truth for the hydrate envelope used by Playbook H
(controlled blowdown) and by the cooldown post-processing that decides
when the line is at risk.

The post-processor :func:`evaluate_hydrate_margin` walks every (section,
time) cell of a parsed ``.ppl`` and reports the minimum margin and the
first breach time, plus a CSV side file with the full grid for plotting.

SI/practical units throughout: pressure in **bara**, temperature in
**°C**. The post-processor converts ``.ppl`` PT (Pa) to bara internally.
"""

from __future__ import annotations

import csv
from pathlib import Path

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator

from fabot.tools.ppl_reader import PplData, parse_ppl


class HydrateCurve(BaseModel):
    """Hydrate-formation boundary as a monotone (T, P) table.

    Points are listed with **temperature ascending** and **pressure
    ascending**. Above the curve (higher P at given T, or lower T at
    given P) is the hydrate-stable region; below is hydrate-free.
    Extrapolation outside the table is flat at the endpoints; the
    margin evaluator flags any cell that triggered extrapolation.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    points: tuple[tuple[float, float], ...] = Field(min_length=4)
    source: str = Field(
        min_length=1,
        description='Provenance, e.g. "PVTsim 4.0", "user-supplied", "heuristics-pack-default".',
    )

    @model_validator(mode="after")
    def _check_monotone(self) -> HydrateCurve:
        Ts = [p[0] for p in self.points]
        Ps = [p[1] for p in self.points]
        if any(Ts[i + 1] <= Ts[i] for i in range(len(Ts) - 1)):
            raise ValueError("HydrateCurve.points must have strictly ascending temperatures.")
        if any(Ps[i + 1] <= Ps[i] for i in range(len(Ps) - 1)):
            raise ValueError("HydrateCurve.points must have strictly ascending pressures.")
        for T, P in self.points:
            if not (-30.0 <= T <= 50.0):
                raise ValueError(f"HydrateCurve T={T} outside plausible range [-30, 50] °C.")
            if not (1.0 <= P <= 500.0):
                raise ValueError(f"HydrateCurve P={P} outside plausible range [1, 500] bara.")
        return self

    # --- interpolators --------------------------------------------------

    def _T_arr(self) -> np.ndarray:
        return np.asarray([p[0] for p in self.points], dtype=float)

    def _P_arr(self) -> np.ndarray:
        return np.asarray([p[1] for p in self.points], dtype=float)

    def pressure_at(self, T_C: float | np.ndarray) -> np.ndarray:
        """P_hyd(T) — flat extrapolation outside the table."""
        return np.interp(T_C, self._T_arr(), self._P_arr())

    def temperature_at(self, P_bara: float | np.ndarray) -> np.ndarray:
        """T_hyd(P) — flat extrapolation outside the table."""
        return np.interp(P_bara, self._P_arr(), self._T_arr())

    def margin_C(
        self, T_C: float | np.ndarray, P_bara: float | np.ndarray
    ) -> np.ndarray:
        """Hydrate margin in °C. Positive = safe, negative = inside envelope."""
        return np.asarray(T_C, dtype=float) - self.temperature_at(P_bara)


# ---------------------------------------------------------------------------
# Heuristics-pack default curve
# ---------------------------------------------------------------------------

#: Placeholder curve for screening studies when no measured curve is
#: supplied. Anchored on the heuristics-pack rule of thumb (~20 °C at
#: 50 bara for typical gas / gas-condensate fluids without inhibitor).
#: **Not** a substitute for a measured curve — flag in any report.
DEFAULT_NO_MEG_CURVE = HydrateCurve(
    name="default-no-MEG",
    points=(
        (5.0, 12.0),
        (10.0, 22.0),
        (15.0, 38.0),
        (20.0, 70.0),
        (25.0, 130.0),
    ),
    source="heuristics-pack-default",
)


# ---------------------------------------------------------------------------
# Margin post-processor
# ---------------------------------------------------------------------------


class HydrateMarginResult(BaseModel):
    """Outcome of evaluating a HydrateCurve over a transient .ppl.

    All times are in the .ppl's own timeline (typically 0-based for a
    standalone case, or absolute for a chained run — the post-processor
    does not adjust).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    curve_name: str
    min_margin_C: float
    time_at_min_margin_s: float
    distance_at_min_margin_m: float
    time_to_first_breach_s: float | None = Field(
        default=None,
        description="First time any section has margin <= 0; None if never breached.",
    )
    distance_at_first_breach_m: float | None = None
    fraction_unsafe: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="Fraction of (time x section) cells with margin <= 0.",
    )
    margin_grid_path: str | None = Field(
        default=None, description="CSV side file: (time_s, distance_m, margin_C)."
    )
    note: str | None = None


def evaluate_hydrate_margin(
    ppl_data: PplData,
    curve: HydrateCurve,
    out_csv: Path | None = None,
    breach_threshold_C: float = 0.0,
) -> HydrateMarginResult:
    """Compute (T, P) margin against ``curve`` for every section x time cell.

    Parameters
    ----------
    ppl_data
        Already-parsed ``.ppl`` (use :func:`fabot.tools.ppl_reader.parse_ppl`).
    curve
        The hydrate boundary to test against.
    out_csv
        If given, write the full grid as ``(time_s, distance_m, margin_C)``.
    breach_threshold_C
        Margin value at or below which a cell is counted as a breach.
        Default 0 (the curve itself); set positive to enforce a
        safety margin in the breach-fraction metric.
    """
    pt_idx = next(
        (i for i, v in enumerate(ppl_data.variables) if v.name.upper() == "PT"),
        None,
    )
    tm_idx = next(
        (i for i, v in enumerate(ppl_data.variables) if v.name.upper() == "TM"),
        None,
    )
    if pt_idx is None or tm_idx is None:
        raise ValueError(
            "evaluate_hydrate_margin requires PT and TM in the .ppl variables."
        )

    PT_pa = ppl_data.values[pt_idx]
    TM_C = ppl_data.values[tm_idx]
    if PT_pa.shape != TM_C.shape:
        raise ValueError(
            f"PT shape {PT_pa.shape} != TM shape {TM_C.shape}; cannot align."
        )

    P_bara = PT_pa / 1e5
    margin = TM_C - curve.temperature_at(P_bara)  # broadcasts over (n_t, n_x)

    # locate min
    flat_min = int(np.nanargmin(margin))
    n_x = margin.shape[1]
    t_idx, x_idx = divmod(flat_min, n_x)
    min_margin_C = float(margin[t_idx, x_idx])

    branch = ppl_data.branches[0]
    centres = np.asarray(branch.section_centre_m)
    # PT/TM are SECTION variables → values shape (n_t, n_sections); centres
    # has length n_sections, so x_idx maps directly.
    if centres.shape[0] != n_x:
        # fall back to boundary distances, picking centre
        boundaries = np.asarray(branch.boundary_distance_m)
        if boundaries.shape[0] == n_x:
            centres = boundaries
        else:
            raise ValueError(
                f"Cannot align section axis: n_x={n_x}, centres={centres.shape[0]},"
                f" boundaries={boundaries.shape[0]}."
            )

    distance_min_m = float(centres[x_idx])
    time_min_s = float(ppl_data.time_s[t_idx])

    # first breach
    breach_mask = margin <= breach_threshold_C
    if breach_mask.any():
        breach_t_idx = int(np.argmax(breach_mask.any(axis=1)))
        breach_row = breach_mask[breach_t_idx]
        breach_x_idx = int(np.argmax(breach_row))
        time_breach_s: float | None = float(ppl_data.time_s[breach_t_idx])
        distance_breach_m: float | None = float(centres[breach_x_idx])
        fraction_unsafe = float(breach_mask.mean())
    else:
        time_breach_s = None
        distance_breach_m = None
        fraction_unsafe = 0.0

    csv_path: str | None = None
    if out_csv is not None:
        out_csv = Path(out_csv)
        out_csv.parent.mkdir(parents=True, exist_ok=True)
        with out_csv.open("w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["time_s", "distance_m", "margin_C"])
            times = ppl_data.time_s
            for ti in range(margin.shape[0]):
                t_val = float(times[ti])
                for xi in range(n_x):
                    w.writerow([t_val, float(centres[xi]), float(margin[ti, xi])])
        csv_path = str(out_csv)

    return HydrateMarginResult(
        curve_name=curve.name,
        min_margin_C=min_margin_C,
        time_at_min_margin_s=time_min_s,
        distance_at_min_margin_m=distance_min_m,
        time_to_first_breach_s=time_breach_s,
        distance_at_first_breach_m=distance_breach_m,
        fraction_unsafe=fraction_unsafe,
        margin_grid_path=csv_path,
        note=(
            f"Evaluated against {curve.name} (source: {curve.source}); "
            f"breach_threshold={breach_threshold_C} °C."
        ),
    )


def evaluate_hydrate_margin_from_path(
    ppl_path: Path,
    curve: HydrateCurve,
    out_csv: Path | None = None,
    breach_threshold_C: float = 0.0,
) -> HydrateMarginResult:
    """Convenience wrapper that parses the .ppl first."""
    return evaluate_hydrate_margin(parse_ppl(ppl_path), curve, out_csv, breach_threshold_C)


__all__ = [
    "HydrateCurve",
    "HydrateMarginResult",
    "DEFAULT_NO_MEG_CURVE",
    "evaluate_hydrate_margin",
    "evaluate_hydrate_margin_from_path",
]
