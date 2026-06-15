"""Report/document discovery and rendering for the dashboard.

FA agents write Markdown reports under ``runs/<project>/``. This
module keeps those files as the canonical source and turns them into a
safe, project-scoped browser view for the dashboard.
"""

from __future__ import annotations

import csv
import html
import math
import mimetypes
import posixpath
import re
from pathlib import Path, PurePosixPath
from urllib.parse import quote, urlsplit

try:  # pragma: no cover - optional dependency fallback is exercised by import shape
    import bleach
    import markdown
except Exception:  # noqa: BLE001 - dashboard can still render escaped fallback text
    bleach = None  # type: ignore[assignment]
    markdown = None  # type: ignore[assignment]

from fabot.workspace import (
    RelevanceRecord,
    find_case_json,
    read_project_manifest,
    read_relevance,
    read_scope_manifest,
)

_DOC_LABELS = {
    "report.md": "Project report",
    "README.md": "README",
    "lessons-learned.md": "Lessons learned",
}
_SCOPE_DOC_LABELS = {
    "report.md": "Scope report",
    "plan.md": "Plan",
    "README.md": "README",
}
_INLINE_LINK_RE = re.compile(r"(!?\[[^\]]*\]\()([^)]+)(\))")
_CODE_SPAN_RE = re.compile(r"<code>([^<]+)</code>")
_TABLE_CELL_TEXT_RE = re.compile(r"(<td(?:\s[^>]*)?>)([^<]+)(</td>)")
_SAFE_PROTOCOLS = {"http", "https", "mailto", "tel"}
_TEXT_EXTENSIONS = {
    ".csv",
    ".geninp",
    ".genkey",
    ".inp",
    ".json",
    ".key",
    ".log",
    ".md",
    ".opi",
    ".out",
    ".simout",
    ".txt",
}
_PLOT_IMAGE_EXTENSIONS = {".gif", ".jpeg", ".jpg", ".png", ".svg", ".webp"}
_PLOTLY_CSV_MAX_ROWS = 5000
_PLOTLY_CSV_MAX_BYTES = 5_000_000


class ReportPathError(ValueError):
    """A requested report path is malformed or escapes the project."""


def project_report_href(project: str) -> str:
    return f"/reports/{quote(project, safe='')}"


def doc_href(project: str, rel_path: str) -> str:
    rel_path = _clean_rel_for_url(rel_path)
    if rel_path == "report.md":
        return project_report_href(project)
    return f"/reports/{quote(project, safe='')}/docs/{_quote_rel_path(rel_path)}"


def artifact_href(project: str, rel_path: str) -> str:
    rel_path = _clean_rel_for_url(rel_path)
    return f"/reports/{quote(project, safe='')}/artifacts/{_quote_rel_path(rel_path)}"


def plot_data_href(project: str, rel_path: str) -> str:
    rel_path = _clean_rel_for_url(rel_path)
    return f"/reports/{quote(project, safe='')}/plot-data/{_quote_rel_path(rel_path)}"


def media_type_for(path: Path) -> str:
    guessed, _ = mimetypes.guess_type(path.name)
    if guessed:
        return guessed
    if path.suffix.lower() in _TEXT_EXTENSIONS:
        return "text/plain; charset=utf-8"
    return "application/octet-stream"


def scan_reports(runs_root: Path | str, *, show_stale: bool = False) -> list[dict]:
    """Return dashboard-friendly report metadata for every project."""
    root = Path(runs_root).expanduser().resolve()
    if not root.is_dir():
        return []

    projects: list[dict] = []
    for project_dir in sorted(root.iterdir(), key=lambda p: p.name.lower()):
        if not _visible_project_dir(project_dir):
            continue
        project = project_dir.name
        manifest = _read_project_quiet(project_dir)
        project_docs = _project_documents(project, project_dir)
        scopes, hidden = _scope_documents(project, project_dir, show_stale=show_stale)
        if manifest is None and not project_docs and not scopes:
            continue
        report = _doc_for(project_docs, "report.md")
        projects.append(
            {
                "name": project,
                "href": project_report_href(project),
                "description": getattr(manifest, "description", None),
                "updated_at": getattr(manifest, "updated_at", None),
                "documents": project_docs,
                "report": report,
                "has_report": report is not None,
                "scopes": scopes,
                "hidden": hidden,
                "scope_count": len(scopes),
                "published_scope_count": sum(1 for scope in scopes if scope["has_report"]),
            }
        )
    projects.sort(key=lambda row: (not row["has_report"], row["name"].lower()))
    return projects


def scope_primary_document(
    runs_root: Path | str,
    project: str,
    scope: str,
) -> dict | None:
    """Return the best scope document link, preferring ``report.md``."""
    project_dir = resolve_project_dir(runs_root, project)
    if not _safe_segment(scope):
        return None
    scope_dir = (project_dir / scope).resolve()
    try:
        scope_dir.relative_to(project_dir)
    except ValueError:
        return None
    if not scope_dir.is_dir():
        return None
    docs = _scope_doc_links(project, scope, scope_dir)
    return _doc_for(docs, f"{scope}/report.md") or _doc_for(docs, f"{scope}/plan.md")


def project_has_report(runs_root: Path | str, project: str) -> bool:
    project_dir = resolve_project_dir(runs_root, project)
    return (project_dir / "report.md").is_file()


def resolve_project_dir(runs_root: Path | str, project: str) -> Path:
    if not _safe_segment(project):
        raise ReportPathError(f"invalid project name {project!r}")
    root = Path(runs_root).expanduser().resolve()
    project_dir = (root / project).resolve()
    try:
        project_dir.relative_to(root)
    except ValueError as exc:
        raise ReportPathError("project path escapes runs root") from exc
    if not project_dir.is_dir():
        raise FileNotFoundError(f"project not found: {project}")
    return project_dir


def resolve_project_file(
    runs_root: Path | str,
    project: str,
    rel_path: str,
    *,
    must_be_markdown: bool = False,
) -> Path:
    """Resolve ``rel_path`` under ``runs/<project>/`` and refuse traversal."""
    project_dir = resolve_project_dir(runs_root, project)
    parts = _safe_rel_parts(rel_path)
    if not parts:
        raise ReportPathError("empty document path")
    target = project_dir.joinpath(*parts).resolve()
    try:
        target.relative_to(project_dir)
    except ValueError as exc:
        raise ReportPathError("document path escapes project") from exc
    if must_be_markdown and target.suffix.lower() != ".md":
        raise ReportPathError("document route only renders Markdown files")
    if not target.is_file():
        raise FileNotFoundError(f"document not found: {rel_path}")
    return target


def document_context(runs_root: Path | str, project: str, rel_path: str) -> dict:
    """Build template context for a rendered Markdown document."""
    rel_path = _clean_rel_for_url(rel_path)
    target = resolve_project_file(runs_root, project, rel_path, must_be_markdown=True)
    source = target.read_text(encoding="utf-8")
    rendered = render_markdown(
        source,
        project=project,
        base_rel_path=rel_path,
        case_links=case_links_for_document(runs_root, project, rel_path),
    )
    return {
        "project": project,
        "title": title_from_markdown(source) or _title_from_rel_path(rel_path),
        "rel_path": rel_path,
        "html": rendered,
        "raw_href": artifact_href(project, rel_path),
        "plot_assets": plot_assets_for_document(runs_root, project, rel_path),
        "relevance": _document_relevance_context(runs_root, project, rel_path),
        "mtime": target.stat().st_mtime,
    }


def plot_assets_for_document(runs_root: Path | str, project: str, rel_path: str) -> dict:
    """Return adjacent static and CSV plot artifacts for a report document."""
    target = resolve_project_file(runs_root, project, rel_path, must_be_markdown=True)
    project_dir = resolve_project_dir(runs_root, project)
    doc_dir = target.parent

    images: list[dict] = []
    image_dirs = [doc_dir]
    plots_dir = doc_dir / "plots"
    if plots_dir.is_dir():
        image_dirs.append(plots_dir)
    seen_images: set[Path] = set()
    for image_dir in image_dirs:
        for path in sorted(image_dir.iterdir(), key=lambda p: p.name.lower()):
            if path in seen_images or not _is_plot_image(path):
                continue
            seen_images.add(path)
            rel = path.relative_to(project_dir).as_posix()
            images.append(
                {
                    "label": _title_from_rel_path(rel),
                    "rel_path": rel,
                    "href": artifact_href(project, rel),
                    "mtime": path.stat().st_mtime,
                }
            )

    plotly: list[dict] = []
    for path in sorted(doc_dir.glob("*.csv"), key=lambda p: p.name.lower()):
        if not _is_plotly_csv(path):
            continue
        rel = path.relative_to(project_dir).as_posix()
        plotly.append(
            {
                "label": _title_from_rel_path(rel),
                "rel_path": rel,
                "data_href": plot_data_href(project, rel),
                "raw_href": artifact_href(project, rel),
                "mtime": path.stat().st_mtime,
            }
        )

    return {"images": images, "plotly": plotly}


def csv_plot_payload(runs_root: Path | str, project: str, rel_path: str) -> dict:
    """Parse a project-scoped CSV artifact into dashboard Plotly input data."""
    rel_path = _clean_rel_for_url(rel_path)
    target = resolve_project_file(runs_root, project, rel_path)
    if target.suffix.lower() != ".csv":
        raise ReportPathError("plot-data route only reads CSV files")
    size = target.stat().st_size
    if size > _PLOTLY_CSV_MAX_BYTES:
        raise ReportPathError("CSV is too large for dashboard Plotly embedding")

    rows: list[dict] = []
    fieldnames: list[str] = []
    truncated = False
    with target.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        fieldnames = [name for name in (reader.fieldnames or []) if name]
        for index, raw_row in enumerate(reader):
            if index >= _PLOTLY_CSV_MAX_ROWS:
                truncated = True
                break
            row: dict[str, object | None] = {}
            for name in fieldnames:
                row[name] = _csv_value(raw_row.get(name))
            rows.append(row)

    columns = [_csv_column_meta(name, rows) for name in fieldnames]
    return {
        "title": _title_from_rel_path(rel_path),
        "rel_path": rel_path,
        "raw_href": artifact_href(project, rel_path),
        "columns": columns,
        "rows": rows,
        "row_count": len(rows),
        "truncated": truncated,
    }


def case_links_for_document(runs_root: Path | str, project: str, rel_path: str) -> dict[str, str]:
    """Map case workdir names to dashboard output-inspector links."""
    project_dir = resolve_project_dir(runs_root, project)
    base_dir = PurePosixPath(_clean_rel_for_url(rel_path)).parent
    context_parts = () if str(base_dir) == "." else base_dir.parts
    candidates: dict[str, tuple[tuple[int, int, str], str]] = {}
    seen_dirs: set[Path] = set()

    for case_sidecar in sorted(project_dir.rglob("case*.json"), key=lambda p: p.as_posix().lower()):
        workdir = case_sidecar.parent
        if workdir in seen_dirs or find_case_json(workdir) is None:
            continue
        seen_dirs.add(workdir)
        rel = PurePosixPath(workdir.relative_to(project_dir).as_posix())
        if not rel.parts:
            continue
        case_name = rel.name
        parent_parts = rel.parent.parts if str(rel.parent) != "." else ()
        score = _case_link_score(context_parts, parent_parts)
        href = _case_explorer_href(project, rel)
        current = candidates.get(case_name)
        if current is None or score > current[0]:
            candidates[case_name] = (score, href)
    return {name: href for name, (_, href) in candidates.items()}


def render_markdown(
    source: str,
    *,
    project: str,
    base_rel_path: str,
    case_links: dict[str, str] | None = None,
) -> str:
    """Render Markdown to sanitized HTML with project-scoped relative links."""
    rewritten = rewrite_markdown_links(source, project=project, base_rel_path=base_rel_path)
    if markdown is None or bleach is None:
        rendered = _render_escaped_markdown(rewritten)
        return link_case_references(rendered, case_links or {})
    html_text = markdown.markdown(
        rewritten,
        extensions=["extra", "sane_lists", "toc"],
        output_format="html5",
    )
    return link_case_references(sanitize_html(html_text), case_links or {})


def link_case_references(html_text: str, case_links: dict[str, str]) -> str:
    """Link exact case-name references in rendered report tables/code spans."""
    if not case_links:
        return html_text

    def _case_href(text: str) -> str | None:
        return case_links.get(html.unescape(text.strip()))

    def _link_code(match: re.Match[str]) -> str:
        text = match.group(1)
        href = _case_href(text)
        if href is None:
            return match.group(0)
        return f'<a class="report-case-link" href="{html.escape(href, quote=True)}"><code>{text}</code></a>'

    def _link_plain_cell(match: re.Match[str]) -> str:
        opener, text, closer = match.groups()
        href = _case_href(text)
        if href is None:
            return match.group(0)
        return (
            f'{opener}<a class="report-case-link" '
            f'href="{html.escape(href, quote=True)}">{text.strip()}</a>{closer}'
        )

    linked = _CODE_SPAN_RE.sub(_link_code, html_text)
    return _TABLE_CELL_TEXT_RE.sub(_link_plain_cell, linked)


def sanitize_html(html_text: str) -> str:
    if bleach is None:
        return html.escape(html_text)
    allowed_tags = {
        "a",
        "blockquote",
        "br",
        "code",
        "dd",
        "del",
        "details",
        "div",
        "dl",
        "dt",
        "em",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "hr",
        "img",
        "li",
        "ol",
        "p",
        "pre",
        "span",
        "strong",
        "sub",
        "summary",
        "sup",
        "table",
        "tbody",
        "td",
        "th",
        "thead",
        "tr",
        "ul",
    }
    allowed_attrs = {
        "*": ["id", "title"],
        "a": ["href", "title"],
        "img": ["alt", "src", "title"],
        "td": ["align"],
        "th": ["align"],
    }
    return bleach.clean(
        html_text,
        tags=allowed_tags,
        attributes=allowed_attrs,
        protocols=sorted(_SAFE_PROTOCOLS),
        strip=True,
    )


def rewrite_markdown_links(source: str, *, project: str, base_rel_path: str) -> str:
    def _replace(match: re.Match[str]) -> str:
        prefix, target, suffix = match.groups()
        is_image = prefix.startswith("!")
        url, title, angled = _split_markdown_target(target)
        rewritten = rewrite_url(url, project=project, base_rel_path=base_rel_path, image=is_image)
        rendered = f"<{rewritten}>" if angled else rewritten
        if title:
            rendered = f"{rendered} {title}"
        return f"{prefix}{rendered}{suffix}"

    return _INLINE_LINK_RE.sub(_replace, source)


def rewrite_url(
    url: str,
    *,
    project: str,
    base_rel_path: str,
    image: bool = False,
) -> str:
    raw = url.strip()
    if not raw or raw.startswith("#"):
        return raw
    split = urlsplit(raw)
    if split.scheme or split.netloc:
        return raw if split.scheme.lower() in _SAFE_PROTOCOLS else "#"
    if raw.startswith("/") or raw.startswith("\\"):
        return "#"

    base_dir = posixpath.dirname(_clean_rel_for_url(base_rel_path))
    joined = posixpath.normpath(posixpath.join(base_dir, split.path))
    if joined == ".":
        joined = ""
    if joined.startswith("../") or joined == ".." or posixpath.isabs(joined):
        return "#"

    href = artifact_href(project, joined) if image or not joined.lower().endswith(".md") else doc_href(project, joined)
    if split.query:
        href = f"{href}?{split.query}"
    if split.fragment:
        href = f"{href}#{split.fragment}"
    return href


def title_from_markdown(source: str) -> str | None:
    for line in source.splitlines():
        stripped = line.strip()
        if stripped.startswith("# "):
            return stripped[2:].strip()
    return None


def _project_documents(project: str, project_dir: Path) -> list[dict]:
    docs: list[dict] = []
    for path in sorted(project_dir.glob("*.md"), key=lambda p: _project_doc_sort_key(p.name)):
        if path.is_file():
            docs.append(_doc_payload(project, path.name, _label_for_doc(path, path.name, _DOC_LABELS), path))
    return docs


def _scope_documents(
    project: str,
    project_dir: Path,
    *,
    show_stale: bool = False,
) -> tuple[list[dict], dict[str, int]]:
    scopes: list[dict] = []
    hidden = {"scopes": 0, "documents": 0, "total": 0}
    runs_root = project_dir.parent
    for scope_dir in sorted(project_dir.iterdir(), key=lambda p: p.name.lower()):
        if not _visible_scope_dir(scope_dir):
            continue
        scope_key = f"{project}/{scope_dir.name}"
        scope_relevance = read_relevance(runs_root, scope_key)
        if scope_relevance.hidden_by_default and not show_stale:
            hidden["scopes"] += 1
            hidden["documents"] += len(_scope_doc_links(project, scope_dir.name, scope_dir, show_stale=True))
            hidden["total"] += 1
            continue
        manifest = _read_scope_quiet(scope_dir)
        docs, hidden_docs = _scope_doc_links_with_hidden(
            project,
            scope_dir.name,
            scope_dir,
            show_stale=show_stale,
        )
        hidden["documents"] += hidden_docs
        if hidden_docs:
            hidden["total"] += hidden_docs
        if manifest is None and not docs:
            continue
        report = _doc_for(docs, f"{scope_dir.name}/report.md")
        primary = report or _doc_for(docs, f"{scope_dir.name}/plan.md")
        primary_rel = primary["rel_path"] if primary else None
        scopes.append(
            {
                "name": scope_dir.name,
                "recipe": getattr(manifest, "recipe", None),
                "goal": getattr(manifest, "goal", None),
                "status": getattr(manifest, "status", None),
                "summary": getattr(manifest, "summary", None),
                "relevance": _relevance_payload(scope_relevance),
                "documents": docs,
                "supporting_documents": [doc for doc in docs if doc["rel_path"] != primary_rel],
                "primary_document": primary,
                "has_report": report is not None,
                "document_count": len(docs),
                "report_state": "published" if report is not None else "not published",
            }
        )
    return scopes, hidden


def _scope_doc_links(
    project: str,
    scope: str,
    scope_dir: Path,
    *,
    show_stale: bool = False,
) -> list[dict]:
    docs, _hidden = _scope_doc_links_with_hidden(
        project,
        scope,
        scope_dir,
        show_stale=show_stale,
    )
    return docs


def _scope_doc_links_with_hidden(
    project: str,
    scope: str,
    scope_dir: Path,
    *,
    show_stale: bool = False,
) -> tuple[list[dict], int]:
    docs: list[dict] = []
    hidden = 0
    runs_root = scope_dir.parent.parent
    paths = [path for path in scope_dir.rglob("*.md") if _visible_markdown_doc(scope_dir, path)]
    for path in sorted(paths, key=lambda p: _scope_doc_sort_key(_posix_relative(p, scope_dir))):
        rel = _posix_relative(path, scope_dir)
        parts = PurePosixPath(rel).parts
        if len(parts) >= 2:
            wave_key = f"{project}/{scope}/{parts[0]}"
            wave_relevance = read_relevance(runs_root, wave_key)
            if wave_relevance.hidden_by_default and not show_stale:
                hidden += 1
                continue
        project_rel = f"{scope}/{rel}"
        docs.append(_doc_payload(project, project_rel, _label_for_doc(path, rel, _SCOPE_DOC_LABELS), path))
    return docs, hidden


def _relevance_payload(record: RelevanceRecord) -> dict:
    return {
        "state": record.state,
        "hidden": record.hidden_by_default,
        "reason": record.reason,
        "superseded_by": list(record.superseded_by),
        "tags": list(record.tags),
    }


def _document_relevance_context(
    runs_root: Path | str,
    project: str,
    rel_path: str,
) -> dict | None:
    parts = PurePosixPath(_clean_rel_for_url(rel_path)).parts
    if not parts or parts[0] in _DOC_LABELS:
        return None
    try:
        scope_record = read_relevance(runs_root, f"{project}/{parts[0]}")
        if len(parts) >= 3:
            wave_record = read_relevance(runs_root, f"{project}/{parts[0]}/{parts[1]}")
            if wave_record.state != "current":
                payload = _relevance_payload(wave_record)
                payload["key"] = wave_record.key
                payload["level"] = "wave"
                return payload
        if scope_record.state != "current":
            payload = _relevance_payload(scope_record)
            payload["key"] = scope_record.key
            payload["level"] = "scope"
            return payload
    except (OSError, ValueError):
        return None
    return None


def _doc_payload(project: str, rel_path: str, label: str, path: Path) -> dict:
    return {
        "label": label,
        "rel_path": _clean_rel_for_url(rel_path),
        "href": doc_href(project, rel_path),
        "raw_href": artifact_href(project, rel_path),
        "mtime": path.stat().st_mtime,
    }


def _doc_for(docs: list[dict], rel_path: str) -> dict | None:
    rel_path = _clean_rel_for_url(rel_path)
    return next((doc for doc in docs if doc["rel_path"] == rel_path), None)


def _is_plot_image(path: Path) -> bool:
    return path.is_file() and path.suffix.lower() in _PLOT_IMAGE_EXTENSIONS


def _is_plotly_csv(path: Path) -> bool:
    return path.is_file() and path.suffix.lower() == ".csv" and path.stat().st_size > 0


def _csv_value(value: str | None) -> object | None:
    if value is None:
        return None
    stripped = value.strip()
    if stripped == "":
        return None
    number = _parse_float(stripped)
    return number if number is not None else stripped


def _parse_float(value: str) -> float | None:
    try:
        number = float(value)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def _csv_column_meta(name: str, rows: list[dict]) -> dict:
    numeric_count = 0
    non_null_count = 0
    unique_values: set[str] = set()
    for row in rows:
        value = row.get(name)
        if value is None:
            continue
        non_null_count += 1
        if isinstance(value, int | float):
            numeric_count += 1
        if len(unique_values) <= 50:
            unique_values.add(str(value))
    return {
        "name": name,
        "numeric": non_null_count > 0 and numeric_count == non_null_count,
        "non_null_count": non_null_count,
        "unique_count": len(unique_values),
    }


def _case_link_score(context_parts: tuple[str, ...], parent_parts: tuple[str, ...]) -> tuple[int, int, str]:
    common = 0
    for left, right in zip(context_parts, parent_parts, strict=False):
        if left != right:
            break
        common += 1
    contained = int(parent_parts[: len(context_parts)] == context_parts)
    # Prefer cases under the report folder, then longest shared prefix,
    # then the nearest parent, with path text as a stable tie-breaker.
    return (contained, common, -len(parent_parts), "/".join(parent_parts))


def _case_explorer_href(project: str, rel_case_path: PurePosixPath) -> str:
    parts = [project, *rel_case_path.parts]
    encoded = "/".join(quote(part, safe="") for part in parts)
    return f"/cases/{encoded}/explorer"


def _label_for_doc(path: Path, rel_path: str, known_labels: dict[str, str]) -> str:
    name = PurePosixPath(rel_path).name
    known = known_labels.get(name)
    if known:
        return known
    return _title_from_file(path) or _title_from_rel_path(rel_path)


def _title_from_file(path: Path) -> str | None:
    try:
        return title_from_markdown(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return None


def _project_doc_sort_key(name: str) -> tuple[int, str]:
    order = {"report.md": 0, "README.md": 1, "lessons-learned.md": 2}
    return (order.get(name, 10), name.lower())


def _scope_doc_sort_key(rel_path: str) -> tuple[int, int, str]:
    name = PurePosixPath(rel_path).name
    if name == "report.md":
        priority = 0
    elif name == "plan.md":
        priority = 1
    elif name == "README.md":
        priority = 2
    elif name.endswith("-digest.md"):
        priority = 3
    elif name.endswith("-summary.md"):
        priority = 4
    elif name == "case-list.md":
        priority = 5
    else:
        priority = 10
    return (priority, len(PurePosixPath(rel_path).parts), rel_path.lower())


def _posix_relative(path: Path, root: Path) -> str:
    return path.relative_to(root).as_posix()


def _read_project_quiet(project_dir: Path):
    try:
        return read_project_manifest(project_dir)
    except (OSError, ValueError):
        return None


def _read_scope_quiet(scope_dir: Path):
    try:
        return read_scope_manifest(scope_dir)
    except (OSError, ValueError):
        return None


def _visible_project_dir(path: Path) -> bool:
    return path.is_dir() and not path.name.startswith(".") and path.name != "_telemetry"


def _visible_scope_dir(path: Path) -> bool:
    return path.is_dir() and not path.name.startswith(".") and path.name not in {"basis", "plots"}


def _visible_markdown_doc(root: Path, path: Path) -> bool:
    if not path.is_file():
        return False
    try:
        rel = path.relative_to(root)
    except ValueError:
        return False
    hidden_parts = {"__pycache__", ".pytest_cache", ".ruff_cache"}
    return all(not part.startswith(".") and part not in hidden_parts for part in rel.parts)


def _safe_segment(value: str) -> bool:
    return bool(value) and "/" not in value and "\\" not in value and value not in {".", ".."}


def _safe_rel_parts(rel_path: str) -> list[str]:
    rel_path = rel_path.replace("\\", "/").strip("/")
    if not rel_path:
        return []
    parts = rel_path.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ReportPathError(f"invalid document path {rel_path!r}")
    return parts


def _clean_rel_for_url(rel_path: str) -> str:
    parts = _safe_rel_parts(rel_path)
    return "/".join(parts)


def _quote_rel_path(rel_path: str) -> str:
    return "/".join(quote(part, safe="") for part in _safe_rel_parts(rel_path))


def _split_markdown_target(target: str) -> tuple[str, str, bool]:
    stripped = target.strip()
    if stripped.startswith("<") and ">" in stripped:
        end = stripped.find(">")
        return stripped[1:end], stripped[end + 1 :].strip(), True
    parts = stripped.split(maxsplit=1)
    if not parts:
        return "", "", False
    title = parts[1] if len(parts) > 1 else ""
    return parts[0], title, False


def _title_from_rel_path(rel_path: str) -> str:
    name = PurePosixPath(rel_path).name
    known = _DOC_LABELS.get(name) or _SCOPE_DOC_LABELS.get(name)
    if known:
        return known
    words = [word for word in re.split(r"[-_]+", PurePosixPath(rel_path).stem) if word]
    return " ".join(word.upper() if word.isupper() else word.capitalize() for word in words) or name


def _render_escaped_markdown(source: str) -> str:
    return f"<pre>{html.escape(source)}</pre>"