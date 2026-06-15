"""Canonical KPI extractors that route around known result-block defects.

The single most error-prone line in any report is the one that reads
``arrival_pressure_pa`` or ``arrival_temperature_C`` from
``result["kpis"]``. On a single-pipe case those KPI fields collapse
to the inlet values because the default trend points (PIPE-1 sec 1,
last PIPE sec 1) overlap (heuristics pack: "KPI sparsity caveat").
The agent contract says: **always read arrival quantities from the
``p_in``/``p_out``/``t_in``/``t_out`` scalars**.

This module enforces that rule. Every accessor below either uses the
trustworthy KPI fields directly or falls back to scalar lookups; none
of them touch the buggy ``arrival_*`` KPI fields.
"""

from __future__ import annotations

from typing import Any


def _scalar_value(result: dict[str, Any], name: str) -> float | None:
    s = result.get("scalars", {}).get(name)
    if s is None:
        return None
    return s.get("value")


def arrival_pressure_pa(result: dict[str, Any]) -> float | None:
    """Outlet pressure in Pa, read from the ``p_out`` scalar.

    Returns ``None`` if the scalar was not requested.
    """
    return _scalar_value(result, "p_out")


def arrival_pressure_bar(result: dict[str, Any]) -> float | None:
    """Outlet pressure in bara."""
    p = arrival_pressure_pa(result)
    return None if p is None else p / 1.0e5


def arrival_temperature_C(result: dict[str, Any]) -> float | None:
    """Outlet temperature in °C, read from the ``t_out`` scalar."""
    return _scalar_value(result, "t_out")


def inlet_pressure_pa(result: dict[str, Any]) -> float | None:
    """Inlet pressure in Pa from the ``p_in`` scalar."""
    return _scalar_value(result, "p_in")


def inlet_pressure_bar(result: dict[str, Any]) -> float | None:
    p = inlet_pressure_pa(result)
    return None if p is None else p / 1.0e5


def inlet_temperature_C(result: dict[str, Any]) -> float | None:
    return _scalar_value(result, "t_in")


def total_dp_pa(result: dict[str, Any]) -> float | None:
    """Total pressure drop in Pa, computed as ``p_in - p_out``.

    This is the override required by the heuristics-pack KPI sparsity
    caveat — the ``total_pressure_drop_pa`` KPI is unreliable on
    single-pipe cases. When the scalars are not present, returns
    ``None`` rather than falling back to the buggy KPI.
    """
    p_in = inlet_pressure_pa(result)
    p_out = arrival_pressure_pa(result)
    if p_in is None or p_out is None:
        return None
    return p_in - p_out


def total_dp_bar(result: dict[str, Any]) -> float | None:
    dp = total_dp_pa(result)
    return None if dp is None else dp / 1.0e5


def dp_per_km_kpa(
    result: dict[str, Any], total_length_m: float
) -> float | None:
    """ΔP/km in kPa/km. ``total_length_m`` is the user's network length."""
    dp = total_dp_pa(result)
    if dp is None or total_length_m <= 0:
        return None
    return (dp / 1.0e3) / (total_length_m / 1000.0)


def heat_loss_kW(result: dict[str, Any]) -> float | None:
    """Total heat loss to ambient, kW. Trustworthy KPI on all cases."""
    v = result.get("kpis", {}).get("total_heat_loss_W")
    return None if v is None else v / 1.0e3


def liquid_inventory_m3(result: dict[str, Any]) -> float | None:
    """Total liquid hold-up, m³. Trustworthy KPI on all cases."""
    return result.get("kpis", {}).get("liquid_inventory_m3")


def liquid_inventory_per_km(
    result: dict[str, Any], total_length_m: float
) -> float | None:
    """Liquid inventory normalised per km — the design-comparison metric.

    See heuristics pack section "When to use which holdup metric": for
    sizing trade-offs between designs of different lengths, lead with
    ``liquid_inventory_m3 / total_length_km``, not the raw inventory.
    """
    inv = liquid_inventory_m3(result)
    if inv is None or total_length_m <= 0:
        return None
    return inv / (total_length_m / 1000.0)


def mean_holdup(result: dict[str, Any]) -> float | None:
    """Length-averaged liquid hold-up, dimensionless. Trustworthy KPI."""
    return result.get("kpis", {}).get("mean_holdup")


def max_segment_holdup(result: dict[str, Any]) -> float | None:
    """Worst-segment liquid hold-up, dimensionless. Trustworthy KPI."""
    return result.get("kpis", {}).get("max_segment_holdup")


def is_ok(result: dict[str, Any]) -> bool:
    """True iff the run wrote a result block with status == "ok"."""
    return result.get("status") == "ok"


__all__ = [
    "arrival_pressure_pa",
    "arrival_pressure_bar",
    "arrival_temperature_C",
    "inlet_pressure_pa",
    "inlet_pressure_bar",
    "inlet_temperature_C",
    "total_dp_pa",
    "total_dp_bar",
    "dp_per_km_kpa",
    "heat_loss_kW",
    "liquid_inventory_m3",
    "liquid_inventory_per_km",
    "mean_holdup",
    "max_segment_holdup",
    "is_ok",
]
