"""Self-reported usage telemetry.

The FA Expert agent calls :func:`log_usage` (via ``fabot log-usage``)
at the end of each scope to record which instruction packs and which
fabot tools/CLI subcommands it actually consulted. The records are
appended to a single workspace-global JSONL file so simple pandas
analysis can answer "which rules earn their keep, which are dead
weight".

This is **self-reporting** — the LLM names what it used; there is no
runtime hook that proves it. Treat the data as a relative-frequency
signal across many runs, not as ground truth for any single run.

Record schema (all fields optional except ``project`` and ``scope``)::

    {
      "recorded_at":  "2026-05-11T10:23:14Z",   # filled in by log_usage
      "project":      "gas-in-the-north",
      "scope":        "blowdown",
      "recipe":       "H",                      # recipe code or None
      "rules":        ["fa-workflow",
                       "fa-recipes:H",
                       "fa-heuristics:hydrate"],
      "tools":        ["run-case", "run-chain",
                       "estimate-pressure-drop"],
      "notes":        "free-form text",
    }

The ``rules`` list is conventional: bare pack stem (``fa-workflow``)
or ``pack:section`` (``fa-recipes:H``). The ``tools`` list uses fabot
CLI subcommand names / MCP tool names verbatim.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

DEFAULT_USAGE_ROOT = Path("runs") / "_telemetry"
USAGE_FILENAME = "usage.jsonl"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def log_usage(
    record: Mapping[str, Any],
    *,
    root: Path | str | None = None,
) -> Path:
    """Append a single usage record to ``<root>/usage.jsonl``.

    ``root`` defaults to :data:`DEFAULT_USAGE_ROOT`
    (``runs/_telemetry/``). The directory is created on demand. The
    record must carry at least ``project`` and ``scope``; anything
    else is accepted verbatim. A ``recorded_at`` UTC timestamp is
    injected if not already present.

    Returns the path to the JSONL file that was written to.
    """
    if "project" not in record or "scope" not in record:
        raise ValueError("usage record must include 'project' and 'scope'")
    payload = dict(record)
    payload.setdefault("recorded_at", _utc_now_iso())
    root_path = Path(root) if root is not None else DEFAULT_USAGE_ROOT
    root_path.mkdir(parents=True, exist_ok=True)
    target = root_path / USAGE_FILENAME
    with target.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(payload, default=str, ensure_ascii=False))
        fh.write("\n")
    return target
