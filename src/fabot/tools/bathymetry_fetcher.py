"""Fetch bathymetry from open-source backends along a polyline route.

Three pluggable backends, all producing the same
``{distance_m, elevation_m}`` shape that
:func:`fabot.tools.bathymetry_smoother.process_bathymetry` already consumes — so the
typical chain is ``fetch_bathymetry → process_bathymetry → run_case``.

Backends
--------

* :class:`EmodnetSampler` — EMODnet Bathymetry REST
  (https://rest.emodnet-bathymetry.eu/). Highest resolution where
  available (composite multibeam + GEBCO2024 fallback inside the
  EMODnet scope). Per-point HTTP — slow for long routes; default
  combined with OpenTopoData as a global fallback (see
  :class:`FallbackSampler`).
* :class:`OpenTopoDataSampler` — public REST
  (https://www.opentopodata.org/). Default dataset ``gebco2020``.
  Batch-friendly (100 pts/request, 1 req/s public limit). Used as
  the global fallback in the default composite.
* :class:`LocalRasterSampler` — samples a local GEBCO / ETOPO
  GeoTIFF or NetCDF via ``rasterio``. Optional dependency, lazy-
  imported on first use.

Sign convention
---------------

Sea-floor depths are returned as **negative** elevations (matches
GEBCO and the existing ``RawBathymetry`` test fixtures). On-land
points come back positive. Out-of-bounds / null cells are returned
as ``NaN`` and surfaced via :class:`UserWarning`.
"""

from __future__ import annotations

import json
import math
import time
import urllib.error
import urllib.request
import warnings
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import numpy as np

# WGS-84 mean Earth radius. Adequate for densification at the
# spacings we care about (10 m – 1 km along great-circle arcs).
_EARTH_RADIUS_M = 6_371_008.8


# ---------------------------------------------------------------------------
# Waypoint + densification
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Waypoint:
    """Single (longitude, latitude) point in WGS-84 decimal degrees."""

    longitude_deg: float
    latitude_deg: float

    def __post_init__(self) -> None:
        if not -180.0 <= self.longitude_deg <= 180.0:
            raise ValueError(
                f"longitude_deg out of range [-180, 180]: {self.longitude_deg}"
            )
        if not -90.0 <= self.latitude_deg <= 90.0:
            raise ValueError(
                f"latitude_deg out of range [-90, 90]: {self.latitude_deg}"
            )


def _haversine_m(
    lon1: float, lat1: float, lon2: float, lat2: float
) -> float:
    """Great-circle distance between two lon/lat points in metres."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlam = math.radians(lon2 - lon1)
    a = (
        math.sin(dphi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlam / 2.0) ** 2
    )
    return 2.0 * _EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(a)))


def _initial_bearing_rad(
    lon1: float, lat1: float, lon2: float, lat2: float
) -> float:
    """Initial bearing (forward azimuth) from point 1 to point 2 [rad]."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dlam = math.radians(lon2 - lon1)
    x = math.sin(dlam) * math.cos(phi2)
    y = math.cos(phi1) * math.sin(phi2) - math.sin(phi1) * math.cos(
        phi2
    ) * math.cos(dlam)
    return math.atan2(x, y)


def _step_along_great_circle(
    lon1: float, lat1: float, bearing_rad: float, distance_m: float
) -> tuple[float, float]:
    """Destination (lon, lat) after stepping ``distance_m`` along bearing."""
    delta = distance_m / _EARTH_RADIUS_M
    phi1 = math.radians(lat1)
    lam1 = math.radians(lon1)
    sin_phi2 = math.sin(phi1) * math.cos(delta) + math.cos(phi1) * math.sin(
        delta
    ) * math.cos(bearing_rad)
    phi2 = math.asin(max(-1.0, min(1.0, sin_phi2)))
    y = math.sin(bearing_rad) * math.sin(delta) * math.cos(phi1)
    x = math.cos(delta) - math.sin(phi1) * sin_phi2
    lam2 = lam1 + math.atan2(y, x)
    # Normalise longitude back to [-180, 180].
    lon2 = (math.degrees(lam2) + 540.0) % 360.0 - 180.0
    return lon2, math.degrees(phi2)


def densify_great_circle(
    waypoints: Sequence[Waypoint], *, spacing_m: float = 100.0
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Densify a polyline of waypoints with samples ~ ``spacing_m`` apart.

    Returns ``(distance_m, longitudes_deg, latitudes_deg)`` aligned
    1-to-1. The first sample sits at ``distance_m = 0`` on the first
    waypoint; the last sample is anchored *exactly* on the final
    waypoint (so the last interval can be slightly shorter than
    ``spacing_m``).

    Each leg between consecutive waypoints is densified independently
    by stepping along its great-circle bearing. Cumulative distance
    runs end-to-end.
    """
    if spacing_m <= 0.0:
        raise ValueError(f"spacing_m must be > 0, got {spacing_m}.")
    if len(waypoints) < 2:
        raise ValueError("need at least 2 waypoints to densify.")

    distances: list[float] = [0.0]
    lons: list[float] = [waypoints[0].longitude_deg]
    lats: list[float] = [waypoints[0].latitude_deg]
    cumulative = 0.0

    for a, b in zip(waypoints[:-1], waypoints[1:], strict=False):
        leg_len = _haversine_m(
            a.longitude_deg, a.latitude_deg, b.longitude_deg, b.latitude_deg
        )
        if leg_len <= 0.0:
            # Coincident waypoints — skip; do not divide by zero.
            continue
        bearing = _initial_bearing_rad(
            a.longitude_deg, a.latitude_deg, b.longitude_deg, b.latitude_deg
        )
        # Number of intermediate samples on this leg (excluding the
        # starting point, which was emitted by the previous leg / the
        # initial waypoint).
        n_intervals = max(1, int(math.ceil(leg_len / spacing_m)))
        step = leg_len / n_intervals
        for k in range(1, n_intervals):
            lon_k, lat_k = _step_along_great_circle(
                a.longitude_deg, a.latitude_deg, bearing, step * k
            )
            distances.append(cumulative + step * k)
            lons.append(lon_k)
            lats.append(lat_k)
        # Anchor the leg endpoint exactly on the supplied waypoint.
        cumulative += leg_len
        distances.append(cumulative)
        lons.append(b.longitude_deg)
        lats.append(b.latitude_deg)

    return (
        np.asarray(distances, dtype=float),
        np.asarray(lons, dtype=float),
        np.asarray(lats, dtype=float),
    )


# ---------------------------------------------------------------------------
# Sampler protocol + result container
# ---------------------------------------------------------------------------


class BathymetrySampler(Protocol):
    """Anything that maps (lon, lat) arrays to elevation [m]."""

    source: str

    def sample(
        self, longitudes_deg: np.ndarray, latitudes_deg: np.ndarray
    ) -> np.ndarray: ...


@dataclass(frozen=True)
class BathymetryFetchResult:
    """Densified + sampled bathymetry along a route."""

    distance_m: np.ndarray
    elevation_m: np.ndarray
    longitudes_deg: np.ndarray
    latitudes_deg: np.ndarray
    source: str
    requested_spacing_m: float
    waypoints: tuple[Waypoint, ...]
    n_nan: int = 0

    @property
    def n_samples(self) -> int:
        return int(self.distance_m.size)

    @property
    def total_length_m(self) -> float:
        return float(self.distance_m[-1]) if self.n_samples else 0.0

    def to_process_input(self) -> dict[str, list[float]]:
        """Return the dict shape ``process_bathymetry`` consumes."""
        return {
            "distance_m": [float(x) for x in self.distance_m],
            "elevation_m": [float(x) for x in self.elevation_m],
        }

    def meta(self) -> dict[str, Any]:
        """Provenance + bbox + sample stats for the report."""
        finite = np.isfinite(self.elevation_m)
        return {
            "source": self.source,
            "requested_spacing_m": self.requested_spacing_m,
            "n_samples": self.n_samples,
            "n_nan": self.n_nan,
            "total_length_m": self.total_length_m,
            "min_elevation_m": (
                float(np.min(self.elevation_m[finite])) if finite.any() else None
            ),
            "max_elevation_m": (
                float(np.max(self.elevation_m[finite])) if finite.any() else None
            ),
            "bbox_lon_deg": [
                float(np.min(self.longitudes_deg)),
                float(np.max(self.longitudes_deg)),
            ],
            "bbox_lat_deg": [
                float(np.min(self.latitudes_deg)),
                float(np.max(self.latitudes_deg)),
            ],
            "waypoints": [
                {"longitude_deg": w.longitude_deg, "latitude_deg": w.latitude_deg}
                for w in self.waypoints
            ],
        }


# ---------------------------------------------------------------------------
# OpenTopoData REST backend
# ---------------------------------------------------------------------------


# Public-API limits per https://www.opentopodata.org/.
_OPENTOPODATA_BATCH = 100
_OPENTOPODATA_RATE_LIMIT_S = 1.0


@dataclass
class OpenTopoDataSampler:
    """Sample elevations from the OpenTopoData public REST API.

    Default dataset is ``gebco2020`` (global, ~450 m resolution).
    Other useful datasets exposed by the public host include
    ``etopo1``, ``mapzen``, ``aster30m``. See
    https://www.opentopodata.org/datasets/ for the full list.
    """

    dataset: str = "gebco2020"
    base_url: str = "https://api.opentopodata.org/v1"
    rate_limit_s: float = _OPENTOPODATA_RATE_LIMIT_S
    timeout_s: float = 30.0
    source: str = field(init=False)

    def __post_init__(self) -> None:
        self.source = f"opentopodata:{self.dataset}"

    def sample(
        self, longitudes_deg: np.ndarray, latitudes_deg: np.ndarray
    ) -> np.ndarray:
        if longitudes_deg.shape != latitudes_deg.shape:
            raise ValueError(
                "longitudes_deg / latitudes_deg shape mismatch."
            )
        n = int(longitudes_deg.size)
        elevations = np.full(n, np.nan, dtype=float)
        for batch_start in range(0, n, _OPENTOPODATA_BATCH):
            if batch_start > 0 and self.rate_limit_s > 0.0:
                time.sleep(self.rate_limit_s)
            batch_end = min(n, batch_start + _OPENTOPODATA_BATCH)
            chunk = self._request_batch(
                longitudes_deg[batch_start:batch_end],
                latitudes_deg[batch_start:batch_end],
            )
            elevations[batch_start:batch_end] = chunk
        n_nan = int(np.isnan(elevations).sum())
        if n_nan:
            warnings.warn(
                f"OpenTopoData returned {n_nan} null elevations "
                f"(out-of-bounds or land mask). Reported as NaN.",
                UserWarning,
                stacklevel=2,
            )
        return elevations

    def _request_batch(
        self, lons: np.ndarray, lats: np.ndarray
    ) -> np.ndarray:
        # OpenTopoData expects "lat,lon|lat,lon|...".
        locs = "|".join(f"{lat:.6f},{lon:.6f}" for lat, lon in zip(lats, lons, strict=False))
        url = f"{self.base_url.rstrip('/')}/{self.dataset}"
        # POST form-encoded so we don't blow past URL length limits.
        body = f"locations={locs}".encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
            },
        )
        last_err: Exception | None = None
        for attempt in (1, 2):  # one retry on transient failure
            try:
                with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                break
            except urllib.error.HTTPError as exc:
                if exc.code >= 500 and attempt == 1:
                    last_err = exc
                    time.sleep(self.rate_limit_s)
                    continue
                detail = exc.read().decode("utf-8", errors="replace")[:500]
                raise RuntimeError(
                    f"OpenTopoData HTTP {exc.code} on {url}: {detail}"
                ) from exc
            except (urllib.error.URLError, TimeoutError) as exc:
                if attempt == 1:
                    last_err = exc
                    time.sleep(self.rate_limit_s)
                    continue
                raise RuntimeError(
                    f"OpenTopoData request failed for {url}: {exc}"
                ) from exc
        else:  # pragma: no cover — loop always breaks or raises above
            raise RuntimeError(
                f"OpenTopoData request failed for {url}: {last_err}"
            )

        status = payload.get("status")
        if status != "OK":
            raise RuntimeError(
                f"OpenTopoData returned status={status!r}: "
                f"{payload.get('error', '<no error message>')}"
            )
        results = payload.get("results", [])
        if len(results) != lons.size:
            raise RuntimeError(
                f"OpenTopoData returned {len(results)} results for "
                f"{lons.size} requested locations."
            )
        out = np.empty(lons.size, dtype=float)
        for i, row in enumerate(results):
            elev = row.get("elevation")
            out[i] = float(elev) if elev is not None else np.nan
        return out


# ---------------------------------------------------------------------------
# EMODnet Bathymetry REST backend
# ---------------------------------------------------------------------------


@dataclass
class EmodnetSampler:
    """Sample elevations from the EMODnet Bathymetry REST API.

    EMODnet returns the highest-resolution composite where its
    multibeam coverage exists (typically commercial / coastal European
    waters); inside the EMODnet processing scope but outside HR
    coverage it falls back to GEBCO 2024 transparently. Outside the
    scope entirely (e.g. Pacific) it returns an empty body — this
    sampler maps that to ``NaN`` so a :class:`FallbackSampler` can
    fill the gap from a global backend.

    The endpoint takes a single POINT per request — no batch — so
    long routes are slow. Default ``rate_limit_s = 0.2`` is a
    polite-public-host pace; raise / lower as your study and the
    public API SLA allow.
    """

    base_url: str = "https://rest.emodnet-bathymetry.eu"
    rate_limit_s: float = 0.2
    timeout_s: float = 30.0
    source: str = field(init=False)

    def __post_init__(self) -> None:
        self.source = "emodnet:depth_sample"

    def sample(
        self, longitudes_deg: np.ndarray, latitudes_deg: np.ndarray
    ) -> np.ndarray:
        if longitudes_deg.shape != latitudes_deg.shape:
            raise ValueError(
                "longitudes_deg / latitudes_deg shape mismatch."
            )
        n = int(longitudes_deg.size)
        out = np.full(n, np.nan, dtype=float)
        for i, (lon, lat) in enumerate(
            zip(longitudes_deg.tolist(), latitudes_deg.tolist(), strict=False)
        ):
            if i > 0 and self.rate_limit_s > 0.0:
                time.sleep(self.rate_limit_s)
            out[i] = self._sample_point(lon, lat)
        n_nan = int(np.isnan(out).sum())
        if n_nan:
            warnings.warn(
                f"EMODnet returned {n_nan} out-of-scope / null cells. "
                f"Reported as NaN.",
                UserWarning,
                stacklevel=2,
            )
        return out

    def _sample_point(self, lon: float, lat: float) -> float:
        # geom=POINT(lon lat). Space URL-encoded as %20.
        url = (
            f"{self.base_url.rstrip('/')}/depth_sample"
            f"?geom=POINT({lon:.7f}%20{lat:.7f})"
        )
        for attempt in (1, 2):
            try:
                with urllib.request.urlopen(url, timeout=self.timeout_s) as resp:
                    body = resp.read().decode("utf-8")
                break
            except urllib.error.HTTPError as exc:
                if exc.code >= 500 and attempt == 1:
                    time.sleep(self.rate_limit_s)
                    continue
                detail = exc.read().decode("utf-8", errors="replace")[:500]
                raise RuntimeError(
                    f"EMODnet HTTP {exc.code} on {url}: {detail}"
                ) from exc
            except (urllib.error.URLError, TimeoutError) as exc:
                if attempt == 1:
                    time.sleep(self.rate_limit_s)
                    continue
                raise RuntimeError(
                    f"EMODnet request failed for {url}: {exc}"
                ) from exc

        # Out-of-scope points come back as an empty body.
        body = body.strip()
        if not body:
            return float("nan")
        try:
            payload = json.loads(body)
        except json.JSONDecodeError as exc:
            raise RuntimeError(
                f"EMODnet returned non-JSON body: {body[:200]!r}"
            ) from exc
        avg = payload.get("avg")
        return float(avg) if avg is not None else float("nan")


# ---------------------------------------------------------------------------
# Composite fallback sampler
# ---------------------------------------------------------------------------


@dataclass
class FallbackSampler:
    """Composite sampler: try ``primary`` first, fill NaN cells from ``secondary``.

    Default fabot configuration: EMODnet (high-res European waters)
    primary, OpenTopoData / GEBCO global secondary. The composite's
    ``source`` tag enumerates both backends so provenance survives
    into the report's ``meta`` block.
    """

    primary: BathymetrySampler
    secondary: BathymetrySampler
    source: str = field(init=False)

    def __post_init__(self) -> None:
        self.source = f"{self.primary.source}+{self.secondary.source}"

    def sample(
        self, longitudes_deg: np.ndarray, latitudes_deg: np.ndarray
    ) -> np.ndarray:
        # Suppress the primary's NaN warning — the composite gets a
        # chance to fill before we decide there's a real gap.
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            out = np.asarray(
                self.primary.sample(longitudes_deg, latitudes_deg),
                dtype=float,
            )
        gap = ~np.isfinite(out)
        n_gap = int(gap.sum())
        if n_gap:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", UserWarning)
                fill = self.secondary.sample(
                    longitudes_deg[gap], latitudes_deg[gap]
                )
            out[gap] = fill
            n_filled = int(np.isfinite(fill).sum())
            warnings.warn(
                f"FallbackSampler: {n_gap} cells absent from primary "
                f"({self.primary.source}); {n_filled} filled from "
                f"secondary ({self.secondary.source}).",
                UserWarning,
                stacklevel=2,
            )
        return out


# ---------------------------------------------------------------------------
# Local raster backend (rasterio, optional dep)
# ---------------------------------------------------------------------------
@dataclass
class LocalRasterSampler:
    """Sample elevations from a local GEBCO / ETOPO raster via rasterio.

    Lazy-imports ``rasterio`` so it stays an optional dependency.
    Raises a clear error if rasterio is not installed.
    """

    raster_path: Path
    band: int = 1
    source: str = field(init=False)

    def __post_init__(self) -> None:
        self.raster_path = Path(self.raster_path)
        if not self.raster_path.exists():
            raise FileNotFoundError(
                f"raster_path does not exist: {self.raster_path}"
            )
        self.source = f"local-raster:{self.raster_path.name}"

    def sample(
        self, longitudes_deg: np.ndarray, latitudes_deg: np.ndarray
    ) -> np.ndarray:
        try:
            import rasterio  # type: ignore[import-not-found]
            from rasterio.warp import transform as rio_transform  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError(
                "LocalRasterSampler requires rasterio. Install with "
                "`pip install rasterio` (or skip this backend)."
            ) from exc

        if longitudes_deg.shape != latitudes_deg.shape:
            raise ValueError(
                "longitudes_deg / latitudes_deg shape mismatch."
            )

        with rasterio.open(self.raster_path) as ds:
            xs = longitudes_deg.tolist()
            ys = latitudes_deg.tolist()
            # Reproject to the raster's CRS if it isn't already EPSG:4326.
            if ds.crs is not None and ds.crs.to_epsg() != 4326:
                xs, ys = rio_transform("EPSG:4326", ds.crs, xs, ys)
            coords = list(zip(xs, ys, strict=False))
            samples = ds.sample(coords, indexes=self.band)
            out = np.array(
                [
                    float(s[0]) if s is not None and len(s) else np.nan
                    for s in samples
                ],
                dtype=float,
            )

        # Translate the raster's NoData to NaN.
        with rasterio.open(self.raster_path) as ds:
            nodata = ds.nodatavals[self.band - 1] if ds.nodatavals else None
        if nodata is not None:
            out[out == nodata] = np.nan

        n_nan = int(np.isnan(out).sum())
        if n_nan:
            warnings.warn(
                f"LocalRasterSampler returned {n_nan} NaN cells "
                f"(out-of-bounds or NoData). Reported as NaN.",
                UserWarning,
                stacklevel=2,
            )
        return out


# ---------------------------------------------------------------------------
# Top-level orchestration
# ---------------------------------------------------------------------------


def fetch_bathymetry(
    waypoints: Sequence[Waypoint],
    sampler: BathymetrySampler,
    *,
    spacing_m: float = 100.0,
) -> BathymetryFetchResult:
    """Densify the route, sample the backend, return the bundled result."""
    distances, lons, lats = densify_great_circle(
        waypoints, spacing_m=spacing_m
    )
    elevations = sampler.sample(lons, lats)
    if elevations.shape != distances.shape:
        raise RuntimeError(
            f"sampler returned {elevations.shape} elevations for "
            f"{distances.shape} samples."
        )
    return BathymetryFetchResult(
        distance_m=distances,
        elevation_m=np.asarray(elevations, dtype=float),
        longitudes_deg=lons,
        latitudes_deg=lats,
        source=sampler.source,
        requested_spacing_m=spacing_m,
        waypoints=tuple(waypoints),
        n_nan=int(np.isnan(elevations).sum()),
    )


def build_sampler(
    backend: str,
    *,
    dataset: str | None = None,
    raster_path: str | Path | None = None,
    rate_limit_s: float | None = None,
    timeout_s: float | None = None,
    band: int | None = None,
) -> BathymetrySampler:
    """Factory for the supported backends.

    ``backend`` is one of:

    * ``"emodnet+opentopodata"`` (default) — EMODnet primary, OpenTopoData
      fallback. Best general-purpose choice: high-resolution composite
      where EMODnet has it, GEBCO global elsewhere.
    * ``"emodnet"`` — bare EMODnet REST. NaN outside the EMODnet scope.
    * ``"opentopodata"`` — bare OpenTopoData (default dataset
      ``gebco2020``). Batch-friendly; good when EMODnet is unavailable
      or the route is entirely outside European waters.
    * ``"local-raster"`` — sample a local GeoTIFF / NetCDF via
      ``rasterio``. Requires ``raster_path``.

    Unused kwargs for the chosen backend are ignored. ``rate_limit_s``
    / ``timeout_s`` apply to whichever HTTP backend is in play (both
    legs of the composite when using ``emodnet+opentopodata``).
    """
    backend = backend.lower()
    if backend == "emodnet+opentopodata":
        primary_kwargs: dict[str, Any] = {}
        if rate_limit_s is not None:
            primary_kwargs["rate_limit_s"] = rate_limit_s
        if timeout_s is not None:
            primary_kwargs["timeout_s"] = timeout_s
        secondary_kwargs: dict[str, Any] = {}
        if dataset is not None:
            secondary_kwargs["dataset"] = dataset
        if timeout_s is not None:
            secondary_kwargs["timeout_s"] = timeout_s
        # Use OpenTopoData's own default rate limit (1 s) for the
        # secondary; raising EMODnet's pace shouldn't accidentally hammer
        # the secondary too.
        return FallbackSampler(
            primary=EmodnetSampler(**primary_kwargs),
            secondary=OpenTopoDataSampler(**secondary_kwargs),
        )
    if backend == "emodnet":
        kwargs: dict[str, Any] = {}
        if rate_limit_s is not None:
            kwargs["rate_limit_s"] = rate_limit_s
        if timeout_s is not None:
            kwargs["timeout_s"] = timeout_s
        return EmodnetSampler(**kwargs)
    if backend == "opentopodata":
        kwargs = {}
        if dataset is not None:
            kwargs["dataset"] = dataset
        if rate_limit_s is not None:
            kwargs["rate_limit_s"] = rate_limit_s
        if timeout_s is not None:
            kwargs["timeout_s"] = timeout_s
        return OpenTopoDataSampler(**kwargs)
    if backend == "local-raster":
        if raster_path is None:
            raise ValueError(
                "backend='local-raster' requires raster_path."
            )
        kwargs = {"raster_path": Path(raster_path)}
        if band is not None:
            kwargs["band"] = band
        return LocalRasterSampler(**kwargs)
    raise ValueError(
        f"unknown backend {backend!r}; expected one of "
        f"'emodnet+opentopodata', 'emodnet', 'opentopodata', "
        f"'local-raster'."
    )
