"""Playbook J — feasibility-map plot template.

Copy into a study fence (e.g.
``runs/<study-slug>/plot_feasibility.py``) and edit the configured
constraint list / wave directories. Renders one filled-contour
feasibility map per life-point on the (ID, U) plane plus a combined
1×N panel.

Expected directory layout (Playbook J wave-1 / wave-2 conventions):

    runs/<study-slug>/wave-1/<life-point>/id-<value>-u-<value>/
    runs/<study-slug>/wave-2/<life-point>/id-<value>-u-<value>/   # optional

ID and U values in the case-dir name use ``p`` as the decimal point
(``id-0p20-u-2p5``); override ``name_parser`` if a different scheme
is in use.

Constraints are user-supplied callables ``(result, ID_m, U_W_m2K) ->
bool`` (True = feasible). The plotter shades the cell by feasibility
and overlays per-constraint boundary contours via interpolation. Each
constraint gets a distinct line colour; the combined feasible region
is filled green, infeasible red.

Usage::

    from scripts.plot_feasibility_map_template import (
        feasibility_map, feasibility_panel
    )

    def hydrate_ok(r, id_m, u):
        t = (r.get("scalars") or {}).get("t_out", {}).get("value")
        return t is not None and t >= 20.0

    def dp_ok(r, id_m, u):
        dp = r.get("kpis", {}).get("total_pressure_drop_pa") or 0
        return dp <= 30e5

    constraints = {"hydrate": hydrate_ok, "dp_cap": dp_ok}

    for lp in ("early", "mid", "late"):
        feasibility_map(
            wave_dirs=[Path("wave-1") / lp, Path("wave-2") / lp],
            out_path=Path(f"plots/feasibility_{lp}.png"),
            constraints=constraints,
            title=f"Feasibility map — {lp}",
        )
    feasibility_panel(
        life_points={
            "early": [Path("wave-1/early"), Path("wave-2/early")],
            "mid":   [Path("wave-1/mid"),   Path("wave-2/mid")],
            "late":  [Path("wave-1/late"),  Path("wave-2/late")],
        },
        out_path=Path("plots/feasibility_all.png"),
        constraints=constraints,
    )
"""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Callable, Iterable, Mapping

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402

ConstraintFn = Callable[[dict, float, float], bool]


# ---------------------------------------------------------------------------
# Loaders
# ---------------------------------------------------------------------------


def _default_name_parser(name: str) -> tuple[float, float]:
    """Parse ``id-0p20-u-2p5`` style names into (ID_m, U_W_m2K)."""
    parts = name.split("-")
    # Expect tokens: id, <id>, u, <u>
    id_tok = parts[parts.index("id") + 1]
    u_tok = parts[parts.index("u") + 1]
    return (
        float(id_tok.replace("p", ".")),
        float(u_tok.replace("p", ".")),
    )


def _load_cells(
    wave_dirs: Iterable[Path],
    name_parser: Callable[[str], tuple[float, float]] | None = None,
) -> list[dict]:
    """Walk wave directories and return one dict per case cell.

    Each cell carries ``id_m``, ``u``, ``wave`` (dir name), ``status``,
    and the parsed ``result`` payload. Cases without a ``result.json``
    are skipped silently — the stage's ``summarize.py`` is responsible
    for flagging missing results loudly.
    """
    parser = name_parser or _default_name_parser
    out: list[dict] = []
    for wdir in wave_dirs:
        if not wdir.exists():
            continue
        wave_label = wdir.parent.name if wdir.parent.name else wdir.name
        for cd in sorted(wdir.iterdir()):
            if not cd.is_dir():
                continue
            rj = cd / "result.json"
            if not rj.exists():
                continue
            try:
                id_m, u = parser(cd.name)
            except Exception:
                continue
            with rj.open() as fh:
                payload = json.load(fh)
            out.append({
                "id_m": id_m,
                "u": u,
                "wave": wave_label,
                "case_dir": cd.name,
                "status": payload.get("status"),
                "result": payload,
            })
    return out


# ---------------------------------------------------------------------------
# Feasibility evaluation
# ---------------------------------------------------------------------------


def _evaluate(
    cells: list[dict],
    constraints: Mapping[str, ConstraintFn],
) -> list[dict]:
    """Annotate each cell with per-constraint pass/fail and combined
    feasibility.

    A failed OLGA case (``status != "ok"``) is treated as infeasible
    on every constraint.
    """
    enriched = []
    for cell in cells:
        ok = cell["status"] == "ok"
        flags = {}
        for name, fn in constraints.items():
            if not ok:
                flags[name] = False
                continue
            try:
                flags[name] = bool(fn(cell["result"], cell["id_m"], cell["u"]))
            except Exception:
                flags[name] = False
        flags["__all__"] = all(flags.values())
        enriched.append({**cell, "flags": flags})
    return enriched


# ---------------------------------------------------------------------------
# Single-panel plot
# ---------------------------------------------------------------------------


_CONSTRAINT_COLORS = [
    "#1f77b4",  # blue   — hydrate
    "#d62728",  # red    — dp cap
    "#2ca02c",  # green  — sweep
    "#9467bd",  # purple — cooldown
    "#ff7f0e",  # orange — extras
]


def _grid_axes(cells: list[dict]) -> tuple[np.ndarray, np.ndarray]:
    ids = sorted({c["id_m"] for c in cells})
    us = sorted({c["u"] for c in cells})
    return np.asarray(ids), np.asarray(us)


def _matrix(
    cells: list[dict],
    ids: np.ndarray,
    us: np.ndarray,
    key: str,
) -> np.ndarray:
    """Build a 2D matrix of bool flag ``key`` indexed by (ID, U).

    Cells missing from a regular grid are NaN (rendered transparent).
    """
    mat = np.full((len(us), len(ids)), np.nan, dtype=float)
    for c in cells:
        i = int(np.argmin(np.abs(ids - c["id_m"])))
        j = int(np.argmin(np.abs(us - c["u"])))
        mat[j, i] = 1.0 if c["flags"][key] else 0.0
    return mat


def feasibility_map(
    *,
    wave_dirs: Iterable[Path],
    out_path: Path,
    constraints: Mapping[str, ConstraintFn],
    title: str = "Feasibility map",
    name_parser: Callable[[str], tuple[float, float]] | None = None,
    ax: plt.Axes | None = None,
    show_legend: bool = True,
) -> Path:
    """Render a single life-point's feasibility map.

    The combined feasible region is filled green; cells failing any
    constraint are filled red. Per-constraint boundaries are overlaid
    as contour lines (one colour per constraint) at the feasibility
    half-level (0.5). Refinement-wave cells are marked with crosses.
    """
    cells = _evaluate(_load_cells(wave_dirs, name_parser=name_parser), constraints)
    if not cells:
        raise RuntimeError(f"No cases loaded from {list(wave_dirs)}")

    ids, us = _grid_axes(cells)
    if len(ids) < 2 or len(us) < 2:
        raise RuntimeError(
            f"Need a 2D grid; got ids={ids.tolist()}, us={us.tolist()}"
        )

    combined = _matrix(cells, ids, us, "__all__")

    own_fig = ax is None
    if own_fig:
        fig, ax = plt.subplots(figsize=(7, 5.5))
    else:
        fig = ax.figure

    # Background shading: green = combined feasible, red = infeasible.
    cmap = matplotlib.colors.ListedColormap(["#fbb4ae", "#b3de69"])
    ax.pcolormesh(
        ids * 1000.0,  # mm
        us,
        combined,
        cmap=cmap,
        shading="nearest",
        vmin=0.0,
        vmax=1.0,
        alpha=0.55,
    )

    # Per-constraint boundaries via contour lines at 0.5 level.
    legend_handles = []
    for k, name in enumerate(constraints):
        mat = _matrix(cells, ids, us, name)
        # Skip if uniformly true or false — no contour to draw.
        if np.nanmin(mat) == np.nanmax(mat):
            continue
        color = _CONSTRAINT_COLORS[k % len(_CONSTRAINT_COLORS)]
        cs = ax.contour(
            ids * 1000.0,
            us,
            mat,
            levels=[0.5],
            colors=[color],
            linewidths=2.0,
        )
        # Use a Line2D proxy for the legend (contour handles are clunky).
        legend_handles.append(
            plt.Line2D([0], [0], color=color, lw=2.0, label=name)
        )
        # Silence unused-var warning.
        _ = cs

    # Cell markers: dot for wave-1, cross for refinement waves.
    wave_labels = sorted({c["wave"] for c in cells})
    wave_marker = {wave_labels[0]: "o"}
    for wl in wave_labels[1:]:
        wave_marker[wl] = "x"
    for wl, marker in wave_marker.items():
        sub = [c for c in cells if c["wave"] == wl]
        ax.scatter(
            [c["id_m"] * 1000.0 for c in sub],
            [c["u"] for c in sub],
            marker=marker,
            color="black",
            s=42 if marker == "o" else 70,
            linewidths=1.4,
            facecolors="none" if marker == "o" else "black",
            label=wl,
            zorder=5,
        )

    ax.set_xscale("log")
    ax.set_yscale("log")
    ax.set_xlabel("Inner diameter [mm]")
    ax.set_ylabel("U-value [W/m²K]")
    ax.set_title(title)
    ax.grid(True, which="both", alpha=0.3)

    if show_legend:
        feas_handles = [
            matplotlib.patches.Patch(color="#b3de69", alpha=0.55, label="feasible"),
            matplotlib.patches.Patch(color="#fbb4ae", alpha=0.55, label="infeasible"),
        ]
        wave_handles = [
            plt.Line2D([0], [0], marker=m, color="black",
                       linestyle="", markersize=7, label=wl)
            for wl, m in wave_marker.items()
        ]
        ax.legend(
            handles=feas_handles + legend_handles + wave_handles,
            loc="best",
            fontsize=8,
        )

    if own_fig:
        fig.tight_layout()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        fig.savefig(out_path, dpi=110)
        plt.close(fig)
    return out_path


# ---------------------------------------------------------------------------
# Combined panel
# ---------------------------------------------------------------------------


def feasibility_panel(
    *,
    life_points: Mapping[str, Iterable[Path]],
    out_path: Path,
    constraints: Mapping[str, ConstraintFn],
    name_parser: Callable[[str], tuple[float, float]] | None = None,
) -> Path:
    """Render a 1×N panel of per-life-point feasibility maps.

    ``life_points`` maps a life-point label to the list of wave dirs
    holding that life-point's cases.
    """
    n = len(life_points)
    fig, axes = plt.subplots(1, n, figsize=(6.0 * n, 5.5), sharey=True)
    if n == 1:
        axes = [axes]
    for ax, (label, dirs) in zip(axes, life_points.items()):
        feasibility_map(
            wave_dirs=dirs,
            out_path=out_path,  # ignored when ax provided
            constraints=constraints,
            title=label,
            name_parser=name_parser,
            ax=ax,
            show_legend=(ax is axes[-1]),
        )
    fig.suptitle("Joint (ID, U) feasibility — life-of-field", y=1.02)
    fig.tight_layout()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, dpi=110, bbox_inches="tight")
    plt.close(fig)
    return out_path


# ---------------------------------------------------------------------------
# Stage summarize.py helper — one row per cell
# ---------------------------------------------------------------------------


def summarize_rows(
    wave_dirs: Iterable[Path],
    constraints: Mapping[str, ConstraintFn] | None = None,
    name_parser: Callable[[str], tuple[float, float]] | None = None,
) -> list[dict]:
    """Return tabular rows for a stage ``summarize.py``.

    Each row carries ``case_dir``, ``id_m``, ``u``, ``status``,
    ``arrival_t_C``, ``total_dp_bar``, plus per-constraint flags when
    ``constraints`` is supplied. Print or pipe through pandas as
    needed.
    """
    cells = _load_cells(wave_dirs, name_parser=name_parser)
    if constraints:
        cells = _evaluate(cells, constraints)
    rows = []
    for c in cells:
        r = c["result"]
        scalars = r.get("scalars") or {}
        kpis = r.get("kpis") or {}
        t_out = (scalars.get("t_out") or {}).get("value")
        dp_pa = kpis.get("total_pressure_drop_pa")
        row = {
            "case_dir": c["case_dir"],
            "wave": c["wave"],
            "id_m": c["id_m"],
            "u": c["u"],
            "status": c["status"],
            "arrival_t_C": t_out,
            "total_dp_bar": (dp_pa / 1e5) if dp_pa is not None else None,
        }
        if constraints:
            for name in constraints:
                row[f"ok_{name}"] = c["flags"][name]
            row["ok_all"] = c["flags"]["__all__"]
        rows.append(row)
    return rows


# ---------------------------------------------------------------------------
# Adaptive refinement helpers (Test 1 — frontier-crossing)
# ---------------------------------------------------------------------------


def adjacent_disagreements(
    wave_dirs: Iterable[Path],
    constraints: Mapping[str, ConstraintFn],
    name_parser: Callable[[str], tuple[float, float]] | None = None,
) -> list[dict]:
    """Return adjacent grid-cell pairs that disagree on any constraint.

    Each entry is a dict with the constraint name, the two cells, and
    the proposed midpoint in (log-ID, log-U) space — the wave-2
    bracket-and-bisect refinement target. Use as input to a
    ``build_wave2.py`` script.
    """
    cells = _evaluate(_load_cells(wave_dirs, name_parser=name_parser), constraints)
    if not cells:
        return []
    ids, us = _grid_axes(cells)
    by_idx: dict[tuple[int, int], dict] = {}
    for c in cells:
        i = int(np.argmin(np.abs(ids - c["id_m"])))
        j = int(np.argmin(np.abs(us - c["u"])))
        by_idx[(i, j)] = c

    pairs: list[dict] = []
    for (i, j), a in by_idx.items():
        for di, dj in ((1, 0), (0, 1)):
            b = by_idx.get((i + di, j + dj))
            if b is None:
                continue
            for name in constraints:
                if a["flags"][name] != b["flags"][name]:
                    mid_id = math.exp(0.5 * (math.log(a["id_m"]) + math.log(b["id_m"])))
                    mid_u = math.exp(0.5 * (math.log(a["u"]) + math.log(b["u"])))
                    pairs.append({
                        "constraint": name,
                        "a": a["case_dir"],
                        "b": b["case_dir"],
                        "mid_id_m": mid_id,
                        "mid_u": mid_u,
                    })
    return pairs
