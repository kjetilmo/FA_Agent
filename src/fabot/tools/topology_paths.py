"""Topology path helpers for branch-ordered profile stitching.

The OLGA network schema stores each FLOWPATH as a branch and connects
branch terminals through nodes. Profile output (`.ppl`) is also
branch-local. This module bridges the two: it derives ordered
source-to-pressure-outlet branch paths so callers can stitch per-branch
profiles onto a cumulative distance axis.
"""

from __future__ import annotations

from dataclasses import dataclass

from fabot.olga.network_builder import NetworkSpec


@dataclass(frozen=True)
class PathBranchSpan:
    """One branch span inside a stitched topology path."""

    branch: str
    inlet_node: str
    outlet_node: str
    x0_m: float
    x1_m: float


@dataclass(frozen=True)
class TopologyPath:
    """Ordered branch path from a source/root branch to a pressure node."""

    name: str
    branches: tuple[str, ...]
    source_names: tuple[str, ...]
    inlet_node: str
    outlet_node: str
    spans: tuple[PathBranchSpan, ...]

    @property
    def total_length_m(self) -> float:
        return self.spans[-1].x1_m if self.spans else 0.0


def source_to_pressure_paths(network: NetworkSpec) -> tuple[TopologyPath, ...]:
    """Return source/root-to-pressure branch paths through ``network``.

    Start branches are the branches carrying positive producer-like
    sources. If the network has no such sources, start branches fall back
    to graph roots: branches whose inlet node has no upstream branch
    outlet connected to it. A split produces one path per reachable
    pressure outlet; multiple sources on the same start branch are kept
    as path metadata rather than duplicating identical traces.
    """
    if not network.branches:
        return ()

    branch_order = [b.name for b in network.branches]
    branch_lookup = {b.name.lower(): b for b in network.branches}
    endpoints = branch_endpoint_nodes(network)
    downstream = _downstream_branch_map(network)
    incoming_by_node = _incoming_branch_outlets(network)
    node_kind = {n.name.lower(): n.kind for n in network.nodes}
    source_names = _positive_source_names_by_branch(network)

    start_keys = [name.lower() for name in branch_order if name.lower() in source_names]
    if not start_keys:
        for name in branch_order:
            key = name.lower()
            inlet_node = endpoints.get(key, {}).get("inlet")
            if inlet_node is None or not incoming_by_node.get(inlet_node.lower()):
                start_keys.append(key)

    seen: set[tuple[tuple[str, ...], str]] = set()
    out: list[TopologyPath] = []
    for start_key in start_keys:
        for seq_keys, outlet_node in _walk_to_pressure(
            start_key,
            downstream,
            endpoints,
            node_kind,
        ):
            key = (seq_keys, outlet_node.lower())
            if key in seen:
                continue
            seen.add(key)
            seq_names = tuple(branch_lookup[k].name for k in seq_keys)
            sources = tuple(source_names.get(start_key, ()))
            out.append(
                TopologyPath(
                    name=_path_name(seq_names, sources, outlet_node),
                    branches=seq_names,
                    source_names=sources,
                    inlet_node=endpoints[seq_keys[0]]["inlet"],
                    outlet_node=outlet_node,
                    spans=_spans_for(seq_names, network, endpoints),
                )
            )
    return tuple(out)


def branch_endpoint_nodes(network: NetworkSpec) -> dict[str, dict[str, str]]:
    """Return ``{branch_lower: {"inlet": node, "outlet": node}}``."""
    out: dict[str, dict[str, str]] = {b.name.lower(): {} for b in network.branches}
    for conn in network.connections:
        for ep in conn.endpoints:
            out.setdefault(ep.branch.lower(), {})[ep.terminal] = conn.node
    return out


def topology_paths_catalog(paths: tuple[TopologyPath, ...]) -> list[dict]:
    """JSON-serialisable view of topology paths for dashboard catalogs."""
    payload: list[dict] = []
    for i, path in enumerate(paths):
        payload.append(
            {
                "index": i,
                "name": path.name,
                "branches": list(path.branches),
                "source_names": list(path.source_names),
                "inlet_node": path.inlet_node,
                "outlet_node": path.outlet_node,
                "total_length_m": path.total_length_m,
                "spans": [
                    {
                        "branch": span.branch,
                        "inlet_node": span.inlet_node,
                        "outlet_node": span.outlet_node,
                        "x0_m": span.x0_m,
                        "x1_m": span.x1_m,
                    }
                    for span in path.spans
                ],
            }
        )
    return payload


def _positive_source_names_by_branch(network: NetworkSpec) -> dict[str, tuple[str, ...]]:
    grouped: dict[str, list[str]] = {}
    for src in network.sources:
        kind = getattr(src, "kind", "")
        if kind == "massflow" and getattr(src, "mass_flow_kg_s", 0.0) <= 0.0:
            continue
        try:
            resolved = network.resolve_location(src.location)
        except ValueError:
            continue
        grouped.setdefault(resolved.branch.lower(), []).append(src.name)
    return {branch: tuple(names) for branch, names in grouped.items()}


def _incoming_branch_outlets(network: NetworkSpec) -> dict[str, list[str]]:
    incoming: dict[str, list[str]] = {n.name.lower(): [] for n in network.nodes}
    for conn in network.connections:
        bucket = incoming.setdefault(conn.node.lower(), [])
        for ep in conn.endpoints:
            if ep.terminal == "outlet":
                bucket.append(ep.branch.lower())
    return incoming


def _downstream_branch_map(network: NetworkSpec) -> dict[str, tuple[str, ...]]:
    node_in: dict[str, list[str]] = {}
    node_out: dict[str, list[str]] = {}
    for conn in network.connections:
        node_in.setdefault(conn.node.lower(), [])
        node_out.setdefault(conn.node.lower(), [])
        for ep in conn.endpoints:
            if ep.terminal == "outlet":
                node_in[conn.node.lower()].append(ep.branch.lower())
            else:
                node_out[conn.node.lower()].append(ep.branch.lower())

    out: dict[str, list[str]] = {b.name.lower(): [] for b in network.branches}
    for node_key, incoming in node_in.items():
        for src in incoming:
            out.setdefault(src, []).extend(node_out.get(node_key, []))
    return {branch: tuple(children) for branch, children in out.items()}


def _walk_to_pressure(
    start: str,
    downstream: dict[str, tuple[str, ...]],
    endpoints: dict[str, dict[str, str]],
    node_kind: dict[str, str],
) -> list[tuple[tuple[str, ...], str]]:
    results: list[tuple[tuple[str, ...], str]] = []
    stack: list[tuple[str, tuple[str, ...]]] = [(start, (start,))]
    while stack:
        branch, seq = stack.pop()
        outlet_node = endpoints.get(branch, {}).get("outlet")
        if outlet_node and node_kind.get(outlet_node.lower()) == "pressure":
            results.append((seq, outlet_node))
        for child in reversed(downstream.get(branch, ())):
            if child in seq:
                continue
            stack.append((child, seq + (child,)))
    return results


def _spans_for(
    branch_names: tuple[str, ...],
    network: NetworkSpec,
    endpoints: dict[str, dict[str, str]],
) -> tuple[PathBranchSpan, ...]:
    spans: list[PathBranchSpan] = []
    offset = 0.0
    for name in branch_names:
        branch = network.branch(name)
        eps = endpoints[name.lower()]
        x1 = offset + float(branch.total_length_m)
        spans.append(
            PathBranchSpan(
                branch=branch.name,
                inlet_node=eps.get("inlet", ""),
                outlet_node=eps.get("outlet", ""),
                x0_m=offset,
                x1_m=x1,
            )
        )
        offset = x1
    return tuple(spans)


def _path_name(
    branch_names: tuple[str, ...],
    source_names: tuple[str, ...],
    outlet_node: str,
) -> str:
    if source_names:
        start = "+".join(source_names)
    else:
        start = branch_names[0] if branch_names else "path"
    return f"{start} -> {outlet_node}"


__all__ = [
    "PathBranchSpan",
    "TopologyPath",
    "branch_endpoint_nodes",
    "source_to_pressure_paths",
    "topology_paths_catalog",
]