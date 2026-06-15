"""Per-stage diagnostic plot template.

Copy into a study fence (e.g. ``runs/<study-slug>/<stage>/plot_stage.py``)
and edit the configured plot list. The agent's per-stage ``summarize.py``
is expected to call this script at the end of each stage so anomalies
surface before the next stage starts (heuristics-pack rule).

Each helper takes a stage workdir + an output dir and writes a single
PNG. They are top-level functions so a study can drop the unused ones
without disturbing the rest.

Usage (from a stage's ``summarize.py``):

    from scripts.plot_stage_template import dp_vs_id, arrival_t_vs_u
    dp_vs_id(stage_dir=Path("."), out_dir=Path("./plots"))

The expected case-directory naming convention is preserved by the
study's ``build_*.py`` (e.g. ``id-0.20-design``, ``u-1p5-turndown``,
``chain-trig-10150s``). Adjust the parsers below if the study uses a
different scheme.
"""
from __future__ import annotations

import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import pandas as pd  # noqa: E402


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _load_results(stage_dir: Path) -> list[tuple[str, dict]]:
    """Return ``(case_dir_name, result_json)`` for every case in the stage."""
    out = []
    for cd in sorted(stage_dir.iterdir()):
        if not cd.is_dir():
            continue
        rj = cd / "result.json"
        if not rj.exists():
            continue
        with rj.open() as fh:
            out.append((cd.name, json.load(fh)))
    return out


def _load_chain_results(stage_dir: Path) -> list[tuple[str, dict]]:
    """Return ``(chain_dir_name, chain_result_json)`` for every chain."""
    out = []
    for cd in sorted(stage_dir.iterdir()):
        if not cd.is_dir():
            continue
        rj = cd / "chain_result.json"
        if not rj.exists():
            continue
        with rj.open() as fh:
            out.append((cd.name, json.load(fh)))
    return out


def _ensure_out(out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    return out_dir


# ---------------------------------------------------------------------------
# Plot helpers — Playbook F sizing (bathtub diagnostic)
# ---------------------------------------------------------------------------


def dp_vs_id(
    *,
    stage_dir: Path,
    out_dir: Path,
    branch_name: str = "trunk",
    name_parser=None,
    filename: str = "dp_vs_id.png",
) -> Path:
    """Trunk ΔP vs ID at design + turndown — the bathtub diagnostic.

    Expected case-dir naming: ``id-<float>-<flow>`` (e.g. ``id-0.25-design``).
    Override ``name_parser`` to return ``(id_m: float, flow: str)`` from
    a different scheme.
    """
    if name_parser is None:
        def name_parser(name: str):
            parts = name.split("-")
            return float(parts[1]), parts[2]

    rows = []
    for name, r in _load_results(stage_dir):
        try:
            id_m, flow = name_parser(name)
        except Exception:
            continue
        per_branch = (r.get("per_branch") or {}).get(branch_name) or {}
        rows.append({
            "id_m": id_m,
            "flow": flow,
            "dp_bar": (per_branch.get("total_pressure_drop_pa") or 0) / 1e5,
            "inv_m3": per_branch.get("liquid_inventory_m3"),
        })
    df = pd.DataFrame(rows)
    if df.empty:
        raise RuntimeError(f"No cases parsed in {stage_dir}")

    fig, ax = plt.subplots(figsize=(7, 5))
    for flow, marker in [("design", "o"), ("turndown", "s")]:
        d = df[df.flow == flow].sort_values("id_m")
        if d.empty:
            continue
        ax.plot(d.id_m * 1000, d.dp_bar, marker=marker, lw=2, label=flow)
    ax.set_xlabel("Inner diameter [mm]")
    ax.set_ylabel(f"{branch_name} ΔP [bar]")
    ax.set_title(f"{branch_name} ΔP vs ID — bathtub diagnostic")
    ax.grid(True, alpha=0.3)
    ax.legend()
    fig.tight_layout()
    path = _ensure_out(out_dir) / filename
    fig.savefig(path, dpi=110)
    plt.close(fig)
    return path


# ---------------------------------------------------------------------------
# Plot helpers — Playbook E insulation sweep
# ---------------------------------------------------------------------------


def arrival_t_vs_u(
    *,
    stage_dir: Path,
    out_dir: Path,
    hydrate_threshold_C: float = 20.0,
    wat_C: float | None = 30.0,
    name_parser=None,
    filename: str = "arrival_t_vs_u.png",
) -> Path:
    """Arrival T vs trunk U at design + turndown.

    Expected case-dir naming: ``u-<float-with-p>-<flow>`` (e.g.
    ``u-2p5-design``). The ``p`` represents a decimal point.
    """
    if name_parser is None:
        def name_parser(name: str):
            parts = name.split("-")
            return float(parts[1].replace("p", ".")), parts[2]

    rows = []
    for name, r in _load_results(stage_dir):
        try:
            u, flow = name_parser(name)
        except Exception:
            continue
        scalars = r.get("scalars") or {}
        t_out = (scalars.get("t_out") or {}).get("value")
        rows.append({"u": u, "flow": flow, "t_out_C": t_out})
    df = pd.DataFrame(rows)
    if df.empty:
        raise RuntimeError(f"No cases parsed in {stage_dir}")

    fig, ax = plt.subplots(figsize=(7, 5))
    for flow, marker in [("design", "o"), ("turndown", "s")]:
        d = df[df.flow == flow].sort_values("u")
        if d.empty:
            continue
        ax.plot(d.u, d.t_out_C, marker=marker, lw=2, label=flow)
    ax.axhline(hydrate_threshold_C, color="red", ls="--", lw=1,
               label=f"Hydrate threshold ({hydrate_threshold_C} °C)")
    if wat_C is not None:
        ax.axhline(wat_C, color="orange", ls=":", lw=1,
                   label=f"WAT placeholder ({wat_C} °C)")
    ax.set_xscale("log")
    ax.set_xlabel("U-value [W/m²K]")
    ax.set_ylabel("Arrival temperature [°C]")
    ax.set_title("Arrival T vs U")
    ax.grid(True, alpha=0.3, which="both")
    ax.legend()
    fig.tight_layout()
    path = _ensure_out(out_dir) / filename
    fig.savefig(path, dpi=110)
    plt.close(fig)
    return path


# ---------------------------------------------------------------------------
# Plot helpers — Playbook G cooldown
# ---------------------------------------------------------------------------


def cooldown_trend(
    *,
    stage_dir: Path,
    out_dir: Path,
    hydrate_threshold_C: float = 20.0,
    no_touch_h: float | None = 10.0,
    cooldown_case_subdir: str = "01-01-cooldown",
    trend_csv_name: str = "trend_t_out_trend.csv",
    filename: str = "cooldown_trend.png",
) -> Path:
    """Outlet temperature trajectory per cooldown chain.

    One line per chain dir under ``stage_dir``; reads the cooldown
    case's outlet-T trend CSV.
    """
    fig, ax = plt.subplots(figsize=(8, 5))
    plotted = 0
    for chain_dir in sorted(stage_dir.iterdir()):
        if not chain_dir.is_dir():
            continue
        csv_path = chain_dir / cooldown_case_subdir / trend_csv_name
        if not csv_path.exists():
            continue
        df = pd.read_csv(csv_path)
        ax.plot(df["time_s"] / 3600.0, df.iloc[:, -1], lw=2, label=chain_dir.name)
        plotted += 1
    if plotted == 0:
        raise RuntimeError(f"No cooldown trend CSVs found under {stage_dir}")

    ax.axhline(hydrate_threshold_C, color="red", ls="--", lw=1,
               label=f"Hydrate threshold ({hydrate_threshold_C} °C)")
    if no_touch_h is not None:
        ax.axvline(no_touch_h, color="black", ls=":", lw=1,
                   label=f"{no_touch_h} h no-touch deadline")
    ax.set_xlabel("Time after shut-in [h]")
    ax.set_ylabel("Outlet temperature [°C]")
    ax.set_title("Cooldown trajectory at outlet")
    ax.grid(True, alpha=0.3)
    ax.legend()
    fig.tight_layout()
    path = _ensure_out(out_dir) / filename
    fig.savefig(path, dpi=110)
    plt.close(fig)
    return path


# ---------------------------------------------------------------------------
# Plot helpers — Playbook H blowdown
# ---------------------------------------------------------------------------


def hydrate_margin(
    *,
    stage_dir: Path,
    out_dir: Path,
    cooldown_case_index: int = 1,
    blowdown_case_index: int = 2,
    filename: str = "hydrate_margin.png",
) -> Path:
    """Cooldown vs blowdown min hydrate margin per trigger time.

    One marker pair per chain dir under ``stage_dir``. Trigger time is
    read from the cooldown case's ``end_time_s_absolute``.
    """
    rows = []
    for name, r in _load_chain_results(stage_dir):
        cases = r.get("cases") or []
        if len(cases) <= max(cooldown_case_index, blowdown_case_index):
            continue
        cooldown = cases[cooldown_case_index]
        blowdown = cases[blowdown_case_index]
        rows.append({
            "name": name,
            "t_trig_h": cooldown["end_time_s_absolute"] / 3600.0,
            "cd_min_marg_C": (cooldown.get("hydrate") or {}).get("min_margin_C"),
            "bd_min_marg_C": (blowdown.get("hydrate") or {}).get("min_margin_C"),
        })
    df = pd.DataFrame(rows).sort_values("t_trig_h")
    if df.empty:
        raise RuntimeError(f"No chain results found under {stage_dir}")

    fig, ax = plt.subplots(figsize=(8, 5))
    ax.plot(df.t_trig_h, df.cd_min_marg_C, marker="o", lw=2,
            label="Cooldown min margin (pre-blowdown)")
    ax.plot(df.t_trig_h, df.bd_min_marg_C, marker="s", lw=2,
            label="Blowdown min margin (post-blowdown)")
    ax.axhline(0.0, color="red", ls="--", lw=1, label="Hydrate boundary (margin = 0)")
    ax.axhline(3.0, color="orange", ls=":", lw=1, label="Operational floor (+3 °C)")
    ax.set_xlabel("Trigger time after shut-in [h]")
    ax.set_ylabel("Hydrate margin (T - T_hyd) [°C]")
    ax.set_title("Hydrate margin per blowdown trigger")
    ax.grid(True, alpha=0.3)
    ax.legend()
    fig.tight_layout()
    path = _ensure_out(out_dir) / filename
    fig.savefig(path, dpi=110)
    plt.close(fig)
    return path


# ---------------------------------------------------------------------------
# Plot helpers — gravity vs friction (any scope using estimator)
# ---------------------------------------------------------------------------


def gravity_vs_friction_bar(
    *,
    stage_dir: Path,
    out_dir: Path,
    branch_name: str | None = None,
    filename: str = "gravity_vs_friction.png",
) -> Path:
    """Stacked bar of |dp_friction| vs |dp_hydrostatic| per case.

    Reads ``result.json`` (OLGA total ΔP) and ``estimate.json``
    (single-phase Darcy estimator split) for every case under
    ``stage_dir``. Bars are sorted by case-dir name. Title shows the
    gravity-fraction band (heuristics-pack thresholds).
    """
    import numpy as np

    rows = []
    for cd in sorted(stage_dir.iterdir()):
        if not cd.is_dir():
            continue
        rj = cd / "result.json"
        ej = cd / "estimate.json"
        if not (rj.exists() and ej.exists()):
            continue
        with rj.open() as fh:
            r = json.load(fh)
        with ej.open() as fh:
            e = json.load(fh)
        if branch_name is not None:
            per_branch = (r.get("per_branch") or {}).get(branch_name) or {}
            dp_olga = per_branch.get("total_pressure_drop_pa") or 0.0
        else:
            dp_olga = (r.get("kpis") or {}).get("total_pressure_drop_pa") or 0.0
        dp_hydro = abs(e.get("dp_hydrostatic_pa") or 0.0)
        dp_olga = abs(dp_olga)
        dp_fric_olga = max(dp_olga - dp_hydro, 0.0)
        rows.append({
            "name": cd.name,
            "dp_friction_bar": dp_fric_olga / 1e5,
            "dp_hydro_bar": dp_hydro / 1e5,
            "dp_total_bar": dp_olga / 1e5,
        })
    df = pd.DataFrame(rows)
    if df.empty:
        raise RuntimeError(f"No (result+estimate) pairs under {stage_dir}")

    df["f_grav"] = df.dp_hydro_bar / df.dp_total_bar.replace(0, np.nan)
    fig, ax = plt.subplots(figsize=(max(7, 0.8 * len(df)), 5))
    x = np.arange(len(df))
    ax.bar(x, df.dp_friction_bar, label="Friction (OLGA total − hydrostatic)",
           color="#4477aa")
    ax.bar(x, df.dp_hydro_bar, bottom=df.dp_friction_bar,
           label="Hydrostatic (estimator)", color="#cc6677")
    ax.set_xticks(x)
    ax.set_xticklabels(df.name, rotation=45, ha="right")
    ax.set_ylabel("ΔP [bar]")
    f_grav_mean = df.f_grav.mean()
    band = ("friction-dominated" if f_grav_mean < 0.2
            else "mixed" if f_grav_mean < 0.6
            else "gravity-dominated" if f_grav_mean < 0.9
            else "hydrostatic-only")
    ax.set_title(f"Gravity vs friction split — mean f_grav={f_grav_mean:.2f} ({band})")
    ax.grid(True, axis="y", alpha=0.3)
    ax.legend()
    fig.tight_layout()
    path = _ensure_out(out_dir) / filename
    fig.savefig(path, dpi=110)
    plt.close(fig)
    return path


# ---------------------------------------------------------------------------
# Plot helpers — flow regime map (Usl vs Usg)
# ---------------------------------------------------------------------------


def regime_map(
    *,
    cases: list[dict],
    out_dir: Path,
    pipe_id_m: float,
    rho_l: float = 750.0,
    rho_g: float = 80.0,
    filename: str = "regime_map.png",
) -> Path:
    """Usl-Usg log-log scatter with regime bands.

    ``cases`` is a list of ``{"name": str, "Usl_m_s": float,
    "Usg_m_s": float}`` dicts — the helper does not estimate
    superficial velocities itself, because the calculation depends on
    per-scope assumptions (GMF split, ρ_L/ρ_G choices). Compute these
    in the calling script and pass them in.

    Bands are heuristics-pack screening (horizontal / near-horizontal,
    ±5°): stratified, slug, annular, bubbly. The ``Usg_min`` sweep
    threshold is drawn as a vertical line.
    """
    import numpy as np

    fig, ax = plt.subplots(figsize=(7, 6))
    # Shaded regime bands (heuristics-pack table).
    ax.axvspan(0.01, 1.0, ymin=0.0, ymax=0.18, color="#bbddee", alpha=0.4,
               label="stratified-smooth")
    ax.axvspan(1.0, 10.0, ymin=0.18, ymax=0.55, color="#ffeebb", alpha=0.4,
               label="stratified-wavy / slug")
    ax.axvspan(10.0, 100.0, ymin=0.0, ymax=0.55, color="#ddeebb", alpha=0.4,
               label="annular")
    ax.axvspan(0.01, 100.0, ymin=0.55, ymax=1.0, color="#eebbdd", alpha=0.3,
               label="bubbly / dispersed")

    # Usg_min sweep velocity (Turner-style, heuristics pack).
    g = 9.81
    usg_min = (1.0 * np.sqrt(((rho_l - rho_g) * g * pipe_id_m) / rho_g))
    ax.axvline(usg_min, color="red", ls="--", lw=1.5,
               label=f"Usg_min ≈ {usg_min:.2f} m/s")

    for c in cases:
        ax.plot(c["Usg_m_s"], c["Usl_m_s"], marker="o", ms=8,
                ls="", label=c["name"])

    ax.set_xscale("log")
    ax.set_yscale("log")
    ax.set_xlim(0.1, 50)
    ax.set_ylim(0.01, 5)
    ax.set_xlabel("Superficial gas velocity Usg [m/s]")
    ax.set_ylabel("Superficial liquid velocity Usl [m/s]")
    ax.set_title(f"Flow regime map (heuristics-pack screening, D={pipe_id_m*1000:.0f} mm)")
    ax.grid(True, which="both", alpha=0.3)
    ax.legend(fontsize=8, loc="upper left", bbox_to_anchor=(1.02, 1.0))
    fig.tight_layout()
    path = _ensure_out(out_dir) / filename
    fig.savefig(path, dpi=110)
    plt.close(fig)
    return path


# ---------------------------------------------------------------------------
# Plot helpers — P-T path on the hydrate curve
# ---------------------------------------------------------------------------


def hydrate_trajectory(
    *,
    trajectories: list[dict],
    out_dir: Path,
    hydrate_curve: list[tuple[float, float]] | None = None,
    filename: str = "hydrate_trajectory.png",
) -> Path:
    """P-T path of the cold-spot section over the hydrate curve.

    ``trajectories`` is a list of dicts:
    ``{"name": str, "T_C": [..], "P_bara": [..], "time_s": [..],
       "phase": str}``.
    ``phase`` may be "cooldown" or "blowdown" — distinguished by
    linestyle. The path colour encodes elapsed time within that
    trajectory using a perceptually-uniform colormap, with hour
    markers labelled along the path. ``time_s`` is optional but
    recommended; without it the path is drawn in a flat colour.
    ``hydrate_curve`` defaults to ``DEFAULT_NO_MEG_CURVE``.
    """
    import numpy as np
    from matplotlib.collections import LineCollection

    if hydrate_curve is None:
        # Heuristics-pack DEFAULT_NO_MEG_CURVE (T_C, P_bara).
        hydrate_curve = [(5, 12), (10, 22), (15, 38), (20, 70), (25, 130)]

    fig, ax = plt.subplots(figsize=(9, 6))
    hc_T = [p[0] for p in hydrate_curve]
    hc_P = [p[1] for p in hydrate_curve]
    ax.plot(hc_T, hc_P, color="red", lw=2, label="Hydrate curve (no MEG)")
    ax.fill_betweenx(hc_P, [0] * len(hc_P), hc_T, color="red", alpha=0.10,
                     label="Hydrate-stable region")

    phase_styles = {
        "cooldown": dict(ls="-", marker="o"),
        "blowdown": dict(ls="--", marker="s"),
        None: dict(ls="-", marker="o"),
    }

    # Establish a single time scale across all trajectories so the
    # colormap is comparable between them. Hours from 0 to max.
    max_t_s = 0.0
    for traj in trajectories:
        ts = traj.get("time_s") or []
        if ts:
            max_t_s = max(max_t_s, float(ts[-1]))
    max_h = max(1.0, max_t_s / 3600.0)
    cmap = plt.get_cmap("viridis")
    norm = plt.Normalize(vmin=0.0, vmax=max_h)

    for traj in trajectories:
        T = np.asarray(traj["T_C"], dtype=float)
        P = np.asarray(traj["P_bara"], dtype=float)
        if T.size == 0:
            continue
        phase = traj.get("phase")
        style = phase_styles.get(phase, phase_styles[None])
        ts = np.asarray(traj.get("time_s") or [], dtype=float)
        label = f"{traj['name']}" + (f" ({phase})" if phase else "")

        if ts.size == T.size and T.size >= 2:
            hours = ts / 3600.0
            pts = np.column_stack([T, P]).reshape(-1, 1, 2)
            segs = np.concatenate([pts[:-1], pts[1:]], axis=1)
            seg_h = 0.5 * (hours[:-1] + hours[1:])
            lc = LineCollection(
                segs, cmap=cmap, norm=norm,
                linestyles=style["ls"], linewidth=2.0,
            )
            lc.set_array(seg_h)
            ax.add_collection(lc)
            # Invisible proxy for the legend with the right linestyle.
            ax.plot([], [], color="0.3", linestyle=style["ls"], lw=2.0, label=label)
            # Hour markers along the path.
            t_end_h = float(hours[-1])
            tick_hours = np.arange(0.0, t_end_h + 1e-9, 1.0)
            if tick_hours.size > 12:
                tick_hours = tick_hours[:: int(np.ceil(tick_hours.size / 12))]
            for h in tick_hours:
                Ti = float(np.interp(h, hours, T))
                Pi = float(np.interp(h, hours, P))
                ax.plot(Ti, Pi, marker=style["marker"],
                        color=cmap(norm(h)), ms=5,
                        markeredgecolor="black", markeredgewidth=0.5,
                        zorder=5)
                ax.annotate(f"{int(round(h))}h", (Ti, Pi),
                            textcoords="offset points", xytext=(4, 4),
                            fontsize=7, color="black", zorder=6)
        else:
            # Fallback: flat colour.
            ax.plot(T, P, color="0.3", linestyle=style["ls"], lw=1.5, label=label)

        # Endpoint markers (start = open, end = filled black-edged).
        ax.plot(T[0], P[0], marker=style["marker"], mfc="white",
                mec="black", ms=8, zorder=7)
        ax.plot(T[-1], P[-1], marker=style["marker"], mfc="black",
                mec="black", ms=7, zorder=7)

    ax.set_xlim(0, 35)
    ax.set_xlabel("Temperature [°C]")
    ax.set_ylabel("Pressure [bara]")
    ax.set_title("P-T path on the hydrate curve — cold-spot section")
    ax.grid(True, alpha=0.3)
    ax.legend(fontsize=8, loc="upper left")
    # Colorbar for the time axis.
    sm = plt.cm.ScalarMappable(cmap=cmap, norm=norm)
    sm.set_array([])
    cb = fig.colorbar(sm, ax=ax, pad=0.02)
    cb.set_label("Elapsed time [h]")
    fig.tight_layout()
    path = _ensure_out(out_dir) / filename
    fig.savefig(path, dpi=110)
    plt.close(fig)
    return path


# ---------------------------------------------------------------------------
# Plot helpers — per-case thumbnail (PT / TM / HOL three-panel mini)
# ---------------------------------------------------------------------------


def per_case_thumbnail(
    *,
    case_dir: Path,
    out_dir: Path,
    branch_name: str | None = None,
    filename: str | None = None,
) -> Path:
    """Three-panel PT / TM / HOL thumbnail for a single case.

    Reads the OLGA ``.ppl`` from the case workdir via
    ``fabot.tools.ppl_reader.parse_ppl``. Output filename defaults to
    ``case-<case_dir.name>.png``. Designed for inline embedding in
    KPI table rows: ~ 400 × 240 px at 80 dpi.
    """
    from fabot.tools.ppl_reader import parse_ppl

    if filename is None:
        filename = f"case-{case_dir.name}.png"

    ppl_files = list(case_dir.glob("*.ppl"))
    if not ppl_files:
        raise RuntimeError(f"No .ppl in {case_dir}")
    pp = parse_ppl(ppl_files[0])
    branches = pp.branches if branch_name is None else [
        b for b in pp.branches if b.name == branch_name
    ]
    if not branches:
        raise RuntimeError(f"No branch matched in {ppl_files[0]}")

    # Concatenate sections across branches (cumulative distance).
    import numpy as np

    def _last_row(var: str, branch: str, n_sections: int) -> np.ndarray:
        for i, v in enumerate(pp.variables):
            if v.name.upper() == var and v.branch == branch and v.location_type == "SECTION":
                arr = pp.values[i]
                return arr[-1]  # last time row
        return np.full(n_sections, np.nan)

    dist = []
    pt = []
    tm = []
    hol = []
    cum = 0.0
    for b in branches:
        d = np.asarray(b.section_centre_m, dtype=float)
        dist.extend((cum + d).tolist())
        cum += float(b.boundary_distance_m[-1]) if len(b.boundary_distance_m) else 0.0
        pt.extend(_last_row("PT", b.name, b.n_sections).tolist())
        tm.extend(_last_row("TM", b.name, b.n_sections).tolist())
        hol.extend(_last_row("HOL", b.name, b.n_sections).tolist())

    dist_km = np.asarray(dist) / 1000.0
    fig, axes = plt.subplots(1, 3, figsize=(5.0, 1.6))
    for ax, y, ylabel, color in (
        (axes[0], np.asarray(pt) / 1e5, "P [bar]", "#4477aa"),
        (axes[1], tm, "T [°C]", "#cc6677"),
        (axes[2], hol, "HOL [-]", "#117733"),
    ):
        ax.plot(dist_km, y, lw=1.2, color=color)
        ax.set_xlabel("km", fontsize=7)
        ax.set_ylabel(ylabel, fontsize=7)
        ax.tick_params(labelsize=6)
        ax.grid(True, alpha=0.3)
    fig.suptitle(case_dir.name, fontsize=8)
    fig.tight_layout(rect=(0, 0, 1, 0.92))
    path = _ensure_out(out_dir) / filename
    fig.savefig(path, dpi=80)
    plt.close(fig)
    return path


# ---------------------------------------------------------------------------
# Plot helpers — flow regime donut + strip (per case, OLGA ID variable)
# ---------------------------------------------------------------------------

# OLGA-S regime codes (from PPL header):
#   1 = Stratified, 2 = Annular, 3 = Slug, 4 = Bubble.
# Project-wide palette — keep consistent across all scopes so readers
# do not re-learn the legend per report.
REGIME_LABELS: dict[int, str] = {
    1: "Stratified",
    2: "Annular",
    3: "Slug",
    4: "Bubble",
}
REGIME_COLOURS: dict[int, str] = {
    1: "#cc3333",   # red    — stratified (operationally undesirable)
    2: "#117733",   # green  — annular (gas-dominated, usually OK)
    3: "#ddaa33",   # amber  — slug (intermittent, manage downstream)
    4: "#4477aa",   # blue   — bubble (liquid-dominated, calm)
}


def regime_donut_strip(
    *,
    case_dir: Path,
    out_dir: Path,
    filename: str | None = None,
    title: str | None = None,
) -> Path:
    """Per-case flow-regime donut (length-weighted) + strip diagram.

    Reads OLGA's per-section ``ID`` (flow regime) from the case ``.ppl``
    via :func:`fabot.tools.ppl_reader.parse_ppl` — no extra output
    request needed; ``ID`` is in the standard PPL set.

    Two stacked panels:

    - **Donut**: length-weighted fraction of each regime across the
      whole flowpath (all branches concatenated). Wedge sizes use
      cell length, *not* cell count, so refined sections do not
      over-weight.
    - **Strip**: 1-row coloured bar, x = cumulative distance, colour =
      regime at that section. Thin segment dividers between branches.

    Output ~ 480 × 320 px at 100 dpi. Designed for inline embedding
    next to a KPI table row.
    """
    import numpy as np
    from fabot.tools.ppl_reader import parse_ppl

    if filename is None:
        filename = f"regime-{case_dir.name}.png"

    ppl_files = list(case_dir.glob("*.ppl"))
    if not ppl_files:
        raise RuntimeError(f"No .ppl in {case_dir}")
    pp = parse_ppl(ppl_files[0])

    # Collect per-section regime codes by mapping BOUNDARY ID values to
    # the section between adjacent boundaries: take the upstream
    # boundary's regime as that section's regime (OLGA convention).
    # Length comes from boundary_distance differences.
    seg_lengths: list[float] = []
    seg_regimes: list[int] = []
    seg_distances: list[float] = []  # cumulative centre distance
    branch_dividers: list[float] = []  # cumulative end-of-branch positions
    cum = 0.0
    for b in pp.branches:
        # Find the ID variable for this branch.
        id_idx = None
        for i, v in enumerate(pp.variables):
            if (v.name.upper() == "ID" and v.branch == b.name
                    and v.location_type == "BOUNDARY"):
                id_idx = i
                break
        if id_idx is None:
            continue
        last = pp.values[id_idx][-1]  # last time row, length = n_sections + 1
        bdist = np.asarray(b.boundary_distance_m, dtype=float)
        for s in range(b.n_sections):
            length = float(bdist[s + 1] - bdist[s])
            centre = cum + 0.5 * (bdist[s] + bdist[s + 1])
            regime = int(round(float(last[s])))
            seg_lengths.append(length)
            seg_regimes.append(regime)
            seg_distances.append(centre)
        cum += float(bdist[-1]) if len(bdist) else 0.0
        branch_dividers.append(cum)

    if not seg_lengths:
        raise RuntimeError(f"No regime data found in {ppl_files[0]}")

    seg_lengths_arr = np.asarray(seg_lengths)
    seg_regimes_arr = np.asarray(seg_regimes)

    total_len = seg_lengths_arr.sum()
    fractions: dict[int, float] = {}
    for code in REGIME_LABELS:
        mask = seg_regimes_arr == code
        if mask.any():
            fractions[code] = float(seg_lengths_arr[mask].sum() / total_len)

    fig = plt.figure(figsize=(4.8, 3.2))
    gs = fig.add_gridspec(2, 1, height_ratios=[3.0, 0.6], hspace=0.35)
    ax_donut = fig.add_subplot(gs[0, 0])
    ax_strip = fig.add_subplot(gs[1, 0])

    # Donut.
    codes_present = sorted(fractions.keys())
    sizes = [fractions[c] for c in codes_present]
    colours = [REGIME_COLOURS[c] for c in codes_present]
    labels = [f"{REGIME_LABELS[c]}  {fractions[c]*100:.0f}%"
              for c in codes_present]
    wedges, _texts = ax_donut.pie(
        sizes, colors=colours, startangle=90, counterclock=False,
        wedgeprops=dict(width=0.35, edgecolor="white", linewidth=1.2),
    )
    ax_donut.set_aspect("equal")
    ax_donut.legend(wedges, labels, loc="center", fontsize=8,
                    frameon=False)

    # Strip.
    boundaries = np.concatenate([
        [0.0],
        np.cumsum(seg_lengths_arr),
    ])
    for s in range(len(seg_lengths_arr)):
        ax_strip.axvspan(
            boundaries[s] / 1000.0, boundaries[s + 1] / 1000.0,
            color=REGIME_COLOURS.get(int(seg_regimes_arr[s]), "#888"),
            ymin=0.0, ymax=1.0,
        )
    for d in branch_dividers[:-1]:
        ax_strip.axvline(d / 1000.0, color="white", lw=0.8)
    ax_strip.set_xlim(0.0, total_len / 1000.0)
    ax_strip.set_ylim(0, 1)
    ax_strip.set_yticks([])
    ax_strip.set_xlabel("Distance along flowpath [km]", fontsize=8)
    ax_strip.tick_params(labelsize=7)

    if title is None:
        title = case_dir.name
    fig.suptitle(f"{title}  —  flow regime (length-weighted)", fontsize=9)
    fig.subplots_adjust(top=0.90, bottom=0.18, left=0.05, right=0.95)
    path = _ensure_out(out_dir) / filename
    fig.savefig(path, dpi=100)
    plt.close(fig)
    return path


# ---------------------------------------------------------------------------
# Plot helpers — project-level bathymetry
# ---------------------------------------------------------------------------


def bathymetry_plot(
    *,
    bathymetry_json: Path,
    out_dir: Path,
    filename: str = "bathymetry.png",
) -> Path:
    """Distance vs elevation plot from a processed bathymetry JSON.

    Accepts either the raw ``{distance_m, elevation_m}`` shape or
    the processed ``process-bathymetry`` output containing
    ``smoothed_preview`` / ``as_built_preview``.
    """
    import numpy as np

    with bathymetry_json.open() as fh:
        data = json.load(fh)
    if "distance_m" in data and "elevation_m" in data:
        d = np.asarray(data["distance_m"], dtype=float)
        e = np.asarray(data["elevation_m"], dtype=float)
        label = "raw survey"
    elif "smoothed_preview" in data:
        prev = data["smoothed_preview"]
        d = np.asarray(prev["distance_m"], dtype=float)
        e = np.asarray(prev["elevation_m"], dtype=float)
        label = "smoothed survey"
    else:
        raise RuntimeError(f"Unrecognised bathymetry JSON shape in {bathymetry_json}")

    fig, ax = plt.subplots(figsize=(8, 4))
    ax.plot(d / 1000.0, e, color="#4477aa", lw=1.8, label=label)
    ax.fill_between(d / 1000.0, e, e.min() - 5, color="#bbddee", alpha=0.4)
    ax.set_xlabel("Distance along line [km]")
    ax.set_ylabel("Elevation [m]")
    ax.set_title("Seabed bathymetry")
    ax.grid(True, alpha=0.3)
    ax.legend(fontsize=8)
    fig.tight_layout()
    path = _ensure_out(out_dir) / filename
    fig.savefig(path, dpi=110)
    plt.close(fig)
    return path


# ---------------------------------------------------------------------------
# CLI — quick smoke
# ---------------------------------------------------------------------------


def main() -> None:
    import argparse

    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("plot", choices=["dp_vs_id", "arrival_t_vs_u",
                                    "cooldown_trend", "hydrate_margin",
                                    "gravity_vs_friction", "bathymetry"])
    p.add_argument("--stage-dir", type=Path)
    p.add_argument("--out-dir", required=True, type=Path)
    p.add_argument("--bathymetry-json", type=Path,
                   help="Required for the 'bathymetry' plot.")
    args = p.parse_args()

    if args.plot == "bathymetry":
        if args.bathymetry_json is None:
            raise SystemExit("--bathymetry-json required for 'bathymetry'")
        out = bathymetry_plot(bathymetry_json=args.bathymetry_json,
                              out_dir=args.out_dir)
    else:
        if args.stage_dir is None:
            raise SystemExit("--stage-dir required for this plot")
        fn = {
            "dp_vs_id": dp_vs_id,
            "arrival_t_vs_u": arrival_t_vs_u,
            "cooldown_trend": cooldown_trend,
            "hydrate_margin": hydrate_margin,
            "gravity_vs_friction": gravity_vs_friction_bar,
        }[args.plot]
        out = fn(stage_dir=args.stage_dir, out_dir=args.out_dir)
    print(f"Wrote {out}")


if __name__ == "__main__":
    main()
