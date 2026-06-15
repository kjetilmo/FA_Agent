"""Pipe network: an ordered sequence of segments (single-branch) and
the multi-branch graph types (Phase 12.2)."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from fabot.domain.pipe import PipeSegment
from fabot.domain.source import SourceState


class Network(BaseModel):
    """Ordered sequence of pipe segments forming a single flowline.

    The single-branch carrier consumed by the OLGA adapter today.
    Phase 12.3 will move the emitter onto :class:`MultiBranchNetwork`
    and this class will become a thin wrapper / be retired.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    segments: tuple[PipeSegment, ...] = Field(min_length=1)

    @field_validator("segments", mode="before")
    @classmethod
    def _to_tuple(cls, value: Sequence[PipeSegment]) -> tuple[PipeSegment, ...]:
        return tuple(value)

    @field_validator("segments")
    @classmethod
    def _unique_names(cls, value: tuple[PipeSegment, ...]) -> tuple[PipeSegment, ...]:
        names = [s.name for s in value]
        if len(set(names)) != len(names):
            duplicates = sorted({n for n in names if names.count(n) > 1})
            raise ValueError(f"Segment names must be unique. Duplicates: {duplicates}")
        return value

    def __iter__(self) -> Iterator[PipeSegment]:  # type: ignore[override]
        return iter(self.segments)

    def __len__(self) -> int:
        return len(self.segments)

    def __getitem__(self, index: int) -> PipeSegment:
        return self.segments[index]

    @property
    def total_length_m(self) -> float:
        return sum(s.length_m for s in self.segments)

    @property
    def total_elevation_change_m(self) -> float:
        return sum(s.elevation_change_m for s in self.segments)


# ---------------------------------------------------------------------------
# Multi-branch graph types (Phase 12.2)
# ---------------------------------------------------------------------------

NodeKind = Literal["pressure", "closed", "junction"]
BranchTerminal = Literal["inlet", "outlet"]


class Branch(BaseModel):
    """A named, ordered tuple of pipes — one OLGA FLOWPATH per branch.

    Pipe indices reset per branch (the i-th pipe inside branch *B*
    becomes ``PIPE-{i+1}`` inside ``FP_<B>``). Pipe segment names are
    not used for OLGA labelling but kept for diagnostics.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    pipes: tuple[PipeSegment, ...] = Field(min_length=1)

    @field_validator("pipes", mode="before")
    @classmethod
    def _coerce_pipes(cls, value: Sequence[PipeSegment]) -> tuple[PipeSegment, ...]:
        return tuple(value)

    @property
    def total_length_m(self) -> float:
        return sum(p.length_m for p in self.pipes)

    @property
    def total_elevation_change_m(self) -> float:
        return sum(p.elevation_change_m for p in self.pipes)


class Node(BaseModel):
    """One OLGA NODE — pressure boundary, closed cap, or junction."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    kind: NodeKind

    # Pressure-node specifics — required iff kind == "pressure".
    pressure_pa: float | None = Field(default=None, gt=0.0)
    temperature_C: float | None = None
    gas_mass_fraction: float | None = Field(default=None, ge=0.0, le=1.0)

    @model_validator(mode="after")
    def _check_kind_fields(self) -> Node:
        if self.kind == "pressure":
            if self.pressure_pa is None:
                raise ValueError(
                    f"node '{self.name}': kind=pressure requires pressure_pa."
                )
            if self.temperature_C is None:
                raise ValueError(
                    f"node '{self.name}': kind=pressure requires temperature_C "
                    "(used as the back-flow composition)."
                )
        else:
            if self.pressure_pa is not None:
                raise ValueError(
                    f"node '{self.name}': kind={self.kind} cannot carry "
                    "pressure_pa."
                )
        return self


class EndpointRef(BaseModel):
    """Reference to one (branch, terminal) endpoint."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    branch: str = Field(min_length=1)
    terminal: BranchTerminal


class Connection(BaseModel):
    """One OLGA CONNECTION line: a node attached to ≥1 branch endpoint(s).

    Fan-in / fan-out at junctions emits one ``CONNECTION`` line per
    endpoint, all referencing the same node.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    node: str = Field(min_length=1)
    endpoints: tuple[EndpointRef, ...] = Field(min_length=1)

    @field_validator("endpoints", mode="before")
    @classmethod
    def _coerce_endpoints(
        cls, value: Sequence[EndpointRef]
    ) -> tuple[EndpointRef, ...]:
        return tuple(value)


class MultiBranchNetwork(BaseModel):
    """The graph the OLGA emitter will consume in Phase 12.3.

    Cross-cutting validation lives on :class:`fabot.olga.network_builder.NetworkSpec`
    (cycle detection, endpoint coverage, etc.). This class is the
    domain-side carrier — it trusts that the spec layer has already
    validated the topology, but still enforces structural invariants
    that the emitter relies on (unique names; every endpoint resolves
    to a known branch).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    branches: tuple[Branch, ...] = Field(min_length=1)
    nodes: tuple[Node, ...] = Field(min_length=1)
    connections: tuple[Connection, ...] = Field(min_length=1)
    sources: tuple[SourceState, ...] = ()

    @field_validator("branches", "nodes", "connections", "sources", mode="before")
    @classmethod
    def _coerce_seq(cls, value: Sequence[BaseModel]) -> tuple[BaseModel, ...]:
        return tuple(value)

    @model_validator(mode="after")
    def _check_consistency(self) -> MultiBranchNetwork:
        branch_names = {b.name for b in self.branches}
        if len(branch_names) != len(self.branches):
            raise ValueError("Branch names must be unique.")
        node_names = {n.name for n in self.nodes}
        if len(node_names) != len(self.nodes):
            raise ValueError("Node names must be unique.")
        source_names = {s.name for s in self.sources}
        if len(source_names) != len(self.sources):
            raise ValueError("Source names must be unique.")
        for conn in self.connections:
            if conn.node not in node_names:
                raise ValueError(
                    f"Connection references unknown node '{conn.node}'."
                )
            for ep in conn.endpoints:
                if ep.branch not in branch_names:
                    raise ValueError(
                        f"Connection on node '{conn.node}' references unknown "
                        f"branch '{ep.branch}'."
                    )
        for src in self.sources:
            if src.location.branch_name not in branch_names:
                raise ValueError(
                    f"Source '{src.name}' references unknown branch "
                    f"'{src.location.branch_name}'."
                )
            branch = self.branch_by_name(src.location.branch_name)
            if src.location.pipe_index > len(branch.pipes):
                raise ValueError(
                    f"Source '{src.name}': pipe_index "
                    f"{src.location.pipe_index} > "
                    f"{len(branch.pipes)} pipes on branch "
                    f"'{branch.name}'."
                )
        return self

    # ------------------------------------------------------------------
    # Sequence-like surface over the flat pipe list.
    #
    # The legacy single-branch ``Network`` exposed ``__len__`` /
    # ``__iter__`` / ``__getitem__`` over its segments tuple, and a
    # handful of post-processing call sites in :mod:`fabot.olga.case_runner` and
    # :mod:`fabot.olga.opi_adapter` still depend on that contract
    # (specifically ``len(network)`` and ``tuple(s.name for s in
    # network)``). Mirror the same surface here, walking pipes in
    # branch order, so multi-branch cases don't crash those fallbacks.
    # ------------------------------------------------------------------

    def __len__(self) -> int:
        return self.n_pipes

    def __iter__(self) -> Iterator[PipeSegment]:  # type: ignore[override]
        for branch in self.branches:
            for pipe in branch.pipes:
                yield pipe

    def __getitem__(self, index: int) -> PipeSegment:
        flat = tuple(p for b in self.branches for p in b.pipes)
        return flat[index]

    def branch_by_name(self, name: str) -> Branch:
        for b in self.branches:
            if b.name == name:
                return b
        raise KeyError(f"branch '{name}' not in network.")

    def node_by_name(self, name: str) -> Node:
        for n in self.nodes:
            if n.name == name:
                return n
        raise KeyError(f"node '{name}' not in network.")

    def iter_pipes(self) -> Iterator[tuple[str, int, PipeSegment]]:
        """Yield (branch_name, 1-based pipe index, segment) over every pipe."""
        for branch in self.branches:
            for idx, pipe in enumerate(branch.pipes, start=1):
                yield branch.name, idx, pipe

    @property
    def total_length_m(self) -> float:
        return sum(b.total_length_m for b in self.branches)

    @property
    def n_pipes(self) -> int:
        return sum(len(b.pipes) for b in self.branches)


__all__ = [
    "Branch",
    "BranchTerminal",
    "Connection",
    "EndpointRef",
    "MultiBranchNetwork",
    "Network",
    "Node",
    "NodeKind",
]
