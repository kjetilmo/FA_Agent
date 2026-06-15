"""Output-request builders that encode the schema rules.

Two non-negotiable rules from the agent contract:

1. **Always include at least one TrendRequest** — an empty ``trends``
   list causes ``run_case`` to skip post-processing silently and the
   CLI exits with no ``result.json``.
2. **Always include the ``p_in``/``p_out``/``t_in``/``t_out`` scalar
   set** — the ``arrival_*`` KPIs collapse on single-pipe cases, and
   the report must read the scalar values instead.

The builders below produce dict-shaped requests (matching the
``CaseSpec`` JSON schema) so they can be dropped straight into a
case dict before round-tripping through ``CaseSpec.model_validate``.
"""

from __future__ import annotations

from typing import Iterable

# Type alias for clarity: each request is a plain JSON-shaped dict.
Request = dict[str, str]
Station = tuple[str, str]  # (tag, location)

#: The four mandatory inlet/outlet scalars. Every report depends on
#: these; the heuristics pack KPI sparsity caveat says to read arrival
#: P/T from these scalars rather than the buggy KPI fields.
INLET_OUTLET_STATIONS: tuple[Station, ...] = (
    ("inlet", "inlet"),
    ("outlet", "outlet"),
)


def _scalar(name: str, variable: str, location: str) -> Request:
    return {"name": name, "variable": variable, "location": location}


def _trend(name: str, variable: str, location: str) -> Request:
    return {"name": name, "variable": variable, "location": location}


def _profile(name: str, variable: str) -> Request:
    return {"name": name, "variable": variable}


def standard_scalars(
    stations: Iterable[Station] = INLET_OUTLET_STATIONS,
    *,
    variables: tuple[str, ...] = ("PT", "TM"),
) -> list[Request]:
    """The ``p_<tag>`` / ``t_<tag>`` scalar pair at every station.

    Naming convention matches every existing study: ``p_inlet``,
    ``t_inlet``, ``p_outlet``, ``t_outlet``, ``p_p07``, ``t_p07``, …
    The ``p_in`` / ``p_out`` / ``t_in`` / ``t_out`` aliases produced
    when the tag is exactly ``"inlet"`` or ``"outlet"`` are the names
    :mod:`fabot.tools.kpi_calculator` expects.
    """
    out: list[Request] = []
    for tag, loc in stations:
        for var in variables:
            prefix = "p" if var == "PT" else ("t" if var == "TM" else var.lower())
            # Map the canonical inlet/outlet tag to "in"/"out" so the
            # scalar names line up with kpis.arrival_*().
            short = {"inlet": "in", "outlet": "out"}.get(tag, tag)
            out.append(_scalar(f"{prefix}_{short}", var, loc))
    return out


def boundary_safe_trends(
    stations: Iterable[Station] = INLET_OUTLET_STATIONS,
) -> list[Request]:
    """The default safe trend pair (PT at inlet + outlet).

    This is the minimum that satisfies the empty-trends defect rule.
    Add more trends with :func:`station_trends` for monitored
    intermediate stations.
    """
    out: list[Request] = []
    for tag, loc in stations:
        short = {"inlet": "in", "outlet": "out"}.get(tag, tag)
        out.append(_trend(f"p_{short}_t", "PT", loc))
    return out


def station_trends(
    stations: Iterable[Station],
    variables: tuple[str, ...] = ("PT", "TM"),
) -> list[Request]:
    """One trend per (station × variable). Names are ``<v>_<tag>_t``.

    For example ``station_trends([("p07","PIPE-7:1")], ("TM",))`` →
    ``[{"name": "tm_p07_t", "variable": "TM", "location": "PIPE-7:1"}]``.
    """
    out: list[Request] = []
    for tag, loc in stations:
        for var in variables:
            prefix = var.lower()
            out.append(_trend(f"{prefix}_{tag}_t", var, loc))
    return out


def standard_profiles(
    variables: tuple[str, ...] = ("PT", "TM", "HOL"),
) -> list[Request]:
    """One profile per variable, with conventional names ``p_along`` etc."""
    short = {"PT": "p_along", "TM": "t_along", "HOL": "hol_along"}
    return [_profile(short.get(v, f"{v.lower()}_along"), v) for v in variables]


def standard_request_block(
    stations: Iterable[Station] = INLET_OUTLET_STATIONS,
    *,
    profiles: tuple[str, ...] = ("PT", "TM", "HOL"),
    extra_trend_variables: tuple[str, ...] = (),
) -> dict[str, list[Request]]:
    """Bundle the safe defaults into the three case-spec list keys.

    The returned dict has exactly the keys ``scalars`` / ``profiles``
    / ``trends`` and is ready to splice into a case dict::

        case = {**common, **standard_request_block(stations=[...])}

    By default emits PT and TM scalars at every station, the same set
    plus HOL as profiles, and a PT trend at every station (the safe
    minimum). Pass ``extra_trend_variables=("TM", "HOL")`` to also
    request TM / HOL trends at the stations.
    """
    stations = list(stations)
    trend_vars: tuple[str, ...] = ("PT",) + tuple(extra_trend_variables)
    return {
        "scalars": standard_scalars(stations),
        "profiles": standard_profiles(profiles),
        "trends": station_trends(stations, trend_vars),
    }


__all__ = [
    "INLET_OUTLET_STATIONS",
    "Station",
    "Request",
    "standard_scalars",
    "boundary_safe_trends",
    "station_trends",
    "standard_profiles",
    "standard_request_block",
]
