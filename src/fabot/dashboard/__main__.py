"""``python -m fabot.dashboard`` entrypoint.

Launches the FastAPI dashboard with uvicorn on localhost.
"""

from __future__ import annotations

import argparse
from pathlib import Path

import uvicorn

from .app import create_app


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="fabot-dashboard")
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Bind host (default 127.0.0.1 — localhost only).",
    )
    parser.add_argument("--port", type=int, default=8765, help="Bind port (default 8765).")
    parser.add_argument(
        "--runs-root",
        type=Path,
        default=None,
        help="Path to the runs/ directory to monitor (default ./runs/).",
    )
    parser.add_argument(
        "--reload",
        action="store_true",
        help="Reload on source change (development only).",
    )
    args = parser.parse_args(argv)

    if args.host not in {"127.0.0.1", "localhost", "::1"}:
        # Phase 11a is intrinsically read-only, but we still refuse to bind
        # to non-loopback interfaces by default — the chat phase 11b will
        # add auth before enabling that.
        parser.error(
            "binding to a non-loopback host is not allowed in spectator mode. "
            "Use 127.0.0.1 or localhost."
        )

    app = create_app(runs_root=args.runs_root)
    uvicorn.run(app, host=args.host, port=args.port, reload=args.reload, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
