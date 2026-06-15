"""Unit tests for the live OPI adapter wrapper.

These tests mock ``opi.exe``; they do not require an OLGA install or license.
"""

from __future__ import annotations

import io
from pathlib import Path

import pytest

from fabot.olga.log_reader import LogSummary
from fabot.olga.opi_adapter import (
    DEFAULT_LICENSE_RETRY_MAX_ATTEMPTS,
    OpiBatchAdapter,
    OpiLicenseUnavailable,
    _RunOutcome,
    is_license_unavailable,
)
from fabot.olga.toolchain import Toolchain


def _toolchain(tmp_path: Path) -> Toolchain:
    return Toolchain(
        root=tmp_path,
        opi_exe=tmp_path / "opi.exe",
        intsim_exe=tmp_path / "OlgaIntSim.exe",
        license_servers="27000@example",
    )


def test_collect_raw_prefers_case_rsw_over_copied_parent(tmp_path: Path) -> None:
    parent = tmp_path / "parent.rsw"
    child = tmp_path / "child.rsw"
    parent.write_bytes(b"parent")
    child.write_bytes(b"child")
    log = tmp_path / "child.live.log"
    log.write_text("NORMAL STOP IN EXECUTION\n", encoding="utf-8")

    outcome = _RunOutcome(
        workdir=tmp_path,
        case_name="child",
        log_path=log,
        tpl_path=None,
        ppl_path=None,
        summary_text="",
        returncode=0,
        log_summary=LogSummary(),
    )

    raw = OpiBatchAdapter._collect_raw(outcome)

    assert raw["rsw"] == child


@pytest.mark.parametrize(
    "text",
    [
        "ERROR license checkout failed for batch 2025.04",
        "water 2025.04 failed: license feature unavailable",
        "No valid licence available on server",
        "FLEXlm error: license server has no tokens",
    ],
)
def test_license_failure_classifier(text: str) -> None:
    assert is_license_unavailable(text, returncode=1)


def test_invoke_opi_retries_license_failure(monkeypatch, tmp_path: Path) -> None:
    genkey = tmp_path / "case.genkey"
    genkey.write_text("ENDCASE\n", encoding="utf-8")
    attempts = [
        (1, "ERROR license checkout failed for batch 2025.04\n"),
        (0, "NORMAL STOP IN EXECUTION\n"),
    ]
    popen_args: list[list[str]] = []

    class FakePopen:
        def __init__(self, args, *, cwd, stdout, stderr, bufsize, text, encoding, errors):
            self.args = list(args)
            self.cwd = Path(cwd)
            self.returncode, output = attempts[len(popen_args)]
            self.stdout = io.StringIO(output)
            popen_args.append(self.args)

        def wait(self) -> int:
            if self.returncode == 0:
                (self.cwd / "case.tpl").write_text("tpl", encoding="utf-8")
            return self.returncode

    sleeps: list[float] = []
    monkeypatch.setattr("fabot.olga.opi_adapter.subprocess.Popen", FakePopen)
    monkeypatch.setattr("fabot.olga.opi_adapter.time.sleep", sleeps.append)

    adapter = OpiBatchAdapter(
        toolchain=_toolchain(tmp_path),
        stream_stdout=False,
        license_retry_interval_s=0.25,
    )

    outcome = adapter._invoke_opi(genkey, "case")

    assert outcome.returncode == 0
    assert outcome.tpl_path == tmp_path / "case.tpl"
    assert len(popen_args) == 2
    assert sleeps == [0.25]
    assert "retrying opi.exe after license wait" in (
        tmp_path / "case.live.log"
    ).read_text(encoding="utf-8")


def test_default_license_retry_cap_is_30() -> None:
    assert DEFAULT_LICENSE_RETRY_MAX_ATTEMPTS == 30


def test_invoke_opi_stops_after_license_retry_cap(monkeypatch, tmp_path: Path) -> None:
    genkey = tmp_path / "case.genkey"
    genkey.write_text("ENDCASE\n", encoding="utf-8")
    attempts = 0

    class FakePopen:
        def __init__(self, args, *, cwd, stdout, stderr, bufsize, text, encoding, errors):
            nonlocal attempts
            attempts += 1
            self.stdout = io.StringIO(
                "ERROR license checkout failed for batch 2025.04\n"
            )

        def wait(self) -> int:
            return 1

    sleeps: list[float] = []
    monkeypatch.setattr("fabot.olga.opi_adapter.subprocess.Popen", FakePopen)
    monkeypatch.setattr("fabot.olga.opi_adapter.time.sleep", sleeps.append)

    adapter = OpiBatchAdapter(
        toolchain=_toolchain(tmp_path),
        stream_stdout=False,
        license_retry_interval_s=0.25,
        license_retry_max_attempts=3,
    )

    with pytest.raises(OpiLicenseUnavailable, match="after 3 attempts"):
        adapter._invoke_opi(genkey, "case")

    assert attempts == 3
    assert sleeps == [0.25, 0.25]
    assert "giving up after 3 attempts" in (
        tmp_path / "case.live.log"
    ).read_text(encoding="utf-8")


def test_invoke_opi_can_disable_license_retry(monkeypatch, tmp_path: Path) -> None:
    genkey = tmp_path / "case.genkey"
    genkey.write_text("ENDCASE\n", encoding="utf-8")

    class FakePopen:
        def __init__(self, args, *, cwd, stdout, stderr, bufsize, text, encoding, errors):
            self.stdout = io.StringIO(
                "ERROR license checkout failed for batch 2025.04\n"
            )

        def wait(self) -> int:
            return 1

    monkeypatch.setattr("fabot.olga.opi_adapter.subprocess.Popen", FakePopen)

    adapter = OpiBatchAdapter(
        toolchain=_toolchain(tmp_path),
        stream_stdout=False,
        retry_license=False,
    )

    with pytest.raises(OpiLicenseUnavailable):
        adapter._invoke_opi(genkey, "case")


def test_license_retry_cap_must_be_positive(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="license_retry_max_attempts"):
        OpiBatchAdapter(
            toolchain=_toolchain(tmp_path),
            stream_stdout=False,
            license_retry_max_attempts=0,
        )
