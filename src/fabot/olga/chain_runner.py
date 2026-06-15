"""Chained transient runs sharing a global timeline.

A :class:`ChainSpec` is an ordered list of :class:`CaseSpec` instances. The
runner walks them in order; for every case after the first it sets
``restart_from = previous.restart_file`` and
``start_time_s = previous.end_time_s_absolute`` *unless* the user already set
those fields explicitly. Each case's individual artifacts (genkey, .tpl,
.ppl, .rsw, per-case CSVs, ``result.json``) are written to
``<workdir_root>/<i>-<case-name>/`` exactly as a standalone ``run_case``
would.

The chain runner additionally writes **stitched CSVs** at ``workdir_root``:
one ``stitched_trend_<name>.csv`` per trend name common to every case, and
one ``stitched_profile_<name>.csv`` per profile name common to every case.
These carry absolute simulation time plus a ``case_index`` column so the
agent can replay the combined timeline without joining the per-case files
itself.

Time conventions:

* The first case may be steady or transient; if steady its ``start_time_s``
  and ``end_time_s_absolute`` are reported as ``0`` and ``end_time_s``
  respectively for stitching purposes.
* Every subsequent case must be transient. Its
  :attr:`fabot.olga.case_runner.TransientStep.time_s` and
  :attr:`fabot.olga.case_runner.TransientSpec.profile_snapshots_s` are interpreted
  *relative to that run* (t=0 = start of this case). The case builder
  offsets them by ``start_time_s`` before emitting OLGA TIME=(...) arrays.
* OLGA's per-case CSVs do not behave uniformly:

  - **Trend `.tpl`** dumps **accumulate** across restarts — every
    transient case's per-case ``trend_<name>.csv`` carries the *entire
    chain so far* in absolute time. The last successful case's CSV is
    the chain trend; ``_stitch_trends`` takes that file and rebuilds
    ``case_index`` by binning row times into each case's
    ``[start_time_s, end_time_s_absolute]`` window.
    - **Profile `.ppl`** snapshots are written at the user's requested
        ``profile_snapshots_s`` times. Current per-case
        ``profile_<name>.csv`` files carry the actual `.ppl` timestamp,
        which is absolute on restart-driven chains. Older CSVs may carry
        case-local time, so ``_stitch_profiles`` detects that shape before
        concatenating.

A failure in any case stops the chain. The :class:`ChainResult` carries the
results of every case actually executed (including the failed one); the
chain ``status`` is ``"ok"`` only when every case succeeded.
"""

from __future__ import annotations

import csv
import json
import time
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from fabot.olga.case_runner import ArrayRef, CaseResult, CaseSpec, run_case
from fabot.olga.adapter import OlgaAdapter
from fabot.olga.lineage import (
    CaseLineage,
    SequenceManifest,
    lineage_from_result,
    make_sequence_id,
    manifest_with_case,
    write_case_lineage,
    write_sequence_manifest,
)
from fabot.olga.restart_validator import RestartStateError, verify_restart_state


class ChainSpec(BaseModel):
    """An ordered list of :class:`CaseSpec` runs sharing a timeline."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(default="chain", min_length=1)
    cases: tuple[CaseSpec, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _check_chain(self) -> ChainSpec:
        # All but the first case must be transient — restart only makes
        # sense for transient runs (a steady restart would re-converge to
        # the same operating point and discard the parent state).
        for i, case in enumerate(self.cases):
            if i == 0:
                continue
            if case.transient is None:
                raise ValueError(
                    f"chain case[{i}] ({case.name!r}) must be transient — "
                    "only transient runs can consume a restart file."
                )
        # Topology must be identical across the chain — restart files
        # carry per-section state that only round-trips when the network
        # geometry is unchanged. Different sources / boundary conditions
        # are fine; different pipes / branches / nodes / connections
        # are not.
        ref = self.cases[0].network
        ref_topology = (
            tuple((b.name, tuple((p.length_m, p.inner_diameter_m, p.wall_thickness_m,
                                   p.roughness_m, p.inclination_deg)
                                 for p in b.pipes))
                  for b in ref.branches),
            tuple((n.name, n.kind) for n in ref.nodes),
            tuple((c.node, tuple((e.branch, e.terminal) for e in c.endpoints))
                  for c in ref.connections),
        )
        for i, case in enumerate(self.cases[1:], start=1):
            net = case.network
            this_topology = (
                tuple((b.name, tuple((p.length_m, p.inner_diameter_m, p.wall_thickness_m,
                                       p.roughness_m, p.inclination_deg)
                                     for p in b.pipes))
                      for b in net.branches),
                tuple((n.name, n.kind) for n in net.nodes),
                tuple((c.node, tuple((e.branch, e.terminal) for e in c.endpoints))
                      for c in net.connections),
            )
            if this_topology != ref_topology:
                raise ValueError(
                    f"chain case[{i}] ({case.name!r}): network topology "
                    "differs from case[0]; restart-driven chains require "
                    "identical pipes / branches / nodes / connections "
                    "across every case."
                )
        return self


class ChainResult(BaseModel):
    """Per-case results plus stitched CSV references for the whole chain."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    status: Literal["ok", "failed"]
    workdir: str
    duration_s: float
    chain_end_time_s: float | None = None
    cases: tuple[CaseResult, ...]
    stitched_trends: dict[str, ArrayRef] = Field(default_factory=dict)
    stitched_profiles: dict[str, ArrayRef] = Field(default_factory=dict)


def _safe_segment(label: str) -> str:
    return "".join(c if c.isalnum() or c in "-_." else "_" for c in label)


def run_chain(
    spec: ChainSpec, adapter: OlgaAdapter, workdir_root: Path
) -> ChainResult:
    """Run every case in ``spec`` in order, wiring restart files together.

    The ``i``-th case is executed in
    ``<workdir_root>/<i:02d>-<safe(name)>/``. Stops on the first failure
    and returns a :class:`ChainResult` with whichever cases completed.
    """
    workdir_root = Path(workdir_root)
    workdir_root.mkdir(parents=True, exist_ok=True)
    t0 = time.perf_counter()

    # Detect canonical workspace layout (runs/<project>/<scope>/<wave>/).
    # When unavailable (test fixtures, scratch paths) the runner still
    # works; the wave/lineage manifests just carry None for the keys.
    from fabot.workspace import case_json_path, result_json_path, try_resolve_wave_context

    _layout_ctx = try_resolve_wave_context(workdir_root)
    _project = _layout_ctx[1] if _layout_ctx else None
    _scope = _layout_ctx[2] if _layout_ctx else None
    _wave = _layout_ctx[3] if _layout_ctx else None
    _scope_key = f"{_project}/{_scope}" if _project and _scope else None
    _wave_key = (
        f"{_project}/{_scope}/{_wave}" if _project and _scope and _wave else None
    )

    # Write the wave manifest before any case starts so an external
    # poller can see the queued cases. Chain case dirs are
    # ``<i:02d>-<safe(name)>``; mirror that naming here.
    from fabot.olga.wave_runner import PlannedCase, write_manifest

    planned_cases = [
        PlannedCase(
            name=case.name,
            case_dir=str(
                workdir_root / f"{i:02d}-{_safe_segment(case.name)}"
            ),
        )
        for i, case in enumerate(spec.cases)
    ]
    write_manifest(
        workdir_root,
        name=spec.name,
        kind="chain",
        cases=planned_cases,
        project=_project,
        scope=_scope,
    )

    sequence_id = make_sequence_id(workdir_root, spec.name)
    sequence_manifest = SequenceManifest(
        sequence_id=sequence_id,
        sequence_label=spec.name,
        sequence_root=str(workdir_root.resolve()),
        status="running",
    )
    write_sequence_manifest(workdir_root, sequence_manifest)

    case_results: list[CaseResult] = []
    case_lineages: list[CaseLineage] = []
    parent: CaseResult | None = None
    for i, case in enumerate(spec.cases):
        sub_wd = workdir_root / f"{i:02d}-{_safe_segment(case.name)}"
        # Auto-wire restart_from and start_time_s from the previous case
        # unless the spec already set them explicitly.
        if parent is not None:
            updates: dict[str, object] = {}
            if case.restart_from is None:
                try:
                    updates["restart_from"] = verify_restart_state(
                        Path(parent.workdir),
                        result_payload=parent.model_dump(mode="json"),
                    )
                except RestartStateError as exc:
                    sub_wd.mkdir(parents=True, exist_ok=True)
                    case_json_path(sub_wd, uid=case.case_uid).write_text(
                        case.model_dump_json(indent=2), encoding="utf-8"
                    )
                    failure = CaseResult(
                        name=case.name,
                        status="failed",
                        workdir=str(sub_wd),
                        duration_s=0.0,
                        error=f"restart continuity: {exc}",
                        mode="transient" if case.transient else "steady",
                        start_time_s=(
                            parent.end_time_s_absolute
                            if case.start_time_s == 0.0 and parent.end_time_s_absolute is not None
                            else case.start_time_s
                        ),
                        end_time_s_absolute=None,
                        restart_parent=parent.restart_file,
                        case_uid=case.case_uid,
                    )
                    case_results.append(failure)
                    result_json_path(sub_wd, uid=case.case_uid).write_text(
                        json.dumps(failure.model_dump(mode="json"), indent=2),
                        encoding="utf-8",
                    )
                    parent_case_uid = parent.case_uid
                    parent_snapshot_id = (
                        parent.restart_artefacts[-1].snapshot_id
                        if parent.restart_artefacts
                        else None
                    )
                    lineage = lineage_from_result(
                        sequence_id=sequence_id,
                        sequence_label=spec.name,
                        sequence_root=workdir_root,
                        case_key=sub_wd.name,
                        case_dir=sub_wd,
                        case_index=i,
                        case_name=case.name,
                        result=failure,
                        network=case.network,
                        scope_key=_scope_key,
                        wave_key=_wave_key,
                        parent_case_uid=parent_case_uid,
                        parent_snapshot_id=parent_snapshot_id,
                    )
                    write_case_lineage(sub_wd, lineage)
                    sequence_manifest = manifest_with_case(
                        sequence_manifest,
                        lineage,
                        status="failed",
                        chain_end_time_s=parent.end_time_s_absolute,
                    )
                    write_sequence_manifest(workdir_root, sequence_manifest)
                    return ChainResult(
                        name=spec.name,
                        status="failed",
                        workdir=str(workdir_root),
                        duration_s=time.perf_counter() - t0,
                        cases=tuple(case_results),
                        chain_end_time_s=parent.end_time_s_absolute,
                    )
            if case.start_time_s == 0.0 and parent.end_time_s_absolute is not None:
                updates["start_time_s"] = parent.end_time_s_absolute
            case = case.model_copy(update=updates) if updates else case

        # Persist the per-case case.json so the dashboard's runs-index
        # (which discovers cases by walking for case.json) and
        # fabot.reporting.result_collector.collect_case both pick up chained cases
        # the same way they pick up flat run-case / run-profile cases.
        sub_wd.mkdir(parents=True, exist_ok=True)
        case_json_path(sub_wd, uid=case.case_uid).write_text(
            case.model_dump_json(indent=2), encoding="utf-8"
        )

        result = run_case(case, adapter, sub_wd)
        case_results.append(result)

        # Mirror the CLI's run-case behaviour and persist result.json
        # next to case.json. run_case (the library) does not write it;
        # the flat run-case command does it from the CLI layer.
        result_json_path(sub_wd, uid=case.case_uid).write_text(
            json.dumps(result.model_dump(mode="json"), indent=2),
            encoding="utf-8",
        )
        parent_case_uid: str | None = None
        parent_snapshot_id: str | None = None
        if parent is not None and parent.case_uid:
            parent_case_uid = parent.case_uid
            if parent.restart_artefacts:
                parent_snapshot_id = parent.restart_artefacts[-1].snapshot_id
        lineage = lineage_from_result(
            sequence_id=sequence_id,
            sequence_label=spec.name,
            sequence_root=workdir_root,
            case_key=sub_wd.name,
            case_dir=sub_wd,
            case_index=i,
            case_name=case.name,
            result=result,
            network=case.network,
            scope_key=_scope_key,
            wave_key=_wave_key,
            parent_case_uid=parent_case_uid,
            parent_snapshot_id=parent_snapshot_id,
        )
        write_case_lineage(sub_wd, lineage)
        case_lineages.append(lineage)
        sequence_manifest = manifest_with_case(
            sequence_manifest,
            lineage,
            status="failed" if result.status == "failed" else "running",
            chain_end_time_s=(parent.end_time_s_absolute if result.status == "failed" and parent else None),
        )
        write_sequence_manifest(workdir_root, sequence_manifest)
        if result.status == "failed":
            return ChainResult(
                name=spec.name,
                status="failed",
                workdir=str(workdir_root),
                duration_s=time.perf_counter() - t0,
                cases=tuple(case_results),
                chain_end_time_s=parent.end_time_s_absolute if parent else None,
            )
        parent = result

    chain_end = parent.end_time_s_absolute if parent else None
    stitched_trends = _stitch_trends(case_results, workdir_root)
    stitched_profiles = _stitch_profiles(case_results, workdir_root)
    if case_lineages:
        sequence_manifest = manifest_with_case(
            sequence_manifest,
            case_lineages[-1],
            status="ok",
            chain_end_time_s=chain_end,
        )
        write_sequence_manifest(workdir_root, sequence_manifest)
    return ChainResult(
        name=spec.name,
        status="ok",
        workdir=str(workdir_root),
        duration_s=time.perf_counter() - t0,
        chain_end_time_s=chain_end,
        cases=tuple(case_results),
        stitched_trends=stitched_trends,
        stitched_profiles=stitched_profiles,
    )


# ---------------------------------------------------------------------------
# Stitching
# ---------------------------------------------------------------------------


def _common_keys(per_case: list[dict[str, ArrayRef]]) -> list[str]:
    if not per_case:
        return []
    common = set(per_case[0].keys())
    for d in per_case[1:]:
        common &= set(d.keys())
    return sorted(common)


def _read_csv(path: Path) -> tuple[list[str], list[list[str]]]:
    with path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.reader(fh)
        header = next(reader, [])
        rows = [row for row in reader]
    return header, rows


def _write_csv(path: Path, header: list[str], rows: list[list[str]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        for r in rows:
            w.writerow(r)


_TIME_TOLERANCE_S = 120.0


def _profile_rows_use_case_local_time(
    row_times: list[float], result: CaseResult
) -> bool:
    """Return True for legacy per-case profile CSVs with local time.

    ``run_case`` now writes the actual `.ppl` timestamp into profile CSVs,
    which is absolute on a chain timeline. Pre-fix CSVs used case-local
    times. Prefer the current absolute interpretation when the data is
    ambiguous; legacy local files usually start near zero for a non-zero
    ``start_time_s``.
    """
    if not row_times:
        return False
    start = float(result.start_time_s or 0.0)
    if start <= _TIME_TOLERANCE_S:
        return False
    end = result.end_time_s_absolute
    min_time = min(row_times)
    max_time = max(row_times)
    if min_time >= start - _TIME_TOLERANCE_S:
        return False
    if end is not None and max_time >= float(end) - _TIME_TOLERANCE_S:
        return False
    duration = (float(end) - start) if end is not None else None
    if duration is None:
        return min_time < start - _TIME_TOLERANCE_S
    return max_time <= duration + _TIME_TOLERANCE_S


def _stitch_trends(
    case_results: list[CaseResult], workdir_root: Path
) -> dict[str, ArrayRef]:
    """Concatenate per-case trend CSVs that share a name across every case.

    OLGA's trend ``.tpl`` **accumulates** across transient restarts —
    every restarted case's per-case ``trend_<name>.csv`` carries the
    full chain so far in absolute time. Naively concatenating the
    per-case CSVs duplicates every prior sample once per restart.

    We walk the per-case CSVs in chain order and keep only rows whose
    absolute ``time_s`` is **strictly greater** than the last kept time.
    This dedup rule:

    * drops the duplicated history a restarted case's CSV inherits
      (the real-OLGA behaviour);
    * also handles a non-accumulating CSV correctly (each case's data
      is kept once, the boundary sample at ``t == previous end`` is
      dropped to avoid a double-counted seam).

    Each kept row carries ``case_index = i`` of the case whose CSV it
    came from — under monotone dedup this is also the case whose
    ``[start_time_s, end_time_s_absolute]`` window contains the row.
    """
    if not case_results:
        return {}

    per_case = [dict(r.trends) for r in case_results]
    out: dict[str, ArrayRef] = {}

    for name in _common_keys(per_case):
        combined_rows: list[list[str]] = []
        last_time: float | None = None
        header_var: str | None = None
        for i, refs in enumerate(per_case):
            ref = refs[name]
            header, rows = _read_csv(Path(ref.path))
            if len(header) < 2:
                continue
            if header_var is None:
                header_var = header[1]
            for row in rows:
                if not row:
                    continue
                try:
                    t = float(row[0])
                except ValueError:
                    continue
                if last_time is not None and t <= last_time:
                    continue
                combined_rows.append([row[0], str(i), row[1] if len(row) > 1 else ""])
                last_time = t
        out_path = workdir_root / f"stitched_trend_{name}.csv"
        out_header = ["time_s", "case_index", header_var or "value"]
        _write_csv(out_path, out_header, combined_rows)
        preview = tuple(
            tuple(_safe_float(c) for c in r) for r in combined_rows[:5]
        )
        out[name] = ArrayRef(
            path=str(out_path),
            columns=tuple(out_header),
            n_rows=len(combined_rows),
            preview=preview,
            note="stitched across chain; time_s is absolute on the chain timeline.",
        )
    return out


def _stitch_profiles(
    case_results: list[CaseResult], workdir_root: Path
) -> dict[str, ArrayRef]:
    """Concatenate per-case profile CSVs that share a name across every case.

    Per-case profile CSVs come in a few shapes. Legacy steady cases use
    ``(segment_index, <var>)`` and are skipped because they have no time
    axis. Transient and `.ppl`-backed steady cases use
    ``(time_s, distance_m, pipe_index, <var>)`` on single-branch networks
    and ``(time_s, distance_m, pipe_index, branch, <var>)`` on
    multi-branch networks. The stitcher preserves every metadata column,
    inserts ``case_index`` immediately before the value column, and writes
    absolute chain time.
    """
    per_case = [dict(r.profiles) for r in case_results]
    out: dict[str, ArrayRef] = {}
    for name in _common_keys(per_case):
        combined_rows: list[list[str]] = []
        metadata_header: list[str] | None = None
        header_var: str | None = None
        for i, refs in enumerate(per_case):
            ref = refs[name]
            header, rows = _read_csv(Path(ref.path))
            if header[:1] != ["time_s"] or len(header) < 4:
                # Steady-shape profile; cannot place on the chain timeline.
                continue
            this_metadata_header = header[1:-1]
            if metadata_header is None:
                metadata_header = this_metadata_header
            elif this_metadata_header != metadata_header:
                # A common profile name with different row shape is unsafe to
                # merge; skip the incompatible case rather than corrupt values.
                continue
            if header_var is None:
                header_var = header[-1]
            parsed_rows: list[tuple[list[str], float]] = []
            for row in rows:
                if not row:
                    continue
                try:
                    t = float(row[0])
                except ValueError:
                    continue
                if len(row) < len(header):
                    continue
                parsed_rows.append((row, t))
            use_local_time = _profile_rows_use_case_local_time(
                [t for _, t in parsed_rows], case_results[i]
            )
            offset = float(case_results[i].start_time_s or 0.0)
            for row, t in parsed_rows:
                t_abs = t + offset if use_local_time else t
                combined_rows.append(
                    [f"{t_abs}", *row[1:-1], str(i), row[-1]]
                )
        if not combined_rows:
            continue
        out_path = workdir_root / f"stitched_profile_{name}.csv"
        out_header = [
            "time_s",
            *(metadata_header or ["distance_m", "pipe_index"]),
            "case_index",
            header_var or "value",
        ]
        _write_csv(out_path, out_header, combined_rows)
        preview = tuple(
            tuple(_safe_float(c) for c in r) for r in combined_rows[:5]
        )
        out[name] = ArrayRef(
            path=str(out_path),
            columns=tuple(out_header),
            n_rows=len(combined_rows),
            preview=preview,
            note="stitched across chain; time_s is absolute on the chain timeline.",
        )
    return out


def _safe_float(s: str) -> float:
    try:
        return float(s)
    except (ValueError, TypeError):
        return float("nan")


__all__ = ["ChainResult", "ChainSpec", "run_chain"]
