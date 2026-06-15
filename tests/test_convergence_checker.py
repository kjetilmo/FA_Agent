"""Tests for the post-hoc numerics health check."""

from __future__ import annotations

from pathlib import Path

import pytest

from fabot.tools.convergence_checker import (
    DEFAULT_THRESHOLDS,
    NumericsHealth,
    NumericsThresholds,
    evaluate_numerics,
)

# ---------------------------------------------------------------------------
# Fixtures: representative .out tails for ok / warn / fail scenarios.
# ---------------------------------------------------------------------------

# Real OLGA 2025.1.2 .out tail (clean run, walltime ratio 0.004, 0 cuts).
_OUT_CLEAN = """\
     ****************  NORMAL STOP IN EXECUTION  ****************



  TIME STEP INFORMATION
  *********************

  NUMBER OF TIME STEPS:  8288
  RUN TIME STEP AGAIN:   0
  AVERAGE TIME STEP:     1.9981
  MAXIMUM TIME STEP:     2.0000 s (Applied last: 610.1435) [Limited first: 610.1435, last: 610.1435]
  MINIMUM TIME STEP:     0.1000 s (Applied last: 601.4404) [Not limited]
  TOTAL SIMULATED TIME: 16560.5502 s


  TIMING INFORMATION
  *********************

  TOTAL EXECUTION TIME:   64.6613 s
  TOTAL CPU USAGE:        20 % (of max 50 %)
  SIMULATION TIME:        63.2725 s
  INITIALIZATION TIME:    1.3877 s
  SS PRE-PROCESSOR TIME:  0.0000 s
  IDLE TIME:              0.0000 s
"""


def _write_out(case_dir: Path, name: str, body: str) -> Path:
    case_dir.mkdir(parents=True, exist_ok=True)
    out = case_dir / f"{name}.out"
    out.write_text(body, encoding="utf-8")
    return out


# ---------------------------------------------------------------------------
# Verdict logic
# ---------------------------------------------------------------------------


def test_clean_run_verdict_ok(tmp_path: Path) -> None:
    _write_out(tmp_path, "case", _OUT_CLEAN)
    health = evaluate_numerics(tmp_path)

    assert health.verdict == "ok"
    assert health.reasons == []
    # Parsed scalars surface unchanged from log_summary.
    assert health.n_time_steps == 8288
    assert health.n_time_step_cuts == 0
    assert health.total_simulated_time_s == 16560.5502
    assert health.total_execution_time_s == 64.6613
    assert health.walltime_per_simsec == pytest.approx(64.6613 / 16560.5502)
    # Raw context is preserved verbatim.
    assert health.time_step_excerpt is not None
    assert "Applied last: 610.1435" in health.time_step_excerpt
    assert health.timing_excerpt is not None
    assert "TOTAL CPU USAGE" in health.timing_excerpt
    assert health.mass_error_excerpts == []
    assert health.olga_messages == []
    # We recorded which file we read.
    assert len(health.log_paths) == 1


def test_unknown_when_no_log_files(tmp_path: Path) -> None:
    health = evaluate_numerics(tmp_path)
    assert health.verdict == "unknown"
    assert health.reasons == ["no parseable OLGA log artefacts in case dir"]
    assert health.log_paths == []
    assert health.time_step_excerpt is None


def test_warn_on_warnings_only(tmp_path: Path) -> None:
    """A clean numerics run with informational WARNING lines should warn,
    not fail. The agent gets the verbatim warnings to decide."""
    body = (
        "WARNING Issues has been found for some pressure / temperature values for Fluid: Fluid1\n"
        + _OUT_CLEAN
    )
    _write_out(tmp_path, "case", body)
    health = evaluate_numerics(tmp_path)
    assert health.verdict == "warn"
    assert any("WARNING line(s)" in r for r in health.reasons)
    assert any("Issues has been found" in m for m in health.olga_messages)


def test_warn_on_excessive_step_cuts(tmp_path: Path) -> None:
    body = _OUT_CLEAN.replace(
        "RUN TIME STEP AGAIN:   0", "RUN TIME STEP AGAIN:   500"
    )
    _write_out(tmp_path, "case", body)
    health = evaluate_numerics(tmp_path)
    assert health.verdict == "warn"
    assert any("step cuts 500/8288" in r for r in health.reasons)


def test_warn_on_slow_walltime_ratio(tmp_path: Path) -> None:
    """Walltime > simulated-time should trigger a warn."""
    body = _OUT_CLEAN.replace(
        "TOTAL EXECUTION TIME:   64.6613 s",
        "TOTAL EXECUTION TIME:   30000.0000 s",
    )
    _write_out(tmp_path, "case", body)
    health = evaluate_numerics(tmp_path)
    assert health.verdict == "warn"
    assert any("walltime / simulated-time" in r for r in health.reasons)
    assert health.walltime_per_simsec is not None
    assert health.walltime_per_simsec > 1.0


def test_fail_on_abnormal_stop(tmp_path: Path) -> None:
    body = (
        "WARNING FLOATING POINT EXCEPTION HAS OCCURRED.(Plot)\n"
        "    ****  ABNORMAL STOP — solver diverged  ****\n"
        + _OUT_CLEAN.replace(
            "****************  NORMAL STOP IN EXECUTION  ****************",
            "",
        )
    )
    _write_out(tmp_path, "case", body)
    health = evaluate_numerics(tmp_path)
    assert health.verdict == "fail"
    assert any("abnormal stop banner" in r.lower() for r in health.reasons)


def test_fail_on_low_progress(tmp_path: Path) -> None:
    """A run that died at 60% completion should fail even without an
    explicit banner, so the agent doesn't silently expand the wave."""
    body = (
        "Elapsed simulation-time is now: 30.00 MIN ( 60.0% of simulation completed )\n"
        # No NORMAL STOP, no .out summary — just truncated logs.
    )
    _write_out(tmp_path, "case", body)
    health = evaluate_numerics(tmp_path)
    assert health.verdict == "fail"
    assert any("final progress 60.0%" in r for r in health.reasons)


def test_fail_on_mass_error_excerpt(tmp_path: Path) -> None:
    body = (
        "Time step information:\n"
        "\n"
        "--*++*-- Time: 6.013e+02s. Step no: 0. Current step-size: 1.000e-01s --*++*--\n"
        "\n"
        "Mass error information:\n"
        "  Branch A: cumulative mass error = 1.234e+02 kg (15% of inventory)\n"
        "\n"
        + _OUT_CLEAN
    )
    _write_out(tmp_path, "case", body)
    health = evaluate_numerics(tmp_path)
    assert health.verdict == "fail"
    assert any("mass-balance report present" in r for r in health.reasons)
    assert len(health.mass_error_excerpts) == 1
    assert "Branch A" in health.mass_error_excerpts[0]


# ---------------------------------------------------------------------------
# Threshold override
# ---------------------------------------------------------------------------


def test_thresholds_override_changes_verdict(tmp_path: Path) -> None:
    body = _OUT_CLEAN.replace(
        "RUN TIME STEP AGAIN:   0", "RUN TIME STEP AGAIN:   500"
    )
    _write_out(tmp_path, "case", body)
    # 500/8288 = 6% — default threshold is 5%, so warn.
    assert evaluate_numerics(tmp_path).verdict == "warn"
    # Loosen to 10% — same artefacts now ok.
    relaxed = NumericsThresholds(step_cut_fraction_warn=0.10)
    assert evaluate_numerics(tmp_path, thresholds=relaxed).verdict == "ok"


# ---------------------------------------------------------------------------
# Source bookkeeping
# ---------------------------------------------------------------------------


def test_log_paths_lists_all_log_files(tmp_path: Path) -> None:
    _write_out(tmp_path, "case", _OUT_CLEAN)
    (tmp_path / "case.olgalog").write_text(
        "WARNING Steady state preprocessor did not converge.\n",
        encoding="utf-8",
    )
    health = evaluate_numerics(tmp_path)
    # Both files should be picked up.
    assert len(health.log_paths) == 2
    suffixes = {Path(p).suffix for p in health.log_paths}
    assert suffixes == {".out", ".olgalog"}
    # Warning line from the .olgalog made it through.
    assert any("Steady state preprocessor" in m for m in health.olga_messages)


# ---------------------------------------------------------------------------
# Pydantic round-trip
# ---------------------------------------------------------------------------


def test_numerics_health_round_trips_through_json(tmp_path: Path) -> None:
    _write_out(tmp_path, "case", _OUT_CLEAN)
    health = evaluate_numerics(tmp_path)
    payload = health.model_dump_json()
    restored = NumericsHealth.model_validate_json(payload)
    assert restored == health


def test_default_thresholds_are_documented_constants() -> None:
    assert DEFAULT_THRESHOLDS.step_cut_fraction_warn == 0.05
    assert DEFAULT_THRESHOLDS.walltime_per_simsec_warn == 1.0
    assert DEFAULT_THRESHOLDS.min_final_progress_pct == 95.0
