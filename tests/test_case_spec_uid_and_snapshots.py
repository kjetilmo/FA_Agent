"""Tests for CaseSpec.case_uid and CaseSpec.restart_snapshots (Phase 4A.2)."""

from __future__ import annotations

import pytest

from fabot.fluids.presets import light_gas_condensate
from fabot.olga.case_runner import (
    BoundaryConditions,
    CaseSpec,
    PipeSpec,
    TransientSpec,
    TransientStep,
    make_single_branch_network,
)
from fabot.workspace.uid import is_valid_uid


def _steady_spec(**overrides) -> CaseSpec:
    bc = BoundaryConditions(
        inlet_mass_flow_kg_s=5.0,
        inlet_temperature_C=60.0,
        inlet_gas_mass_fraction=0.6,
        outlet_pressure_pa=5e6,
    )
    network = make_single_branch_network(
        pipes=[PipeSpec(length_m=1000.0, inner_diameter_m=0.2)],
        boundary=bc,
    )
    return CaseSpec(network=network, fluid=light_gas_condensate(), **overrides)


def _transient_spec(**overrides) -> CaseSpec:
    bc = BoundaryConditions(
        inlet_mass_flow_kg_s=5.0,
        inlet_temperature_C=60.0,
        inlet_gas_mass_fraction=0.6,
        outlet_pressure_pa=5e6,
    )
    network = make_single_branch_network(
        pipes=[PipeSpec(length_m=1000.0, inner_diameter_m=0.2)],
        boundary=bc,
    )
    transient = TransientSpec(
        schedule=(TransientStep(time_s=0.0, inlet_mass_flow_kg_s=5.0),),
    )
    return CaseSpec(
        network=network,
        fluid=light_gas_condensate(),
        end_time_s=14400.0,  # 4 h
        transient=transient,
        **overrides,
    )


def test_case_uid_is_auto_minted_on_construction() -> None:
    spec = _steady_spec()
    assert is_valid_uid(spec.case_uid)


def test_explicit_case_uid_is_preserved() -> None:
    uid = "ABCDEFGHJKMN"
    spec = _steady_spec(case_uid=uid)
    assert spec.case_uid == uid


def test_two_specs_get_distinct_uids() -> None:
    a = _steady_spec()
    b = _steady_spec()
    assert a.case_uid != b.case_uid


def test_restart_snapshots_accepted_on_transient() -> None:
    spec = _transient_spec(restart_snapshots=(3600.0, 7200.0, 10800.0))
    assert spec.restart_snapshots == (3600.0, 7200.0, 10800.0)


def test_restart_snapshots_default_none() -> None:
    spec = _transient_spec()
    assert spec.restart_snapshots is None


def test_restart_snapshots_empty_tuple_accepted() -> None:
    spec = _transient_spec(restart_snapshots=())
    assert spec.restart_snapshots == ()


def test_restart_snapshots_refused_on_steady() -> None:
    with pytest.raises(ValueError, match="requires a `transient` block"):
        _steady_spec(restart_snapshots=(3600.0,))


def test_restart_snapshots_must_be_strictly_increasing() -> None:
    with pytest.raises(ValueError, match="strictly increasing"):
        _transient_spec(restart_snapshots=(3600.0, 3600.0))
    with pytest.raises(ValueError, match="strictly increasing"):
        _transient_spec(restart_snapshots=(7200.0, 3600.0))


def test_restart_snapshots_must_be_positive() -> None:
    with pytest.raises(ValueError, match="must be > 0"):
        _transient_spec(restart_snapshots=(0.0,))


def test_restart_snapshots_must_not_exceed_end_time() -> None:
    with pytest.raises(ValueError, match="exceeds end_time_s"):
        _transient_spec(restart_snapshots=(3600.0, 20000.0))


def test_case_uid_round_trips_through_model_dump() -> None:
    spec = _steady_spec()
    uid = spec.case_uid
    dumped = spec.model_dump_json()
    rebuilt = CaseSpec.model_validate_json(dumped)
    assert rebuilt.case_uid == uid


def test_legacy_case_json_without_uid_gets_one() -> None:
    # Simulate a legacy on-disk case.json that predates Phase 4A:
    # the file has no case_uid field. Pydantic mints one on read
    # (in memory only — file is not rewritten).
    spec = _steady_spec()
    dumped = spec.model_dump()
    del dumped["case_uid"]
    rebuilt = CaseSpec.model_validate(dumped)
    assert is_valid_uid(rebuilt.case_uid)
    assert rebuilt.case_uid != spec.case_uid  # fresh mint


# ---------------------------------------------------------------------------
# Phase 4A.3: restart-snapshot resolver
# ---------------------------------------------------------------------------

from fabot.olga.case_runner import _resolve_restart_write_times, _build_restart_artefacts


def test_resolve_restart_write_times_steady_returns_empty() -> None:
    assert _resolve_restart_write_times(_steady_spec()) == ()


def test_resolve_restart_write_times_none_defaults_to_hourly() -> None:
    # end_time_s = 14400 → snapshots at 3600, 7200, 10800, 14400.
    times = _resolve_restart_write_times(_transient_spec())
    assert times == (3600.0, 7200.0, 10800.0, 14400.0)


def test_resolve_restart_write_times_empty_tuple_stays_empty() -> None:
    times = _resolve_restart_write_times(_transient_spec(restart_snapshots=()))
    assert times == ()


def test_resolve_restart_write_times_explicit_is_honoured() -> None:
    times = _resolve_restart_write_times(
        _transient_spec(restart_snapshots=(3600.0, 7200.0))
    )
    assert times == (3600.0, 7200.0)


def test_resolve_restart_write_times_offsets_by_start_time() -> None:
    times = _resolve_restart_write_times(
        _transient_spec(start_time_s=10000.0, restart_snapshots=(3600.0, 7200.0))
    )
    assert times == (13600.0, 17200.0)


# ---------------------------------------------------------------------------
# Phase 4A.4: restart-artefact enumeration
# ---------------------------------------------------------------------------


def test_build_restart_artefacts_steady_yields_single_final() -> None:
    spec = _steady_spec()
    arts = _build_restart_artefacts(spec, ())
    assert len(arts) == 1
    assert arts[0].kind == "final"
    assert arts[0].chunk_index == 0
    assert arts[0].t_sim_s == spec.end_time_s  # start_time_s defaults to 0


def test_build_restart_artefacts_transient_init_and_final_only() -> None:
    spec = _transient_spec()
    # () = no user snapshots → init + final only.
    arts = _build_restart_artefacts(spec, ())
    assert [a.kind for a in arts] == ["init", "final"]
    assert [a.chunk_index for a in arts] == [0, 1]
    assert arts[0].t_sim_s == 0.0
    assert arts[1].t_sim_s == 14400.0


def test_build_restart_artefacts_with_user_snapshots() -> None:
    spec = _transient_spec()
    arts = _build_restart_artefacts(spec, (3600.0, 7200.0, 10800.0))
    assert [a.kind for a in arts] == ["init", "user", "user", "user", "final"]
    assert [a.chunk_index for a in arts] == [0, 1, 2, 3, 4]
    assert [a.t_sim_s for a in arts] == [0.0, 3600.0, 7200.0, 10800.0, 14400.0]


def test_build_restart_artefacts_snapshot_ids_encode_time() -> None:
    spec = _transient_spec()
    arts = _build_restart_artefacts(spec, (3600.0,))
    assert [a.snapshot_id for a in arts] == ["snap-t0s", "snap-t3600s", "snap-t14400s"]


def test_build_restart_artefacts_drops_boundary_duplicates() -> None:
    # A user-requested time that coincides with init or final must not
    # produce a duplicate chunk; the boundary kind wins.
    spec = _transient_spec()
    arts = _build_restart_artefacts(spec, (0.0, 14400.0, 3600.0))
    kinds = [a.kind for a in arts]
    assert kinds == ["init", "user", "final"]
    assert [a.t_sim_s for a in arts] == [0.0, 3600.0, 14400.0]


def test_build_restart_artefacts_offset_by_start_time() -> None:
    # Chain-segment style: start_time_s offsets every chunk.
    spec = _transient_spec(start_time_s=7200.0)
    arts = _build_restart_artefacts(spec, (10800.0, 14400.0))
    assert [a.t_sim_s for a in arts] == [7200.0, 10800.0, 14400.0, 21600.0]
    assert arts[0].kind == "init"
    assert arts[-1].kind == "final"
