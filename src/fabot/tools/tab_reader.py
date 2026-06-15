"""Parser for OLGA `.tab` PVT tables.

Supports the standard ASCII keyword format used by OLGA:

    PVTTABLE LABEL = "Fluid1", PHASE = THREE, \\
        ...metadata..., \\
        PRESSURE = (...) Pa, \\
        TEMPERATURE = (...) C, \\
        COLUMNS = (PT, TM, ROG, ROHL, ROWT, ...)
    PVTTABLE POINT = (p, t, ROG, ROHL, ROWT, ...)
    PVTTABLE POINT = (...)
    ...

Only one fluid block per file is supported (which matches every sample
case shipped with OLGA 2025.1.2). Comments (lines starting with ``!``)
and blank lines are ignored. Backslash line-continuations are joined
before parsing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from scipy.interpolate import RegularGridInterpolator

# ----------------------------------------------------------------------------
# Low-level tokenisation helpers
# ----------------------------------------------------------------------------


def _strip_comments_and_join_continuations(text: str) -> list[str]:
    """Return a list of *logical* lines (continuations joined, comments removed)."""
    logical: list[str] = []
    buffer = ""
    for raw in text.splitlines():
        line = raw.rstrip()
        stripped = line.lstrip()
        if not stripped or stripped.startswith("!"):
            # Skip blank / comment lines without flushing an in-progress
            # continuation: real OLGA files embed comments mid-header.
            continue
        if line.endswith("\\"):
            buffer += line[:-1].rstrip() + " "
        else:
            buffer += line
            logical.append(buffer)
            buffer = ""
    if buffer:
        logical.append(buffer)
    return logical


def _split_top_level(s: str, sep: str) -> list[str]:
    """Split ``s`` by ``sep`` ignoring separators inside ()/[]/"" pairs."""
    parts: list[str] = []
    depth = 0
    in_quote = False
    quote_char = ""
    start = 0
    for i, ch in enumerate(s):
        if in_quote:
            if ch == quote_char:
                in_quote = False
            continue
        if ch in ('"', "'"):
            in_quote = True
            quote_char = ch
            continue
        if ch in "([":
            depth += 1
        elif ch in ")]":
            depth -= 1
        elif depth == 0 and ch == sep:
            parts.append(s[start:i])
            start = i + 1
    parts.append(s[start:])
    return [p.strip() for p in parts]


_NUMBER_RE = re.compile(r"^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$")


def _parse_value(raw: str) -> Any:
    """Parse a header right-hand value: number, quoted string, or list."""
    raw = raw.strip()
    if not raw:
        return None
    if raw.startswith("("):
        # Locate the matching closing paren (lists may be followed by a unit).
        depth = 0
        close = -1
        for i, ch in enumerate(raw):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    close = i
                    break
        if close < 0:
            raise ValueError(f"Unbalanced parentheses in value: {raw[:60]}…")
        inner = raw[1:close].strip()
        if not inner:
            return []
        items = _split_top_level(inner, ",")
        return [_parse_scalar(item) for item in items]
    return _parse_scalar(raw)


def _parse_scalar(raw: str) -> Any:
    raw = raw.strip()
    if (raw.startswith('"') and raw.endswith('"')) or (
        raw.startswith("'") and raw.endswith("'")
    ):
        return raw[1:-1]
    # Strip a trailing unit token (a single whitespace-separated word) if the
    # leading part parses as a number. Units we care about are interpreted at
    # extraction time; the parser keeps things unitless.
    tokens = raw.split()
    if len(tokens) >= 2 and _NUMBER_RE.match(tokens[0]):
        # Could be "1.0 Pa" or "1.0 kg/m3" — drop everything after the first token.
        try:
            return float(tokens[0])
        except ValueError:
            pass
    if _NUMBER_RE.match(raw):
        return float(raw)
    return raw


# ----------------------------------------------------------------------------
# Header parsing
# ----------------------------------------------------------------------------


def _parse_header(line: str) -> dict[str, Any]:
    """Parse a ``PVTTABLE LABEL = ..., PHASE = ..., ...`` line into a dict."""
    body = line.strip()
    if body.upper().startswith("PVTTABLE"):
        body = body[len("PVTTABLE") :].lstrip()
    pairs = _split_top_level(body, ",")
    out: dict[str, Any] = {}
    for pair in pairs:
        if "=" not in pair:
            continue
        key, _, value = pair.partition("=")
        out[key.strip().upper()] = _parse_value(value)
    return out


_POINT_RE = re.compile(r"PVTTABLE\s+POINT\s*=\s*\((.*)\)\s*$", re.IGNORECASE | re.DOTALL)


def _parse_point(line: str) -> list[float]:
    match = _POINT_RE.search(line)
    if match is None:
        raise ValueError(f"Unrecognised PVTTABLE POINT line: {line[:80]}…")
    items = _split_top_level(match.group(1), ",")
    return [float(_parse_scalar(item)) for item in items]


# ----------------------------------------------------------------------------
# Public API
# ----------------------------------------------------------------------------


@dataclass(frozen=True)
class PVTTable:
    """Parsed OLGA PVT table.

    ``data`` has shape ``(n_pressure, n_temperature, n_columns - 2)`` and
    excludes the leading PT/TM columns. ``columns`` lists the names of the
    remaining columns in order (e.g. ``["ROG", "ROHL", ...]``).

    Pressures are stored in Pa, temperatures in K (converted from the
    table's native °C grid).
    """

    label: str
    phase: str
    pressure_pa: np.ndarray
    temperature_K: np.ndarray
    columns: tuple[str, ...]
    data: np.ndarray
    metadata: dict[str, Any]
    source_path: Path

    # ---- factory ---------------------------------------------------------

    @classmethod
    def from_dict(
        cls,
        header: dict[str, Any],
        points: list[list[float]],
        source_path: Path,
    ) -> PVTTable:
        if "PRESSURE" not in header or "TEMPERATURE" not in header:
            raise ValueError("PVT header missing PRESSURE / TEMPERATURE arrays.")
        if "COLUMNS" not in header:
            raise ValueError("PVT header missing COLUMNS specification.")

        pressure_pa = np.asarray(header["PRESSURE"], dtype=float)
        # OLGA temperature grid is in °C — convert to K.
        temperature_C = np.asarray(header["TEMPERATURE"], dtype=float)
        temperature_K = temperature_C + 273.15

        columns_all = tuple(str(c).upper() for c in header["COLUMNS"])
        if columns_all[:2] != ("PT", "TM"):
            raise ValueError(
                f"Expected first two COLUMNS to be (PT, TM); got {columns_all[:2]}."
            )
        value_columns = columns_all[2:]

        n_p = len(pressure_pa)
        n_t = len(temperature_K)
        if len(points) != n_p * n_t:
            raise ValueError(
                f"Point count mismatch: got {len(points)}, expected {n_p * n_t} "
                f"(n_pressure={n_p}, n_temperature={n_t})."
            )

        arr = np.asarray(points, dtype=float)
        if arr.shape[1] != len(columns_all):
            raise ValueError(
                f"POINT row width {arr.shape[1]} != COLUMNS count {len(columns_all)}."
            )

        # Build a lookup table indexed by (P, T).
        data = np.full((n_p, n_t, len(value_columns)), np.nan)
        p_index = {float(p): i for i, p in enumerate(pressure_pa)}
        t_index_C = {float(t): i for i, t in enumerate(temperature_C)}
        for row in arr:
            ip = p_index.get(float(row[0]))
            it = t_index_C.get(float(row[1]))
            if ip is None or it is None:
                # Fall back to nearest-match within tolerance.
                ip = int(np.argmin(np.abs(pressure_pa - row[0])))
                it = int(np.argmin(np.abs(temperature_C - row[1])))
            data[ip, it, :] = row[2:]

        if np.isnan(data).any():
            missing = int(np.isnan(data[..., 0]).sum())
            raise ValueError(f"PVT grid has {missing} unfilled (P,T) cells.")

        meta = {k: v for k, v in header.items() if k not in {"PRESSURE", "TEMPERATURE", "COLUMNS"}}
        return cls(
            label=str(header.get("LABEL", "Fluid")),
            phase=str(header.get("PHASE", "")),
            pressure_pa=pressure_pa,
            temperature_K=temperature_K,
            columns=value_columns,
            data=data,
            metadata=meta,
            source_path=source_path,
        )

    # ---- queries ---------------------------------------------------------

    def column(self, name: str) -> np.ndarray:
        """Return the 2-D ``(n_p, n_t)`` slice for ``name`` (case-insensitive)."""
        idx = self._column_index(name)
        return self.data[:, :, idx]

    def interpolator(self, name: str) -> RegularGridInterpolator:
        """Build a bilinear (P, T)→value interpolator for the named column.

        Pressure is in Pa, temperature in K, matching the stored grid.
        """
        return RegularGridInterpolator(
            (self.pressure_pa, self.temperature_K),
            self.column(name),
            method="linear",
            bounds_error=False,
            fill_value=None,
        )

    def in_range(self, p_pa: float, t_K: float) -> bool:
        return (
            self.pressure_pa[0] <= p_pa <= self.pressure_pa[-1]
            and self.temperature_K[0] <= t_K <= self.temperature_K[-1]
        )

    def summary(self) -> dict[str, Any]:
        """Return a small JSON-friendly description of the table.

        Used by `fabot.mcp.inspect_fluid` and the report's Fluid section.
        Includes the label, phase, P/T grid bounds, available columns,
        and a reference density at the first grid point so callers can
        sanity-check the table without re-parsing it.
        """
        ref_rog: float | None = None
        ref_rohl: float | None = None
        if "ROG" in self.columns:
            ref_rog = float(self.column("ROG")[0, 0])
        if "ROHL" in self.columns:
            ref_rohl = float(self.column("ROHL")[0, 0])
        return {
            "label": self.label,
            "phase": self.phase,
            "source_path": str(self.source_path),
            "n_pressure": int(self.pressure_pa.size),
            "n_temperature": int(self.temperature_K.size),
            "pressure_pa_min": float(self.pressure_pa[0]),
            "pressure_pa_max": float(self.pressure_pa[-1]),
            "temperature_K_min": float(self.temperature_K[0]),
            "temperature_K_max": float(self.temperature_K[-1]),
            "columns": list(self.columns),
            "ref_density_gas_kg_m3": ref_rog,
            "ref_density_liquid_kg_m3": ref_rohl,
        }

    def _column_index(self, name: str) -> int:
        upper = name.upper()
        try:
            return self.columns.index(upper)
        except ValueError as exc:
            raise KeyError(f"Column {name!r} not in table; have {self.columns}.") from exc


# ----------------------------------------------------------------------------
# Top-level entry point
# ----------------------------------------------------------------------------


def parse_tab(path: str | Path) -> PVTTable:
    """Parse an OLGA `.tab` PVT file."""
    source = Path(path).expanduser().resolve()
    text = source.read_text(encoding="utf-8", errors="replace")
    logical_lines = _strip_comments_and_join_continuations(text)

    header_dict: dict[str, Any] | None = None
    points: list[list[float]] = []
    for line in logical_lines:
        upper = line.lstrip().upper()
        if upper.startswith("PVTTABLE POINT"):
            points.append(_parse_point(line))
        elif upper.startswith("PVTTABLE"):
            if header_dict is not None:
                raise ValueError(
                    f"Multiple PVTTABLE header blocks found in {source}; only one is supported."
                )
            header_dict = _parse_header(line)
        # Anything else is silently ignored.

    if header_dict is None:
        raise ValueError(f"No PVTTABLE header found in {source}.")
    if not points:
        raise ValueError(f"No PVTTABLE POINT rows found in {source}.")

    return PVTTable.from_dict(header_dict, points, source)
