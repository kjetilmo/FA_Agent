"""``fabot-mcp`` console entry point — start the MCP stdio server."""

from __future__ import annotations


def main(argv: list[str] | None = None) -> int:
    from fabot.mcp.server import main as serve_main

    serve_main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
