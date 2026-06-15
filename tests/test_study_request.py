"""Tests for fabot.reporting.study_request — output-request builders.

The contract:
- The four ``p_in``/``p_out``/``t_in``/``t_out`` scalars are always
  emitted by ``standard_scalars()`` for the default station list.
- ``boundary_safe_trends()`` returns a non-empty trend list — this
  is the rule that prevents the empty-trends defect.
- ``standard_request_block()`` produces a dict with the three keys
  ``CaseSpec`` expects, each non-empty.
"""

from __future__ import annotations

from fabot.reporting import study_request as r


def test_standard_scalars_default_emits_canonical_kpi_names() -> None:
    """The agent contract requires p_in/p_out/t_in/t_out scalars for
    every report — the kpis module reads from those exact names."""
    out = r.standard_scalars()
    names = {s["name"] for s in out}
    assert {"p_in", "p_out", "t_in", "t_out"} <= names


def test_standard_scalars_pt_and_tm_at_each_station() -> None:
    out = r.standard_scalars()
    assert len(out) == 4
    pt = [s for s in out if s["variable"] == "PT"]
    tm = [s for s in out if s["variable"] == "TM"]
    assert {s["location"] for s in pt} == {"inlet", "outlet"}
    assert {s["location"] for s in tm} == {"inlet", "outlet"}


def test_standard_scalars_with_extra_stations() -> None:
    out = r.standard_scalars(
        stations=[("inlet", "inlet"), ("p07", "PIPE-7:1"), ("outlet", "outlet")]
    )
    names = {s["name"] for s in out}
    # Intermediate stations keep their tag verbatim; in/out are aliased.
    assert {"p_p07", "t_p07"} <= names
    assert {"p_in", "p_out"} <= names


def test_boundary_safe_trends_non_empty() -> None:
    """The empty-trends defect rule: at least one TrendRequest, always."""
    trends = r.boundary_safe_trends()
    assert len(trends) >= 1
    assert all(t["variable"] == "PT" for t in trends)
    assert {t["location"] for t in trends} == {"inlet", "outlet"}


def test_station_trends_naming() -> None:
    out = r.station_trends(
        [("p13", "PIPE-13:1")], variables=("TM", "HOL")
    )
    assert {s["name"] for s in out} == {"tm_p13_t", "hol_p13_t"}


def test_standard_profiles_default_three_variables() -> None:
    out = r.standard_profiles()
    assert {p["variable"] for p in out} == {"PT", "TM", "HOL"}
    assert {p["name"] for p in out} == {"p_along", "t_along", "hol_along"}


def test_standard_request_block_has_all_three_keys() -> None:
    block = r.standard_request_block()
    assert set(block) == {"scalars", "profiles", "trends"}
    assert block["scalars"]
    assert block["profiles"]
    assert block["trends"]  # never empty — defends against empty-trends


def test_standard_request_block_with_extra_trend_variables() -> None:
    block = r.standard_request_block(extra_trend_variables=("TM",))
    trend_vars = {t["variable"] for t in block["trends"]}
    assert "PT" in trend_vars and "TM" in trend_vars
