"""OS-level OLGA process inspector.

Surfaces the live ``opi.exe`` / ``Olga-*.exe`` / ``OlgaIntSim-*.exe``
processes with CPU and memory usage, and correlates each one back to a
workdir under ``runs/`` (when possible) by inspecting its ``cwd`` first,
then its command-line for an absolute workdir path. Read-only — never
signals or kills processes.

Process names are matched by a regex so future OLGA versions
(``Olga-2026.x.exe`` etc.) are picked up without code changes.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

try:
    import psutil  # type: ignore[import-untyped]
except ImportError:  # pragma: no cover - dashboard extras not installed
    psutil = None  # type: ignore[assignment]

# Match: opi.exe, Olga-2025.1.2.exe, OlgaIntSim-2025.1.2.exe,
# OlgaOpc-2025.1.2.exe, plus any future Olga<suffix>-<version>.exe.
# Case-insensitive, anchored.
OLGA_PROCESS_PATTERN = re.compile(
    r"^(opi|olga(?:[a-z]*)(?:[-_][\d.]+)?)\.exe$",
    re.IGNORECASE,
)


def is_olga_process_name(name: str) -> bool:
    """Return True if ``name`` looks like an OLGA-suite executable."""
    return bool(OLGA_PROCESS_PATTERN.match(name or ""))


@dataclass(frozen=True)
class ProcessInfo:
    pid: int
    name: str
    cpu_percent: float
    memory_mb: float
    cwd: Path | None
    workdir: Path | None  # resolved relative to runs_root, when possible
    started_at: float  # epoch seconds


def _match_workdir(cwd: Path | None, cmdline: list[str], runs_root: Path) -> Path | None:
    runs_root = runs_root.resolve()
    if cwd is not None:
        try:
            cwd.resolve().relative_to(runs_root)
            return cwd.resolve()
        except (ValueError, OSError):
            pass
    # Fall back to scanning cmdline for an absolute path under runs_root
    for tok in cmdline:
        if not tok or len(tok) < 4:
            continue
        try:
            p = Path(tok).resolve()
        except OSError:
            continue
        try:
            p.relative_to(runs_root)
            # If it's a file, take its parent
            return p.parent if p.is_file() else p
        except ValueError:
            continue
    return None


def list_olga_processes(runs_root: Path) -> list[ProcessInfo]:
    """Return one :class:`ProcessInfo` per live OLGA process.

    Returns an empty list when ``psutil`` is not installed or the host
    is not Windows. Never raises on per-process access errors — those
    processes are silently skipped.
    """
    if psutil is None:
        return []
    # Cheap fast path: enumerate only ``pid`` + ``name`` (one syscall per
    # process), filter by name *before* any of the expensive psutil calls
    # (cpu/mem/cwd/cmdline each cost a Win32 OpenProcess + query). On a
    # busy Windows box with hundreds of processes this turns a ~1.5–2 s
    # walk into a few ms when no OLGA is running.
    candidates: list = []
    for proc in psutil.process_iter(attrs=["pid", "name"]):
        name = (proc.info.get("name") if proc.info else None) or ""
        if is_olga_process_name(name):
            candidates.append((proc, name))
    if not candidates:
        return []
    out: list[ProcessInfo] = []
    for proc, name in candidates:
        try:
            with proc.oneshot():
                pid = proc.pid
                cpu = proc.cpu_percent(interval=None)
                mem_mb = proc.memory_info().rss / (1024 * 1024)
                try:
                    cwd_str = proc.cwd()
                    cwd: Path | None = Path(cwd_str) if cwd_str else None
                except (psutil.AccessDenied, psutil.NoSuchProcess, OSError):
                    cwd = None
                try:
                    cmdline = proc.cmdline()
                except (psutil.AccessDenied, psutil.NoSuchProcess):
                    cmdline = []
                started_at = proc.create_time()
            workdir = _match_workdir(cwd, cmdline, runs_root)
            out.append(
                ProcessInfo(
                    pid=pid,
                    name=name,
                    cpu_percent=cpu,
                    memory_mb=mem_mb,
                    cwd=cwd,
                    workdir=workdir,
                    started_at=started_at,
                )
            )
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    out.sort(key=lambda p: p.started_at)
    return out
