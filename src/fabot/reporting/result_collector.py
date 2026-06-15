"""Walk a study directory and join inputs with outputs into flat records.

Replaces the ``gather()`` / ``collect()`` functions duplicated across
``runs/sine-bathy-5km-opt/{evaluate,plot,final_compare}.py`` and
``runs/blowdown-B/summarize.py``. Each :class:`CaseRecord` is a flat
dict-shaped object joining design inputs (ID, U, flow, fluid label),
operating point (boundary), and result outputs (KPIs, scalar values,
status) — the units that every feasibility / scoreboard step needs.

Discovery follows two patterns:

- **Flat layout** (cooldown-shortlist, blowdown-B):
  ``runs/<slug>/<case-name>/{case.json,result.json}``.
- **Wave layout** (Playbook F):
  ``runs/<slug>/wave-<N>/<case-name>/{case.json,result.json}``.

:func:`walk_cases` handles the flat layout; :func:`walk_waves`
handles the wave layout and tags each record with its wave index.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

from fabot.tools import case_result_reader as io
from fabot.tools import kpi_calculator as kpis


@dataclass(frozen=True)
class CaseRecord:
    """One row of the flat per-study table.

    ``inputs`` and ``outputs`` carry the raw dicts (``case.json`` and
    ``result.json``) for callers that need fields beyond the
    derived attributes; the named attributes cover the common case.
    """

    name: str
    case_dir: Path
    status: str  # "ok" | "failed" | "missing"
    inputs: dict[str, Any] = field(repr=False)
    outputs: dict[str, Any] = field(repr=False)
    wave: int | None = None

    # --- Convenience accessors ---------------------------------------
    @property
    def is_ok(self) -> bool:
        return self.status == "ok"

    # Inputs
    @property
    def inlet_mass_flow_kg_s(self) -> float:
        return float(self.inputs["boundary"]["inlet_mass_flow_kg_s"])

    @property
    def inlet_temperature_C(self) -> float:
        return float(self.inputs["boundary"]["inlet_temperature_C"])

    @property
    def inlet_gas_mass_fraction(self) -> float:
        return float(self.inputs["boundary"]["inlet_gas_mass_fraction"])

    @property
    def outlet_pressure_pa(self) -> float:
        return float(self.inputs["boundary"]["outlet_pressure_pa"])

    @property
    def n_pipes(self) -> int:
        return len(self.inputs.get("pipes", []))

    @property
    def total_length_m(self) -> float:
        return sum(
            float(p["length_m"]) for p in self.inputs.get("pipes", [])
        )

    @property
    def first_pipe_id_m(self) -> float | None:
        """ID of the first pipe — usually the same as every pipe in
        sweep studies (which apply the same ID to every segment).
        Returns None on an empty pipes list (should not happen)."""
        pipes = self.inputs.get("pipes", [])
        return float(pipes[0]["inner_diameter_m"]) if pipes else None

    @property
    def first_pipe_u_W_m2K(self) -> float | None:
        pipes = self.inputs.get("pipes", [])
        return float(pipes[0]["u_value_W_m2K"]) if pipes else None

    # Outputs (delegate to the canonical extractors)
    @property
    def arrival_pressure_bar(self) -> float | None:
        return kpis.arrival_pressure_bar(self.outputs)

    @property
    def arrival_temperature_C(self) -> float | None:
        return kpis.arrival_temperature_C(self.outputs)

    @property
    def total_dp_bar(self) -> float | None:
        return kpis.total_dp_bar(self.outputs)

    @property
    def dp_per_km_kpa(self) -> float | None:
        return kpis.dp_per_km_kpa(self.outputs, self.total_length_m)

    @property
    def heat_loss_kW(self) -> float | None:
        return kpis.heat_loss_kW(self.outputs)

    @property
    def liquid_inventory_m3(self) -> float | None:
        return kpis.liquid_inventory_m3(self.outputs)

    @property
    def liquid_inventory_per_km(self) -> float | None:
        return kpis.liquid_inventory_per_km(self.outputs, self.total_length_m)

    @property
    def mean_holdup(self) -> float | None:
        return kpis.mean_holdup(self.outputs)

    @property
    def max_segment_holdup(self) -> float | None:
        return kpis.max_segment_holdup(self.outputs)


def _build_record(
    case_dir: Path, *, wave: int | None = None
) -> CaseRecord | None:
    """Build one :class:`CaseRecord` from a case directory.

    Returns ``None`` if neither ``case.json`` nor ``result.json``
    exists (the directory is not a case at all). A directory that
    has ``case.json`` but no ``result.json`` is reported with
    ``status="missing"``.
    """
    case_json = case_dir / "case.json"
    from fabot.workspace import find_case_json, find_result_json

    if find_case_json(case_dir) is None:
        return None
    inputs = io.load_case(case_dir)
    name = str(inputs.get("name") or case_dir.name)
    if find_result_json(case_dir) is None:
        return CaseRecord(
            name=name, case_dir=case_dir, status="missing",
            inputs=inputs, outputs={}, wave=wave,
        )
    outputs = io.load_result(case_dir)
    status = str(outputs.get("status", "failed"))
    return CaseRecord(
        name=name, case_dir=case_dir, status=status,
        inputs=inputs, outputs=outputs, wave=wave,
    )


def walk_cases(
    study_dir: Path | str, *, status_filter: str | None = None
) -> list[CaseRecord]:
    """Discover case directories directly under ``study_dir``.

    Sorted by directory name. ``status_filter`` keeps only records
    whose ``status`` matches (e.g. ``"ok"``); pass ``None`` to keep
    everything including missing/failed.
    """
    study_dir = Path(study_dir)
    records: list[CaseRecord] = []
    for child in sorted(study_dir.iterdir()):
        if not child.is_dir():
            continue
        record = _build_record(child)
        if record is None:
            continue
        if status_filter is None or record.status == status_filter:
            records.append(record)
    return records


def walk_waves(
    study_dir: Path | str,
    *,
    pattern: str = "wave-*",
    status_filter: str | None = None,
) -> list[CaseRecord]:
    """Discover case directories under each ``wave-<N>`` subdir.

    The wave index is parsed from the trailing integer in the wave
    directory name. Records keep their ``wave`` attribute so callers
    can group / filter on it.
    """
    study_dir = Path(study_dir)
    records: list[CaseRecord] = []
    for wave_dir in sorted(study_dir.glob(pattern)):
        if not wave_dir.is_dir():
            continue
        wave_idx = _parse_wave_index(wave_dir.name)
        for child in sorted(wave_dir.iterdir()):
            if not child.is_dir():
                continue
            record = _build_record(child, wave=wave_idx)
            if record is None:
                continue
            if status_filter is None or record.status == status_filter:
                records.append(record)
    return records


def _parse_wave_index(name: str) -> int | None:
    """Extract the trailing integer from a wave dir name (``wave-3`` → 3)."""
    tail = name.rsplit("-", 1)[-1]
    try:
        return int(tail)
    except ValueError:
        return None


def iter_records(records: list[CaseRecord]) -> Iterator[dict[str, Any]]:
    """Yield records as plain dicts — useful for ``pandas.DataFrame``.

    Picks a fixed minimal column set (status, derived KPIs, common
    inputs); for fuller projections, ``[r.outputs for r in records]``
    is always available.
    """
    for r in records:
        yield {
            "name": r.name,
            "wave": r.wave,
            "status": r.status,
            "case_dir": str(r.case_dir),
            "inlet_mass_flow_kg_s": r.inlet_mass_flow_kg_s if r.is_ok else None,
            "inlet_gas_mass_fraction": r.inlet_gas_mass_fraction if r.is_ok else None,
            "first_pipe_id_m": r.first_pipe_id_m if r.is_ok else None,
            "first_pipe_u_W_m2K": r.first_pipe_u_W_m2K if r.is_ok else None,
            "total_length_m": r.total_length_m if r.is_ok else None,
            "arrival_pressure_bar": r.arrival_pressure_bar if r.is_ok else None,
            "arrival_temperature_C": r.arrival_temperature_C if r.is_ok else None,
            "total_dp_bar": r.total_dp_bar if r.is_ok else None,
            "dp_per_km_kpa": r.dp_per_km_kpa if r.is_ok else None,
            "heat_loss_kW": r.heat_loss_kW if r.is_ok else None,
            "liquid_inventory_m3": r.liquid_inventory_m3 if r.is_ok else None,
            "mean_holdup": r.mean_holdup if r.is_ok else None,
            "max_segment_holdup": r.max_segment_holdup if r.is_ok else None,
        }


__all__ = [
    "CaseRecord",
    "walk_cases",
    "walk_waves",
    "iter_records",
]
