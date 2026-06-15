"""Tests for the verbatim OLGA log summariser."""

from __future__ import annotations

from pathlib import Path

from fabot.olga.log_reader import LogSummary, latest_progress_pct, parse_olga_log

REPO_ROOT = Path(__file__).resolve().parents[1]
BASIC_CONSOLELOG = REPO_ROOT / "examples" / "BasicCase" / "BasicCase.consolelog"


def test_empty_input_returns_empty_summary() -> None:
    summary = parse_olga_log("")
    assert summary == LogSummary()
    assert summary.messages == ()
    assert summary.final_progress_pct is None
    assert summary.normal_stop is False


def test_basiccase_consolelog_extracts_warnings_progress_and_normal_stop() -> None:
    text = BASIC_CONSOLELOG.read_text(encoding="utf-8", errors="replace")
    summary = parse_olga_log(text)

    # The fluid warning is verbatim and the leading timestamp is stripped.
    assert any(
        m.startswith("WARNING Issues has been found") for m in summary.messages
    ), summary.messages
    # Progress hits 100 % in this fixture.
    assert summary.final_progress_pct == 100.0
    # NORMAL STOP banner is there.
    assert summary.normal_stop is True
    # No errors.
    assert summary.n_errors == 0


def test_steady_state_not_converged_passes_through_verbatim() -> None:
    """The user's motivating warning must arrive in `messages` unmodified."""
    text = (
        "10:00:00.000: WARNING The steady state preprocessor did not converge.\n"
        "10:00:01.000: WARNING The steady state preprocessor did not converge.\n"
        "Elapsed simulation-time is now: 1.00 H ( 100.0% of simulation completed )\n"
        "    ****************  NORMAL STOP IN EXECUTION  ****************\n"
    )
    summary = parse_olga_log(text)
    # Same line repeated twice → de-duped with (×2) suffix.
    assert summary.messages == (
        "WARNING The steady state preprocessor did not converge. (×2)",
    )
    assert summary.final_progress_pct == 100.0
    assert summary.normal_stop is True


def test_abnormal_stop_banner_counted_as_error() -> None:
    text = (
        "WARNING FLOATING POINT EXCEPTION HAS OCCURRED.(Plot)\n"
        "    ****  ABNORMAL STOP — solver diverged  ****\n"
    )
    summary = parse_olga_log(text)
    assert summary.normal_stop is False
    assert summary.n_warnings == 1
    assert summary.n_errors == 1
    # The ABNORMAL STOP banner is in the messages list verbatim.
    assert any("ABNORMAL STOP" in m.upper() for m in summary.messages)


def test_progress_takes_max_value_seen() -> None:
    text = (
        "Elapsed simulation-time is now: 0.00 S ( 0.0% of simulation completed )\n"
        "Elapsed simulation-time is now: 30.0 MIN ( 50.0% of simulation completed )\n"
        "Elapsed simulation-time is now: 60.0 MIN ( 100.0% of simulation completed )\n"
    )
    assert parse_olga_log(text).final_progress_pct == 100.0


def test_dedup_preserves_first_occurrence_order() -> None:
    text = (
        "WARNING B second\n"
        "WARNING A first\n"
        "WARNING B second\n"
        "WARNING C third\n"
        "WARNING A first\n"
    )
    summary = parse_olga_log(text)
    assert summary.messages == (
        "WARNING B second (×2)",
        "WARNING A first (×2)",
        "WARNING C third",
    )


def test_latest_progress_pct_returns_max_or_none() -> None:
    assert latest_progress_pct("") is None
    assert latest_progress_pct("no ticker here") is None
    text = (
        "Elapsed simulation-time is now: 0.00 S ( 0.0% of simulation completed )\n"
        "Elapsed simulation-time is now: 30.0 MIN ( 42.5% of simulation completed )\n"
        "Elapsed simulation-time is now: 20.0 MIN ( 12.0% of simulation completed )\n"
    )
    assert latest_progress_pct(text) == 42.5


# ---------------------------------------------------------------------------
# .out end-of-run summary parsing (TIME STEP / TIMING / Mass error blocks)
# ---------------------------------------------------------------------------

# A representative excerpt mirroring OLGA 2025.1.2 .out file format.
_OUT_TAIL = """\
     ****************  NORMAL STOP IN EXECUTION  ****************



  TIME STEP INFORMATION
  *********************

  NUMBER OF TIME STEPS:  8288
  RUN TIME STEP AGAIN:   3
  AVERAGE TIME STEP:     1.9981
  MAXIMUM TIME STEP:     2.0000 s (Applied last: 610.1435) [Limited first: 610.1435, last: 610.1435]
  MINIMUM TIME STEP:     0.1000 s (Applied last: 601.4404) [Not limited]
  TOTAL SIMULATED TIME: 16560.5502 s


  TIMING INFORMATION
  *********************
  (Note: this might be affected by total system load)

  TOTAL EXECUTION TIME:   64.6613 s
  TOTAL CPU USAGE:        20 % (of max 50 %)
  SIMULATION TIME:        63.2725 s
  INITIALIZATION TIME:    1.3877 s
  SS PRE-PROCESSOR TIME:  0.0000 s
  IDLE TIME:              0.0000 s
"""


def test_out_end_of_run_blocks_parsed() -> None:
    summary = parse_olga_log(_OUT_TAIL)

    # Raw blocks surfaced verbatim, header included.
    assert summary.time_step_summary is not None
    assert "NUMBER OF TIME STEPS:  8288" in summary.time_step_summary
    assert "Applied last: 610.1435" in summary.time_step_summary  # raw context preserved
    assert summary.timing_summary is not None
    assert "TOTAL CPU USAGE:        20 %" in summary.timing_summary
    assert "Note: this might be affected by total system load" in summary.timing_summary

    # Convenience scalars match the source.
    assert summary.n_time_steps == 8288
    assert summary.n_time_step_cuts == 3
    assert summary.avg_time_step_s == 1.9981
    assert summary.max_time_step_s == 2.0
    assert summary.min_time_step_s == 0.1
    assert summary.total_simulated_time_s == 16560.5502
    assert summary.total_execution_time_s == 64.6613
    assert summary.simulation_time_s == 63.2725

    # Healthy run: no mass error excerpts.
    assert summary.mass_error_excerpts == ()


def test_out_blocks_absent_returns_none_fields() -> None:
    """A plain stdout/.olgalog with no .out tail leaves all new fields unset."""
    text = (
        "Elapsed simulation-time is now: 1.00 H ( 100.0% of simulation completed )\n"
        "    ****************  NORMAL STOP IN EXECUTION  ****************\n"
    )
    summary = parse_olga_log(text)
    assert summary.time_step_summary is None
    assert summary.timing_summary is None
    assert summary.mass_error_excerpts == ()
    assert summary.n_time_steps is None
    assert summary.n_time_step_cuts is None
    assert summary.total_execution_time_s is None


def test_mass_error_excerpts_only_kept_when_non_empty() -> None:
    """OLGA emits the ``Mass error information:`` header even when there
    is nothing to report. We must drop empty headers and keep populated
    blocks verbatim."""
    text = (
        "Time step information:\n"
        "\n"
        "--*++*-- Time: 6.013e+02s. Step no: 0/165586. Current step-size: 1.000e-01s --*++*--\n"
        "\n"
        "Mass error information:\n"
        "\n"
        "\n"
        "Time step information:\n"
        "\n"
        "--*++*-- Time: 1.000e+03s. Step no: 100/165586. Current step-size: 5.000e-01s --*++*--\n"
        "\n"
        "Mass error information:\n"
        "  Branch A: cumulative mass error = 1.234e-02 kg (0.05% of inventory)\n"
        "  Branch B: cumulative mass error = -7.8e-04 kg\n"
        "\n"
    )
    summary = parse_olga_log(text)
    # Only the populated block should be surfaced.
    assert len(summary.mass_error_excerpts) == 1
    excerpt = summary.mass_error_excerpts[0]
    assert excerpt.startswith("Mass error information:")
    assert "Branch A: cumulative mass error = 1.234e-02 kg" in excerpt
    assert "Branch B" in excerpt


def test_out_block_extraction_handles_real_fixture() -> None:
    """Smoke test against a real OLGA 2025.1.2 .out file in the workspace."""
    fixture = (
        REPO_ROOT
        / "runs"
        / "manifold-two-well"
        / "blowdown"
        / "chain-id-0.13-t14760"
        / "02-02-cool-id-0.13-t14760"
        / "02-cool-id-0.13-t14760.out"
    )
    if not fixture.exists():
        # Repo snapshot may not include this run; the inline-fixture
        # tests above cover the parser independently.
        return
    summary = parse_olga_log(fixture.read_text(encoding="utf-8", errors="replace"))
    assert summary.n_time_steps is not None and summary.n_time_steps > 0
    assert summary.total_simulated_time_s is not None
    assert summary.total_execution_time_s is not None
    assert summary.time_step_summary is not None
    assert summary.timing_summary is not None
