"""Multi-branch network schema for FA Bot v2.

Replaces the v1 flat ``pipes`` + ``boundary`` shape with a graph-based
:class:`NetworkSpec` describing branches (FLOWPATHs), nodes (closed /
pressure / junction), connections (which branch terminals attach to
which node), and sources (mass-flow, pressure-driven, or inflow-relation
— positive or signed-negative for in-line withdrawal).

Topology supported:

* Multiple branches with multiple inlets;
* Junction nodes that commingle ≥ 2 branch terminals;
* Multiple PRESSURE outlet nodes;
* In-line sources / sinks anywhere on a branch (negative MASSFLOW = sink);
* Reservoir-pressure (linear IPR) and tabulated IPR sources.

Cycles in the directed branch-and-junction graph are rejected.

Location grammar
----------------

``BRANCH-<name>:PIPE-<n>[:section]`` — branch-prefixed, fully qualified.
Pipe indices are **per-branch**, so PIPE-1 inside one branch is unrelated
to PIPE-1 in another. ``<name>`` is matched case-insensitively against
``BranchSpec.name``.

Distance forms (resolve to the section containing that chainage):

* ``BRANCH-<name>@<distance>(m|km)``           — distance from branch inlet
* ``BRANCH-<name>:PIPE-<n>@<distance>(m|km)``  — distance from pipe inlet

When the pipe carries a ``Discretisation`` (or a non-default
``section_length_m``), the resolver snaps to the actual segment grid
emitted by ``_pipe_line``. Anchor distances merged into the
discretisation's ``pin_distances_m`` therefore land on segment
boundaries by construction.

Shorthand ``"inlet"`` / ``"outlet"`` is permitted **only** when the
network has exactly one branch — they resolve to that branch's first and
last sections respectively. Any multi-branch network must use the fully
qualified form, otherwise location resolution raises with a message
pointing the caller at the prefixed grammar.
"""

from __future__ import annotations

import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


# ---------------------------------------------------------------------------
# Branch
# ---------------------------------------------------------------------------


_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*$")


def _check_name(value: str, kind: str) -> str:
    if not _NAME_RE.match(value):
        raise ValueError(
            f"{kind} name {value!r} must start with a letter and contain only "
            "letters, digits, '_' or '-'."
        )
    return value


class BranchSpec(BaseModel):
    """One FLOWPATH-equivalent: an ordered tuple of pipes."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    # Avoid a hard import cycle (fabot.olga.case_runner imports network_spec) by typing
    # as bare ``tuple`` and coercing element-by-element via the before-mode
    # validator below. Each element ends up as a fabot.olga.case_runner.PipeSpec.
    pipes: tuple = Field(min_length=1)

    @field_validator("pipes", mode="before")
    @classmethod
    def _coerce_pipes(cls, value):
        from fabot.olga.case_runner import PipeSpec  # local import to break cycle

        if value is None:
            return value
        out = []
        for item in value:
            if isinstance(item, PipeSpec):
                out.append(item)
            elif isinstance(item, dict):
                out.append(PipeSpec.model_validate(item))
            else:
                # Let the after-mode validator surface a clean error.
                out.append(item)
        return tuple(out)

    @model_validator(mode="after")
    def _validate(self) -> BranchSpec:
        from fabot.olga.case_runner import PipeSpec  # local import to break cycle

        _check_name(self.name, "branch")
        for i, p in enumerate(self.pipes):
            if not isinstance(p, PipeSpec):
                raise ValueError(
                    f"branch {self.name!r}: pipes[{i}] must be a PipeSpec, "
                    f"got {type(p).__name__}."
                )
        return self

    @property
    def total_length_m(self) -> float:
        return sum(p.length_m for p in self.pipes)

    def n_sections(self, pipe_index_1based: int) -> int:
        """Mirror the genkey NSEGMENT rule.

        Defers to :func:`fabot.olga.case_runner.nsegment_for`, which honours any
        ``PipeSpec.discretisation`` override and otherwise falls back to
        ``max(1, round(L/s))`` with the 100 m default.
        """
        if not (1 <= pipe_index_1based <= len(self.pipes)):
            raise IndexError(
                f"pipe index {pipe_index_1based} out of range 1..{len(self.pipes)}"
            )
        from fabot.olga.case_runner import nsegment_for  # local import to break cycle

        return nsegment_for(self.pipes[pipe_index_1based - 1])


# ---------------------------------------------------------------------------
# Nodes
# ---------------------------------------------------------------------------


class NodeSpec(BaseModel):
    """A network node — pressure boundary, closed dead-end, or junction.

    * ``pressure`` — outlet boundary holding the back-pressure. Requires
      ``pressure_pa`` (and optionally ``temperature_C``,
      ``gas_mass_fraction``, ``water_fraction`` for the back-flow boundary
      composition that OLGA needs even when no back-flow occurs).
    * ``closed`` — sealed end. Nothing flows through. Used for an isolated
      branch inlet that is fed only by an in-line SOURCE further down.
    * ``junction`` — pure mixer / splitter. No boundary condition; OLGA
      enforces mass and momentum balance across the connected branch
      terminals.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    kind: Literal["pressure", "closed", "junction"]
    pressure_pa: float | None = Field(default=None, gt=0.0)
    temperature_C: float | None = None
    gas_mass_fraction: float = Field(default=1.0, ge=0.0, le=1.0)
    water_fraction: float = Field(default=0.0, ge=0.0, le=1.0)

    @model_validator(mode="after")
    def _validate(self) -> NodeSpec:
        _check_name(self.name, "node")
        if self.kind == "pressure":
            if self.pressure_pa is None:
                raise ValueError(
                    f"node {self.name!r}: kind='pressure' requires pressure_pa."
                )
            if self.temperature_C is None:
                raise ValueError(
                    f"node {self.name!r}: kind='pressure' requires temperature_C "
                    "(used as the back-flow composition; pick the local fluid "
                    "temperature)."
                )
        else:
            # closed / junction must not carry pressure-node-only fields.
            if self.pressure_pa is not None:
                raise ValueError(
                    f"node {self.name!r}: pressure_pa is only valid when "
                    "kind='pressure'."
                )
        return self


# ---------------------------------------------------------------------------
# Connections
# ---------------------------------------------------------------------------


class EndpointRef(BaseModel):
    """One terminal of one branch, for use in a :class:`ConnectionSpec`."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    branch: str = Field(min_length=1)
    terminal: Literal["inlet", "outlet"]


class ConnectionSpec(BaseModel):
    """A node and the branch terminals attached to it.

    OLGA models commingling and splitting via a single NODE that gathers
    multiple FLOWPATH terminals; each entry in :attr:`endpoints` becomes
    one ``CONNECTION TERMINALS = (FP_<branch> <terminal>, NODE_<node>
    FLOWTERM_<k>)`` line in the genkey, with ``<k>`` numbered sequentially
    per node.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    node: str = Field(min_length=1)
    endpoints: tuple[EndpointRef, ...] = Field(min_length=1)


# ---------------------------------------------------------------------------
# Sources — discriminated union on ``kind``
# ---------------------------------------------------------------------------


class _SourceBase(BaseModel):
    """Common fields shared by every source kind.

    Note: there is **no** per-source transient ``schedule`` field. All
    transient overrides go on :class:`fabot.olga.case_runner.TransientSpec.schedule`,
    which is the single user-facing path the OLGA emitter reads. An
    earlier ``SourceStep`` / ``schedule`` field on this class was dead
    code (parsed but never read by the OLGA path) and was removed in
    Phase 13 to prevent the schedule from being silently dropped.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    location: str = Field(
        min_length=1,
        description='Branch-prefixed location, e.g. "BRANCH-A:PIPE-3:section-5".',
    )
    temperature_C: float
    gas_mass_fraction: float = Field(default=0.5, ge=0.0, le=1.0)
    feed_label: str | None = Field(
        default=None,
        min_length=1,
        description=(
            "Optional override of which BLACKOILFEED this source injects. "
            "``None`` ⇒ the case's primary fluid label. When set, must "
            "match either the primary fluid or one of "
            "``CaseSpec.extra_fluids`` (use this to inject gas-lift "
            "gas, MEG, or any secondary feed). Ignored in .tab mode."
        ),
    )

    @model_validator(mode="after")
    def _validate_common(self) -> _SourceBase:
        _check_name(self.name, "source")
        return self


class MassFlowSourceSpec(_SourceBase):
    """SOURCE TYPE=MASSFLOW (default).

    ``mass_flow_kg_s`` is signed: positive = inflow, negative = withdrawal
    (i.e. an in-line sink, modelled in OLGA as a SOURCE with negative
    mass flow).
    """

    kind: Literal["massflow"] = "massflow"
    mass_flow_kg_s: float  # signed; no >= 0 constraint


class PressureDrivenSourceSpec(_SourceBase):
    """SOURCE TYPE=PRESSUREDRIVEN — linear IPR.

    OLGA computes the mass flow from a linear inflow relation:

        ``q = max(0, productivity_index * (reservoir_pressure - p_local))``

    ``productivity_index_kg_s_per_pa`` is the slope; ``reservoir_pressure_pa``
    is the static reservoir pressure.

    .. note::
        Exact OLGA keyword names verified by the Phase-3 spike. Until the
        spike runs, treat as placeholder — the *schema* is stable, the
        emitter mapping may shift.
    """

    kind: Literal["pressuredriven"] = "pressuredriven"
    reservoir_pressure_pa: float = Field(gt=0.0)
    productivity_index_kg_s_per_pa: float = Field(gt=0.0)


class InflowRelationSourceSpec(_SourceBase):
    """SOURCE TYPE=INFLOWRELATION — tabulated (P, q) IPR.

    OLGA interpolates the local pressure into the table to determine the
    inflow rate. Pressures must be strictly increasing; mass flows are
    typically monotone-decreasing in pressure (the production curve).

    .. note::
        Exact OLGA keyword names verified by the Phase-3 spike.
    """

    kind: Literal["inflowrelation"] = "inflowrelation"
    pressure_pa_table: tuple[float, ...] = Field(min_length=2)
    mass_flow_kg_s_table: tuple[float, ...] = Field(min_length=2)

    @model_validator(mode="after")
    def _validate_table(self) -> InflowRelationSourceSpec:
        if len(self.pressure_pa_table) != len(self.mass_flow_kg_s_table):
            raise ValueError(
                f"source {self.name!r}: pressure and mass-flow tables must "
                f"have the same length ({len(self.pressure_pa_table)} vs "
                f"{len(self.mass_flow_kg_s_table)})."
            )
        last = -float("inf")
        for i, p in enumerate(self.pressure_pa_table):
            if p <= 0:
                raise ValueError(
                    f"source {self.name!r}: pressure_pa_table[{i}] must be > 0."
                )
            if p <= last:
                raise ValueError(
                    f"source {self.name!r}: pressure_pa_table must be "
                    f"strictly increasing (row {i}: {p} <= {last})."
                )
            last = p
        return self


SourceSpec = Annotated[
    MassFlowSourceSpec | PressureDrivenSourceSpec | InflowRelationSourceSpec,
    Field(discriminator="kind"),
]


# ---------------------------------------------------------------------------
# Location parsing
# ---------------------------------------------------------------------------


_LOC_BRANCH_RE = re.compile(
    r"^BRANCH-(?P<branch>[A-Za-z][A-Za-z0-9_-]*)(?:@(?P<dist>[0-9]*\.?[0-9]+)(?P<unit>m|km))?$",
    re.IGNORECASE,
)
_LOC_PIPE_RE = re.compile(
    r"^PIPE-(?P<n>\d+)(?:@(?P<dist>[0-9]*\.?[0-9]+)(?P<unit>m|km))?$",
    re.IGNORECASE,
)


def _to_metres(distance: float, unit: str) -> float:
    u = unit.lower()
    if u == "m":
        return float(distance)
    if u == "km":
        return float(distance) * 1000.0
    raise ValueError(f"unknown distance unit {unit!r} (use 'm' or 'km').")


class ResolvedLocation(BaseModel):
    """Result of resolving a location string against a :class:`NetworkSpec`."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    branch: str
    pipe_label: str  # "PIPE-N" within the branch
    pipe_index: int  # 1-based
    section: int  # 1-based


def parse_location(
    loc: str,
) -> tuple[str | None, int | None, int | None, float | None, str | None]:
    """Parse a location string.

    Returns ``(branch, pipe_index, section, distance_m, scope)`` where
    ``scope`` is ``"branch"`` or ``"pipe"`` for distance forms (telling
    the resolver whether the distance is from the branch inlet or from
    the pipe inlet) and ``None`` otherwise.

    Forms accepted:

    * ``BRANCH-<name>``                       — section unset
    * ``BRANCH-<name>:PIPE-<n>[:section]``    — explicit
    * ``BRANCH-<name>@<distance>(m|km)``      — distance from branch inlet
    * ``BRANCH-<name>:PIPE-<n>@<distance>(m|km)`` — distance from pipe inlet
    * ``inlet`` / ``outlet``                  — single-branch shorthand

    Returns ``(None, None, None, None, None)`` for the bare shorthands
    (the caller resolves those against the network's single branch).
    """
    if not loc or not loc.strip():
        raise ValueError("empty location string.")
    s = loc.strip()
    lower = s.lower()
    if lower == "inlet" or lower == "outlet":
        return (lower, None, None, None, None)
    parts = [p for p in s.split(":") if p]
    if not parts:
        raise ValueError(f"invalid location {loc!r}.")
    branch_name: str | None = None
    pipe_idx: int | None = None
    section: int | None = None
    distance_m: float | None = None
    scope: str | None = None

    head = parts[0]
    m_branch = _LOC_BRANCH_RE.match(head)
    if m_branch:
        branch_name = m_branch.group("branch")
        if m_branch.group("dist") is not None:
            distance_m = _to_metres(
                float(m_branch.group("dist")), m_branch.group("unit")
            )
            scope = "branch"
        parts = parts[1:]
    if not parts:
        return (branch_name, None, None, distance_m, scope)

    if scope == "branch":
        raise ValueError(
            f"invalid location {loc!r}: cannot combine BRANCH-…@<distance> "
            "with a PIPE-… suffix; use either branch-distance or "
            "pipe-distance form."
        )

    head = parts[0]
    m_pipe = _LOC_PIPE_RE.match(head)
    if not m_pipe:
        raise ValueError(
            f"invalid location {loc!r}: expected 'PIPE-N' segment, got {head!r}. "
            "Grammar: 'BRANCH-<name>[:PIPE-<n>[:section]]', "
            "'BRANCH-<name>@<distance>(m|km)', "
            "'BRANCH-<name>:PIPE-<n>@<distance>(m|km)', or "
            "'inlet' / 'outlet' on a single-branch network."
        )
    pipe_idx = int(m_pipe.group("n"))
    if m_pipe.group("dist") is not None:
        distance_m = _to_metres(
            float(m_pipe.group("dist")), m_pipe.group("unit")
        )
        scope = "pipe"
    parts = parts[1:]
    if parts:
        if distance_m is not None:
            raise ValueError(
                f"invalid location {loc!r}: cannot combine PIPE-…@<distance> "
                "with an explicit :section."
            )
        sec = parts[0]
        sec_lower = sec.lower()
        if sec_lower.startswith("section-"):
            sec = sec[len("section-"):]
        try:
            section = int(sec)
        except ValueError as exc:
            raise ValueError(
                f"invalid location {loc!r}: section must be an integer, "
                f"got {sec!r}."
            ) from exc
    return (branch_name, pipe_idx, section, distance_m, scope)


# ---------------------------------------------------------------------------
# NetworkSpec
# ---------------------------------------------------------------------------


class NetworkSpec(BaseModel):
    """Complete description of a multi-branch OLGA network topology."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    branches: tuple[BranchSpec, ...] = Field(min_length=1)
    nodes: tuple[NodeSpec, ...] = Field(min_length=1)
    connections: tuple[ConnectionSpec, ...] = Field(min_length=1)
    sources: tuple[SourceSpec, ...] = Field(default=())

    # ---- helpers (post-validation) ---------------------------------

    def branch(self, name: str) -> BranchSpec:
        for b in self.branches:
            if b.name.lower() == name.lower():
                return b
        raise KeyError(f"no branch named {name!r}")

    def node(self, name: str) -> NodeSpec:
        for n in self.nodes:
            if n.name.lower() == name.lower():
                return n
        raise KeyError(f"no node named {name!r}")

    @property
    def total_length_m(self) -> float:
        return sum(b.total_length_m for b in self.branches)

    def to_domain(self):
        """Translate this spec into a :class:`fabot.domain.MultiBranchNetwork`.

        The domain layer is what the OLGA emitter (Phase 12.3) consumes.
        Spec-side validators have already enforced topology / cycle / name
        rules, so this is a pure mapping. Pipe segments inherit the
        spec-supplied PipeSpec fields unchanged; segment names are
        synthesised as ``"<branch>-PIPE-<i>"`` so the legacy
        unique-name invariant on PipeSegment holds across the whole
        network.
        """
        from fabot.domain import (
            Branch as _Branch,
            Connection as _Connection,
            EndpointRef as _EndpointRef,
            MultiBranchNetwork as _MBNet,
            Node as _Node,
            PipeSegment as _PipeSegment,
            ResolvedSourceLocation as _ResLoc,
            SourceKind as _SourceKind,
            SourceState as _SourceState,
        )

        branches = tuple(
            _Branch(
                name=b.name,
                pipes=tuple(
                    _PipeSegment(
                        name=f"{b.name}-PIPE-{i + 1}",
                        length_m=p.length_m,
                        inner_diameter_m=p.inner_diameter_m,
                        wall_thickness_m=p.wall_thickness_m,
                        roughness_m=p.roughness_m,
                        inclination_deg=p.inclination_deg,
                        u_value_W_m2K=p.u_value_W_m2K,
                        ambient_temperature_C=p.ambient_temperature_C,
                        section_length_m=p.section_length_m,
                        discretisation=p.discretisation,
                    )
                    for i, p in enumerate(b.pipes)
                ),
            )
            for b in self.branches
        )

        nodes = tuple(
            _Node(
                name=n.name,
                kind=n.kind,
                pressure_pa=n.pressure_pa,
                temperature_C=n.temperature_C,
                gas_mass_fraction=(
                    n.gas_mass_fraction if n.kind == "pressure" else None
                ),
            )
            for n in self.nodes
        )

        connections = tuple(
            _Connection(
                node=c.node,
                endpoints=tuple(
                    _EndpointRef(branch=ep.branch, terminal=ep.terminal)
                    for ep in c.endpoints
                ),
            )
            for c in self.connections
        )

        sources_out: list = []
        for src in self.sources:
            resolved = self.resolve_location(src.location)
            loc = _ResLoc(
                branch_name=resolved.branch,
                pipe_index=resolved.pipe_index,
                section=resolved.section,
            )
            if isinstance(src, MassFlowSourceSpec):
                sources_out.append(
                    _SourceState(
                        name=src.name,
                        kind=_SourceKind.MASSFLOW,
                        location=loc,
                        temperature_C=src.temperature_C,
                        gas_mass_fraction=src.gas_mass_fraction,
                        mass_flow_kg_s=src.mass_flow_kg_s,
                        feed_label=src.feed_label,
                    )
                )
            elif isinstance(src, PressureDrivenSourceSpec):
                sources_out.append(
                    _SourceState(
                        name=src.name,
                        kind=_SourceKind.PRESSUREDRIVEN,
                        location=loc,
                        temperature_C=src.temperature_C,
                        gas_mass_fraction=src.gas_mass_fraction,
                        reservoir_pressure_pa=src.reservoir_pressure_pa,
                        productivity_index_kg_s_per_pa=(
                            src.productivity_index_kg_s_per_pa
                        ),
                        feed_label=src.feed_label,
                    )
                )
            elif isinstance(src, InflowRelationSourceSpec):
                sources_out.append(
                    _SourceState(
                        name=src.name,
                        kind=_SourceKind.INFLOWRELATION,
                        location=loc,
                        temperature_C=src.temperature_C,
                        gas_mass_fraction=src.gas_mass_fraction,
                        pressure_pa_table=tuple(src.pressure_pa_table),
                        mass_flow_kg_s_table=tuple(src.mass_flow_kg_s_table),
                        feed_label=src.feed_label,
                    )
                )
            else:  # pragma: no cover — discriminator guarantees coverage
                raise TypeError(f"unknown source kind: {type(src).__name__}")

        # Use the first branch name as the network name; emitter doesn't
        # depend on this and there's no spec-level network name today.
        return _MBNet(
            name=self.branches[0].name,
            branches=branches,
            nodes=nodes,
            connections=connections,
            sources=tuple(sources_out),
        )

    def resolve_location(self, loc: str) -> ResolvedLocation:
        """Resolve a location string against this network."""
        branch_name, pipe_idx, section, distance_m, scope = parse_location(loc)
        if branch_name in (None, "inlet", "outlet"):
            if len(self.branches) != 1:
                raise ValueError(
                    f"location {loc!r}: bare 'inlet'/'outlet' shorthand is "
                    "only valid on single-branch networks. Use "
                    "'BRANCH-<name>:PIPE-<n>[:section]' instead."
                )
            br = self.branches[0]
            if branch_name == "inlet":
                return ResolvedLocation(
                    branch=br.name, pipe_label="PIPE-1",
                    pipe_index=1, section=1,
                )
            if branch_name == "outlet":
                idx = len(br.pipes)
                return ResolvedLocation(
                    branch=br.name, pipe_label=f"PIPE-{idx}",
                    pipe_index=idx, section=br.n_sections(idx),
                )
            # branch_name is None — caller said e.g. "PIPE-3:5" without the
            # BRANCH- prefix on a single-branch network. Allow it.
            br_name = br.name
        else:
            br_name = branch_name
        try:
            br = self.branch(br_name)
        except KeyError as exc:
            raise ValueError(
                f"location {loc!r}: branch {br_name!r} not in network "
                f"({[b.name for b in self.branches]})."
            ) from exc

        # Distance form: resolve to (pipe_idx, section) by walking the branch.
        if distance_m is not None:
            from fabot.olga.case_runner import lsegment_for, nsegment_for
            from fabot.tools.segmentation_builder import (
                section_index_for_distance,
                boundaries_from_lsegment,
            )

            if scope == "branch":
                # Walk pipes summing length until distance falls inside.
                cum = 0.0
                target_pipe = None
                local_d = 0.0
                for i, p in enumerate(br.pipes, start=1):
                    if cum + p.length_m + 1e-9 >= distance_m:
                        target_pipe = i
                        local_d = distance_m - cum
                        break
                    cum += p.length_m
                if target_pipe is None:
                    raise ValueError(
                        f"location {loc!r}: distance {distance_m} m exceeds "
                        f"branch length {br.total_length_m} m."
                    )
                pipe_idx = target_pipe
                p = br.pipes[pipe_idx - 1]
            else:  # scope == "pipe"
                if pipe_idx is None or not (1 <= pipe_idx <= len(br.pipes)):
                    raise ValueError(
                        f"location {loc!r}: PIPE-{pipe_idx} out of range "
                        f"on branch {br.name!r}."
                    )
                p = br.pipes[pipe_idx - 1]
                if not (-1e-6 <= distance_m <= p.length_m + 1e-6):
                    raise ValueError(
                        f"location {loc!r}: distance {distance_m} m outside "
                        f"PIPE-{pipe_idx} length {p.length_m} m."
                    )
                local_d = distance_m

            # Build the lsegment list (explicit or implicit uniform) and
            # snap to the nearest section.
            lsegs = lsegment_for(p)
            if lsegs is None:
                n = nsegment_for(p)
                lsegs = (p.length_m / n,) * n
            sec = section_index_for_distance(lsegs, local_d)
            return ResolvedLocation(
                branch=br.name, pipe_label=f"PIPE-{pipe_idx}",
                pipe_index=pipe_idx, section=sec,
            )

        if pipe_idx is None:
            raise ValueError(
                f"location {loc!r}: missing PIPE-<n> segment after the branch."
            )
        if not (1 <= pipe_idx <= len(br.pipes)):
            raise ValueError(
                f"location {loc!r}: PIPE-{pipe_idx} out of range 1..{len(br.pipes)} "
                f"on branch {br.name!r}."
            )
        nseg = br.n_sections(pipe_idx)
        sec = section if section is not None else 1
        if not (1 <= sec <= nseg):
            raise ValueError(
                f"location {loc!r}: section {sec} out of range 1..{nseg} "
                f"on PIPE-{pipe_idx} of branch {br.name!r}."
            )
        return ResolvedLocation(
            branch=br.name, pipe_label=f"PIPE-{pipe_idx}",
            pipe_index=pipe_idx, section=sec,
        )

    # ---- validators ------------------------------------------------

    @model_validator(mode="after")
    def _validate(self) -> NetworkSpec:
        # 1. Unique branch / node / source names (case-insensitive).
        _require_unique([b.name for b in self.branches], "branch")
        _require_unique([n.name for n in self.nodes], "node")
        _require_unique([s.name for s in self.sources], "source")

        branch_lookup = {b.name.lower(): b for b in self.branches}
        node_lookup = {n.name.lower(): n for n in self.nodes}

        # 2. Every endpoint references a known branch + valid terminal,
        #    and every (branch, terminal) appears in exactly one connection.
        seen_terminals: dict[tuple[str, str], str] = {}
        for c in self.connections:
            if c.node.lower() not in node_lookup:
                raise ValueError(
                    f"connection references unknown node {c.node!r} "
                    f"({list(node_lookup)})."
                )
            for ep in c.endpoints:
                if ep.branch.lower() not in branch_lookup:
                    raise ValueError(
                        f"connection on node {c.node!r}: endpoint references "
                        f"unknown branch {ep.branch!r}."
                    )
                key = (ep.branch.lower(), ep.terminal)
                if key in seen_terminals:
                    raise ValueError(
                        f"branch {ep.branch!r} terminal {ep.terminal!r} is "
                        f"connected twice (nodes {seen_terminals[key]!r} "
                        f"and {c.node!r}); each terminal may attach to "
                        "exactly one node."
                    )
                seen_terminals[key] = c.node

        # 3. Every (branch, terminal) must be connected.
        for b in self.branches:
            for term in ("inlet", "outlet"):
                if (b.name.lower(), term) not in seen_terminals:
                    raise ValueError(
                        f"branch {b.name!r} terminal {term!r} is not "
                        "attached to any node — every branch terminal must "
                        "be connected."
                    )

        # 4. At least one PRESSURE node — OLGA otherwise has no
        #    pressure boundary and the steady solver will fail.
        if not any(n.kind == "pressure" for n in self.nodes):
            raise ValueError(
                "network has no PRESSURE node; at least one outlet must be "
                "a pressure boundary."
            )

        # 5. DAG check on the directed graph (branch outlets feed into
        #    junctions, which fan back out to branch inlets). A cycle of
        #    branches via junction commingling is illegal in v2.
        _check_no_cycles(self.branches, self.connections)

        # 6. Every source location resolves into a known branch + pipe + section.
        for src in self.sources:
            try:
                self.resolve_location(src.location)
            except ValueError as exc:
                raise ValueError(
                    f"source {src.name!r}: {exc}"
                ) from exc

        return self


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _require_unique(names: list[str], kind: str) -> None:
    seen: set[str] = set()
    dups: list[str] = []
    for n in names:
        key = n.lower()
        if key in seen:
            dups.append(n)
        seen.add(key)
    if dups:
        raise ValueError(
            f"{kind} names must be unique (case-insensitive). Duplicates: {dups}"
        )


def _check_no_cycles(
    branches: tuple[BranchSpec, ...],
    connections: tuple[ConnectionSpec, ...],
) -> None:
    """Reject cycles in the branch / junction graph.

    Build a directed graph where each branch is a node, with an edge
    ``b1 -> b2`` whenever ``b1.outlet`` and ``b2.inlet`` connect to the
    same junction node. (Pressure / closed nodes are sinks / sources and
    cannot create cycles by themselves.) Then run iterative DFS.
    """
    # Map node -> (incoming branch outlets, outgoing branch inlets)
    node_in: dict[str, list[str]] = {}
    node_out: dict[str, list[str]] = {}
    for c in connections:
        node_in.setdefault(c.node.lower(), [])
        node_out.setdefault(c.node.lower(), [])
        for ep in c.endpoints:
            if ep.terminal == "outlet":
                node_in[c.node.lower()].append(ep.branch.lower())
            else:
                node_out[c.node.lower()].append(ep.branch.lower())

    # adjacency: branch -> list[branch]
    adj: dict[str, list[str]] = {b.name.lower(): [] for b in branches}
    for node_key in node_in:
        for src in node_in[node_key]:
            for dst in node_out.get(node_key, []):
                adj[src].append(dst)

    WHITE, GRAY, BLACK = 0, 1, 2
    color: dict[str, int] = {n: WHITE for n in adj}
    for start in list(adj):
        if color[start] != WHITE:
            continue
        stack: list[tuple[str, int]] = [(start, 0)]
        path: list[str] = []
        while stack:
            node, idx = stack[-1]
            if idx == 0:
                if color[node] == GRAY:
                    cycle = path[path.index(node):] + [node]
                    raise ValueError(
                        "network contains a cycle through branches: "
                        + " -> ".join(cycle)
                    )
                color[node] = GRAY
                path.append(node)
            if idx < len(adj[node]):
                stack[-1] = (node, idx + 1)
                nxt = adj[node][idx]
                if color[nxt] == GRAY:
                    cycle = path[path.index(nxt):] + [nxt]
                    raise ValueError(
                        "network contains a cycle through branches: "
                        + " -> ".join(cycle)
                    )
                if color[nxt] == WHITE:
                    stack.append((nxt, 0))
            else:
                color[node] = BLACK
                stack.pop()
                if path and path[-1] == node:
                    path.pop()


__all__ = [
    "BranchSpec",
    "ConnectionSpec",
    "EndpointRef",
    "InflowRelationSourceSpec",
    "MassFlowSourceSpec",
    "NetworkSpec",
    "NodeSpec",
    "PressureDrivenSourceSpec",
    "ResolvedLocation",
    "SourceSpec",
    "parse_location",
]
