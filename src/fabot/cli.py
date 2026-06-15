"""Command-line interface for the FA Bot tools.

Mirrors the four MCP server tools so the agent (or a human) can drive
the same workflows from a terminal when MCP is unavailable. Each
subcommand reads JSON from a file (or stdin) and writes JSON to a
file (or stdout). Schemas are identical to the MCP surface — the
underlying Pydantic models are shared.

Subcommands
-----------

* ``run-case <case.json> [--workdir DIR] [--out FILE]`` —
  run one OLGA case via :class:`OpiBatchAdapter`. Steady by default;
  transient when the CaseSpec carries a ``transient`` block.
* ``estimate-pressure-drop <case.json> --rho RHO --mu MU [--out FILE]`` —
  single-phase Darcy–Weisbach sanity bound.
* ``process-bathymetry <input.json> [--out FILE]`` —
  smooth + resample a seabed survey into ``PipeSpec`` items.
* ``read-array <csv-path> [--start N] [--count N] [--out FILE]`` —
  paged read of a profile/trend CSV side file produced by ``run-case``.
* ``lessons-index [--focus implementation]`` —
    read-only index of generated ``runs/**/lessons-learned.md`` files so
    coding agents can promote study lessons at the right time.

All commands exit non-zero on validation/runtime errors with the error
message on stderr. Use ``--out -`` (the default) to stream JSON to
stdout.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path
from typing import Any

import numpy as np

from fabot.tools.bathymetry_smoother import RawBathymetry, process_bathymetry
from fabot.tools.bathymetry_fetcher import (
    Waypoint,
    build_sampler,
    fetch_bathymetry,
)
from fabot.olga.case_runner import CaseSpec, run_case
from fabot.olga.chain_runner import ChainSpec, run_chain
from fabot.olga.lineage import (
    CaseLineage,
    SequenceManifest,
    infer_stage,
    lineage_from_result,
    make_sequence_id,
    manifest_with_case,
    read_case_lineage,
    read_sequence_manifest,
    topology_signature_for_network,
    write_case_lineage,
    write_sequence_manifest,
)
from fabot.tools.convergence_checker import evaluate_numerics
from fabot.olga.wave_runner import wave_status, wave_wait
from fabot.olga.adapter import OlgaAdapter
from fabot.tools.profile_builder import (
    DEFAULT_SCREEN_TOP_K,
    ProductionProfile,
    identify_critical,
    plot_profile,
    run_profile,
    write_profile_report,
    write_summary_csv,
)
from fabot.tools.usage_logger import DEFAULT_USAGE_ROOT, log_usage
from fabot.tools.pressure_drop_validator import darcy_weisbach_estimate
from fabot.workspace import (
    ScopeStateError,
    audit_relevance,
    case_json_path,
    close_scope,
    find_case_json,
    find_result_json,
    open_scope,
    read_relevance,
    result_json_path,
    scan_lessons,
    scope_status,
    update_relevance,
)

_DEFAULT_RUNS_ROOT = Path("runs")


# ---------------------------------------------------------------------------
# I/O helpers
# ---------------------------------------------------------------------------


def _safe_segment(label: str) -> str:
    return "".join(c if c.isalnum() or c in "-_." else "_" for c in label)


def _sequence_case_key(case_dir: Path, sequence_root: Path) -> str:
    try:
        return case_dir.resolve().relative_to(sequence_root.resolve()).as_posix()
    except ValueError:
        return case_dir.name


def _read_json(path: str) -> Any:
    if path == "-":
        return json.load(sys.stdin)
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _write_json(payload: Any, out: str) -> None:
    text = json.dumps(payload, indent=2, default=str)
    if out == "-":
        sys.stdout.write(text)
        sys.stdout.write("\n")
    else:
        out_path = Path(out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text + "\n", encoding="utf-8")


def _to_float(s: str) -> float | None:
    if s == "" or s is None:
        return None
    try:
        return float(s)
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# Adapter resolution
# ---------------------------------------------------------------------------


def _live_adapter() -> OlgaAdapter:
    """Build the live OLGA adapter. Imported lazily so the CLI loads
    even when OLGA is missing (e.g. during stub-adapter tests)."""
    from fabot.olga.opi_adapter import OpiBatchAdapter
    from fabot.olga.toolchain import Toolchain

    return OpiBatchAdapter(toolchain=Toolchain.discover())


# ---------------------------------------------------------------------------
# Subcommand handlers
# ---------------------------------------------------------------------------


def _print_case_summary(result: Any, *, stream=sys.stderr) -> None:
    """Print a one-line OLGA summary + any verbatim WARNING/ERROR lines.

    Keeps the agent's terminal scrollback informative even when the
    invoker doesn't read ``result.json``. The summary covers the two
    structural signals (progress %, normal stop) plus a count of
    OLGA WARNING/ERROR lines; the full lines are then echoed indented.
    """
    name = getattr(result, "name", "?")
    status = getattr(result, "status", "?")
    progress = getattr(result, "olga_progress_pct", None)
    normal_stop = getattr(result, "olga_normal_stop", None)
    messages = list(getattr(result, "olga_messages", []) or [])
    parts = [f"[{name}] status={status}"]
    if progress is not None:
        parts.append(f"progress={progress:.1f}%")
    if normal_stop is True:
        parts.append("normal_stop=True")
    elif normal_stop is False:
        parts.append("normal_stop=False")
    parts.append(f"olga_messages={len(messages)}")
    dash = getattr(result, "dashboard_url", None)
    if dash:
        parts.append(f"dashboard={dash}")
    stream.write(" ".join(parts) + "\n")
    for line in messages:
        stream.write(f"  ! {line}\n")
    stream.flush()


def _cmd_run_case(args: argparse.Namespace, *, adapter: OlgaAdapter | None = None) -> int:
    case_dict = _read_json(args.case_path)
    spec = CaseSpec.model_validate(case_dict)
    if args.workdir is not None:
        wd = Path(args.workdir)
    else:
        wd = _DEFAULT_RUNS_ROOT / _safe_segment(spec.name)
    runner_adapter = adapter if adapter is not None else _live_adapter()
    result = run_case(spec, runner_adapter, wd)
    payload = result.model_dump(mode="json")
    if args.out == "auto":
        out_path = str(result_json_path(wd, uid=spec.case_uid))
    else:
        out_path = args.out
    _write_json(payload, out_path)
    _print_case_summary(result)
    return 0 if result.status == "ok" else 1


def _cmd_run_chain(args: argparse.Namespace, *, adapter: OlgaAdapter | None = None) -> int:
    chain_dict = _read_json(args.chain_path)
    spec = ChainSpec.model_validate(chain_dict)
    if args.workdir_root is not None:
        wd_root = Path(args.workdir_root)
    else:
        wd_root = _DEFAULT_RUNS_ROOT / _safe_segment(spec.name)
    runner_adapter = adapter if adapter is not None else _live_adapter()
    result = run_chain(spec, runner_adapter, wd_root)
    payload = result.model_dump(mode="json")
    if args.out == "auto":
        out_path = str(wd_root / "chain_result.json")
    else:
        out_path = args.out
    _write_json(payload, out_path)
    for case_result in getattr(result, "cases", ()):
        _print_case_summary(case_result)
    return 0 if result.status == "ok" else 1


def _cmd_run_wave(
    args: argparse.Namespace, *, adapter: OlgaAdapter | None = None
) -> int:
    """Run an explicit list of cases under one wave directory.

    Library wrapper: see :func:`fabot.olga.wave_orchestrator.run_wave`.
    Replaces the per-study ``scripts/run_wave_template.py`` copies.
    """
    from fabot.olga.wave_orchestrator import WaveSpec, run_wave

    wave_dict = _read_json(args.wave_path)
    spec = WaveSpec.model_validate(wave_dict)
    if args.workdir is not None:
        wd = Path(args.workdir)
    else:
        wd = _DEFAULT_RUNS_ROOT / _safe_segment(spec.name)
    runner_adapter = adapter if adapter is not None else _live_adapter()
    result = run_wave(spec, runner_adapter, wd, max_workers=args.workers)
    payload = result.model_dump(mode="json")
    if args.out == "auto":
        out_path = str(wd / "wave_result.json")
    else:
        out_path = args.out
    _write_json(payload, out_path)
    for row in result.cases:
        marker = "ok " if row.status == "ok" else "FAIL"
        suffix = "" if row.error is None else f"  {row.error}"
        print(f"  [{marker}] {row.name}{suffix}")
    return 0 if result.status == "ok" else 1


# ---------------------------------------------------------------------------
# Workspace scope lifecycle (project.json + scope.json sidecars)
# ---------------------------------------------------------------------------


def _scope_runs_root(args: argparse.Namespace) -> Path:
    return Path(args.runs_root) if args.runs_root else _DEFAULT_RUNS_ROOT


def _cmd_scope_open(args: argparse.Namespace) -> int:
    try:
        manifest = open_scope(
            _scope_runs_root(args),
            project=args.project,
            scope=args.scope,
            recipe=args.recipe,
            goal=args.goal,
            description=args.description,
            reopen=args.reopen,
        )
    except ScopeStateError as exc:
        print(f"scope-open: {exc}", file=sys.stderr)
        return 1
    _write_json(manifest.model_dump(mode="json"), args.out)
    return 0


def _cmd_scope_close(args: argparse.Namespace) -> int:
    try:
        manifest = close_scope(
            _scope_runs_root(args),
            project=args.project,
            scope=args.scope,
            summary=args.summary,
            outcome=args.outcome,
        )
    except ScopeStateError as exc:
        print(f"scope-close: {exc}", file=sys.stderr)
        return 1
    _write_json(manifest.model_dump(mode="json"), args.out)
    return 0


def _cmd_scope_status(args: argparse.Namespace) -> int:
    manifest = scope_status(
        _scope_runs_root(args),
        project=args.project,
        scope=args.scope,
    )
    if manifest is None:
        print(
            f"scope-status: no scope.json for {args.project}/{args.scope}",
            file=sys.stderr,
        )
        return 1
    _write_json(manifest.model_dump(mode="json"), args.out)
    return 0


# ---------------------------------------------------------------------------
# Relevance curation sidecars
# ---------------------------------------------------------------------------


def _relevance_runs_root(args: argparse.Namespace) -> Path:
    return Path(args.runs_root) if args.runs_root else _DEFAULT_RUNS_ROOT


def _cmd_relevance_status(args: argparse.Namespace) -> int:
    record = read_relevance(_relevance_runs_root(args), args.key)
    _write_json(record.model_dump(mode="json"), args.out)
    return 0


def _cmd_relevance_set(args: argparse.Namespace) -> int:
    record = update_relevance(
        _relevance_runs_root(args),
        args.key,
        state=args.state,
        tags=args.tag,
        reason=args.reason,
        superseded_by=args.superseded_by,
        supersedes=args.supersedes,
        derived_from=args.derived_from,
        updated_by=args.updated_by,
    )
    _write_json(record.model_dump(mode="json"), args.out)
    return 0


def _cmd_relevance_audit(args: argparse.Namespace) -> int:
    audit = audit_relevance(_relevance_runs_root(args), args.project)
    _write_json(audit.model_dump(mode="json"), args.out)
    return 0


def _cmd_estimate_pressure_drop(args: argparse.Namespace) -> int:
    case_dict = _read_json(args.case_path)
    spec = CaseSpec.model_validate(case_dict)
    estimate = darcy_weisbach_estimate(
        spec,
        mixture_density_kg_m3=args.rho,
        mixture_viscosity_pa_s=args.mu,
    )
    _write_json(estimate.model_dump(mode="json"), args.out)
    return 0


def _cmd_continue_case(
    args: argparse.Namespace, *, adapter: OlgaAdapter | None = None
) -> int:
    """Continue an already-finished case for additional dynamic time.

    Use case: a steady run was found undersized on ``end_time_s``
    after the fact (e.g. KPIs hadn't relaxed past the
    OLGA-STEADYSTATE seeding artifact). Rather than rerun from cold
    STEADYSTATE — which is the expensive phase — this restarts
    from the case's ``.rsw`` and integrates ``--extra-time-s``
    additional dynamic time. The post-STEADYSTATE solver is *not*
    re-invoked; OLGA's RESTART READFILE picks up the prior state.

    Output: a sibling directory ``<case_dir>-cont/`` containing the
    new ``case.json``, the rendered genkey, OLGA artifacts, and a
    ``result.json``. The original case dir is untouched.
    """
    from fabot.olga.case_runner import TransientSpec, TransientStep
    from fabot.olga.restart_validator import verify_restart_state
    from fabot.workspace import mint_case_uid

    src_dir = Path(args.case_dir)
    src_case_path = find_case_json(src_dir)
    src_result_path = find_result_json(src_dir)
    if src_case_path is None:
        raise FileNotFoundError(f"no case.json in {src_dir}")
    if src_result_path is None:
        raise FileNotFoundError(
            f"no result.json in {src_dir}; cannot continue an unrun case"
        )

    src_result = json.loads(src_result_path.read_text(encoding="utf-8"))
    if src_result.get("status") != "ok":
        raise ValueError(
            f"source case status is {src_result.get('status')!r}; "
            "only ok cases can be continued"
        )
    rsw_path = verify_restart_state(src_dir, result_payload=src_result)

    base_spec = CaseSpec.model_validate_json(src_case_path.read_text("utf-8"))

    # Build a continuation: same network, fluid, output requests,
    # numerics, plus a single no-op transient step. Restart from the
    # source .rsw. start_time_s carries forward so stitched timelines
    # remain consistent.
    cont_name = base_spec.name + "-cont"
    cont_spec = base_spec.model_copy(
        update={
            "name": cont_name,
            "case_uid": mint_case_uid(),
            "end_time_s": float(args.extra_time_s),
            "start_time_s": float(src_result.get("end_time_s_absolute") or 0.0),
            "transient": TransientSpec(
                schedule=(TransientStep(time_s=0.0),),
            ),
            "restart_from": rsw_path,
        }
    )

    if args.workdir is not None:
        wd = Path(args.workdir)
    else:
        wd = src_dir.parent / f"{src_dir.name}-cont"
    wd.mkdir(parents=True, exist_ok=True)
    # Persist the continuation spec for reproducibility.
    case_json_path(wd, uid=cont_spec.case_uid).write_text(
        cont_spec.model_dump_json(indent=2), encoding="utf-8"
    )

    runner_adapter = adapter if adapter is not None else _live_adapter()
    result = run_case(cont_spec, runner_adapter, wd)
    payload = result.model_dump(mode="json")
    out_path = (
        result_json_path(wd, uid=cont_spec.case_uid) if args.out == "auto" else args.out
    )
    _write_json(payload, str(out_path))
    try:
        src_lineage = read_case_lineage(src_dir)
    except Exception:  # noqa: BLE001 - legacy cases may not have lineage yet
        src_lineage = None

    if src_lineage is not None:
        sequence_root = Path(src_lineage.sequence_root)
        sequence_id = src_lineage.sequence_id
        sequence_label = src_lineage.sequence_label
        try:
            sequence_manifest = read_sequence_manifest(sequence_root)
        except Exception:  # noqa: BLE001 - sidecar may predate the manifest
            sequence_manifest = SequenceManifest(
                sequence_id=sequence_id,
                sequence_label=sequence_label,
                sequence_root=str(sequence_root.resolve()),
                status="running",
                cases=(src_lineage,),
            )
        case_index = max(
            [case.case_index for case in sequence_manifest.cases]
            + [src_lineage.case_index]
        ) + 1
        parent_case_uid = src_lineage.case_uid or src_result.get("case_uid") or base_spec.case_uid
    else:
        sequence_root = wd.parent
        sequence_label = f"{base_spec.name}-continuation"
        sequence_id = make_sequence_id(sequence_root, sequence_label)
        source_row = CaseLineage(
            sequence_id=sequence_id,
            sequence_label=sequence_label,
            sequence_root=str(sequence_root.resolve()),
            case_key=_sequence_case_key(src_dir, sequence_root),
            case_dir=str(src_dir.resolve()),
            case_index=0,
            stage=infer_stage(base_spec.name),
            restart_file=str(Path(rsw_path).resolve()),
            start_time_s=float(src_result.get("start_time_s") or 0.0),
            end_time_s_absolute=src_result.get("end_time_s_absolute"),
            topology_signature=topology_signature_for_network(base_spec.network),
            status="ok",
            confidence="inferred",
            case_uid=src_result.get("case_uid") or base_spec.case_uid,
        )
        sequence_manifest = SequenceManifest(
            sequence_id=sequence_id,
            sequence_label=sequence_label,
            sequence_root=str(sequence_root.resolve()),
            status="running",
            cases=(source_row,),
        )
        case_index = 1
        parent_case_uid = src_result.get("case_uid") or base_spec.case_uid

    # Pick the snapshot inside the parent's .rsw that this continuation
    # consumes. Prefer the last restart_artefacts entry written by the
    # parent run; fall back to a synthetic id if the parent predates
    # the artefacts list.
    parent_snapshot_id: str | None = None
    src_artefacts = src_result.get("restart_artefacts") or []
    if src_artefacts:
        parent_snapshot_id = src_artefacts[-1].get("snapshot_id")
    if parent_snapshot_id is None:
        parent_snapshot_id = f"snap-rsw-{Path(rsw_path).stem}"

    child_lineage = lineage_from_result(
        sequence_id=sequence_id,
        sequence_label=sequence_label,
        sequence_root=sequence_root,
        case_key=_sequence_case_key(wd, sequence_root),
        case_dir=wd,
        case_index=case_index,
        case_name=cont_name,
        result=result,
        network=cont_spec.network,
        parent_case_uid=parent_case_uid,
        parent_snapshot_id=parent_snapshot_id,
    )
    write_case_lineage(wd, child_lineage)
    sequence_manifest = manifest_with_case(
        sequence_manifest,
        child_lineage,
        status="ok" if result.status == "ok" else "failed",
        chain_end_time_s=result.end_time_s_absolute,
    )
    write_sequence_manifest(sequence_root, sequence_manifest)
    return 0 if result.status == "ok" else 1


def _cmd_validate_network(args: argparse.Namespace) -> int:
    case_dict = _read_json(args.case_path)
    try:
        spec = CaseSpec.model_validate(case_dict)
    except Exception as exc:  # noqa: BLE001 — surface the validation error verbatim
        _write_json({"ok": False, "errors": [str(exc)]}, args.out)
        return 1
    net = spec.network
    payload = {
        "ok": True,
        "errors": [],
        "summary": {
            "n_branches": len(net.branches),
            "n_pipes": sum(len(b.pipes) for b in net.branches),
            "n_nodes": len(net.nodes),
            "n_connections": len(net.connections),
            "n_sources": len(net.sources),
            "branch_names": [b.name for b in net.branches],
            "source_kinds": [s.kind for s in net.sources],
            "total_length_m": float(
                sum(p.length_m for b in net.branches for p in b.pipes)
            ),
        },
    }
    _write_json(payload, args.out)
    return 0


def _cmd_process_bathymetry(args: argparse.Namespace) -> int:
    payload = _read_json(args.input_path)
    if not isinstance(payload, dict):
        raise ValueError("input must be a JSON object with distance_m and elevation_m.")
    distance_m = payload.get("distance_m")
    elevation_m = payload.get("elevation_m")
    if distance_m is None or elevation_m is None:
        raise ValueError("input must contain distance_m and elevation_m arrays.")
    raw = RawBathymetry(
        distance_m=np.asarray(distance_m, dtype=float),
        elevation_m=np.asarray(elevation_m, dtype=float),
    )
    kwargs = {
        k: payload[k]
        for k in (
            "inner_diameter_m",
            "wall_thickness_m",
            "roughness_m",
            "u_value_W_m2K",
            "ambient_temperature_C",
            "smoothing_window_m",
            "segment_target_length_m",
        )
        if k in payload
    }
    result = process_bathymetry(raw, **kwargs)
    out = {
        "pipes": [p.model_dump(mode="json") for p in result.pipes],
        "n_segments": len(result.pipes),
        "total_length_m": float(sum(p.length_m for p in result.pipes)),
        "max_inclination_deg": float(
            max(abs(p.inclination_deg) for p in result.pipes)
        ),
        "min_elevation_m": float(result.smoothed.elevation_m.min()),
        "max_elevation_m": float(result.smoothed.elevation_m.max()),
        "smoothed_preview": [
            [float(d), float(z)]
            for d, z in zip(
                result.smoothed.distance_m[:5],
                result.smoothed.elevation_m[:5],
                strict=False,
            )
        ],
        "as_built_preview": [
            [float(d), float(z)]
            for d, z in zip(
                result.as_built_nodes.distance_m[:5],
                result.as_built_nodes.elevation_m[:5],
                strict=False,
            )
        ],
    }
    _write_json(out, args.out)
    return 0


def _cmd_fetch_bathymetry(args: argparse.Namespace) -> int:
    payload = _read_json(args.input_path)
    if not isinstance(payload, dict):
        raise ValueError(
            "input must be a JSON object with at least a `waypoints` array."
        )
    waypoints_raw = payload.get("waypoints")
    if not isinstance(waypoints_raw, list) or len(waypoints_raw) < 2:
        raise ValueError(
            "input.waypoints must be a list of at least 2 "
            "{longitude_deg, latitude_deg} objects."
        )
    waypoints = [
        Waypoint(
            longitude_deg=float(w["longitude_deg"]),
            latitude_deg=float(w["latitude_deg"]),
        )
        for w in waypoints_raw
    ]
    spacing_m = float(payload.get("spacing_m", 100.0))
    backend = payload.get("backend", "emodnet+opentopodata")
    sampler = build_sampler(
        backend,
        dataset=payload.get("dataset"),
        raster_path=payload.get("raster_path"),
        rate_limit_s=payload.get("rate_limit_s"),
        timeout_s=payload.get("timeout_s"),
        band=payload.get("band"),
    )
    result = fetch_bathymetry(waypoints, sampler, spacing_m=spacing_m)
    out = {
        "process_bathymetry_input": result.to_process_input(),
        "meta": result.meta(),
    }
    _write_json(out, args.out)
    return 0


def _cmd_identify_critical(args: argparse.Namespace) -> int:
    profile = ProductionProfile.from_json(args.profile_path)
    base_case = _read_json(args.case_path)
    top_k = args.top_k if args.top_k is not None else DEFAULT_SCREEN_TOP_K
    if top_k <= 0:
        top_k = None
    report = identify_critical(
        profile,
        base_case,
        mixture_density_kg_m3=args.rho,
        mixture_viscosity_pa_s=args.mu,
        top_k=top_k,
        service=args.service,
    )
    payload = {
        "profile_name": profile.name,
        "selected": list(report.selected),
        "reasons": {n: list(rs) for n, rs in report.reasons.items()},
        "screened_metrics": report.screened_metrics,
        "top_k_applied": report.top_k_applied,
    }
    _write_json(payload, args.out)
    return 0


def _cmd_run_profile(
    args: argparse.Namespace, *, adapter: OlgaAdapter | None = None
) -> int:
    profile = ProductionProfile.from_json(args.profile_path)
    base_case = _read_json(args.case_path)
    if args.workdir is not None:
        wd = Path(args.workdir)
    else:
        wd = _DEFAULT_RUNS_ROOT / _safe_segment(profile.name)
    selected_names: list[str] | None = None
    critical_report = None
    if args.only_critical:
        if args.rho is None or args.mu is None:
            raise ValueError(
                "--only-critical requires --rho and --mu to drive the screen."
            )
        critical_report = identify_critical(
            profile,
            base_case,
            mixture_density_kg_m3=args.rho,
            mixture_viscosity_pa_s=args.mu,
            top_k=args.top_k if args.top_k is not None else DEFAULT_SCREEN_TOP_K,
            service=args.service,
        )
        selected_names = list(critical_report.selected)
    runner_adapter = adapter if adapter is not None else _live_adapter()
    result = run_profile(
        profile,
        base_case,
        runner_adapter,
        wd,
        point_names=selected_names,
        confirm=args.confirm,
        max_workers=args.workers,
    )
    # Persist standard side files alongside the per-point case dirs.
    out_json = wd / "profile_result.json"
    out_json.write_text(json.dumps(result.to_dict(), indent=2), encoding="utf-8")
    write_summary_csv(result, wd / "summary.csv")
    write_profile_report(
        result,
        profile,
        critical_report,
        wd / "report.md",
        assumptions={
            "mixture_density_kg_m3": args.rho,
            "mixture_viscosity_pa_s": args.mu,
        }
        if args.rho is not None and args.mu is not None
        else None,
    )
    if args.plots:
        try:
            plot_profile(result, profile, wd / "plots")
        except Exception as exc:  # noqa: BLE001 — plotting is best-effort
            sys.stderr.write(
                json.dumps(
                    {"warning": "plot_profile failed", "message": str(exc)}
                )
                + "\n"
            )
    if args.out == "auto":
        out_path = str(out_json)
    else:
        out_path = args.out
    _write_json(result.to_dict(), out_path)
    sys.stderr.write(
        f"[profile {result.profile_name}] points: ok={result.n_ok} "
        f"failed={result.n_failed} (per-point details in result.json files "
        f"under {wd})\n"
    )
    sys.stderr.flush()
    return 0 if result.n_failed == 0 else 1


def _cmd_read_array(args: argparse.Namespace) -> int:
    p = Path(args.path)
    if not p.exists():
        raise FileNotFoundError(f"array file not found: {args.path}")
    if args.start < 0:
        raise ValueError("start must be >= 0.")
    count = max(0, min(int(args.count), 5000))
    rows: list[list[float | None]] = []
    total = 0
    with p.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.reader(fh)
        header = next(reader, [])
        for i, row in enumerate(reader):
            total += 1
            if i < args.start or len(rows) >= count:
                continue
            rows.append([_to_float(v) for v in row])
    out = {
        "path": str(p),
        "columns": header,
        "n_rows": total,
        "start": args.start,
        "count": len(rows),
        "rows": rows,
    }
    _write_json(out, args.out)
    return 0


def _split_csv(value: str | None) -> list[str]:
    if not value:
        return []
    return [item.strip() for item in value.split(",") if item.strip()]


def _cmd_wave_status(args: argparse.Namespace) -> int:
    workdir = Path(args.workdir)
    if not workdir.is_dir():
        raise FileNotFoundError(f"workdir not found: {args.workdir}")
    status = wave_status(workdir)
    payload = json.loads(status.model_dump_json())
    _write_json(payload, args.out)
    return 0


def _cmd_wave_wait(args: argparse.Namespace) -> int:
    workdir = Path(args.workdir)
    if not workdir.is_dir():
        raise FileNotFoundError(f"workdir not found: {args.workdir}")
    result = wave_wait(
        workdir,
        until=args.until,
        timeout_s=args.timeout,
        poll_interval_s=args.poll_interval,
    )
    payload = json.loads(result.model_dump_json())
    _write_json(payload, args.out)
    return 0


def _cmd_check_numerics(args: argparse.Namespace) -> int:
    case_dir = Path(args.case_dir)
    if not case_dir.is_dir():
        raise FileNotFoundError(f"case dir not found: {args.case_dir}")
    health = evaluate_numerics(case_dir)
    payload = json.loads(health.model_dump_json())
    out = args.out
    if out == "auto":
        out = str(case_dir / "numerics.json")
    _write_json(payload, out)
    return 0


def _cmd_log_usage(args: argparse.Namespace) -> int:
    if args.from_json is not None:
        record = _read_json(args.from_json)
        if not isinstance(record, dict):
            raise ValueError("--from-json payload must be a JSON object.")
        if args.project is not None:
            record["project"] = args.project
        if args.scope is not None:
            record["scope"] = args.scope
        if args.recipe is not None:
            record["recipe"] = args.recipe
        if args.notes is not None:
            record["notes"] = args.notes
        if args.rules:
            record["rules"] = _split_csv(args.rules)
        if args.tools:
            record["tools"] = _split_csv(args.tools)
    else:
        if not args.project or not args.scope:
            raise ValueError(
                "log-usage requires --project and --scope (or --from-json)."
            )
        record = {
            "project": args.project,
            "scope": args.scope,
            "recipe": args.recipe,
            "rules": _split_csv(args.rules),
            "tools": _split_csv(args.tools),
        }
        if args.notes is not None:
            record["notes"] = args.notes
    root = Path(args.root) if args.root else None
    target = log_usage(record, root=root)
    _write_json({"ok": True, "path": str(target)}, args.out)
    return 0


def _cmd_lessons_index(args: argparse.Namespace) -> int:
    index = scan_lessons(
        Path(args.runs_root) if args.runs_root else _DEFAULT_RUNS_ROOT,
        focus=args.focus,
        max_chars=args.max_chars,
        max_snippets_per_file=args.max_snippets_per_file,
    )
    _write_json(index.model_dump(mode="json"), args.out)
    return 0


# ---------------------------------------------------------------------------
# Argparse plumbing
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fabot",
        description=(
            "FA Bot CLI — mirrors the fabot MCP tools for use without MCP. "
            "Each subcommand consumes JSON and emits JSON; schemas match "
            "the MCP server."
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    rc = sub.add_parser(
        "run-case",
        help=(
            "Run one OLGA case from a CaseSpec JSON file. Steady by default; "
            "transient if the CaseSpec carries a 'transient' block."
        ),
    )
    rc.add_argument("case_path", help="Path to CaseSpec JSON (or '-' for stdin).")
    rc.add_argument(
        "--workdir",
        default=None,
        help="Directory for OLGA artifacts. Default: runs/<case-name>/.",
    )
    rc.add_argument(
        "--out",
        default="auto",
        help=(
            "Where to write the CaseResult JSON. 'auto' (default) writes "
            "<workdir>/result.json. '-' streams to stdout."
        ),
    )

    es = sub.add_parser(
        "estimate-pressure-drop",
        help="Single-phase Darcy–Weisbach pressure-drop estimate.",
    )
    es.add_argument("case_path", help="Path to CaseSpec JSON (or '-' for stdin).")
    es.add_argument("--rho", type=float, required=True, help="Bulk density [kg/m^3].")
    es.add_argument("--mu", type=float, required=True, help="Bulk dynamic viscosity [Pa*s].")
    es.add_argument("--out", default="-", help="Output path. Default: stdout.")

    pb = sub.add_parser(
        "process-bathymetry",
        help="Smooth + resample a seabed survey into PipeSpec items.",
    )
    pb.add_argument(
        "input_path",
        help=(
            "Path to JSON with at least {distance_m: [...], elevation_m: "
            "[...]}. May also carry the optional pipeline / processing "
            "kwargs."
        ),
    )
    pb.add_argument("--out", default="-", help="Output path. Default: stdout.")

    fb = sub.add_parser(
        "fetch-bathymetry",
        help=(
            "Sample seabed elevation along a polyline of (lon, lat) "
            "waypoints from an open-source backend."
        ),
    )
    fb.add_argument(
        "input_path",
        help=(
            "Path to JSON with {waypoints: [{longitude_deg, latitude_deg}, "
            "...], spacing_m?, backend?, dataset?, raster_path?, "
            "rate_limit_s?, timeout_s?}. backend defaults to "
            "'emodnet+opentopodata' (EMODnet primary, OpenTopoData/GEBCO "
            "global fallback); other choices: 'emodnet', 'opentopodata', "
            "'local-raster' (local GeoTIFF/NetCDF via rasterio)."
        ),
    )
    fb.add_argument("--out", default="-", help="Output path. Default: stdout.")

    ra = sub.add_parser(
        "read-array",
        help="Paged read of a profile/trend CSV side file.",
    )
    ra.add_argument("path", help="ArrayRef.path from a CaseResult.")
    ra.add_argument("--start", type=int, default=0, help="First row (0-indexed). Default 0.")
    ra.add_argument("--count", type=int, default=200, help="Rows to return. Hard cap 5000.")
    ra.add_argument("--out", default="-", help="Output path. Default: stdout.")

    ic = sub.add_parser(
        "identify-critical",
        help=(
            "Screen a production profile (no OLGA) and emit the "
            "critical-case shortlist."
        ),
    )
    ic.add_argument("profile_path", help="Path to a ProductionProfile JSON.")
    ic.add_argument("case_path", help="Path to the base CaseSpec JSON.")
    ic.add_argument("--rho", type=float, required=True, help="Bulk density [kg/m^3].")
    ic.add_argument("--mu", type=float, required=True, help="Bulk viscosity [Pa*s].")
    ic.add_argument(
        "--top-k",
        type=int,
        default=None,
        help=(
            f"Cap on the shortlist size (default {DEFAULT_SCREEN_TOP_K}; "
            "pass 0 to disable)."
        ),
    )
    ic.add_argument(
        "--service",
        default=None,
        help=(
            "Plausibility-band tag (single_phase_oil | single_phase_gas | "
            "multiphase_oil_dom | multiphase_gas_dom). Auto-detected from "
            "the base case GMF when omitted."
        ),
    )
    ic.add_argument("--out", default="-", help="Output path. Default: stdout.")

    rp = sub.add_parser(
        "run-profile",
        help=(
            "Materialise and run every selected operating point in a "
            "production profile through OLGA."
        ),
    )
    rp.add_argument("profile_path", help="Path to a ProductionProfile JSON.")
    rp.add_argument("case_path", help="Path to the base CaseSpec JSON.")
    rp.add_argument(
        "--workdir",
        default=None,
        help="Directory for per-point subdirs. Default: runs/<profile-name>/.",
    )
    rp.add_argument(
        "--only-critical",
        action="store_true",
        help="Run only the points selected by identify-critical.",
    )
    rp.add_argument(
        "--rho",
        type=float,
        default=None,
        help="Bulk density for the screen [kg/m^3]. Required with --only-critical.",
    )
    rp.add_argument(
        "--mu",
        type=float,
        default=None,
        help="Bulk viscosity for the screen [Pa*s]. Required with --only-critical.",
    )
    rp.add_argument(
        "--top-k",
        type=int,
        default=None,
        help=f"Screen cap when --only-critical (default {DEFAULT_SCREEN_TOP_K}).",
    )
    rp.add_argument(
        "--service",
        default=None,
        help="Plausibility-band tag (see identify-critical --service).",
    )
    rp.add_argument(
        "--confirm",
        action="store_true",
        help="Override the 30-case hard cap (after user acknowledgement).",
    )
    rp.add_argument(
        "--workers",
        type=int,
        default=1,
        help=(
            "Number of OLGA cases to run concurrently. Default 1 "
            "(sequential). Raise only after confirming OLGA license "
            "headroom for concurrent opi.exe sessions."
        ),
    )
    rp.add_argument(
        "--no-plots",
        dest="plots",
        action="store_false",
        default=True,
        help="Skip writing the plots/ subdir.",
    )
    rp.add_argument(
        "--out",
        default="auto",
        help=(
            "Where to write the ProfileResult JSON. 'auto' (default) writes "
            "<workdir>/profile_result.json. '-' streams to stdout."
        ),
    )

    rch = sub.add_parser(
        "run-chain",
        help=(
            "Run a sequence of OLGA cases that share a global timeline, "
            "with each case restarting from the previous one's .rsw."
        ),
    )
    rch.add_argument("chain_path", help="Path to ChainSpec JSON (or '-' for stdin).")
    rch.add_argument(
        "--workdir-root",
        default=None,
        help=(
            "Directory under which per-case subdirs and stitched CSVs land. "
            "Default: runs/<chain-name>/."
        ),
    )
    rch.add_argument(
        "--out",
        default="auto",
        help=(
            "Where to write the ChainResult JSON. 'auto' (default) writes "
            "<workdir-root>/chain_result.json. '-' streams to stdout."
        ),
    )

    rw = sub.add_parser(
        "run-wave",
        help=(
            "Run an explicit list of CaseSpecs under one wave dir. "
            "Library replacement for the legacy run_wave_template.py "
            "shell-out pattern."
        ),
    )
    rw.add_argument("wave_path", help="Path to WaveSpec JSON (or '-' for stdin).")
    rw.add_argument(
        "--workdir",
        default=None,
        help=(
            "Wave root dir. Each case lands in <workdir>/<safe(name)>/. "
            "Default: runs/<wave-name>/."
        ),
    )
    rw.add_argument(
        "--workers",
        type=int,
        default=1,
        help=(
            "Max concurrent OLGA cases. Default 1 (sequential). Raise "
            "only after confirming OLGA license headroom."
        ),
    )
    rw.add_argument(
        "--out",
        default="auto",
        help=(
            "Where to write the WaveResult JSON. 'auto' (default) writes "
            "<workdir>/wave_result.json. '-' streams to stdout."
        ),
    )

    # --- scope lifecycle ---------------------------------------------------
    def _add_scope_common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--project", required=True, help="Project name.")
        p.add_argument("--scope", required=True, help="Scope name.")
        p.add_argument(
            "--runs-root",
            default=None,
            help=f"Runs root. Default: {_DEFAULT_RUNS_ROOT}.",
        )
        p.add_argument(
            "--out",
            default="-",
            help="Where to write the manifest JSON. Default: stdout.",
        )

    so = sub.add_parser(
        "scope-open",
        help=(
            "Open (or reopen) a study scope. Atomically writes "
            "scope.json under runs/<project>/<scope>/ and creates "
            "project.json if absent. Idempotent for already-open scopes."
        ),
    )
    _add_scope_common(so)
    so.add_argument("--recipe", default=None, help="Recipe letter (A-K).")
    so.add_argument("--goal", default=None, help="One-line study goal.")
    so.add_argument("--description", default=None, help="Project description.")
    so.add_argument(
        "--reopen",
        action="store_true",
        help="Permit reopening a closed/aborted scope.",
    )

    sc = sub.add_parser(
        "scope-close",
        help=(
            "Close a study scope. Stamps closed_at and (optionally) a "
            "summary into scope.json. Outcome may be 'closed' (default) "
            "or 'aborted'."
        ),
    )
    _add_scope_common(sc)
    sc.add_argument("--summary", default=None, help="Closing summary.")
    sc.add_argument(
        "--outcome",
        default="closed",
        choices=["closed", "aborted"],
        help="Scope outcome. Default: closed.",
    )

    ss = sub.add_parser(
        "scope-status",
        help=(
            "Read the current scope.json under runs/<project>/<scope>/ "
            "and print the manifest. Exit 1 if no scope.json exists."
        ),
    )
    _add_scope_common(ss)

    rs = sub.add_parser(
        "relevance-status",
        help=(
            "Read relevance.json for a scope/wave key. Missing sidecars "
            "return the default current record."
        ),
    )
    rs.add_argument(
        "--key",
        required=True,
        help="Scope or wave key: <project>/<scope> or <project>/<scope>/<wave>.",
    )
    rs.add_argument(
        "--runs-root",
        default=None,
        help="Root runs directory. Default: ./runs.",
    )
    rs.add_argument("--out", default="-", help="Output path. Default: stdout.")

    rset = sub.add_parser(
        "relevance-set",
        help=(
            "Write relevance.json for a scope/wave key. Use this instead "
            "of hand-editing curation sidecars."
        ),
    )
    rset.add_argument(
        "--key",
        required=True,
        help="Scope or wave key: <project>/<scope> or <project>/<scope>/<wave>.",
    )
    rset.add_argument(
        "--state",
        choices=[
            "current",
            "reference",
            "superseded",
            "outdated",
            "invalidated",
            "archived",
        ],
        default=None,
        help="Relevance state. Missing preserves the existing state.",
    )
    rset.add_argument(
        "--tag",
        action="append",
        default=None,
        help="Tag to store on the sidecar. Repeat for multiple tags.",
    )
    rset.add_argument("--reason", default=None, help="Human-readable curation reason.")
    rset.add_argument(
        "--superseded-by",
        action="append",
        default=None,
        help="Key that supersedes this item. Repeat for multiple keys.",
    )
    rset.add_argument(
        "--supersedes",
        action="append",
        default=None,
        help="Key superseded by this item. Repeat for multiple keys.",
    )
    rset.add_argument(
        "--derived-from",
        action="append",
        default=None,
        help="Key this item was derived from. Repeat for multiple keys.",
    )
    rset.add_argument("--updated-by", default=None, help="Actor label for audit metadata.")
    rset.add_argument(
        "--runs-root",
        default=None,
        help="Root runs directory. Default: ./runs.",
    )
    rset.add_argument("--out", default="-", help="Output path. Default: stdout.")

    ra = sub.add_parser(
        "relevance-audit",
        help=(
            "Read-only project curation audit. Flags hidden items missing "
            "reasons or supersession targets."
        ),
    )
    ra.add_argument("--project", required=True, help="Project slug to audit.")
    ra.add_argument(
        "--runs-root",
        default=None,
        help="Root runs directory. Default: ./runs.",
    )
    ra.add_argument("--out", default="-", help="Output path. Default: stdout.")

    vn = sub.add_parser(
        "validate-network",
        help=(
            "Cheap (no OLGA) validation of a CaseSpec's network block. "
            "Returns ok/error report + summary."
        ),
    )
    vn.add_argument("case_path", help="Path to CaseSpec JSON (or '-' for stdin).")
    vn.add_argument("--out", default="-", help="Output path. Default: stdout.")

    cc = sub.add_parser(
        "continue-case",
        help=(
            "Restart a finished steady case for additional dynamic time "
            "(rescue path for cases found undersized on end_time_s after "
            "the fact). Skips the OLGA STEADYSTATE re-seed by reading "
            "the original case's .rsw."
        ),
    )
    cc.add_argument(
        "case_dir",
        help="Path to the original case dir (must contain case.json + result.json).",
    )
    cc.add_argument(
        "--extra-time-s", type=float, required=True,
        help="Additional dynamic integration horizon [s].",
    )
    cc.add_argument(
        "--workdir", default=None,
        help=(
            "Where the continuation lands. Default: <case_dir>-cont/ "
            "alongside the original."
        ),
    )
    cc.add_argument(
        "--out", default="auto",
        help=(
            "Where to write the new CaseResult JSON. 'auto' (default) "
            "writes <workdir>/result.json. '-' streams to stdout."
        ),
    )

    ws = sub.add_parser(
        "wave-status",
        help=(
            "Read a wave.manifest.json (written by run-profile / "
            "run-chain) and report per-case status (queued / running / "
            "ok / failed) plus aggregate counts. Designed for polling "
            "a wave that was launched with run_in_terminal mode=async "
            "\u2014 calling this never re-launches OLGA."
        ),
    )
    ws.add_argument(
        "workdir",
        help="Wave root dir (the one that holds wave.manifest.json).",
    )
    ws.add_argument(
        "--out",
        default="-",
        help="Where to write the WaveStatus JSON. Default: stdout.",
    )

    ww = sub.add_parser(
        "wave-wait",
        help=(
            "Block until a wave makes progress, finishes, or times out. "
            "Read-only long-poll wrapper around wave-status \u2014 the "
            "FA agent's anti-zoning-out primitive. Safe to call against "
            "an in-flight async wave; never sends signals to OLGA."
        ),
    )
    ww.add_argument(
        "workdir",
        help="Wave root dir (the one that holds wave.manifest.json).",
    )
    ww.add_argument(
        "--until",
        choices=["next-case", "all-done"],
        default="next-case",
        help=(
            "'next-case' (default) returns as soon as any case "
            "transitions into ok/failed compared to the entry baseline. "
            "'all-done' waits until every planned case is terminal."
        ),
    )
    ww.add_argument(
        "--timeout",
        type=float,
        default=90.0,
        help=(
            "Hard cap on wall-clock seconds to wait. Default 90 s. "
            "Use 0 for a single non-blocking snapshot."
        ),
    )
    ww.add_argument(
        "--poll-interval",
        type=float,
        default=2.0,
        help="Seconds between manifest reads. Default 2 s.",
    )
    ww.add_argument(
        "--out",
        default="-",
        help="Where to write the WaveWaitResult JSON. Default: stdout.",
    )

    cn = sub.add_parser(
        "check-numerics",
        help=(
            "Post-hoc numerics health check on a finished OLGA case dir. "
            "Reads .out / .olgalog / .live.log artefacts already on disk "
            "and emits a NumericsHealth verdict (ok/warn/fail/unknown) "
            "plus parsed scalars and verbatim TIME STEP / TIMING / Mass "
            "error excerpts. Does not invoke OLGA."
        ),
    )
    cn.add_argument(
        "case_dir",
        help="Path to a case dir produced by run-case / run-profile / run-chain.",
    )
    cn.add_argument(
        "--out",
        default="auto",
        help=(
            "Where to write the NumericsHealth JSON. 'auto' (default) "
            "writes <case_dir>/numerics.json. '-' streams to stdout."
        ),
    )

    lu = sub.add_parser(
        "log-usage",
        help=(
            "Append a self-reported usage record (which instruction packs "
            "and which fabot tools were consulted in this scope) to the "
            "global usage.jsonl. Called by the FA Expert agent at the end "
            "of each scope; safe to invoke from anywhere."
        ),
    )
    lu.add_argument("--project", default=None, help="Project slug (e.g. 'gas-in-the-north').")
    lu.add_argument("--scope", default=None, help="Scope slug (e.g. 'blowdown').")
    lu.add_argument(
        "--recipe", default=None,
        help="Recipe code (A–J) or short label, if applicable.",
    )
    lu.add_argument(
        "--rules", default=None,
        help=(
            "Comma-separated instruction-pack tags consulted, e.g. "
            "'fa-workflow,fa-recipes:H,fa-heuristics:hydrate'."
        ),
    )
    lu.add_argument(
        "--tools", default=None,
        help=(
            "Comma-separated fabot CLI subcommand / MCP tool names "
            "actually invoked, e.g. 'run-case,run-chain,estimate-pressure-drop'."
        ),
    )
    lu.add_argument("--notes", default=None, help="Free-form note (one line).")
    lu.add_argument(
        "--from-json", default=None,
        help=(
            "Read the full record from a JSON file (or '-' for stdin). "
            "CLI flags override matching keys in the payload."
        ),
    )
    lu.add_argument(
        "--root", default=None,
        help=f"Override the telemetry root. Default: {DEFAULT_USAGE_ROOT}.",
    )
    lu.add_argument("--out", default="-", help="Where to write the ack JSON. Default: stdout.")

    lessons = sub.add_parser(
        "lessons-index",
        help=(
            "Read generated runs/**/lessons-learned.md files and emit a "
            "compact JSON index. Use --focus implementation before code, "
            "docs, dashboard, schema, or instruction changes."
        ),
    )
    lessons.add_argument(
        "--runs-root",
        default=None,
        help=f"Runs root. Default: {_DEFAULT_RUNS_ROOT}.",
    )
    lessons.add_argument(
        "--focus",
        choices=["all", "implementation"],
        default="implementation",
        help=(
            "Snippet filter. 'implementation' keeps code/tooling/docs/"
            "instruction follow-up candidates; 'all' includes every "
            "markdown block. Default: implementation."
        ),
    )
    lessons.add_argument(
        "--max-chars",
        type=int,
        default=1200,
        help="Maximum characters per snippet. Default 1200.",
    )
    lessons.add_argument(
        "--max-snippets-per-file",
        type=int,
        default=20,
        help="Maximum snippets returned per lessons file. Default 20.",
    )
    lessons.add_argument("--out", default="-", help="Output path. Default: stdout.")

    return parser


_HANDLERS = {
    "run-case": _cmd_run_case,
    "estimate-pressure-drop": _cmd_estimate_pressure_drop,
    "process-bathymetry": _cmd_process_bathymetry,
    "fetch-bathymetry": _cmd_fetch_bathymetry,
    "read-array": _cmd_read_array,
    "run-chain": _cmd_run_chain,
    "run-wave": _cmd_run_wave,
    "scope-open": _cmd_scope_open,
    "scope-close": _cmd_scope_close,
    "scope-status": _cmd_scope_status,
    "relevance-status": _cmd_relevance_status,
    "relevance-set": _cmd_relevance_set,
    "relevance-audit": _cmd_relevance_audit,
    "identify-critical": _cmd_identify_critical,
    "run-profile": _cmd_run_profile,
    "validate-network": _cmd_validate_network,
    "continue-case": _cmd_continue_case,
    "check-numerics": _cmd_check_numerics,
    "wave-status": _cmd_wave_status,
    "wave-wait": _cmd_wave_wait,
    "log-usage": _cmd_log_usage,
    "lessons-index": _cmd_lessons_index,
}


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    handler = _HANDLERS[args.command]
    try:
        return handler(args)
    except Exception as exc:  # noqa: BLE001 — surface every error as JSON on stderr
        sys.stderr.write(
            json.dumps({"error": type(exc).__name__, "message": str(exc)}) + "\n"
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
