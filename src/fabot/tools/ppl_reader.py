"""Reader for OLGA `.ppl` (profile) output files.

The format is a plain-text layout used by every OLGA release since at
least 2017:

* a header block of single-quoted strings (one per line),
* one ``BRANCH`` block per branch carrying section count and boundary
  geometry,
* a ``CATALOG`` section listing the variables (count followed by
  ``'NAME:LOCATION:'  'UNIT'  'DESCRIPTION'`` rows),
* a ``TIME SERIES`` (or ``TIME PROFILE``) marker, and
* per time step, one timestamp followed by one block of N (SECTION) or
  N+1 (BOUNDARY) values per variable.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np

_QUOTED = re.compile(r"'((?:[^']|'')*)'")


def _parse_tag_pairs(pre_unit: list[str]) -> dict[str, str]:
    """Parse an OLGA catalog tag/value token sequence into a dict."""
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


def _quoted_tokens(line: str) -> list[str]:
    return [m.group(1).replace("''", "'") for m in _QUOTED.finditer(line)]


def _next_quoted(lines: list[str], i: int) -> str:
    """Return the first quoted token on the next non-blank line after ``i``."""
    j = i + 1
    while j < len(lines):
        tokens = _quoted_tokens(lines[j])
        if tokens:
            return tokens[0]
        j += 1
    return ""


@dataclass(frozen=True)
class PplVariable:
    """One catalog row in a `.ppl` file."""

    name: str
    location_type: str  # "SECTION" or "BOUNDARY"
    branch: str
    unit: str
    description: str


@dataclass(frozen=True)
class PplBranch:
    """Geometry of one branch in a `.ppl` file (boundary positions)."""

    name: str
    n_sections: int
    boundary_distance_m: np.ndarray  # length n_sections + 1
    boundary_elevation_m: np.ndarray  # same length

    @property
    def section_centre_m(self) -> np.ndarray:
        d = self.boundary_distance_m
        return 0.5 * (d[:-1] + d[1:])


@dataclass(frozen=True)
class PplData:
    """Parsed contents of a `.ppl` file.

    ``values`` is keyed by variable index; each entry has shape
    ``(n_times, n_points)`` where ``n_points`` is ``branch.n_sections`` for
    SECTION variables and ``branch.n_sections + 1`` for BOUNDARY variables.
    Branched cases are reported in :attr:`branches`; v1 only emits one
    branch but the parser supports the format generally.
    """

    title: str
    project: str
    variables: tuple[PplVariable, ...]
    branches: tuple[PplBranch, ...]
    time_s: np.ndarray
    values: dict[int, np.ndarray]
    source_path: Path

    def variable_index(self, name: str) -> int:
        upper = name.upper()
        for i, v in enumerate(self.variables):
            if v.name.upper() == upper:
                return i
        raise KeyError(f"Variable {name!r} not found in {self.source_path.name}.")


def parse_ppl(path: str | Path) -> PplData:
    """Parse an OLGA `.ppl` profile-output file.

    Layout:

    * header (TITLE / PROJECT / DATE / ...)
    * one ``BRANCH`` block per branch: ``'NAME'`` then ``N`` then
      ``N+1`` boundary distances then ``N+1`` boundary elevations
    * ``CATALOG`` with one entry per variable, where the first quoted
      token is ``SECTION:`` or ``BOUNDARY:`` (we keep it as
      :attr:`PplVariable.location_type`)
    * ``TIME SERIES`` then, per time step, one timestamp followed by
      one block of ``N`` (SECTION) or ``N+1`` (BOUNDARY) values per
      variable, possibly wrapped across multiple lines.
    """
    src = Path(path).expanduser().resolve()
    raw = src.read_text(encoding="utf-8", errors="replace").splitlines()
    title = ""
    project = ""
    branches: list[PplBranch] = []
    variables: list[PplVariable] = []

    n = len(raw)
    i = 0

    def _read_floats(start: int, count: int) -> tuple[list[float], int]:
        """Pull ``count`` floats starting at line ``start``; return (values, next_i)."""
        values: list[float] = []
        j = start
        while j < n and len(values) < count:
            for tok in raw[j].split():
                try:
                    values.append(float(tok))
                except ValueError:
                    continue
            j += 1
            if len(values) >= count:
                break
        if len(values) < count:
            raise ValueError(
                f"{src.name}: expected {count} floats starting at line {start + 1}, "
                f"got {len(values)}."
            )
        return values[:count], j

    # --- header + BRANCH blocks + CATALOG ---
    while i < n:
        line = raw[i].strip()
        upper = line.upper()
        if upper.startswith("'TITLE'"):
            title = _next_quoted(raw, i)
            i += 2
            continue
        if upper.startswith("'PROJECT'"):
            project = _next_quoted(raw, i)
            i += 2
            continue
        if upper == "BRANCH":
            # Next line: branch name (quoted), then count, then 2*(N+1) floats.
            i += 1
            while i < n and not raw[i].strip():
                i += 1
            name_tokens = _quoted_tokens(raw[i])
            branch_name = name_tokens[0] if name_tokens else raw[i].strip().strip("'")
            i += 1
            while i < n and not raw[i].strip():
                i += 1
            n_sections = int(raw[i].strip())
            i += 1
            distances, i = _read_floats(i, n_sections + 1)
            elevations, i = _read_floats(i, n_sections + 1)
            branches.append(
                PplBranch(
                    name=branch_name,
                    n_sections=n_sections,
                    boundary_distance_m=np.asarray(distances, dtype=float),
                    boundary_elevation_m=np.asarray(elevations, dtype=float),
                )
            )
            continue
        if upper.startswith("CATALOG"):
            i += 1
            count = int(raw[i].strip())
            i += 1
            for _ in range(count):
                while i < n and not raw[i].strip():
                    i += 1
                ln = raw[i]
                tokens = _quoted_tokens(ln)
                leading = ln.split("'", 1)[0].strip()
                name = leading or (tokens[0] if tokens else "")
                # Pre-unit tokens come in (key, value) pairs:
                # 'SECTION:' '' 'BRANCH:' 'PIPELINE'  → location_type = SECTION,
                # branch = PIPELINE.
                unit_idx = next(
                    (k for k, t in enumerate(tokens) if t.startswith("(")),
                    len(tokens),
                )
                pre_unit = tokens[:unit_idx]
                tag_map = _parse_tag_pairs(pre_unit)
                location_type = ""
                if "SECTION" in tag_map:
                    location_type = "SECTION"
                elif "BOUNDARY" in tag_map:
                    location_type = "BOUNDARY"
                branch = tag_map.get("BRANCH", "")
                unit = tokens[unit_idx].strip("()") if unit_idx < len(tokens) else ""
                description = tokens[unit_idx + 1] if unit_idx + 1 < len(tokens) else ""
                variables.append(
                    PplVariable(
                        name=name.strip(),
                        location_type=location_type or "SECTION",
                        branch=branch,
                        unit=unit.strip(),
                        description=description.strip(),
                    )
                )
                i += 1
            continue
        if upper.startswith("TIME SERIES") or upper.startswith("TIME PROFILE"):
            i += 1
            break
        i += 1

    if not branches:
        raise ValueError(f"{src.name}: no BRANCH block found.")
    if not variables:
        raise ValueError(f"{src.name}: empty CATALOG.")

    # Map each variable to its branch (single-branch v1 keeps it simple).
    branch_by_name = {b.name: b for b in branches}

    def _points_for(var: PplVariable) -> int:
        b = branch_by_name.get(var.branch, branches[0])
        return b.n_sections + 1 if var.location_type == "BOUNDARY" else b.n_sections

    times: list[float] = []
    columns: dict[int, list[list[float]]] = {k: [] for k in range(len(variables))}

    while i < n:
        # Skip blanks; a timestamp is a single float on its own line.
        while i < n and not raw[i].strip():
            i += 1
        if i >= n:
            break
        try:
            t_val = float(raw[i].strip())
        except ValueError:
            i += 1
            continue
        times.append(t_val)
        i += 1
        for var_idx, var in enumerate(variables):
            count = _points_for(var)
            block, i = _read_floats(i, count)
            columns[var_idx].append(block)

    if not times:
        raise ValueError(f"{src.name}: no time steps found.")

    time_arr = np.asarray(times, dtype=float)
    values = {k: np.asarray(rows, dtype=float) for k, rows in columns.items()}
    return PplData(
        title=title,
        project=project,
        variables=tuple(variables),
        branches=tuple(branches),
        time_s=time_arr,
        values=values,
        source_path=src,
    )
