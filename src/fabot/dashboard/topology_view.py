"""Dashboard-facing topology helpers.

Bridges the dashboard to the :mod:`fabot.tools.topology_plotter` renderer
so the dashboard can:

* discover projects with basis files,
* serve cytoscape elements for the in-browser viewer,
* persist a user's drag layout (``<basis_stem>.layout.json``) and
  regenerate the static PNG in one round-trip — no manual file
  juggling.
"""
from __future__ import annotations

import json
from pathlib import Path
from xml.sax.saxutils import escape

from fabot.tools import topology_plotter as _pt

_PACKAGE_DIR = Path(__file__).resolve().parent
_WORKSPACE_ROOT = _PACKAGE_DIR.parents[2]
_CYTOSCAPE_JS = _WORKSPACE_ROOT / "scripts" / "_assets" / "cytoscape.min.js"


def cytoscape_js_path() -> Path:
    """Path to the vendored cytoscape.min.js (served via /vendor)."""
    return _CYTOSCAPE_JS


def find_projects(runs_root: Path) -> list[dict]:
    """List top-level project dirs under ``runs/`` that have a basis."""
    out: list[dict] = []
    if not runs_root.is_dir():
        return out
    for p in sorted(runs_root.iterdir()):
        if not p.is_dir():
            continue
        basis_dir = p / "basis"
        if not basis_dir.is_dir():
            continue
        bases = find_basis_files(runs_root, p.name)
        if not bases:
            continue
        out.append({"name": p.name, "bases": [b["stem"] for b in bases]})
    return out


def find_basis_files(runs_root: Path, project: str) -> list[dict]:
    """List basis JSON files for a project.

    Matches ``basis/base-case*.json`` (the agent's convention).
    """
    project_dir = (runs_root / project).resolve()
    try:
        project_dir.relative_to(runs_root.resolve())
    except ValueError:
        return []
    basis_dir = project_dir / "basis"
    if not basis_dir.is_dir():
        return []
    out: list[dict] = []
    for p in sorted(basis_dir.glob("base-case*.json")):
        out.append({"stem": p.stem, "path": p})
    return out


def basis_path(runs_root: Path, project: str, basis_stem: str) -> Path:
    """Resolve a basis JSON path, refusing traversal."""
    if "/" in basis_stem or "\\" in basis_stem or basis_stem in ("", ".", ".."):
        raise ValueError("invalid basis name")
    candidate = (runs_root / project / "basis" / f"{basis_stem}.json").resolve()
    try:
        candidate.relative_to(runs_root.resolve())
    except ValueError:
        raise ValueError("invalid basis path")
    if not candidate.is_file():
        raise FileNotFoundError(f"basis not found: {basis_stem}.json")
    return candidate


def default_png_path(runs_root: Path, project: str, basis_stem: str) -> Path:
    """Conventional PNG path for a basis file.

    Mirrors the agent's naming:
      * ``base-case`` → ``plots/topology.png``
      * ``base-case-<suffix>`` → ``plots/topology-<suffix>.png``
      * anything else → ``plots/topology-<stem>.png``
    """
    plots_dir = runs_root / project / "plots"
    if basis_stem == "base-case":
        name = "topology.png"
    elif basis_stem.startswith("base-case-"):
        name = f"topology-{basis_stem[len('base-case-'):]}.png"
    else:
        name = f"topology-{basis_stem}.png"
    return plots_dir / name


def layout_path(png_path: Path) -> Path:
    return png_path.with_name(f"{png_path.stem}.layout.json")


def build_elements(basis_json: Path, png_path: Path) -> dict:
    """Return Cytoscape elements + metadata for the viewer."""
    with basis_json.open() as fh:
        case = json.load(fh)
    network = case.get("network")
    if not network:
        raise ValueError(f"{basis_json.name} has no 'network' section")
    override = _pt._load_layout_override(png_path)
    elements = _pt._build_cy_elements(network, pos=override)
    return {
        "title": case.get("name", basis_json.stem),
        "elements": elements,
        "has_saved_layout": override is not None,
        "png_mtime": png_path.stat().st_mtime if png_path.is_file() else None,
    }


def build_elements_from_network(
    network: dict,
    *,
    pos: dict[str, tuple[float, float]] | None = None,
) -> list[dict]:
    """Cytoscape elements for a raw ``network`` dict (case.json shape)."""
    return _pt._build_cy_elements(network, pos=pos)


def render_topology_svg(
    network: dict,
    *,
    pos: dict[str, tuple[float, float]] | None = None,
    title: str | None = None,
    width: int = 900,
    height: int = 260,
) -> str:
    """Render a compact topology-map SVG for dashboard thumbnails."""
    nodes = network.get("nodes") or []
    branches = network.get("branches") or []
    if not nodes:
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
            'role="img" aria-label="Topology map"></svg>'
        )

    layout = _pt._layout(network, override=pos)
    branch_endpoints = _pt._node_endpoint_positions(layout, network)

    source_points: dict[str, tuple[float, float, str, str]] = {}
    for source in network.get("sources", []):
        loc = str(source.get("location", ""))
        branch_name: str | None = None
        prefix = loc.split(":", 1)[0]
        if prefix.startswith("BRANCH-"):
            branch_name = prefix[len("BRANCH-"):]
        elif len(branches) == 1:
            branch_name = branches[0].get("name")
        if not branch_name:
            continue
        inlet = branch_endpoints.get(branch_name, {}).get("inlet")
        if inlet is None:
            continue
        sx, sy = inlet
        source_id = f"source::{source.get('name', 'source')}"
        label = str(source.get("name", "source"))
        source_points[source_id] = (sx - 0.28, sy + 0.18, label, branch_name)

    all_points = list(layout.values()) + [(x, y) for x, y, _, _ in source_points.values()]
    min_x = min(x for x, _ in all_points)
    max_x = max(x for x, _ in all_points)
    min_y = min(y for _, y in all_points)
    max_y = max(y for _, y in all_points)
    if max_x - min_x < 1e-6:
        min_x -= 0.5
        max_x += 0.5
    if max_y - min_y < 1e-6:
        min_y -= 0.5
        max_y += 0.5

    pad_x = 46.0
    pad_y = 34.0
    x_span = max_x - min_x
    y_span = max_y - min_y
    scale = min((width - 2 * pad_x) / x_span, (height - 2 * pad_y) / y_span)
    plot_w = x_span * scale
    plot_h = y_span * scale
    offset_x = (width - plot_w) / 2.0
    offset_y = (height - plot_h) / 2.0

    def to_svg(x: float, y: float) -> tuple[float, float]:
        return offset_x + (x - min_x) * scale, height - offset_y - (y - min_y) * scale

    def node_shape(node: dict, x: float, y: float) -> str:
        name = escape(str(node.get("name", "")))
        kind = str(node.get("kind", "junction"))
        title_text = name
        if kind == "pressure" and node.get("pressure_pa") is not None:
            title_text += f"\n{float(node['pressure_pa']) / 1e5:.1f} bara"
        if kind == "pressure":
            return (
                f'<g class="topology-node topology-pressure"><title>{escape(title_text)}</title>'
                f'<rect x="{x - 32:.2f}" y="{y - 15:.2f}" width="64" height="30" rx="7" '
                'fill="#cfe8ff" stroke="#2563eb" stroke-width="1.4" />'
                f'<text x="{x:.2f}" y="{y + 34:.2f}" text-anchor="middle" class="node-label">{name}</text></g>'
            )
        if kind == "closed":
            return (
                f'<g class="topology-node topology-closed"><title>{escape(title_text)}</title>'
                f'<circle cx="{x:.2f}" cy="{y:.2f}" r="15" fill="#f1f5f9" '
                'stroke="#64748b" stroke-width="1.4" />'
                f'<line x1="{x - 8:.2f}" y1="{y - 8:.2f}" x2="{x + 8:.2f}" y2="{y + 8:.2f}" stroke="#64748b" />'
                f'<line x1="{x - 8:.2f}" y1="{y + 8:.2f}" x2="{x + 8:.2f}" y2="{y - 8:.2f}" stroke="#64748b" />'
                f'<text x="{x:.2f}" y="{y + 34:.2f}" text-anchor="middle" class="node-label">{name}</text></g>'
            )
        return (
            f'<g class="topology-node topology-junction"><title>{escape(title_text)}</title>'
            f'<polygon points="{x:.2f},{y - 17:.2f} {x + 17:.2f},{y:.2f} '
            f'{x:.2f},{y + 17:.2f} {x - 17:.2f},{y:.2f}" fill="#fde68a" '
            'stroke="#b45309" stroke-width="1.4" />'
            f'<text x="{x:.2f}" y="{y + 36:.2f}" text-anchor="middle" class="node-label">{name}</text></g>'
        )

    parts: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        'role="img" aria-label="Topology map">',
        "<defs>",
        '<marker id="arrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
        '<path d="M 0 0 L 10 5 L 0 10 z" fill="#475569" /></marker>',
        "</defs>",
        f'<rect x="0" y="0" width="{width}" height="{height}" rx="10" fill="var(--svg-bg, #f8fafc)" />',
        '<style>.branch-label,.node-label{font-family:-apple-system,BlinkMacSystemFont,&quot;Segoe UI&quot;,sans-serif;'
        'font-size:12px;fill:var(--svg-label,#334155)}.branch-label{font-weight:600}.source-label{font-size:11px;fill:#166534}</style>',
    ]
    if title:
        parts.append(
            f'<text x="18" y="22" class="node-label" font-weight="600">{escape(title)}</text>'
        )

    for branch in branches:
        name = str(branch.get("name", ""))
        endpoints = branch_endpoints.get(name, {})
        if "inlet" not in endpoints or "outlet" not in endpoints:
            continue
        x0, y0 = to_svg(*endpoints["inlet"])
        x1, y1 = to_svg(*endpoints["outlet"])
        label_x = (x0 + x1) / 2.0
        label_y = (y0 + y1) / 2.0 - 8.0
        parts.append(
            f'<g class="topology-branch"><title>{escape(name)}</title>'
            f'<line x1="{x0:.2f}" y1="{y0:.2f}" x2="{x1:.2f}" y2="{y1:.2f}" '
            'stroke="#475569" stroke-width="2.4" stroke-linecap="round" marker-end="url(#arrow)" />'
            f'<text x="{label_x:.2f}" y="{label_y:.2f}" text-anchor="middle" class="branch-label">{escape(name)}</text></g>'
        )

    for _, (sx, sy, label, branch_name) in source_points.items():
        target = branch_endpoints.get(branch_name, {}).get("inlet")
        if target is None:
            continue
        x0, y0 = to_svg(sx, sy)
        x1, y1 = to_svg(*target)
        parts.append(
            f'<g class="topology-source-link"><title>{escape(label)}</title>'
            f'<line x1="{x0:.2f}" y1="{y0:.2f}" x2="{x1:.2f}" y2="{y1:.2f}" '
            'stroke="#16a34a" stroke-width="1.8" stroke-dasharray="5 4" marker-end="url(#arrow)" />'
            f'<polygon points="{x0:.2f},{y0 - 15:.2f} {x0 + 15:.2f},{y0 + 13:.2f} {x0 - 15:.2f},{y0 + 13:.2f}" '
            'fill="#16a34a" stroke="#166534" stroke-width="1.2" />'
            f'<text x="{x0:.2f}" y="{y0 + 30:.2f}" text-anchor="middle" class="source-label">{escape(label)}</text></g>'
        )

    for node in nodes:
        name = node.get("name")
        if name not in layout:
            continue
        x, y = to_svg(*layout[name])
        parts.append(node_shape(node, x, y))

    parts.append("</svg>")
    return "".join(parts)


def _network_signature(network: dict) -> tuple[frozenset, frozenset]:
    """Compact identity for matching a case network to a basis.

    Two networks match if they share the same set of branch names
    AND the same set of node names. This catches the common case
    (wave perturbations of the same topology) without false positives
    when a project has structurally different bases (e.g. two
    independent tiebacks under one project).
    """
    branches = frozenset(b.get("name", "") for b in network.get("branches", []))
    nodes = frozenset(n.get("name", "") for n in network.get("nodes", []))
    return branches, nodes


def match_basis_for_network(
    runs_root: Path, project: str, network: dict
) -> list[str]:
    """Return basis stems whose network signature matches ``network``.

    Empty list when no project / no bases / no matches.
    """
    target = _network_signature(network)
    out: list[str] = []
    for entry in find_basis_files(runs_root, project):
        try:
            with entry["path"].open() as fh:
                case = json.load(fh)
        except (OSError, json.JSONDecodeError):
            continue
        net = case.get("network") or {}
        if _network_signature(net) == target:
            out.append(entry["stem"])
    return out


def _branch_length_m(branch: dict) -> float:
    return float(sum(p.get("length_m", 0.0) for p in branch.get("pipes", [])))


def _load_node_elevations(runs_root: Path, project: str) -> dict[str, float]:
    """Read ``runs/<project>/basis/node_elevations.json`` if present.

    Schema: ``{"nodes": {"<node-name>": <elevation_m_MSL>, ...}}``
    or the bare ``{"<node-name>": <elev>, ...}``. Elevations are
    metres relative to MSL — sea-bed is negative, top-side is
    positive. Bad / unparseable files are skipped silently.
    """
    path = (runs_root / project / "basis" / "node_elevations.json").resolve()
    if not path.is_file():
        return {}
    try:
        with path.open() as fh:
            data = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return {}
    if isinstance(data, dict) and "nodes" in data and isinstance(data["nodes"], dict):
        data = data["nodes"]
    if not isinstance(data, dict):
        return {}
    out: dict[str, float] = {}
    for k, v in data.items():
        try:
            out[str(k)] = float(v)
        except (TypeError, ValueError):
            continue
    return out


def infer_inlet_elevation_m(
    runs_root: Path,
    project: str,
    branch: dict | None = None,
    *,
    network: dict | None = None,
    branch_length_m: float | None = None,
) -> float | None:
    """Best-effort inlet-elevation lookup.

    Resolution order:

    1. ``runs/<project>/basis/node_elevations.json`` — if the
       branch's inlet node is listed, use it directly. If only the
       outlet node is listed, integrate the branch's pipe
       inclinations back from there.
    2. ``runs/<project>/basis/bathymetry*.json`` — match by total
       branch length within 0.5 % and use the raw fetched
       ``elevation_m[0]`` (or integrate back from
       ``tie_in_water_depth_m``).

    Returns ``None`` if no anchor could be resolved. ``branch`` and
    ``network`` are only required for path 1; ``branch_length_m`` is
    sufficient for path 2 alone (back-compat).
    """
    import math as _math

    # Path 1 — node_elevations.json (preferred for multi-branch
    # topologies where bathymetry lookup is ambiguous).
    node_elevs = _load_node_elevations(runs_root, project)
    if node_elevs and branch is not None and network is not None:
        bname = branch.get("name")
        inlet_node: str | None = None
        outlet_node: str | None = None
        for conn in network.get("connections", []):
            for ep in conn.get("endpoints", []):
                if ep.get("branch") == bname:
                    if ep.get("terminal") == "inlet":
                        inlet_node = conn.get("node")
                    elif ep.get("terminal") == "outlet":
                        outlet_node = conn.get("node")
        if inlet_node and inlet_node in node_elevs:
            return node_elevs[inlet_node]
        if outlet_node and outlet_node in node_elevs:
            outlet_elev = node_elevs[outlet_node]
            delta = sum(
                float(p.get("length_m", 0.0))
                * _math.sin(_math.radians(float(p.get("inclination_deg", 0.0))))
                for p in branch.get("pipes", [])
            )
            return outlet_elev - delta

    # Path 2 — basis bathymetry by total length.
    if branch_length_m is None and branch is not None:
        branch_length_m = _branch_length_m(branch)
    if branch_length_m is None:
        return None

    project_basis = (runs_root / project / "basis").resolve()
    if not project_basis.is_dir():
        return None
    candidates = [
        p for p in sorted(project_basis.glob("bathymetry*.json"))
        if "-fetched" not in p.stem and "-process-input" not in p.stem
    ]
    tol = max(50.0, branch_length_m * 0.005)
    for processed in candidates:
        try:
            with processed.open() as fh:
                bath = json.load(fh)
        except (OSError, json.JSONDecodeError):
            continue
        total = float(bath.get("total_length_m", 0.0))
        if abs(total - branch_length_m) > tol:
            continue
        # Prefer the raw -fetched sibling if it carries elevation_m.
        fetched = processed.with_name(processed.stem + "-fetched.json")
        if fetched.is_file():
            try:
                with fetched.open() as fh:
                    raw = json.load(fh)
                pi = raw.get("process_bathymetry_input") or raw
                elevs = pi.get("elevation_m") or []
                if elevs:
                    return float(elevs[0])
            except (OSError, json.JSONDecodeError, KeyError):
                pass
        # Fallback: integrate processed pipe inclinations back from
        # the outlet (tie-in) depth. tie_in_water_depth_m is positive,
        # outlet elevation is its negation.
        tie_in = bath.get("tie_in_water_depth_m")
        pipes = bath.get("pipes") or []
        if tie_in is None or not pipes:
            continue
        outlet_elev = -float(tie_in)
        delta = sum(
            float(p.get("length_m", 0.0))
            * _math.sin(_math.radians(float(p.get("inclination_deg", 0.0))))
            for p in pipes
        )
        return outlet_elev - delta
    return None


def save_layout_and_render(
    basis_json: Path,
    png_path: Path,
    nodes: dict[str, dict[str, float]],
) -> dict:
    """Persist the dragged layout and regenerate the PNG.

    ``nodes`` is ``{name: {x, y}}`` in **matplotlib coordinates**
    (the viewer un-scales the cytoscape coords before POSTing).
    Returns ``{"png_mtime": <epoch>}`` so the client can cache-bust
    the PNG embed.
    """
    if not isinstance(nodes, dict) or not nodes:
        raise ValueError("nodes payload must be a non-empty dict")
    cleaned: dict[str, dict[str, float]] = {}
    for name, xy in nodes.items():
        if not isinstance(name, str) or not isinstance(xy, dict):
            raise ValueError("malformed node entry")
        cleaned[name] = {"x": float(xy["x"]), "y": float(xy["y"])}
    target = layout_path(png_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({"nodes": cleaned}, indent=2), encoding="utf-8")
    out = _pt.render(basis_json, png_path, emit_html=False)
    return {"png_mtime": out.stat().st_mtime}
