"""Async log tailer for SSE streaming.

Tails one file: emits the existing tail (last ``seed_bytes``) once,
then yields new bytes every ``poll_s`` until the consumer disconnects
or ``stop_after_s`` of inactivity passes.

Runs file IO in a thread executor so the FastAPI event loop stays
responsive.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import AsyncIterator

DEFAULT_POLL_S = 0.5
DEFAULT_SEED_BYTES = 8 * 1024
DEFAULT_STOP_AFTER_IDLE_S = 60 * 60


async def tail_file(
    path: Path,
    *,
    poll_s: float = DEFAULT_POLL_S,
    seed_bytes: int = DEFAULT_SEED_BYTES,
    stop_after_idle_s: float = DEFAULT_STOP_AFTER_IDLE_S,
    until_path_exists: Path | None = None,
) -> AsyncIterator[str]:
    """Async generator yielding SSE-formatted ``data:`` chunks.

    If ``until_path_exists`` is set, the generator emits a final
    ``event: done`` once that file appears, then stops.
    """
    loop = asyncio.get_event_loop()

    def _read_seed() -> tuple[bytes, int]:
        if not path.is_file():
            return (b"", 0)
        size = path.stat().st_size
        with path.open("rb") as fh:
            if size > seed_bytes:
                fh.seek(size - seed_bytes)
            return (fh.read(), size)

    data, pos = await loop.run_in_executor(None, _read_seed)
    if data:
        yield _format_sse(data.decode("utf-8", errors="replace"))

    last_change = time.monotonic()
    while True:
        await asyncio.sleep(poll_s)

        def _read_new(p: int) -> tuple[bytes, int]:
            if not path.is_file():
                return (b"", p)
            size = path.stat().st_size
            if size <= p:
                return (b"", p)
            with path.open("rb") as fh:
                fh.seek(p)
                return (fh.read(), size)

        chunk, pos = await loop.run_in_executor(None, _read_new, pos)
        if chunk:
            last_change = time.monotonic()
            yield _format_sse(chunk.decode("utf-8", errors="replace"))

        if until_path_exists is not None and until_path_exists.is_file():
            yield "event: done\ndata: result.json appeared\n\n"
            return

        if time.monotonic() - last_change > stop_after_idle_s:
            yield "event: idle\ndata: tail closed (idle timeout)\n\n"
            return


def _format_sse(text: str) -> str:
    """Format a chunk of text as one SSE message (escaping line breaks)."""
    # SSE "data:" lines split on \n
    lines = text.splitlines()
    if not lines:
        return ""
    return "".join(f"data: {line}\n" for line in lines) + "\n"
