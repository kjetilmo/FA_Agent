"""Live OPI batch adapter — drives :program:`opi.exe` as a subprocess.

This adapter is fully wired against OLGA 2025.1.2 and runs real cases when
a license is available. When OLGA exits with a recognizable license checkout
failure, the adapter waits and retries the same local run up to a finite cap.
Other non-zero exits raise :class:`OpiRunError` with the captured
``BatchExecutionSummary`` log so the cause is visible.

.. warning::
   **Local execution only.** This adapter never sends cases to the OLGA
   cloud (PTS). The ``opi.exe`` cloud switches (``/k`` / ``/cloud`` /
   ``/token``) are explicitly blocked: any attempt to enable them via
   ``extra_args`` raises :class:`CloudExecutionDisabled`. Cloud execution
   is intentionally not wired into the bot — a DoE matrix could otherwise
   submit thousands of paid runs in one call.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

import numpy as np

from fabot.olga.adapter import OlgaAdapter, SteadyCase, TransientCase
from fabot.olga.genkey_builder import GenkeyCaseBuilder
from fabot.olga.log_reader import LogSummary, parse_olga_log
from fabot.olga.results import (
    SegmentResults,
    SteadyResult,
    TransientResult,
    TrendSeries,
)
from fabot.olga.toolchain import Toolchain
from fabot.tools.tpl_reader import TplData, parse_tpl

DEFAULT_LICENSE_RETRY_MAX_ATTEMPTS = 30

# ``opi.exe`` switches that route the run to the SLB cloud (PTS). Forwarding
# any of these would silently turn a local DoE sweep into a paid cloud job,
# so the adapter refuses them in both the constructor and the final argv.
_FORBIDDEN_OPI_SWITCHES: frozenset[str] = frozenset(
    {"/k", "-k", "/cloud", "--cloud", "/token", "--token"}
)


class OpiRunError(RuntimeError):
    """Raised when ``opi.exe`` exits non-zero or no outputs are produced."""


class OpiLicenseUnavailable(OpiRunError):
    """Raised when license checkout fails and retry is disabled or exhausted."""


class CloudExecutionDisabled(RuntimeError):
    """Raised when arguments would enable OLGA cloud (PTS) submission."""


_LICENSE_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\blicen[cs]e\b.*\b(?:checkout|check\s*out|denied|unavailable|available|server|token|feature)",
        r"\b(?:checkout|check\s*out|denied|unavailable|available|server|token|feature)\b.*\blicen[cs]e\b",
        r"\bno\s+(?:valid\s+)?licen[cs]e\b",
        r"\ball\s+licen[cs]es\s+.*\b(?:in\s+use|checked\s+out)\b",
        r"\b(?:batch|water)\s+20\d{2}\.\d{2}\b.*\b(?:failed|unavailable|checkout|licen[cs]e)\b",
        r"\bFLEX(?:lm|net)\b.*\b(?:error|licen[cs]e|checkout)\b",
        r"\bLM_\w+\b.*\blicen[cs]e\b",
    )
)


def is_license_unavailable(text: str, *, returncode: int | None = None) -> bool:
    """Return True when OLGA output looks like a license checkout miss.

    OLGA release wording drifts, so this intentionally keys on the
    repeated vocabulary around license checkout / tokens / feature
    availability rather than one exact message. ``returncode`` is accepted
    for call-site readability; the text is the source of truth.
    """
    if not text:
        return False
    return any(p.search(text) for p in _LICENSE_PATTERNS)


@dataclass(frozen=True)
class _RunOutcome:
    workdir: Path
    case_name: str
    log_path: Path
    tpl_path: Path | None
    ppl_path: Path | None
    summary_text: str
    returncode: int
    log_summary: LogSummary


class OpiBatchAdapter(OlgaAdapter):
    """Run OLGA cases by shelling out to ``opi.exe``."""

    def __init__(
        self,
        toolchain: Toolchain | None = None,
        *,
        threads: int = 4,
        priority: str = "Normal",
        builder: GenkeyCaseBuilder | None = None,
        extra_args: tuple[str, ...] = (),
        stream_stdout: bool = True,
        stream_prefix: str | None = None,
        retry_license: bool = True,
        license_retry_interval_s: float = 30.0,
        license_retry_max_attempts: int = DEFAULT_LICENSE_RETRY_MAX_ATTEMPTS,
    ) -> None:
        self._toolchain = toolchain or Toolchain.discover()
        self._threads = threads
        self._priority = priority
        self._builder = builder or GenkeyCaseBuilder()
        offending = sorted({a for a in extra_args if a.lower() in _FORBIDDEN_OPI_SWITCHES})
        if offending:
            raise CloudExecutionDisabled(
                "OpiBatchAdapter is local-only; refusing forbidden opi.exe "
                f"switches: {offending}."
            )
        self._extra_args = tuple(extra_args)
        if license_retry_interval_s < 0:
            raise ValueError("license_retry_interval_s must be >= 0.")
        if license_retry_max_attempts < 1:
            raise ValueError("license_retry_max_attempts must be >= 1.")
        self._retry_license = retry_license
        self._license_retry_interval_s = float(license_retry_interval_s)
        self._license_retry_max_attempts = int(license_retry_max_attempts)
        # When True, opi.exe stdout (progress ticker, WARNINGs) is
        # tee'd line-by-line to the parent process's stdout so the
        # invoking agent's terminal sees real-time progress. Disable
        # via env var ``FABOT_OPI_QUIET=1`` for callers that pipe
        # stdout to a JSON consumer.
        if os.environ.get("FABOT_OPI_QUIET", "").strip() in {"1", "true", "yes"}:
            stream_stdout = False
        self._stream_stdout = stream_stdout
        self._stream_prefix = stream_prefix

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def run_steady(self, case: SteadyCase, *, workdir: Path) -> SteadyResult:
        generated = self._builder.write_steady(case, workdir)
        outcome = self._invoke_opi(generated.genkey_path, case.name)
        segments = self._segments_from_outputs(outcome, network=case.network)
        return SteadyResult(
            case_name=case.name,
            segments=segments,
            workdir=outcome.workdir,
            log_path=outcome.log_path,
            raw_outputs=self._collect_raw(outcome),
            log_summary=outcome.log_summary,
        )

    def run_transient(self, case: TransientCase, *, workdir: Path) -> TransientResult:
        generated = self._builder.write_transient(case, workdir)
        outcome = self._invoke_opi(generated.genkey_path, case.name)
        trends = self._trends_from_tpl(outcome.tpl_path)
        return TransientResult(
            case_name=case.name,
            trends=trends,
            profiles=(),  # PPL parsing comes in a follow-up
            workdir=outcome.workdir,
            log_path=outcome.log_path,
            raw_outputs=self._collect_raw(outcome),
            log_summary=outcome.log_summary,
        )

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _invoke_opi(self, genkey_path: Path, case_name: str) -> _RunOutcome:
        attempt = 0
        while True:
            outcome = self._invoke_opi_once(
                genkey_path,
                case_name,
                append_live_log=attempt > 0,
            )
            if outcome.returncode != 0:
                log_text = outcome.summary_text.strip()
                if is_license_unavailable(log_text, returncode=outcome.returncode):
                    if not self._retry_license:
                        raise OpiLicenseUnavailable(
                            f"opi.exe could not check out an OLGA license for "
                            f"case {case_name!r} and retry is disabled.\n"
                            f"--- log ({outcome.log_path.name}) ---\n{log_text}"
                        )
                    attempt += 1
                    if attempt >= self._license_retry_max_attempts:
                        self._report_license_exhausted(case_name, outcome, attempt)
                        raise OpiLicenseUnavailable(
                            f"opi.exe could not check out an OLGA license for "
                            f"case {case_name!r} after {attempt} attempts.\n"
                            f"--- log ({outcome.log_path.name}) ---\n{log_text}"
                        )
                    self._report_license_retry(case_name, outcome, attempt)
                    time.sleep(self._license_retry_interval_s)
                    continue
                raise OpiRunError(
                    f"opi.exe exited with code {outcome.returncode} for "
                    f"case {case_name!r}.\n"
                    f"--- log ({outcome.log_path.name}) ---\n{log_text}"
                )
            if outcome.tpl_path is None and outcome.ppl_path is None:
                raise OpiRunError(
                    f"opi.exe finished but produced no .tpl/.ppl outputs in "
                    f"{outcome.workdir}.\n"
                    f"--- log ---\n{outcome.summary_text.strip()}"
                )
            return outcome

    def _invoke_opi_once(
        self,
        genkey_path: Path,
        case_name: str,
        *,
        append_live_log: bool = False,
    ) -> _RunOutcome:
        workdir = genkey_path.parent
        olgalog_path = workdir / f"{case_name}.olgalog"
        # ``opi.exe`` only writes ``.olgalog`` / ``.olgalog.simOut`` at
        # process exit (verified empirically). To give the dashboard
        # something to SSE-tail in real time, we mirror opi's stdout
        # ourselves into ``<case>.live.log`` line by line.
        live_log_path = workdir / f"{case_name}.live.log"
        args = [
            str(self._toolchain.opi_exe),
            "/t",
            str(self._threads),
            "/p",
            self._priority,
            "/l",
            olgalog_path.name,
            *self._extra_args,
            genkey_path.name,
        ]
        # Defence in depth: even if a future refactor bypasses _extra_args
        # screening, scrub the final argv so a stray /cloud cannot reach
        # opi.exe.
        offending = sorted({a for a in args if a.lower() in _FORBIDDEN_OPI_SWITCHES})
        if offending:
            raise CloudExecutionDisabled(
                f"Refusing to invoke opi.exe with cloud switches: {offending}."
            )
        captured_lines: list[str] = []
        mode = "a" if append_live_log else "w"
        with live_log_path.open(mode, encoding="utf-8", buffering=1) as live_fh:
            if append_live_log:
                live_fh.write("\n--- retrying opi.exe after license wait ---\n")
            proc = subprocess.Popen(
                args,
                cwd=workdir,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                bufsize=1,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            assert proc.stdout is not None
            try:
                for line in proc.stdout:
                    captured_lines.append(line)
                    live_fh.write(line)
                    live_fh.flush()
                    if self._stream_stdout:
                        self._tee_to_stdout(line)
            finally:
                proc.stdout.close()
                returncode = proc.wait()
        captured_text = "".join(captured_lines)
        # Prefer opi's post-exit ``.olgalog.simOut`` / ``.olgalog`` if
        # present (a touch more polished than the raw stream); fall
        # back to the live capture. Either way, ``log_summary`` parses
        # the same text that gets returned in ``summary_text``.
        sim_out = workdir / f"{olgalog_path.name}.simOut"
        summary_text = ""
        for candidate in (sim_out, olgalog_path):
            if candidate.is_file():
                summary_text = candidate.read_text(encoding="utf-8", errors="replace")
                break
        if not summary_text:
            summary_text = captured_text
        log_summary = parse_olga_log(summary_text or captured_text)
        tpl = next(iter(workdir.glob("*.tpl")), None)
        ppl = next(iter(workdir.glob("*.ppl")), None)
        # Prefer the live-captured log path (always exists, written by
        # us) so the dashboard tail and CaseResult both point at the
        # file the agent can actually fetch.
        return _RunOutcome(
            workdir=workdir,
            case_name=case_name,
            log_path=live_log_path,
            tpl_path=tpl,
            ppl_path=ppl,
            summary_text=summary_text or captured_text,
            returncode=returncode,
            log_summary=log_summary,
        )

    def _report_license_retry(
        self, case_name: str, outcome: _RunOutcome, attempt: int
    ) -> None:
        msg = (
            f"[fabot] OLGA license unavailable for case {case_name!r}; "
            f"retrying in {self._license_retry_interval_s:g} s "
            f"(attempt {attempt}/{self._license_retry_max_attempts}).\n"
        )
        try:
            with outcome.log_path.open("a", encoding="utf-8") as fh:
                fh.write(msg)
        except OSError:
            pass
        if self._stream_stdout:
            self._tee_to_stdout(msg)

    def _report_license_exhausted(
        self, case_name: str, outcome: _RunOutcome, attempt: int
    ) -> None:
        msg = (
            f"[fabot] OLGA license unavailable for case {case_name!r}; "
            f"giving up after {attempt} attempts.\n"
        )
        try:
            with outcome.log_path.open("a", encoding="utf-8") as fh:
                fh.write(msg)
        except OSError:
            pass
        if self._stream_stdout:
            self._tee_to_stdout(msg)

    def _tee_to_stdout(self, line: str) -> None:
        out: TextIO = sys.stdout
        try:
            if self._stream_prefix:
                out.write(f"[{self._stream_prefix}] {line}")
            else:
                out.write(line)
            out.flush()
        except (OSError, ValueError):
            # Stdout closed or detached — silent fallback to file-only.
            pass

    def _trends_from_tpl(self, tpl_path: Path | None) -> tuple[TrendSeries, ...]:
        if tpl_path is None:
            return ()
        data = parse_tpl(tpl_path)
        out: list[TrendSeries] = []
        for i, var in enumerate(data.variables):
            pipe, section = self._parse_location(var.location)
            out.append(
                TrendSeries(
                    variable=var.name,
                    unit=var.unit,
                    time_s=data.time_s,
                    values=data.values[:, i],
                    pipe=pipe,
                    section=section,
                )
            )
        return tuple(out)

    @staticmethod
    def _parse_location(location: str) -> tuple[str | None, int | None]:
        if not location:
            return None, None
        parts = [p for p in location.split(":") if p]
        if len(parts) >= 2 and parts[-1].isdigit():
            return ":".join(parts[:-1]), int(parts[-1])
        return location, None

    def _segments_from_outputs(
        self,
        outcome: _RunOutcome,
        *,
        network,  # type: ignore[no-untyped-def]  # avoid forward import
    ) -> SegmentResults:
        if outcome.tpl_path is None:
            raise OpiRunError(
                f"Steady run for {outcome.case_name!r} produced no .tpl; "
                "cannot extract segment results."
            )
        data = parse_tpl(outcome.tpl_path)
        # Build SegmentResults from the *last* time step of trend data;
        # for the v1 builder we request PT/TM/HOL at the inlet section of
        # PIPE-1 .. PIPE-N. Fall back to NaN where a column is missing.
        n = len(network)
        pressure = np.full(n, np.nan)
        temperature = np.full(n, np.nan)
        holdup = np.full(n, np.nan)
        for i in range(n):
            pipe = f"PIPE-{i + 1}"
            pressure[i] = self._last_value(data, "PT", pipe)
            temperature[i] = self._last_value(data, "TM", pipe)
            holdup[i] = self._last_value(data, "HOL", pipe)
        outlet_p = self._last_value(data, "PT", f"PIPE-{n}")
        outlet_t = self._last_value(data, "TM", f"PIPE-{n}")
        return SegmentResults(
            segment_names=tuple(s.name for s in network),
            pressure_pa=pressure,
            temperature_K=temperature + 273.15,  # OLGA TM is in °C
            liquid_holdup=holdup,
            pressure_drop_pa=np.r_[np.diff(pressure), 0.0] * -1.0,
            temperature_drop_K=np.r_[np.diff(temperature), 0.0] * -1.0,
            outlet_pressure_pa=outlet_p,
            outlet_temperature_K=outlet_t + 273.15,
        )

    @staticmethod
    def _last_value(data: TplData, name: str, pipe_hint: str) -> float:
        for i, var in enumerate(data.variables):
            if var.name.upper() != name.upper():
                continue
            if pipe_hint and pipe_hint not in var.location:
                continue
            return float(data.values[-1, i])
        return float("nan")

    @staticmethod
    def _collect_raw(outcome: _RunOutcome) -> dict[str, Path]:
        raw: dict[str, Path] = {}
        if outcome.tpl_path is not None:
            raw["tpl"] = outcome.tpl_path
        if outcome.ppl_path is not None:
            raw["ppl"] = outcome.ppl_path
        if outcome.log_path.is_file():
            raw["log"] = outcome.log_path
        # Every OLGA run writes a <case>.rsw next to the genkey by default.
        # Restarted cases also contain a copied parent .rsw, so never take
        # the first glob result: prefer the file produced by this case.
        exact = outcome.workdir / f"{outcome.case_name}.rsw"
        rsw = exact if exact.is_file() else next(iter(outcome.workdir.glob("*.rsw")), None)
        if rsw is not None:
            raw["rsw"] = rsw
        return raw
