"""Verbatim extraction of WARNING/ERROR lines and a few non-interpretive
signals from OLGA's stdout / ``.olgalog`` / ``.out`` text.

Design choice: pass WARNINGs and ERRORs **verbatim** rather than
classifying them. OLGA wording drifts between releases; the LLM is
better placed than this module to decide whether
``WARNING The steady state preprocessor did not converge.`` warrants a
longer transient. Two structural signals that are not "interpretation"
are also extracted:

* ``final_progress_pct`` from the ``( X.X% of simulation completed )``
  ticker — answers "did the run actually finish, or did it stop at
  60%?" with a number.
* ``normal_stop`` from ``NORMAL STOP IN EXECUTION`` — the marker OLGA
  prints on a clean exit.

Duplicate WARNING/ERROR lines (common in transient runs that re-emit
the same warning every timestep) are collapsed to a single entry with a
``(×N)`` suffix to keep ``CaseResult`` JSON small.

Additionally, when the input contains an OLGA ``.out`` end-of-run
summary, three raw text blocks are surfaced unchanged:

* the ``TIME STEP INFORMATION`` banner block (DT min/avg/max, step
  count, ``RUN TIME STEP AGAIN`` cuts, total simulated time),
* the ``TIMING INFORMATION`` block (wall execution time, simulation
  time, CPU usage), and
* any non-empty ``Mass error information:`` snapshot blocks that
  followed a ``Time step information:`` divider.

A handful of obvious scalars (step count, cut count, min DT, total
simulated time, total execution time) are also parsed out for
convenience, but the raw excerpts remain the source of truth — the
LLM gets the actual OLGA wording, not just our interpretation.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# Lines like:
#   "07:03:22.438: WARNING Issues has been found ..."
#   "WARNING The steady state preprocessor did not converge."
# We strip leading timestamps and keep the rest.
_TIMESTAMP_RE = re.compile(r"^\s*\d{1,2}:\d{2}:\d{2}(?:\.\d+)?:\s*")
_WARNING_RE = re.compile(r"^\s*WARNING\b", re.IGNORECASE)
_ERROR_RE = re.compile(r"^\s*ERROR\b", re.IGNORECASE)
# Catch the centred ABNORMAL/ERROR STOP banner lines OLGA prints.
_STOP_BANNER_RE = re.compile(
    r"\*{3,}\s*(?:ABNORMAL|ERROR)\s+STOP[^*]*\*{3,}", re.IGNORECASE
)
_PROGRESS_RE = re.compile(
    r"\(\s*([0-9]+(?:\.[0-9]+)?)\s*%\s*of\s*simulation\s*completed\s*\)",
    re.IGNORECASE,
)
_NORMAL_STOP_RE = re.compile(r"NORMAL\s+STOP\s+IN\s+EXECUTION", re.IGNORECASE)

# End-of-run summary blocks in OLGA ``.out``. The headers are wrapped
# in ``*`` divider lines, e.g.::
#
#       TIME STEP INFORMATION
#       *********************
#       NUMBER OF TIME STEPS:  8288
#       ...
#
# We anchor on the all-caps header line; the block extends until the
# next blank-line-separated section or the next all-caps header.
_OUT_BLOCK_HEADER_RE = re.compile(
    r"^\s*(TIME STEP INFORMATION|TIMING INFORMATION)\s*$"
)
# Per-snapshot ``Time step information:`` (lower case, with colon)
# divider that introduces interleaved per-FlowPath sub-blocks including
# possible ``Mass error information:`` content.
_SNAPSHOT_DIVIDER_RE = re.compile(r"^\s*Time step information:\s*$")
_MASS_ERROR_HEADER_RE = re.compile(r"^\s*Mass error information:\s*$")

# Cheap scalar extractors over the TIME STEP / TIMING blocks. Numbers
# may be integers, decimals, or scientific notation.
_NUM_RE = r"([-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)"
_RE_N_STEPS = re.compile(r"NUMBER OF TIME STEPS:\s*" + _NUM_RE)
_RE_STEP_AGAIN = re.compile(r"RUN TIME STEP AGAIN:\s*" + _NUM_RE)
_RE_AVG_DT = re.compile(r"AVERAGE TIME STEP:\s*" + _NUM_RE)
_RE_MAX_DT = re.compile(r"MAXIMUM TIME STEP:\s*" + _NUM_RE)
_RE_MIN_DT = re.compile(r"MINIMUM TIME STEP:\s*" + _NUM_RE)
_RE_TOTAL_SIM = re.compile(r"TOTAL SIMULATED TIME:\s*" + _NUM_RE)
_RE_TOTAL_EXEC = re.compile(r"TOTAL EXECUTION TIME:\s*" + _NUM_RE)
_RE_SIM_TIME = re.compile(r"^\s*SIMULATION TIME:\s*" + _NUM_RE, re.MULTILINE)


@dataclass(frozen=True)
class LogSummary:
    """Verbatim WARNING/ERROR extraction plus structural signals and,
    when an OLGA ``.out`` end-of-run summary is present, raw excerpts of
    its TIME STEP / TIMING / Mass error blocks."""

    messages: tuple[str, ...] = field(default_factory=tuple)
    """Verbatim WARNING/ERROR lines, deduplicated (with ``(×N)`` suffix
    when the same line appeared more than once)."""

    final_progress_pct: float | None = None
    """Largest ``X% of simulation completed`` value seen, or ``None``
    if the ticker never appeared."""

    normal_stop: bool = False
    """True iff the ``NORMAL STOP IN EXECUTION`` banner was emitted."""

    time_step_summary: str | None = None
    """Verbatim text of the end-of-run ``TIME STEP INFORMATION`` block
    from ``.out`` (DT min/avg/max, step count, cuts, total simulated
    time). ``None`` when the block was not in the input."""

    timing_summary: str | None = None
    """Verbatim text of the end-of-run ``TIMING INFORMATION`` block
    from ``.out`` (wall execution, simulation, init, idle times; CPU
    usage). ``None`` when the block was not in the input."""

    mass_error_excerpts: tuple[str, ...] = field(default_factory=tuple)
    """Non-empty ``Mass error information:`` snapshot blocks, verbatim,
    in the order they appeared. Empty tuple is the healthy case (OLGA
    emits the header even when it has nothing to report)."""

    n_time_steps: int | None = None
    n_time_step_cuts: int | None = None
    """From ``RUN TIME STEP AGAIN`` — number of timesteps that had to
    be retried with a smaller DT."""
    min_time_step_s: float | None = None
    max_time_step_s: float | None = None
    avg_time_step_s: float | None = None
    total_simulated_time_s: float | None = None
    total_execution_time_s: float | None = None
    simulation_time_s: float | None = None
    """From ``SIMULATION TIME:`` — wall time spent inside the solver,
    excluding init / SS pre-processor / idle."""

    @property
    def n_warnings(self) -> int:
        return sum(
            1 for m in self.messages if m.lstrip().upper().startswith("WARNING")
        )

    @property
    def n_errors(self) -> int:
        return sum(
            1
            for m in self.messages
            if m.lstrip().upper().startswith("ERROR") or "ABNORMAL STOP" in m.upper()
            or "ERROR STOP" in m.upper()
        )


def latest_progress_pct(text: str) -> float | None:
    """Return the largest ``X% of simulation completed`` value in ``text``.

    Lightweight scan used for live progress reporting (the dashboard
    tails a running case's ``.live.log``). Returns ``None`` when the
    ticker has not appeared yet — e.g. early in a transient run or for
    a steady run that never prints it.
    """
    if not text:
        return None
    best: float | None = None
    for m in _PROGRESS_RE.finditer(text):
        try:
            pct = float(m.group(1))
        except ValueError:
            continue
        best = pct if best is None else max(best, pct)
    return best


def parse_olga_log(text: str) -> LogSummary:
    """Scan ``text`` (OLGA stdout or ``.olgalog`` contents) and return a
    :class:`LogSummary`. Empty/None input returns an empty summary.
    """
    if not text:
        return LogSummary()

    seen: dict[str, int] = {}
    order: list[str] = []
    progress: float | None = None
    normal_stop = False

    for raw in text.splitlines():
        line = _TIMESTAMP_RE.sub("", raw).rstrip()
        if not line:
            continue

        m = _PROGRESS_RE.search(line)
        if m:
            try:
                pct = float(m.group(1))
            except ValueError:
                pct = None
            if pct is not None:
                progress = pct if progress is None else max(progress, pct)

        if _NORMAL_STOP_RE.search(line):
            normal_stop = True

        if (
            _WARNING_RE.match(line)
            or _ERROR_RE.match(line)
            or _STOP_BANNER_RE.search(line)
        ):
            key = line
            if key not in seen:
                seen[key] = 1
                order.append(key)
            else:
                seen[key] += 1

    messages = tuple(
        f"{line} (×{seen[line]})" if seen[line] > 1 else line for line in order
    )

    out_blocks = _extract_out_blocks(text)
    parsed = _parse_out_scalars(
        out_blocks.get("TIME STEP INFORMATION"),
        out_blocks.get("TIMING INFORMATION"),
    )
    mass_excerpts = _extract_mass_error_excerpts(text)

    return LogSummary(
        messages=messages,
        final_progress_pct=progress,
        normal_stop=normal_stop,
        time_step_summary=out_blocks.get("TIME STEP INFORMATION"),
        timing_summary=out_blocks.get("TIMING INFORMATION"),
        mass_error_excerpts=mass_excerpts,
        **parsed,
    )


def _extract_out_blocks(text: str) -> dict[str, str]:
    """Find the end-of-run ``TIME STEP INFORMATION`` and
    ``TIMING INFORMATION`` blocks in ``text`` (typically the contents
    of an OLGA ``.out`` file) and return them verbatim, keyed by header.

    A block starts at its all-caps header line and ends at the next
    such header, or at the next double-blank-line gap, whichever comes
    first. The header itself is included.
    """
    lines = text.splitlines()
    out: dict[str, str] = {}
    i = 0
    while i < len(lines):
        m = _OUT_BLOCK_HEADER_RE.match(lines[i])
        if not m:
            i += 1
            continue
        header = m.group(1)
        start = i
        i += 1
        blank_run = 0
        while i < len(lines):
            if _OUT_BLOCK_HEADER_RE.match(lines[i]):
                break
            if not lines[i].strip():
                blank_run += 1
                if blank_run >= 2:
                    break
            else:
                blank_run = 0
            i += 1
        # Trim trailing blank lines.
        end = i
        while end > start + 1 and not lines[end - 1].strip():
            end -= 1
        # Last writer wins — typically OLGA emits each block once at
        # end-of-run, but if an external concatenation produced two we
        # keep the latest (most complete) copy.
        out[header] = "\n".join(lines[start:end])
    return out


def _parse_out_scalars(
    time_step_block: str | None, timing_block: str | None
) -> dict[str, float | int | None]:
    """Pull a handful of obvious scalars out of the two .out blocks.
    Returns a dict suitable for ``LogSummary(**...)``. Missing values
    are ``None``.
    """
    result: dict[str, float | int | None] = {
        "n_time_steps": None,
        "n_time_step_cuts": None,
        "min_time_step_s": None,
        "max_time_step_s": None,
        "avg_time_step_s": None,
        "total_simulated_time_s": None,
        "total_execution_time_s": None,
        "simulation_time_s": None,
    }
    if time_step_block:
        if (m := _RE_N_STEPS.search(time_step_block)):
            result["n_time_steps"] = int(float(m.group(1)))
        if (m := _RE_STEP_AGAIN.search(time_step_block)):
            result["n_time_step_cuts"] = int(float(m.group(1)))
        if (m := _RE_AVG_DT.search(time_step_block)):
            result["avg_time_step_s"] = float(m.group(1))
        if (m := _RE_MAX_DT.search(time_step_block)):
            result["max_time_step_s"] = float(m.group(1))
        if (m := _RE_MIN_DT.search(time_step_block)):
            result["min_time_step_s"] = float(m.group(1))
        if (m := _RE_TOTAL_SIM.search(time_step_block)):
            result["total_simulated_time_s"] = float(m.group(1))
    if timing_block:
        if (m := _RE_TOTAL_EXEC.search(timing_block)):
            result["total_execution_time_s"] = float(m.group(1))
        if (m := _RE_SIM_TIME.search(timing_block)):
            result["simulation_time_s"] = float(m.group(1))
    return result


def _extract_mass_error_excerpts(text: str) -> tuple[str, ...]:
    """Return any ``Mass error information:`` snapshot blocks that have
    actual content beneath the header.

    OLGA emits ``Mass error information:`` after every ``Time step
    information:`` divider in the per-snapshot output. The header alone
    (followed by blank lines) means "no mass error to report" and is
    discarded. A header followed by non-blank content is preserved
    verbatim, header included, in input order.
    """
    lines = text.splitlines()
    out: list[str] = []
    for i, line in enumerate(lines):
        if not _MASS_ERROR_HEADER_RE.match(line):
            continue
        # Walk forward collecting until the next divider / header /
        # all-caps OLGA section banner.
        j = i + 1
        body: list[str] = []
        blank_run = 0
        while j < len(lines):
            nxt = lines[j]
            if (
                _MASS_ERROR_HEADER_RE.match(nxt)
                or _SNAPSHOT_DIVIDER_RE.match(nxt)
                or _OUT_BLOCK_HEADER_RE.match(nxt)
                or re.match(r"^\s*[A-Z][A-Z ]{3,}:\s*$", nxt)
                or re.match(r"^-{3,}\s*$", nxt)
            ):
                break
            body.append(nxt)
            if not nxt.strip():
                blank_run += 1
                if blank_run >= 3:
                    break
            else:
                blank_run = 0
            j += 1
        # Strip trailing blank lines; if anything non-blank remains,
        # keep the excerpt (header + body).
        while body and not body[-1].strip():
            body.pop()
        if any(b.strip() for b in body):
            out.append("\n".join([line, *body]))
    return tuple(out)


__all__ = ["LogSummary", "latest_progress_pct", "parse_olga_log"]
