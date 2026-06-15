"""Derived-case builders.

The pattern from ``runs/blowdown-B/build_cases.py`` and
``runs/cooldown-shortlist/build_cases.py`` is: take an existing
``case.json``, deep-copy the pipes and fluid path, mutate the
boundary / transient / valve blocks, and write a new ``case.json``.
The mutation is mostly bookkeeping (deep copies, dict rebuilds) and
where most of the per-study build script's lines come from.

This module collapses the bookkeeping into four composable helpers:

- :func:`clone_case` — deep-copy a case dict from disk and apply
  shallow edits (name change, boundary tweaks, etc.).
- :func:`with_transient` — attach (or replace) the ``transient`` block.
- :func:`with_valve` — append a :class:`fabot.olga.case_runner.ValveSpec` dict.
- :func:`with_leak` — append a :class:`fabot.olga.case_runner.LeakSpec` dict.
- :func:`with_hydrate_curve` — attach a :class:`HydrateCurve` dict.

Each helper returns a **new** case dict (never mutates its input)
and validates the result by round-tripping through
:class:`fabot.olga.case_runner.CaseSpec`. That round-trip is what makes the
helpers refuse to emit invalid combinations — the empty-trends
defect, the NODE-PARAMETERS list-length rule, missing scalar
stations, etc. all surface as Pydantic validation errors before any
file is written.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Iterable

from fabot.olga.case_runner import CaseSpec
from fabot.tools.hydrate_evaluator import HydrateCurve


def _validated(case: dict[str, Any]) -> dict[str, Any]:
    """Round-trip through :class:`CaseSpec` to enforce the schema rules.

    Returns the dict unchanged if validation passes; raises the
    underlying Pydantic ``ValidationError`` otherwise. We do not
    return the model itself — every helper is dict-in / dict-out so
    the caller can keep composing.
    """
    CaseSpec.model_validate(case)
    return case


def clone_case(
    src: Path | str | dict[str, Any],
    *,
    name: str | None = None,
    boundary: dict[str, Any] | None = None,
    end_time_s: float | None = None,
    pipe_overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Deep-copy an existing case dict and apply shallow edits.

    Parameters
    ----------
    src
        Either a path to a ``case.json`` file or an in-memory case dict.
    name
        Optional new ``name`` (otherwise inherits the source name).
    boundary
        If given, applies the v1-style shorthand override: any of
        ``inlet_mass_flow_kg_s`` / ``inlet_temperature_C`` /
        ``inlet_gas_mass_fraction`` set on the dict are written onto
        the **only** MASSFLOW source, and ``outlet_pressure_pa`` is
        written onto the **only** PRESSURE node. Multi-source /
        multi-outlet overrides land in Phase 6 — pass a fully edited
        ``network`` block directly until then.
    end_time_s
        Optional override.
    pipe_overrides
        Apply the same ``key=value`` edits to **every** pipe in the
        first branch (Phase 1 single-branch shortcut). Used for grid
        sweeps (``inner_diameter_m=0.12``, ``u_value_W_m2K=2.5``).
        Use direct dict mutation for per-pipe edits.

    Returns the new case dict, validated.
    """
    if isinstance(src, (str, Path)):
        case = json.loads(Path(src).read_text())
    else:
        case = copy.deepcopy(src)

    if name is not None:
        case["name"] = name
    if boundary is not None:
        _apply_boundary_shorthand(case, boundary)
    if end_time_s is not None:
        case["end_time_s"] = float(end_time_s)
    if pipe_overrides:
        branches = (case.get("network") or {}).get("branches") or []
        for branch in branches:
            for pipe in branch.get("pipes", []):
                for k, v in pipe_overrides.items():
                    pipe[k] = v

    return _validated(case)


def _apply_boundary_shorthand(case: dict[str, Any], boundary: dict[str, Any]) -> None:
    """Translate the legacy four-field ``boundary`` dict onto ``case.network``.

    Single-source / single-pressure-node only — multi-X support arrives
    with Phase 6's per-source profile overrides.
    """
    network = case.get("network")
    if not isinstance(network, dict):
        raise ValueError(
            "clone_case(boundary=...): case has no `network` block to "
            "apply the shorthand override against."
        )
    sources = network.get("sources") or []
    massflow = [
        s for s in sources if (s.get("kind") or "massflow") == "massflow"
    ]
    if len(massflow) != 1:
        raise ValueError(
            f"clone_case boundary shorthand needs exactly one MASSFLOW "
            f"source on the case (got {len(massflow)}); use a direct "
            "network override for multi-source cases."
        )
    src_dict = massflow[0]
    if "inlet_mass_flow_kg_s" in boundary:
        src_dict["mass_flow_kg_s"] = boundary["inlet_mass_flow_kg_s"]
    if "inlet_temperature_C" in boundary:
        src_dict["temperature_C"] = boundary["inlet_temperature_C"]
    if "inlet_gas_mass_fraction" in boundary:
        src_dict["gas_mass_fraction"] = boundary["inlet_gas_mass_fraction"]

    if "outlet_pressure_pa" in boundary:
        pressure_nodes = [
            n for n in network.get("nodes", []) if n.get("kind") == "pressure"
        ]
        if len(pressure_nodes) != 1:
            raise ValueError(
                f"clone_case boundary shorthand needs exactly one PRESSURE "
                f"node (got {len(pressure_nodes)})."
            )
        pressure_nodes[0]["pressure_pa"] = boundary["outlet_pressure_pa"]


def with_transient(
    case: dict[str, Any],
    *,
    schedule: list[dict[str, Any]],
    kpis: list[dict[str, Any]] | None = None,
    profile_snapshots_s: Iterable[float] | None = None,
) -> dict[str, Any]:
    """Attach (or replace) the ``transient`` block on ``case``.

    Returns a new dict; ``case`` is not mutated.
    """
    out = copy.deepcopy(case)
    block: dict[str, Any] = {"schedule": list(schedule)}
    if kpis is not None:
        block["kpis"] = list(kpis)
    if profile_snapshots_s is not None:
        block["profile_snapshots_s"] = sorted(set(profile_snapshots_s))
    out["transient"] = block
    return _validated(out)


def with_valve(
    case: dict[str, Any],
    *,
    location: str = "outlet",
    schedule: list[dict[str, float]],
    stroke_time_s: float = 1.0,
    diameter_m: float | None = None,
) -> dict[str, Any]:
    """Append one :class:`fabot.olga.case_runner.ValveSpec` dict to ``case.valves``.

    The first schedule row must have ``time_s == 0`` (validator
    enforces); a typical use is ``[{"time_s": 0, "opening": 1.0},
    {"time_s": 60, "opening": 0.0}]`` for a shut-in.
    """
    out = copy.deepcopy(case)
    valves = list(out.get("valves") or [])
    valve: dict[str, Any] = {
        "location": location,
        "stroke_time_s": float(stroke_time_s),
        "schedule": list(schedule),
    }
    if diameter_m is not None:
        valve["diameter_m"] = float(diameter_m)
    valves.append(valve)
    out["valves"] = valves
    return _validated(out)


def with_leak(
    case: dict[str, Any],
    *,
    label: str = "LEAK-1",
    location: str = "outlet",
    diameter_m: float,
    backpressure_pa: float,
    schedule: list[dict[str, float]],
    discharge_coefficient: float = 1.0,
    stroke_time_s: float = 1.0,
) -> dict[str, Any]:
    """Append one :class:`fabot.olga.case_runner.LeakSpec` dict to ``case.leaks``.

    The first schedule row must have ``time_s == 0`` (validator
    enforces). A typical blowdown idiom is
    ``[{"time_s": 0, "opening": 0.0}, {"time_s": 30, "opening": 1.0}]``
    paired with ``stroke_time_s=30.0`` and ``backpressure_pa`` set to
    the flare-header pressure.
    """
    out = copy.deepcopy(case)
    leaks = list(out.get("leaks") or [])
    leak: dict[str, Any] = {
        "label": label,
        "location": location,
        "diameter_m": float(diameter_m),
        "backpressure_pa": float(backpressure_pa),
        "discharge_coefficient": float(discharge_coefficient),
        "stroke_time_s": float(stroke_time_s),
        "schedule": list(schedule),
    }
    leaks.append(leak)
    out["leaks"] = leaks
    return _validated(out)


def with_hydrate_curve(
    case: dict[str, Any],
    curve: HydrateCurve | dict[str, Any],
) -> dict[str, Any]:
    """Attach a :class:`HydrateCurve` to ``case.hydrate_curve``.

    Accepts either a ``HydrateCurve`` instance or its dict form. The
    post-processor (in :func:`fabot.olga.case_runner.run_case`) requires a
    transient run with a parsable ``.ppl`` to actually compute the
    margin grid; on a steady run the field is silently ignored.
    """
    out = copy.deepcopy(case)
    if isinstance(curve, HydrateCurve):
        # mode='json' so paths/tuples become JSON-friendly types.
        out["hydrate_curve"] = curve.model_dump(mode="json")
    else:
        out["hydrate_curve"] = copy.deepcopy(curve)
    return _validated(out)


def write_case(case: dict[str, Any], path: Path | str) -> Path:
    """Validate ``case`` one more time and write it as JSON.

    The double-validation (here plus inside each helper) is cheap and
    catches any direct mutation the caller did between helper calls.
    Returns the absolute output path.
    """
    out_path = Path(path)
    _validated(case)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(case, indent=2))
    return out_path.resolve()


__all__ = [
    "clone_case",
    "with_transient",
    "with_valve",
    "with_leak",
    "with_hydrate_curve",
    "write_case",
]
