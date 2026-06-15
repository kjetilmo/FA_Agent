"""Discovery of generated ``lessons-learned.md`` files under ``runs/``.

Flow-assurance scopes use project lessons files as durable study memory.
This module makes those files cheap for coding agents to find when a
lesson should graduate into source code, tests, docs, or instruction
packs.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

LESSONS_FILENAME = "lessons-learned.md"

LessonFocus = Literal["all", "implementation"]

_IMPLEMENTATION_SECTIONS = frozenset(
    {
        "execution lessons",
        "reusable ideas / improvements",
        "reusable ideas",
        "improvements",
        "open follow-ups",
        "recommended next checks",
    }
)

_IMPLEMENTATION_KEYWORDS = frozenset(
    {
        "bug",
        "cli",
        "code",
        "copilot",
        "dashboard",
        "defect",
        "do not",
        "docs",
        "documentation",
        "follow-up",
        "implementation",
        "instruction",
        "mcp",
        "multi-source",
        "never",
        "quirk",
        "recipe",
        "reporting",
        "runner",
        "schema",
        "sidecar",
        "template",
        "tool",
        "workflow",
    }
)


class LessonSnippet(BaseModel):
    """One actionable chunk from a lessons document."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    section: str | None = None
    heading: str | None = None
    start_line: int = Field(ge=1)
    text: str
    matched_keywords: tuple[str, ...] = ()


class LessonsDocument(BaseModel):
    """A generated lessons file plus selected snippets from it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    project: str | None = None
    location: str
    path: str
    title: str | None = None
    mtime: float | None = None
    n_snippets: int
    truncated_snippets: int = 0
    snippets: tuple[LessonSnippet, ...] = ()


class LessonsIndex(BaseModel):
    """Index returned by ``fabot lessons-index``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    runs_root: str
    focus: LessonFocus
    n_documents: int
    documents: tuple[LessonsDocument, ...] = ()


def scan_lessons(
    runs_root: Path | str = "runs",
    *,
    focus: LessonFocus = "implementation",
    max_chars: int = 1200,
    max_snippets_per_file: int = 20,
) -> LessonsIndex:
    """Return a read-only index of generated lessons files.

    ``focus="implementation"`` keeps the output suitable for coding-agent
    context by selecting sections and notes that look like code, tooling,
    documentation, dashboard, or instruction follow-up candidates. The
    original files remain the source of truth; this is just a compact map
    of what to read next.
    """
    root = Path(runs_root).expanduser().resolve()
    if focus not in ("all", "implementation"):
        raise ValueError("focus must be 'all' or 'implementation'")
    if max_chars <= 0:
        raise ValueError("max_chars must be > 0")
    if max_snippets_per_file <= 0:
        raise ValueError("max_snippets_per_file must be > 0")
    if not root.is_dir():
        return LessonsIndex(
            runs_root=str(root),
            focus=focus,
            n_documents=0,
            documents=(),
        )

    documents: list[LessonsDocument] = []
    for path in sorted(root.rglob(LESSONS_FILENAME), key=lambda candidate: candidate.as_posix()):
        if not path.is_file():
            continue
        try:
            source = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        snippets = [
            snippet
            for snippet in _snippets_from_markdown(source, max_chars=max_chars)
            if focus == "all" or _is_implementation_snippet(snippet)
        ]
        selected = snippets[:max_snippets_per_file]
        documents.append(
            LessonsDocument(
                project=_project_for(path, root),
                location=_location_for(path, root),
                path=_display_path(path),
                title=_title_from_markdown(source),
                mtime=path.stat().st_mtime,
                n_snippets=len(snippets),
                truncated_snippets=max(0, len(snippets) - len(selected)),
                snippets=tuple(selected),
            )
        )

    return LessonsIndex(
        runs_root=str(root),
        focus=focus,
        n_documents=len(documents),
        documents=tuple(documents),
    )


def _snippets_from_markdown(source: str, *, max_chars: int) -> list[LessonSnippet]:
    lines = source.splitlines()
    snippets: list[LessonSnippet] = []
    section: str | None = None
    heading: str | None = None
    block: list[str] = []
    block_start = 1

    def flush_block() -> None:
        nonlocal block, block_start
        text = "\n".join(block).strip()
        if not text:
            block = []
            return
        matched = _matched_keywords("\n".join(part for part in (section, heading, text) if part))
        snippets.append(
            LessonSnippet(
                section=section,
                heading=heading,
                start_line=block_start,
                text=_truncate(text, max_chars),
                matched_keywords=matched,
            )
        )
        block = []

    for line_number, line in enumerate(lines, start=1):
        stripped = line.strip()
        if stripped.startswith("#"):
            heading_level, heading_text = _parse_heading(stripped)
            if heading_level is not None:
                flush_block()
                if heading_level == 2:
                    section = heading_text
                    heading = None
                elif heading_level >= 3:
                    heading = heading_text
                continue
        if not stripped:
            flush_block()
            continue
        if not block:
            block_start = line_number
        block.append(line)
    flush_block()
    return snippets


def _parse_heading(stripped_line: str) -> tuple[int | None, str | None]:
    marker = stripped_line.split(" ", 1)[0]
    if not marker or set(marker) != {"#"}:
        return None, None
    if len(marker) > 6:
        return None, None
    title = stripped_line[len(marker):].strip()
    return len(marker), title or None


def _is_implementation_snippet(snippet: LessonSnippet) -> bool:
    section = (snippet.section or "").strip().lower()
    if section in _IMPLEMENTATION_SECTIONS:
        return True
    return bool(snippet.matched_keywords)


def _matched_keywords(text: str) -> tuple[str, ...]:
    lower = text.lower()
    return tuple(
        keyword for keyword in sorted(_IMPLEMENTATION_KEYWORDS) if keyword in lower
    )


def _truncate(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 3].rstrip() + "..."


def _title_from_markdown(source: str) -> str | None:
    for line in source.splitlines():
        heading_level, heading_text = _parse_heading(line.strip())
        if heading_level == 1:
            return heading_text
    return None


def _project_for(path: Path, root: Path) -> str | None:
    try:
        relative = path.relative_to(root)
    except ValueError:
        return None
    return relative.parts[0] if len(relative.parts) >= 2 else None


def _location_for(path: Path, root: Path) -> str:
    try:
        relative = path.relative_to(root)
    except ValueError:
        return path.parent.as_posix()
    return Path(*relative.parts[:-1]).as_posix() if len(relative.parts) > 1 else "."


def _display_path(path: Path) -> str:
    try:
        return path.resolve().relative_to(Path.cwd().resolve()).as_posix()
    except ValueError:
        return str(path)


__all__ = [
    "LESSONS_FILENAME",
    "LessonFocus",
    "LessonSnippet",
    "LessonsDocument",
    "LessonsIndex",
    "scan_lessons",
]