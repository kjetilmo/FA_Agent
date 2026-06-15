"""SVG renderer for a CaseSpec network.

Renders a 2-D profile view: cumulative distance along the flowpath on
the X axis, cumulative elevation derived from each pipe's
``length_m * sin(inclination_deg)`` on the Y axis. Encodes per-pipe
attributes visually:

- Stroke width ∝ ``inner_diameter_m`` (clamped to 2..16 px).
- Stroke color: blue → red colormap on ``u_value_W_m2K``.
- Source marker (green) at inlet, sink marker (red) at outlet.
- Valve glyphs (orange diamond) at any ``ValveSpec`` location.
- Leak glyphs (red triangle) at any ``LeakSpec`` location.

Hover tooltips embedded as SVG ``<title>`` elements per pipe.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from xml.sax.saxutils import escape

from fabot.olga.case_runner import CaseSpec, PipeSpec

WIDTH = 900
HEIGHT = 360
PAD_LEFT = 70
PAD_RIGHT = 30
PAD_TOP = 30
PAD_BOTTOM = 50

MIN_STROKE = 2.0
MAX_STROKE = 16.0
MIN_ID = 0.05  # m
MAX_ID = 0.50  # m

# Blue -> red across U range (typical 0.5 .. 10 W/m²K)
MIN_U = 0.5
MAX_U = 10.0


@dataclass
class _Layout:
    xs: list[float]  # cumulative distance start of each pipe (m)
    ys: list[float]  # cumulative elevation start of each pipe (m)
    total_distance: float
    min_elev: float
    max_elev: float


def _layout(pipes: tuple[PipeSpec, ...], inlet_elevation_m: float = 0.0) -> _Layout:
    xs: list[float] = [0.0]
    ys: list[float] = [inlet_elevation_m]
    for p in pipes:
        dx = p.length_m * math.cos(math.radians(p.inclination_deg))
        dy = p.length_m * math.sin(math.radians(p.inclination_deg))
        xs.append(xs[-1] + dx)
        ys.append(ys[-1] + dy)
    return _Layout(
        xs=xs,
        ys=ys,
        total_distance=xs[-1],
        min_elev=min(ys),
        max_elev=max(ys),
    )


def _scale_factory(layout: _Layout):
    x_range = max(1e-9, layout.total_distance)
    y_range = max(1e-9, layout.max_elev - layout.min_elev)
    plot_w = WIDTH - PAD_LEFT - PAD_RIGHT
    plot_h = HEIGHT - PAD_TOP - PAD_BOTTOM

    def to_px(x_m: float, y_m: float) -> tuple[float, float]:
        x_px = PAD_LEFT + (x_m / x_range) * plot_w
        # Y axis is inverted in SVG, and we want elevation up = visually up
        y_norm = (y_m - layout.min_elev) / y_range
        y_px = PAD_TOP + (1.0 - y_norm) * plot_h
        return (x_px, y_px)

    return to_px


def _stroke_for(pipe: PipeSpec) -> float:
    span = MAX_ID - MIN_ID
    norm = min(1.0, max(0.0, (pipe.inner_diameter_m - MIN_ID) / span))
    return MIN_STROKE + norm * (MAX_STROKE - MIN_STROKE)


def _color_for(pipe: PipeSpec) -> str:
    span = MAX_U - MIN_U
    norm = min(1.0, max(0.0, (pipe.u_value_W_m2K - MIN_U) / span))
    # Blue (low U, well insulated) -> Red (high U, bare)
    r = int(40 + norm * (220 - 40))
    g = int(80 + (1.0 - abs(0.5 - norm) * 2) * 80)
    b = int(220 - norm * (220 - 40))
    return f"rgb({r},{g},{b})"


def _fmt(x: float, unit: str = "") -> str:
    if abs(x) >= 1000:
        return f"{x / 1000:.2f} k{unit}".strip()
    if abs(x) >= 1:
        return f"{x:.2f} {unit}".strip()
    return f"{x:.4g} {unit}".strip()


def render_network(
    spec: CaseSpec,
    branch_index: int = 0,
    *,
    inlet_elevation_m: float = 0.0,
    msl_relative: bool = False,
) -> str:
    """Render a CaseSpec branch profile to an SVG string.

    ``branch_index`` selects which branch's pipes to draw. The
    inlet/outlet markers and valve/leak overlays are scoped to that
    branch — sources whose ``location`` doesn't reference the chosen
    branch are skipped.

    When ``msl_relative=True``, ``inlet_elevation_m`` is taken as the
    inlet's elevation relative to MSL (typically negative — below
    sea level). The Y axis label switches to "depth [m MSL]" and a
    dashed MSL = 0 line is drawn when 0 falls inside the visible
    range.
    """
    branches = list(spec.network.branches)
    if not branches:
        return '<svg xmlns="http://www.w3.org/2000/svg"></svg>'
    branch_index = max(0, min(branch_index, len(branches) - 1))
    branch = branches[branch_index]
    branch_name = branch.name
    pipes = tuple(branch.pipes)
    layout = _layout(pipes, inlet_elevation_m=inlet_elevation_m if msl_relative else 0.0)
    to_px = _scale_factory(layout)

    parts: list[str] = []
    parts.append(
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH} {HEIGHT}" '
        f'class="network-svg" role="img" aria-label="Network profile">'
    )
    # Background
    parts.append(
        f'<rect x="0" y="0" width="{WIDTH}" height="{HEIGHT}" fill="var(--svg-bg)" />'
    )

    # Axes
    plot_left = PAD_LEFT
    plot_right = WIDTH - PAD_RIGHT
    plot_top = PAD_TOP
    plot_bottom = HEIGHT - PAD_BOTTOM
    axis_style = 'stroke="var(--svg-axis)" stroke-width="1" fill="none"'
    parts.append(f'<line x1="{plot_left}" y1="{plot_bottom}" x2="{plot_right}" y2="{plot_bottom}" {axis_style} />')
    parts.append(f'<line x1="{plot_left}" y1="{plot_top}" x2="{plot_left}" y2="{plot_bottom}" {axis_style} />')

    # Axis labels and ticks
    label_style = 'font-family="sans-serif" font-size="11" fill="var(--svg-label)"'
    # X ticks (5 ticks)
    for i in range(5):
        frac = i / 4.0
        x_m = frac * layout.total_distance
        x_px = plot_left + frac * (plot_right - plot_left)
        parts.append(
            f'<line x1="{x_px}" y1="{plot_bottom}" x2="{x_px}" y2="{plot_bottom + 5}" '
            f'stroke="var(--svg-axis)" />'
        )
        parts.append(
            f'<text x="{x_px}" y="{plot_bottom + 18}" text-anchor="middle" {label_style}>'
            f'{_fmt(x_m, "m")}</text>'
        )
    # Y ticks (3 ticks)
    for i in range(3):
        frac = i / 2.0
        y_m = layout.min_elev + frac * (layout.max_elev - layout.min_elev)
        x_px = plot_left
        y_px = plot_top + (1.0 - frac) * (plot_bottom - plot_top)
        parts.append(
            f'<line x1="{x_px - 5}" y1="{y_px}" x2="{x_px}" y2="{y_px}" stroke="var(--svg-axis)" />'
        )
        parts.append(
            f'<text x="{x_px - 8}" y="{y_px + 4}" text-anchor="end" {label_style}>'
            f'{_fmt(y_m, "m")}</text>'
        )
    parts.append(
        f'<text x="{(plot_left + plot_right) / 2}" y="{HEIGHT - 8}" text-anchor="middle" '
        f'font-family="sans-serif" font-size="12" fill="var(--svg-strong)">distance along flowpath</text>'
    )
    parts.append(
        f'<text x="14" y="{(plot_top + plot_bottom) / 2}" text-anchor="middle" '
        f'font-family="sans-serif" font-size="12" fill="var(--svg-strong)" '
        f'transform="rotate(-90 14 {(plot_top + plot_bottom) / 2})">'
        f'{"depth [m MSL]" if msl_relative else "elevation [m]"}</text>'
    )

    # MSL=0 reference line (only when MSL-relative and zero is visible).
    if msl_relative and layout.min_elev <= 0.0 <= layout.max_elev:
        _, y_msl = to_px(0.0, 0.0)
        parts.append(
            f'<line x1="{plot_left}" y1="{y_msl}" x2="{plot_right}" y2="{y_msl}" '
            f'stroke="#3070c0" stroke-width="1" stroke-dasharray="4,3" />'
        )
        parts.append(
            f'<text x="{plot_right - 4}" y="{y_msl - 4}" text-anchor="end" '
            f'font-family="sans-serif" font-size="10" fill="#3070c0">MSL</text>'
        )

    # Pipe segments
    for i, pipe in enumerate(pipes):
        x0_m, y0_m = layout.xs[i], layout.ys[i]
        x1_m, y1_m = layout.xs[i + 1], layout.ys[i + 1]
        x0, y0 = to_px(x0_m, y0_m)
        x1, y1 = to_px(x1_m, y1_m)
        stroke = _stroke_for(pipe)
        color = _color_for(pipe)
        title = (
            f"PIPE-{i + 1}\n"
            f"length: {pipe.length_m:.1f} m\n"
            f"ID: {pipe.inner_diameter_m * 1000:.1f} mm\n"
            f"inclination: {pipe.inclination_deg:+.2f} deg\n"
            f"U: {pipe.u_value_W_m2K:.2f} W/m²K\n"
            f"ambient: {pipe.ambient_temperature_C:.1f} °C"
        )
        parts.append(
            f'<g class="pipe" data-pipe-index="{i + 1}">'
            f'<title>{escape(title)}</title>'
            f'<line x1="{x0:.2f}" y1="{y0:.2f}" x2="{x1:.2f}" y2="{y1:.2f}" '
            f'stroke="{color}" stroke-width="{stroke:.2f}" stroke-linecap="round" />'
            f"</g>"
        )

    # Inlet (source) marker — pull from the only MASSFLOW source on the
    # only branch (Phase 1 single-source assumption mirrors the runner).
    sx, sy = to_px(layout.xs[0], layout.ys[0])
    n_branches = len(branches)

    def _belongs(loc: str) -> bool:
        if loc.startswith(f"BRANCH-{branch_name}"):
            return True
        if n_branches == 1 and not loc.startswith("BRANCH-"):
            return True
        return False

    massflow_sources = [
        s for s in spec.network.sources
        if getattr(s, "kind", "massflow") == "massflow"
        and _belongs(getattr(s, "location", ""))
    ]
    src = massflow_sources[0] if massflow_sources else None
    if src is not None:
        inlet_title = (
            f"inlet (source)\n"
            f"mass flow: {src.mass_flow_kg_s:.3f} kg/s\n"
            f"T: {src.temperature_C:.1f} °C\n"
            f"GMF: {src.gas_mass_fraction:.3f}"
        )
    else:
        inlet_title = "inlet (source)"
    parts.append(
        f'<g class="marker source"><title>{escape(inlet_title)}</title>'
        f'<polygon points="{sx - 8},{sy + 8} {sx + 8},{sy + 8} {sx},{sy - 8}" '
        f'fill="#3a8a3a" stroke="#1f5d1f" stroke-width="1.5" />'
        f"</g>"
    )

    # Outlet (sink) marker — find the node connected to this branch's
    # outlet terminal via the connection map.
    ex, ey = to_px(layout.xs[-1], layout.ys[-1])
    outlet_node_name: str | None = None
    for conn in spec.network.connections:
        for ep in conn.endpoints:
            if ep.branch == branch_name and ep.terminal == "outlet":
                outlet_node_name = conn.node
                break
        if outlet_node_name:
            break
    outlet_node = next(
        (n for n in spec.network.nodes
         if n.name == outlet_node_name and n.kind == "pressure"),
        None,
    )
    if outlet_node is not None and outlet_node.pressure_pa is not None:
        outlet_title = (
            f"outlet (node {outlet_node.name})\n"
            f"P: {outlet_node.pressure_pa / 1e5:.2f} bara"
        )
    else:
        outlet_title = f"outlet (node {outlet_node_name or '?'})"
    parts.append(
        f'<g class="marker sink"><title>{escape(outlet_title)}</title>'
        f'<rect x="{ex - 7}" y="{ey - 7}" width="14" height="14" '
        f'fill="#b04040" stroke="#601f1f" stroke-width="1.5" />'
        f"</g>"
    )

    # Valves
    for v in spec.valves:
        if not _belongs(v.location):
            continue
        if v.location == "inlet" or v.location.endswith(":inlet"):
            vx_m, vy_m = layout.xs[0], layout.ys[0]
        else:
            vx_m, vy_m = layout.xs[-1], layout.ys[-1]
        vx, vy = to_px(vx_m, vy_m)
        d = v.diameter_m
        d_str = f"{d * 1000:.1f} mm" if d is not None else "(auto)"
        steps = ", ".join(f"({s.time_s:.0f}s, {s.opening:.2f})" for s in v.schedule[:4])
        if len(v.schedule) > 4:
            steps += ", …"
        valve_title = (
            f"valve @ {v.location}\n"
            f"diameter: {d_str}\n"
            f"stroke: {v.stroke_time_s:.1f} s\n"
            f"schedule: {steps}"
        )
        # Diamond
        parts.append(
            f'<g class="marker valve"><title>{escape(valve_title)}</title>'
            f'<polygon points="{vx},{vy - 12} {vx + 10},{vy} {vx},{vy + 12} {vx - 10},{vy}" '
            f'fill="#e08020" stroke="#7f4710" stroke-width="1.5" />'
            f"</g>"
        )

    # Leaks (red triangle, distinct from valve diamond)
    for lk in spec.leaks:
        if not _belongs(lk.location):
            continue
        if lk.location == "inlet" or lk.location.endswith(":inlet"):
            lx_m, ly_m = layout.xs[0], layout.ys[0]
        else:
            lx_m, ly_m = layout.xs[-1], layout.ys[-1]
        lx, ly = to_px(lx_m, ly_m)
        steps = ", ".join(
            f"({s.time_s:.0f}s, {s.opening:.2f})" for s in lk.schedule[:4]
        )
        if len(lk.schedule) > 4:
            steps += ", …"
        leak_title = (
            f"leak \"{lk.label}\" @ {lk.location}\n"
            f"diameter: {lk.diameter_m * 1000:.1f} mm\n"
            f"backpressure: {lk.backpressure_pa / 1e5:.2f} bara\n"
            f"CD: {lk.discharge_coefficient:.2f}\n"
            f"stroke: {lk.stroke_time_s:.1f} s\n"
            f"schedule: {steps}"
        )
        # Downward-pointing triangle, offset slightly so it doesn't
        # overlap a valve at the same endpoint.
        parts.append(
            f'<g class="marker leak"><title>{escape(leak_title)}</title>'
            f'<polygon points="{lx - 11},{ly - 14} {lx + 11},{ly - 14} {lx},{ly + 4}" '
            f'fill="#c02828" stroke="#601010" stroke-width="1.5" />'
            f"</g>"
        )

    # Legend
    legend_x = WIDTH - PAD_RIGHT - 200
    legend_y = PAD_TOP + 4
    fluid = spec.fluid_label or (spec.fluid_path.name if spec.fluid_path else "—")
    parts.append(
        f'<g class="legend">'
        f'<rect x="{legend_x}" y="{legend_y}" width="190" height="68" '
        f'fill="var(--svg-node-bg)" stroke="var(--svg-node-stroke)" />'
        f'<text x="{legend_x + 8}" y="{legend_y + 16}" {label_style}>'
        f'pipes: {len(pipes)}, total {_fmt(layout.total_distance, "m")}</text>'
        f'<text x="{legend_x + 8}" y="{legend_y + 32}" {label_style}>'
        f'ID: {min(p.inner_diameter_m for p in pipes) * 1000:.0f}–'
        f'{max(p.inner_diameter_m for p in pipes) * 1000:.0f} mm '
        f'(stroke ∝ ID)</text>'
        f'<text x="{legend_x + 8}" y="{legend_y + 48}" {label_style}>'
        f'U: {min(p.u_value_W_m2K for p in pipes):.2f}–'
        f'{max(p.u_value_W_m2K for p in pipes):.2f} W/m²K (color)</text>'
        f'<text x="{legend_x + 8}" y="{legend_y + 62}" {label_style}>'
        f'fluid: {escape(fluid)}</text>'
        f"</g>"
    )

    parts.append("</svg>")
    return "".join(parts)
