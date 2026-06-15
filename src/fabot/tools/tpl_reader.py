"""Reader for OLGA `.tpl` (trend) output files.

The format is a plain-text layout used by every OLGA release since at
least 2017:

* a header block of single-quoted strings (one per line),
* a ``CATALOG`` section listing the variables (count followed by
  ``'NAME:LOCATION:'  'UNIT'  'DESCRIPTION'`` rows),
* a ``TIME SERIES`` marker, and
* a numeric matrix where each row starts with a time stamp.

This module provides the minimum needed by :class:`fabot.olga.OpiBatchAdapter`
to extract trend variables. The parser is permissive about whitespace and
case; unknown header fields are ignored.

.. note::
   The format documentation lives in OLGA help (Documentation/OLGAHelp.chm).
   Validate against a real ``.tpl`` produced by OLGA before relying on the
   detailed catalog parsing — variable-row layouts have minor variations.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np

_QUOTED = re.compile(r"'((?:[^']|'')*)'")


def _parse_tag_pairs(pre_unit: list[str]) -> dict[str, str]:
    """Parse an OLGA catalog tag/value token sequence into a dict.

    OLGA emits location metadata as alternating ``'TAG:'`` ``'VALUE'``
    quoted-token pairs. When two ``TAG:`` tokens appear in a row (e.g.
    ``'SECTION:' 'BRANCH:' 'A'`` for multi-branch `.tpl`), the first tag
    has an empty value and the second pair carries the data. This helper
    walks the sequence and returns ``{tag_uppercased_no_colon: value}``.
    Stand-alone (non-tag) tokens are stored under the empty-string key as
    a colon-joined fallback.
    """
    out: dict[str, str] = {}
    extras: list[str] = []
    k = 0
    while k < len(pre_unit):
        tok = pre_unit[k]
        if tok.endswith(":"):
            key = tok[:-1].upper()
            if k + 1 < len(pre_unit) and not pre_unit[k + 1].endswith(":"):
                out[key] = pre_unit[k + 1]
                k += 2
            else:
                out[key] = ""
                k += 1
        else:
            extras.append(tok)
            k += 1
    if extras:
        out.setdefault("", ":".join(extras))
    return out


@dataclass(frozen=True)
class TplVariable:
    """Metadata for a single OLGA trend variable column.

    ``branch`` is the FLOWPATH name (empty string for legacy single-train
    `.tpl` files written by pre-multi-branch builds, or for global
    variables that do not carry a branch tag). ``location`` is a
    colon-joined human-readable form retained for back-compat lookups
    (``"PIPE-N:section"`` for legacy files, ``"BRANCH:PIPE-N:section"``
    for multi-branch).
    """

    name: str
    location: str  # "[branch:]pipe:section" or empty for global vars
    unit: str
    description: str
    branch: str = ""


@dataclass(frozen=True)
class TplData:
    """Parsed contents of a `.tpl` file."""

    title: str
    project: str
    variables: tuple[TplVariable, ...]
    time_s: np.ndarray
    values: np.ndarray  # shape (n_steps, n_variables)
    source_path: Path

    def variable_index(self, name: str, location: str | None = None) -> int:
        upper = name.upper()
        for i, v in enumerate(self.variables):
            if v.name.upper() == upper and (location is None or v.location == location):
                return i
        raise KeyError(f"Variable {name!r} (location={location!r}) not found in {self.source_path.name}.")

    def column(self, name: str, location: str | None = None) -> np.ndarray:
        return self.values[:, self.variable_index(name, location)]


def _quoted_tokens(line: str) -> list[str]:
    return [m.group(1).replace("''", "'") for m in _QUOTED.finditer(line)]


def parse_tpl(path: str | Path) -> TplData:
    """Parse an OLGA `.tpl` trend-output file."""
    src = Path(path).expanduser().resolve()
    raw = src.read_text(encoding="utf-8", errors="replace").splitlines()

    title = ""
    project = ""
    variables: list[TplVariable] = []
    data_rows: list[list[float]] = []

    i = 0
    n = len(raw)
    in_catalog = False
    in_data = False
    catalog_remaining = 0
    n_columns = 0

    while i < n:
        line = raw[i].strip()
        if not line:
            i += 1
            continue

        upper = line.upper()
        if not in_data and upper.startswith("'TITLE'"):
            title = _next_quoted(raw, i)
        elif not in_data and upper.startswith("'PROJECT'"):
            project = _next_quoted(raw, i)
        elif not in_data and upper == "CATALOG":
            in_catalog = True
            i += 1
            try:
                catalog_remaining = int(raw[i].strip())
            except ValueError as exc:
                raise ValueError(
                    f"{src.name}: expected variable count after CATALOG, got {raw[i]!r}."
                ) from exc
            n_columns = catalog_remaining
            i += 1
            continue
        elif in_catalog and catalog_remaining > 0:
            tokens = _quoted_tokens(line)
            # OLGA 2025 layout: each variable line starts with an unquoted
            # name (PT, TM, HOL, ...), followed by alternating key/value
            # quoted pairs locating the variable, then '(UNIT)' and a
            # description. Older releases pack the name into the first
            # quoted token as ``NAME:LOCATION:``.
            leading = line.split("'", 1)[0].strip()
            branch = ""
            if leading:
                name = leading
                # The unit token is the first quoted token starting with '('.
                unit_idx = next(
                    (k for k, t in enumerate(tokens) if t.startswith("(")),
                    len(tokens),
                )
                pre_unit = tokens[:unit_idx]
                tag_map = _parse_tag_pairs(pre_unit)
                branch = tag_map.get("BRANCH", "")
                pipe = tag_map.get("PIPE", "")
                section = tag_map.get("NR", "")
                loc_parts = [p for p in (branch, pipe, section) if p]
                if not loc_parts:
                    # Variable carries non-pipe tags (e.g. NODE:); fall
                    # through to the joined-extras fallback so callers
                    # can still find it by string.
                    loc_parts = [tag_map.get("", "")] if tag_map.get("") else []
                location = ":".join(loc_parts)
                unit = tokens[unit_idx].strip("()") if unit_idx < len(tokens) else ""
                description = tokens[unit_idx + 1] if unit_idx + 1 < len(tokens) else ""
            else:
                # Legacy layout: tokens[0] is NAME[:LOCATION...]
                if not tokens:
                    i += 1
                    continue
                name_loc = tokens[0]
                unit = tokens[1] if len(tokens) > 1 else ""
                description = tokens[2] if len(tokens) > 2 else ""
                if ":" in name_loc:
                    name, _, location = name_loc.partition(":")
                    location = location.rstrip(":")
                else:
                    name, location = name_loc, ""
            variables.append(
                TplVariable(
                    name=name.strip(),
                    location=location.strip(),
                    unit=unit.strip(),
                    description=description.strip(),
                    branch=branch.strip(),
                )
            )
            catalog_remaining -= 1
            if catalog_remaining == 0:
                in_catalog = False
        elif not in_data and (
            upper.startswith("TIME SERIES")
            or upper.startswith("TIME PROFILE")
            or upper.startswith("TIMESERIES")
        ):
            in_data = True
        elif in_data:
            tokens = line.split()
            if not tokens:
                i += 1
                continue
            try:
                row = [float(t) for t in tokens]
            except ValueError:
                i += 1
                continue
            if n_columns and len(row) != n_columns + 1:
                # Some files prepend the time column; tolerate either layout.
                if len(row) == n_columns:
                    row = [float(len(data_rows))] + row
                else:
                    i += 1
                    continue
            data_rows.append(row)

        i += 1

    if not data_rows:
        raise ValueError(f"{src.name}: no numeric data rows found.")
    if not variables:
        raise ValueError(f"{src.name}: CATALOG section missing or empty.")

    matrix = np.asarray(data_rows, dtype=float)
    time_s = matrix[:, 0]
    values = matrix[:, 1:]
    if values.shape[1] != len(variables):
        raise ValueError(
            f"{src.name}: data column count {values.shape[1]} does not match "
            f"catalog ({len(variables)})."
        )
    return TplData(
        title=title,
        project=project,
        variables=tuple(variables),
        time_s=time_s,
        values=values,
        source_path=src,
    )


def _next_quoted(lines: list[str], i: int) -> str:
    """Return the first quoted token on the next non-blank line after ``i``."""
    j = i + 1
    while j < len(lines):
        tokens = _quoted_tokens(lines[j])
        if tokens:
            return tokens[0]
        j += 1
    return ""
