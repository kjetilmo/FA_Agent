"""Render a topology diagram from a CaseSpec network.

Produces a project-level topology figure that the FA Bot agent
embeds in `runs/<project>/README.md` and `runs/<project>/report.md`
during Step 0a (project bootstrap).

Usage:

    python src/fabot/tools/topology_plotter.py runs/<project>/basis/base-case.json \
        --out runs/<project>/plots/topology.png

Outputs (per call):

- ``<out>``               — matplotlib PNG (canonical embed for
                            Markdown reports).
- ``<out_dir>/topology.html`` — self-contained interactive viewer
                            (Cytoscape.js, drag/zoom). Opt out
                            with ``--no-html``.

Layout strategy:

- Default matplotlib layout is a simple 3-column layered placement
  (closed inlets left, pressure sinks right, junctions middle).
- If a sibling ``topology.layout.json`` is present next to the
  PNG, those node positions are used instead. The HTML viewer's
  "Save layout" button writes that file (via browser download);
  drop it into ``<out_dir>/`` and re-run this script to bake the
  dragged positions into the static PNG.

Node-kind glyphs:
- pressure: rounded box (sink / source-of-state at fixed P).
- closed:   circle with cross (no flow boundary).
- junction: diamond.

Matplotlib + a vendored ``cytoscape.min.js`` — no networkx,
graphviz, or other system deps.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.patches as mpatches  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402

_ASSETS_DIR = Path(__file__).resolve().parent / "_assets"
_CYTOSCAPE_JS = _ASSETS_DIR / "cytoscape.min.js"


def _layout_filename(out_path: Path) -> str:
    """Sibling layout-JSON filename for a given PNG output path."""
    return f"{out_path.stem}.layout.json"


def _html_filename(out_path: Path) -> str:
    """Sibling HTML viewer filename for a given PNG output path."""
    return f"{out_path.stem}.html"


# ---------------------------------------------------------------------------
# Layout
# ---------------------------------------------------------------------------


def _node_layer(node: dict, branches_in: list[str], branches_out: list[str]) -> int:
    """Crude layering: 0 = source-side, 2 = sink-side, 1 = middle."""
    kind = node.get("kind")
    if kind == "closed":
        return 0
    if kind == "pressure":
        return 2
    # junction or anything else
    if branches_in and not branches_out:
        return 2
    if branches_out and not branches_in:
        return 0
    return 1


def _layout(
    network: dict,
    override: dict[str, tuple[float, float]] | None = None,
) -> dict[str, tuple[float, float]]:
    """Return ``{node_name: (x, y)}`` placements.

    When ``override`` is supplied, those positions are used as-is
    for any node listed; nodes missing from the override fall
    back to the layered default.
    """
    # Build per-node lists of branches that arrive / depart.
    incoming: dict[str, list[str]] = {n["name"]: [] for n in network["nodes"]}
    outgoing: dict[str, list[str]] = {n["name"]: [] for n in network["nodes"]}
    for conn in network["connections"]:
        for ep in conn["endpoints"]:
            (outgoing if ep["terminal"] == "inlet" else incoming)[conn["node"]].append(
                ep["branch"]
            )

    layers: dict[int, list[str]] = {0: [], 1: [], 2: []}
    for n in network["nodes"]:
        layer = _node_layer(n, incoming[n["name"]], outgoing[n["name"]])
        layers[layer].append(n["name"])

    pos: dict[str, tuple[float, float]] = {}
    x_for_layer = {0: 0.0, 1: 1.0, 2: 2.0}
    for layer, names in layers.items():
        n = len(names) or 1
        for i, name in enumerate(names):
            y = (n - 1) / 2.0 - i  # top-down, centred on 0
            pos[name] = (x_for_layer[layer], y)

    if override:
        for name, xy in override.items():
            if name in pos:
                pos[name] = (float(xy[0]), float(xy[1]))
    return pos


def _node_endpoint_positions(
    pos: dict[str, tuple[float, float]],
    network: dict,
) -> dict[str, dict[str, tuple[float, float]]]:
    """Return ``{branch_name: {"inlet": (x,y), "outlet": (x,y)}}``."""
    out: dict[str, dict[str, tuple[float, float]]] = {
        b["name"]: {} for b in network["branches"]
    }
    for conn in network["connections"]:
        nx, ny = pos[conn["node"]]
        for ep in conn["endpoints"]:
            out[ep["branch"]][ep["terminal"]] = (nx, ny)
    return out


# ---------------------------------------------------------------------------
# Drawing
# ---------------------------------------------------------------------------


def _draw_node(ax, name: str, x: float, y: float, kind: str, meta: dict) -> None:
    if kind == "pressure":
        rect = mpatches.FancyBboxPatch(
            (x - 0.18, y - 0.10), 0.36, 0.20,
            boxstyle="round,pad=0.02", linewidth=1.5,
            facecolor="#cce5ff", edgecolor="#1f4e8c", zorder=3,
        )
        ax.add_patch(rect)
        label = name
        if meta.get("pressure_pa") is not None:
            label += f"\n{meta['pressure_pa']/1e5:.0f} bara"
        if meta.get("temperature_C") is not None:
            label += f", {meta['temperature_C']:.0f} °C"
    elif kind == "closed":
        circ = mpatches.Circle((x, y), 0.12, facecolor="#f0f0f0",
                               edgecolor="#666", linewidth=1.5, zorder=3)
        ax.add_patch(circ)
        ax.plot([x - 0.085, x + 0.085], [y - 0.085, y + 0.085],
                color="#666", lw=1.0, zorder=4)
        ax.plot([x - 0.085, x + 0.085], [y + 0.085, y - 0.085],
                color="#666", lw=1.0, zorder=4)
        label = name
    else:  # junction
        diamond = mpatches.RegularPolygon(
            (x, y), numVertices=4, radius=0.14, orientation=0,
            facecolor="#ffeebb", edgecolor="#aa7700", linewidth=1.5, zorder=3,
        )
        ax.add_patch(diamond)
        label = name
    ax.annotate(label, (x, y - 0.18), ha="center", va="top",
                fontsize=8, zorder=5)


def _draw_branch(
    ax,
    name: str,
    inlet_xy: tuple[float, float],
    outlet_xy: tuple[float, float],
    pipes: list[dict],
) -> None:
    x0, y0 = inlet_xy
    x1, y1 = outlet_xy
    ax.annotate(
        "", xy=(x1, y1), xytext=(x0, y0),
        arrowprops=dict(arrowstyle="->", lw=1.6, color="#333",
                        connectionstyle="arc3,rad=0.0"),
        zorder=2,
    )
    # Mid-point label.
    mx, my = (x0 + x1) / 2.0, (y0 + y1) / 2.0
    total_len = sum(p.get("length_m", 0.0) for p in pipes) / 1000.0
    ids = sorted({round(p.get("inner_diameter_m", 0.0), 4) for p in pipes})
    id_label = ", ".join(f"{d*1000:.0f} mm" for d in ids)
    label = f"{name}\n{total_len:.2f} km · ID {id_label}"
    if any(abs(p.get("inclination_deg", 0.0)) > 30 for p in pipes):
        label += " (riser)"
    ax.annotate(
        label, (mx, my), ha="center", va="center", fontsize=7,
        bbox=dict(boxstyle="round,pad=0.2", facecolor="white",
                  edgecolor="#888", linewidth=0.6),
        zorder=4,
    )


def _draw_source(
    ax,
    source: dict,
    branch_endpoints: dict[str, dict[str, tuple[float, float]]],
) -> None:
    # Source location is "BRANCH-<name>:PIPE-<n>[:section]"; we just
    # anchor near the branch inlet.
    loc = source.get("location", "")
    parts = loc.split(":")
    if not parts or not parts[0].startswith("BRANCH-"):
        return
    branch = parts[0][len("BRANCH-"):]
    eps = branch_endpoints.get(branch)
    if not eps or "inlet" not in eps:
        return
    bx, by = eps["inlet"]
    # Triangle a bit before the inlet end.
    tx = bx - 0.08
    ty = by + 0.05
    tri = mpatches.RegularPolygon((tx, ty), numVertices=3, radius=0.06,
                                  orientation=1.57, facecolor="#117733",
                                  edgecolor="#0a4422", linewidth=1.0, zorder=5)
    ax.add_patch(tri)
    label_lines = [source["name"]]
    kind = source.get("kind")
    if kind == "massflow":
        label_lines.append(f"{source.get('mass_flow_kg_s', 0.0):.1f} kg/s")
    elif kind == "pressuredriven":
        label_lines.append(f"PI={source.get('productivity_index_kg_s_per_pa', 0.0):.1e}")
    elif kind == "inflowrelation":
        label_lines.append("IPR table")
    if source.get("temperature_C") is not None:
        label_lines.append(f"{source['temperature_C']:.0f} °C")
    if source.get("gas_mass_fraction") is not None:
        label_lines.append(f"GMF={source['gas_mass_fraction']:.2f}")
    ax.annotate("\n".join(label_lines), (tx - 0.04, ty + 0.10),
                ha="right", va="bottom", fontsize=6.5, zorder=5)


# ---------------------------------------------------------------------------
# Layout-override I/O
# ---------------------------------------------------------------------------


def _layout_override_path(out_path: Path) -> Path:
    """Sibling layout-JSON path for a given PNG output path."""
    return out_path.with_name(_layout_filename(out_path))


def _load_layout_override(
    out_path: Path,
) -> dict[str, tuple[float, float]] | None:
    """Read ``topology.layout.json`` next to ``out_path`` if present.

    Schema:
        {"nodes": {"<name>": {"x": <float>, "y": <float>}, ...}}

    Returns ``None`` if the file is missing or malformed.
    """
    path = _layout_override_path(out_path)
    if not path.exists():
        return None
    try:
        with path.open() as fh:
            data = json.load(fh)
        nodes = data.get("nodes") or {}
        out: dict[str, tuple[float, float]] = {}
        for name, xy in nodes.items():
            out[name] = (float(xy["x"]), float(xy["y"]))
        return out
    except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        print(f"warning: ignoring {path.name} ({exc})", file=sys.stderr)
        return None


# ---------------------------------------------------------------------------
# HTML viewer (Cytoscape.js)
# ---------------------------------------------------------------------------


def _source_label_lines(source: dict) -> list[str]:
    """Multi-line label for a source node — shared by PNG + HTML."""
    lines = [source["name"]]
    kind = source.get("kind")
    if kind == "massflow":
        lines.append(f"{source.get('mass_flow_kg_s', 0.0):.1f} kg/s")
    elif kind == "pressuredriven":
        lines.append(f"PI={source.get('productivity_index_kg_s_per_pa', 0.0):.1e}")
    elif kind == "inflowrelation":
        lines.append("IPR table")
    if source.get("temperature_C") is not None:
        lines.append(f"{source['temperature_C']:.0f} °C")
    if source.get("gas_mass_fraction") is not None:
        lines.append(f"GMF={source['gas_mass_fraction']:.2f}")
    return lines


def _node_label(node: dict) -> str:
    label = node["name"]
    if node.get("kind") == "pressure":
        if node.get("pressure_pa") is not None:
            label += f"\n{node['pressure_pa']/1e5:.0f} bara"
        if node.get("temperature_C") is not None:
            label += f", {node['temperature_C']:.0f} °C"
    return label


def _branch_label(branch: dict) -> str:
    pipes = list(branch["pipes"])
    total_len = sum(p.get("length_m", 0.0) for p in pipes) / 1000.0
    ids = sorted({round(p.get("inner_diameter_m", 0.0), 4) for p in pipes})
    id_label = ", ".join(f"{d*1000:.0f} mm" for d in ids)
    label = f"{branch['name']}\n{total_len:.2f} km · ID {id_label}"
    if any(abs(p.get("inclination_deg", 0.0)) > 30 for p in pipes):
        label += " (riser)"
    return label


def _branch_endpoint_nodes(network: dict) -> dict[str, dict[str, str]]:
    """``{branch_name: {"inlet": <node>, "outlet": <node>}}``."""
    out: dict[str, dict[str, str]] = {b["name"]: {} for b in network["branches"]}
    for conn in network["connections"]:
        for ep in conn["endpoints"]:
            out[ep["branch"]][ep["terminal"]] = conn["node"]
    return out


def _build_cy_elements(
    network: dict,
    *,
    pos: dict[str, tuple[float, float]] | None = None,
) -> list[dict]:
    """Cytoscape.js element list for the network.

    If ``pos`` is provided, node positions are baked in (the
    viewer's initial layout becomes 'preset').
    """
    elements: list[dict] = []
    # Network nodes.
    for n in network["nodes"]:
        data = {
            "id": n["name"],
            "label": _node_label(n),
            "kind": n.get("kind", "junction"),
            "category": "node",
        }
        el: dict = {"data": data}
        if pos and n["name"] in pos:
            x, y = pos[n["name"]]
            # Cytoscape y axis points down; matplotlib y points up.
            el["position"] = {"x": float(x) * 200.0, "y": float(-y) * 120.0}
        elements.append(el)

    # Branches as edges between endpoint nodes.
    branch_nodes = _branch_endpoint_nodes(network)
    for b in network["branches"]:
        eps = branch_nodes.get(b["name"], {})
        if "inlet" in eps and "outlet" in eps:
            elements.append({
                "data": {
                    "id": f"branch::{b['name']}",
                    "source": eps["inlet"],
                    "target": eps["outlet"],
                    "label": _branch_label(b),
                    "category": "branch",
                }
            })

    # Sources as auxiliary nodes + dashed edge into the branch's
    # inlet node.
    for s in network.get("sources", []):
        loc = s.get("location", "")
        parts = loc.split(":")
        if not parts or not parts[0].startswith("BRANCH-"):
            continue
        branch = parts[0][len("BRANCH-"):]
        eps = branch_nodes.get(branch, {})
        target = eps.get("inlet")
        if not target:
            continue
        src_id = f"source::{s['name']}"
        src_el: dict = {
            "data": {
                "id": src_id,
                "label": "\n".join(_source_label_lines(s)),
                "kind": "source",
                "category": "source",
            }
        }
        if pos and src_id in pos:
            x, y = pos[src_id]
            src_el["position"] = {"x": float(x) * 200.0, "y": float(-y) * 120.0}
        elements.append(src_el)
        elements.append({
            "data": {
                "id": f"src-edge::{s['name']}",
                "source": src_id,
                "target": target,
                "category": "source-link",
            }
        })

    return elements


_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>__TITLE__</title>
<style>
  html, body { margin: 0; padding: 0; height: 100%; font-family: sans-serif; }
  #toolbar {
    position: fixed; top: 0; left: 0; right: 0; z-index: 10;
    background: #f4f4f4; border-bottom: 1px solid #ccc;
    padding: 6px 12px; font-size: 13px; display: flex; gap: 12px; align-items: center;
  }
  #toolbar button { font-size: 13px; padding: 4px 10px; cursor: pointer; }
  #toolbar .title { font-weight: bold; flex: 1; }
  #toolbar .hint { color: #666; font-size: 12px; }
  #cy { position: absolute; top: 36px; left: 0; right: 0; bottom: 0; }
</style>
</head>
<body>
<div id="toolbar">
  <span class="title">__TITLE__</span>
  <span class="hint">drag nodes · scroll to zoom · Save layout → drop the JSON next to the PNG and rerun the script</span>
  <button id="btn-fit">Fit</button>
  <button id="btn-relayout">Re-layout</button>
  <button id="btn-save">Save layout</button>
</div>
<div id="cy"></div>
<script>
__CYTOSCAPE_JS__
</script>
<script>
(function () {
  const elements = __ELEMENTS__;
  const nodeColors = {
    pressure: '#cce5ff',
    closed:   '#f0f0f0',
    junction: '#ffeebb',
    source:   '#117733',
  };
  const nodeShapes = {
    pressure: 'round-rectangle',
    closed:   'ellipse',
    junction: 'diamond',
    source:   'triangle',
  };
  const cy = cytoscape({
    container: document.getElementById('cy'),
    elements: elements,
    wheelSensitivity: 0.2,
    style: [
      {
        selector: 'node',
        style: {
          'label': 'data(label)',
          'text-wrap': 'wrap',
          'text-valign': 'bottom',
          'text-margin-y': 6,
          'font-size': 11,
          'background-color': (n) => nodeColors[n.data('kind')] || '#dddddd',
          'shape': (n) => nodeShapes[n.data('kind')] || 'ellipse',
          'border-width': 1.5,
          'border-color': '#444',
          'width': 36,
          'height': 36,
        }
      },
      {
        selector: 'node[kind = "source"]',
        style: {
          'color': '#ffffff',
          'text-outline-color': '#0a4422',
          'text-outline-width': 2,
          'text-valign': 'top',
          'text-margin-y': -6,
        }
      },
      {
        selector: 'edge',
        style: {
          'curve-style': 'bezier',
          'target-arrow-shape': 'triangle',
          'arrow-scale': 1.2,
          'line-color': '#333',
          'target-arrow-color': '#333',
          'width': 2,
          'label': 'data(label)',
          'font-size': 10,
          'text-rotation': 'autorotate',
          'text-background-color': '#ffffff',
          'text-background-opacity': 0.9,
          'text-background-padding': 2,
          'text-background-shape': 'roundrectangle',
        }
      },
      {
        selector: 'edge[category = "source-link"]',
        style: {
          'line-style': 'dashed',
          'line-color': '#117733',
          'target-arrow-color': '#117733',
          'label': '',
        }
      }
    ],
  });

  const hasPreset = elements.some(e => e.position);
  function runLayout() {
    cy.layout({
      name: 'breadthfirst',
      directed: true,
      spacingFactor: 1.4,
      padding: 30,
    }).run();
  }
  if (hasPreset) {
    cy.layout({ name: 'preset', padding: 30 }).run();
  } else {
    runLayout();
  }

  document.getElementById('btn-fit').onclick = () => cy.fit(null, 30);
  document.getElementById('btn-relayout').onclick = runLayout;
  document.getElementById('btn-save').onclick = () => {
    const out = { nodes: {} };
    cy.nodes().forEach(n => {
      const p = n.position();
      out.nodes[n.id()] = { x: p.x, y: p.y };
    });
    const blob = new Blob([JSON.stringify(out, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = '__LAYOUT_FILENAME__';
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
  };
})();
</script>
</body>
</html>
"""


def _emit_html(
    case: dict,
    network: dict,
    out_path: Path,
    title: str,
    *,
    pos: dict[str, tuple[float, float]] | None = None,
) -> Path:
    """Write ``topology.html`` next to ``out_path``.

    When ``pos`` is provided, node positions are baked into the
    Cytoscape elements (the viewer renders them via the 'preset'
    layout). Otherwise the viewer falls back to its default
    breadthfirst layout on first open.
    """
    if not _CYTOSCAPE_JS.exists():
        raise RuntimeError(
            f"vendored cytoscape.min.js missing at {_CYTOSCAPE_JS} — "
            "see scripts/_assets/README.md to refresh"
        )
    cyto_js = _CYTOSCAPE_JS.read_text(encoding="utf-8")
    elements = _build_cy_elements(network, pos=pos)
    html = (
        _HTML_TEMPLATE
        .replace("__TITLE__", title)
        .replace("__LAYOUT_FILENAME__", _layout_filename(out_path))
        .replace("__CYTOSCAPE_JS__", cyto_js)
        .replace("__ELEMENTS__", json.dumps(elements))
    )
    html_path = out_path.with_name(_html_filename(out_path))
    html_path.write_text(html, encoding="utf-8")
    return html_path


# ---------------------------------------------------------------------------
# Top-level
# ---------------------------------------------------------------------------


def render(
    case_json: Path,
    out_path: Path,
    *,
    title: str | None = None,
    emit_html: bool = True,
) -> Path:
    with case_json.open() as fh:
        case = json.load(fh)
    network = case.get("network")
    if not network:
        raise RuntimeError(f"{case_json} has no 'network' section")

    override = _load_layout_override(out_path)
    pos = _layout(network, override=override)
    branch_eps = _node_endpoint_positions(pos, network)

    fig, ax = plt.subplots(figsize=(9, 5))
    x_vals = [x for x, _ in pos.values()]
    y_vals = [y for _, y in pos.values()]
    if x_vals:
        ax.set_xlim(min(x_vals) - 0.6, max(x_vals) + 0.7)
    else:
        ax.set_xlim(-0.5, 2.6)
    if y_vals:
        ax.set_ylim(min(y_vals) - 0.7, max(y_vals) + 0.7)
    ax.set_aspect("equal")
    ax.axis("off")

    for n in network["nodes"]:
        x, y = pos[n["name"]]
        _draw_node(ax, n["name"], x, y, n["kind"], n)

    for b in network["branches"]:
        eps = branch_eps[b["name"]]
        if "inlet" in eps and "outlet" in eps:
            _draw_branch(ax, b["name"], eps["inlet"], eps["outlet"], list(b["pipes"]))

    for s in network.get("sources", []):
        _draw_source(ax, s, branch_eps)

    if title is None:
        title = case.get("name", case_json.stem)
    ax.set_title(f"Topology — {title}", fontsize=11)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, dpi=120, bbox_inches="tight")
    plt.close(fig)

    if emit_html:
        # The HTML viewer uses its own auto-layout on first open
        # (so users see Cytoscape's breadthfirst layout, not the
        # 3-column heuristic). Only bake positions in when the
        # user has explicitly saved a layout.
        _emit_html(case, network, out_path, title,
                   pos=override if override else None)
    return out_path


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("case_json", type=Path,
                   help="CaseSpec JSON (typically basis/base-case.json).")
    p.add_argument("--out", required=True, type=Path,
                   help="Output PNG path.")
    p.add_argument("--title", default=None,
                   help="Override the figure title (default: case name).")
    p.add_argument("--no-html", action="store_true",
                   help="Skip writing the sibling topology.html viewer.")
    args = p.parse_args()
    out = render(args.case_json, args.out,
                 title=args.title, emit_html=not args.no_html)
    print(f"Wrote {out}")
    if not args.no_html:
        print(f"Wrote {out.with_name(_html_filename(out))}")


if __name__ == "__main__":
    main()
