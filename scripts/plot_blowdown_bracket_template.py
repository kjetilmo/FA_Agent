"""Template — Playbook H standard plots (blowdown trigger bracket).

Copy into a scope dir alongside the chain dirs produced by
``build_chains_blowdown_template.py`` and run::

    & 'C:\\ProgramData\\Anaconda3\\python.exe' plot.py

Three plots per ID candidate:
  1. Outlet TM vs absolute time across the full chain, one trace per
     trigger.
  2. Cold-spot (T, P) trajectory over the hydrate curve, one trace per
     trigger.
  3. Margin-grid heatmap (time x distance) for the recommended trigger.

Reads the chain-runner stitched CSVs directly. ``fabot.olga.chain_runner`` already
dedups the accumulating trends on restart and rebases case-local
profile snapshots into absolute time, so no per-case rebasing is
needed here. The margin-grid step still walks per-case files because
the post-processor writes one ``hydrate_margin_grid.csv`` per case.
"""
from __future__ import annotations

import json
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from fabot.tools.hydrate_evaluator import DEFAULT_NO_MEG_CURVE

# ---------------------------------------------------------------------------
# constants — edit per study
# ---------------------------------------------------------------------------
ROOT = Path(__file__).resolve().parent
PLOTS = ROOT / "plots"
PLOTS.mkdir(exist_ok=True)

COLD_DISTANCE_M = 1850.0           # location of the cold spot on the trunk
RECOMMENDED_TRIGGER_S = {          # 0.7 x t_breach band — fill from the bracket
    0.13: 14760.0,
    0.14: 15060.0,
}


# ---------------------------------------------------------------------------
# discover
# ---------------------------------------------------------------------------
def discover():
    """Return ``{ID: [(trigger_s, chain_dir), ...]}`` sorted by trigger."""
    chains: dict[float, list[tuple[float, Path]]] = {}
    for cd in sorted(ROOT.glob("chain-id-*-t*")):
        if not cd.is_dir():
            continue
        parts = cd.name.split("-")           # chain-id-0.13-t14760
        idv = float(parts[2])
        tv = float(parts[3].lstrip("t"))
        chains.setdefault(idv, []).append((tv, cd))
    for k in chains:
        chains[k].sort()
    return chains


def hydrate_curve_xy():
    pts = DEFAULT_NO_MEG_CURVE.points
    return [p[0] for p in pts], [p[1] for p in pts]


# ---------------------------------------------------------------------------
# loaders (read stitched CSVs directly)
# ---------------------------------------------------------------------------
def outlet_trace(chain_dir: Path) -> tuple[np.ndarray, np.ndarray, list[float]]:
    df = pd.read_csv(chain_dir / "stitched_trend_t_out_t.csv")
    times = df["time_s"].to_numpy()
    temps = df["TM"].to_numpy()
    case_starts_h: list[float] = []
    last = -1
    for t, c in zip(times, df["case_index"].to_numpy()):
        if int(c) != last and int(c) > 0:
            case_starts_h.append(float(t) / 3600.0)
        last = int(c)
    return times, temps, case_starts_h


def cold_spot_trajectory(chain_dir: Path) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    t_df = pd.read_csv(chain_dir / "stitched_profile_t_along.csv")
    p_df = pd.read_csv(chain_dir / "stitched_profile_p_along.csv")
    t_cs = t_df[np.isclose(t_df["distance_m"], COLD_DISTANCE_M)].sort_values("time_s")
    p_cs = p_df[np.isclose(p_df["distance_m"], COLD_DISTANCE_M)].sort_values("time_s")
    merged = pd.merge(t_cs[["time_s", "TM"]], p_cs[["time_s", "PT"]], on="time_s")
    return merged["time_s"].to_numpy(), merged["TM"].to_numpy(), merged["PT"].to_numpy() / 1e5


# ---------------------------------------------------------------------------
# plot 1: outlet TM vs time, one panel per ID
# ---------------------------------------------------------------------------
def plot_outlet_temperature(chains):
    n = len(chains)
    fig, axes = plt.subplots(1, n, figsize=(7 * n, 5), sharey=True, squeeze=False)
    axes = axes[0]
    for ax, idv in zip(axes, sorted(chains.keys())):
        for tv, cd in chains[idv]:
            t, T, case_starts_h = outlet_trace(cd)
            line, = ax.plot(t / 3600.0, T, label=f"trigger={tv/3600:.2f} h")
            ax.axvline(tv / 3600.0, ls=":", color=line.get_color(), alpha=0.5)
        for cs in case_starts_h[1:]:
            ax.axvline(cs, color="grey", ls="-", lw=0.6, alpha=0.4)
        ax.axhline(20.0, color="red", ls="--", lw=1, label="hydrate T @ ~50 bara")
        ax.set_xlabel("Absolute time since seed start [h]")
        ax.set_title(f"ID = {idv} m")
        ax.grid(alpha=0.3)
        ax.legend(fontsize=8)
    axes[0].set_ylabel("Outlet TM [°C]")
    fig.suptitle("Outlet temperature across seed → relax → cooldown → blowdown\n"
                 "(grey = case boundary; dotted = blowdown trigger)")
    fig.tight_layout()
    out = PLOTS / "outlet_temperature_vs_time.png"
    fig.savefig(out, dpi=120); plt.close(fig)
    print(f"wrote {out}")


# ---------------------------------------------------------------------------
# plot 2: cold-spot (T, P) trajectory over hydrate curve
# ---------------------------------------------------------------------------
def plot_tp_trajectory(chains):
    Th, Ph = hydrate_curve_xy()
    n = len(chains)
    fig, axes = plt.subplots(1, n, figsize=(7 * n, 6), sharey=True, squeeze=False)
    axes = axes[0]
    for ax, idv in zip(axes, sorted(chains.keys())):
        ax.plot(Th, Ph, color="red", lw=2, label="Hydrate boundary (no MEG, placeholder)")
        ax.fill_betweenx(Ph, Th, [t - 50 for t in Th], color="red", alpha=0.10,
                         label="Hydrate-stable region")
        for tv, cd in chains[idv]:
            _, T, P = cold_spot_trajectory(cd)
            line, = ax.plot(T, P, "o-", ms=4, label=f"trigger={tv/3600:.2f} h")
            ax.plot(T[0], P[0], "s", color=line.get_color(), ms=8, mfc="white", mew=2)
            ax.plot(T[-1], P[-1], "*", color=line.get_color(), ms=12, mec="black")
        ax.set_xlabel(f"Cold-spot temperature [°C]  ({COLD_DISTANCE_M:.0f} m on trunk)")
        ax.set_title(f"ID = {idv} m")
        ax.set_xlim(-5, 50)
        ax.grid(alpha=0.3)
        ax.legend(fontsize=8, loc="lower right")
    axes[0].set_ylabel("Cold-spot pressure [bara]")
    fig.suptitle("(T, P) trajectory at the cold spot — square = start, star = end")
    fig.tight_layout()
    out = PLOTS / "tp_trajectory_cold_spot.png"
    fig.savefig(out, dpi=120); plt.close(fig)
    print(f"wrote {out}")


# ---------------------------------------------------------------------------
# plot 3: margin grid heatmap for recommended trigger
# ---------------------------------------------------------------------------
def plot_margin_heatmap(chains):
    n = len(chains)
    fig, axes = plt.subplots(1, n, figsize=(7 * n, 6), squeeze=False)
    axes = axes[0]
    for ax, idv in zip(axes, sorted(chains.keys())):
        target = RECOMMENDED_TRIGGER_S[idv]
        tv, cd = min(chains[idv], key=lambda x: abs(x[0] - target))
        cr = json.loads((cd / "chain_result.json").read_text())
        frames = []
        for i, c in enumerate(cr["cases"]):
            grid = (c.get("hydrate") or {}).get("margin_grid_path")
            if not grid:
                continue
            grid_path = Path(grid)
            if not grid_path.exists():
                # post-rename fixup: try the canonical chain-runner subdir
                # naming `<i:02d>-<safe(case.name)>/`.
                safe = c["name"].replace("/", "_").replace("\\", "_")
                grid_path = cd / f"{i:02d}-{safe}" / grid_path.name
            df = pd.read_csv(grid_path)
            local = df["time_s"].to_numpy()
            t0 = float(local.min())
            df = df.assign(time_s=(local - t0) + float(c["start_time_s"]))
            frames.append(df)
        if not frames:
            ax.set_title(f"ID = {idv} (no margin grid)")
            continue
        df = pd.concat(frames, ignore_index=True).sort_values(["time_s", "distance_m"])
        pivot = df.pivot_table(index="distance_m", columns="time_s", values="margin_C")
        T = pivot.columns.to_numpy() / 3600.0
        D = pivot.index.to_numpy()
        Z = pivot.to_numpy()
        vmax = float(np.nanmax(np.abs(Z)))
        im = ax.pcolormesh(T, D, Z, cmap="RdBu", vmin=-vmax, vmax=vmax, shading="auto")
        try:
            ax.contour(T, D, Z, levels=[0.0], colors="black", linewidths=1.5)
        except Exception:
            pass
        ax.axhline(COLD_DISTANCE_M, color="black", ls=":", alpha=0.6)
        ax.axvline(tv / 3600.0, color="green", ls="--", lw=1.5,
                   label=f"blowdown @ {tv/3600:.2f} h")
        ax.set_xlabel("Absolute time since seed start [h]")
        ax.set_ylabel("Distance along trunk [m]")
        ax.set_title(f"ID = {idv} m  (margin to hydrate, °C)")
        ax.legend(loc="upper left", fontsize=8)
        fig.colorbar(im, ax=ax, label="margin [°C]")
    fig.suptitle("Hydrate margin grid — recommended trigger; black contour = breach (margin = 0)")
    fig.tight_layout()
    out = PLOTS / "margin_grid_recommended.png"
    fig.savefig(out, dpi=120); plt.close(fig)
    print(f"wrote {out}")


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    chains = discover()
    for k, v in chains.items():
        print(f"ID {k}: {len(v)} chains  triggers={[f'{t/3600:.2f}h' for t,_ in v]}")
    plot_outlet_temperature(chains)
    plot_tp_trajectory(chains)
    plot_margin_heatmap(chains)
