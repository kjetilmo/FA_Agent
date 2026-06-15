"""Local FastAPI spectator dashboard for FA Bot runs.

Phase 11a (read-only). Watches ``runs/`` on disk plus the OS process list,
exposes a small HTMX-driven web UI at ``localhost:8765`` for monitoring
ongoing OLGA simulations and inspecting historical results.

No write endpoints. The dashboard does not invoke ``fabot.cli`` or any
adapter — it observes the filesystem and the process list only.
"""

from .app import create_app

__all__ = ["create_app"]
