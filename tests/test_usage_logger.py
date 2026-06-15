"""Tests for the self-reported usage telemetry endpoint."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from fabot.cli import main as cli_main
from fabot.tools.usage_logger import USAGE_FILENAME, log_usage


def _read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_log_usage_appends_with_timestamp(tmp_path: Path) -> None:
    target = log_usage(
        {"project": "demo", "scope": "sizing", "rules": ["fa-workflow"]},
        root=tmp_path,
    )
    assert target == tmp_path / USAGE_FILENAME
    records = _read_jsonl(target)
    assert len(records) == 1
    rec = records[0]
    assert rec["project"] == "demo"
    assert rec["scope"] == "sizing"
    assert rec["rules"] == ["fa-workflow"]
    assert rec["recorded_at"].endswith("Z")

    log_usage(
        {"project": "demo", "scope": "blowdown", "tools": ["run-chain"]},
        root=tmp_path,
    )
    records = _read_jsonl(target)
    assert len(records) == 2
    assert records[1]["scope"] == "blowdown"
    assert records[1]["tools"] == ["run-chain"]


def test_log_usage_requires_project_and_scope(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        log_usage({"project": "demo"}, root=tmp_path)
    with pytest.raises(ValueError):
        log_usage({"scope": "sizing"}, root=tmp_path)


def test_cli_log_usage_writes_jsonl(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = tmp_path / "telemetry"
    rc = cli_main([
        "log-usage",
        "--project", "gas-in-the-north",
        "--scope", "blowdown",
        "--recipe", "H",
        "--rules", "fa-workflow,fa-recipes:H,fa-heuristics:hydrate",
        "--tools", "run-case,run-chain",
        "--notes", "smoke",
        "--root", str(root),
    ])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True
    target = Path(out["path"])
    assert target == root / USAGE_FILENAME
    records = _read_jsonl(target)
    assert len(records) == 1
    rec = records[0]
    assert rec["project"] == "gas-in-the-north"
    assert rec["scope"] == "blowdown"
    assert rec["recipe"] == "H"
    assert rec["rules"] == ["fa-workflow", "fa-recipes:H", "fa-heuristics:hydrate"]
    assert rec["tools"] == ["run-case", "run-chain"]
    assert rec["notes"] == "smoke"


def test_cli_log_usage_from_json_with_overrides(tmp_path: Path) -> None:
    root = tmp_path / "telemetry"
    payload = tmp_path / "rec.json"
    payload.write_text(
        json.dumps({"project": "p", "scope": "s", "rules": ["fa-workflow"]}),
        encoding="utf-8",
    )
    rc = cli_main([
        "log-usage",
        "--from-json", str(payload),
        "--scope", "override-scope",
        "--tools", "run-case",
        "--root", str(root),
        "--out", str(tmp_path / "ack.json"),
    ])
    assert rc == 0
    records = _read_jsonl(root / USAGE_FILENAME)
    assert len(records) == 1
    rec = records[0]
    assert rec["project"] == "p"
    assert rec["scope"] == "override-scope"
    assert rec["rules"] == ["fa-workflow"]
    assert rec["tools"] == ["run-case"]
