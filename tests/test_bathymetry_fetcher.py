"""Tests for fabot.tools.bathymetry_fetcher."""

from __future__ import annotations

import io
import json
from typing import Any
from unittest.mock import MagicMock

import numpy as np
import pytest

from fabot.tools.bathymetry_fetcher import (
    BathymetryFetchResult,
    EmodnetSampler,
    FallbackSampler,
    LocalRasterSampler,
    OpenTopoDataSampler,
    Waypoint,
    _haversine_m,
    build_sampler,
    densify_great_circle,
    fetch_bathymetry,
)


# ---------------------------------------------------------------------------
# Waypoint validation
# ---------------------------------------------------------------------------


def test_waypoint_validates_lon_lat() -> None:
    Waypoint(longitude_deg=0.0, latitude_deg=0.0)  # ok
    with pytest.raises(ValueError):
        Waypoint(longitude_deg=181.0, latitude_deg=0.0)
    with pytest.raises(ValueError):
        Waypoint(longitude_deg=0.0, latitude_deg=-91.0)


# ---------------------------------------------------------------------------
# Densification
# ---------------------------------------------------------------------------


def test_densify_two_waypoints_anchors_endpoints() -> None:
    a = Waypoint(longitude_deg=0.0, latitude_deg=60.0)
    b = Waypoint(longitude_deg=0.5, latitude_deg=60.0)
    spacing = 1000.0  # 1 km
    d, lons, lats = densify_great_circle([a, b], spacing_m=spacing)

    leg_len = _haversine_m(0.0, 60.0, 0.5, 60.0)
    expected_n = int(np.ceil(leg_len / spacing)) + 1
    assert d.size == expected_n
    assert lons.size == expected_n
    assert lats.size == expected_n

    # Endpoints anchored exactly.
    assert d[0] == pytest.approx(0.0)
    assert d[-1] == pytest.approx(leg_len)
    assert lons[0] == pytest.approx(0.0)
    assert lats[0] == pytest.approx(60.0)
    assert lons[-1] == pytest.approx(0.5)
    assert lats[-1] == pytest.approx(60.0)

    # Distances strictly increasing.
    assert np.all(np.diff(d) > 0)

    # Intermediate spacing within a few % of target (last interval can be
    # slightly shorter because endpoints are anchored exactly).
    intervals = np.diff(d)
    assert np.all(intervals <= spacing * 1.0001)
    assert np.median(intervals) == pytest.approx(spacing, rel=0.01)


def test_densify_multi_leg_cumulative_distance() -> None:
    waypoints = [
        Waypoint(longitude_deg=0.0, latitude_deg=60.0),
        Waypoint(longitude_deg=0.1, latitude_deg=60.0),
        Waypoint(longitude_deg=0.1, latitude_deg=60.05),
    ]
    d, lons, lats = densify_great_circle(waypoints, spacing_m=500.0)

    assert d[0] == pytest.approx(0.0)
    leg1 = _haversine_m(0.0, 60.0, 0.1, 60.0)
    leg2 = _haversine_m(0.1, 60.0, 0.1, 60.05)
    assert d[-1] == pytest.approx(leg1 + leg2)
    assert np.all(np.diff(d) > 0)

    # The waypoint between the two legs should appear in the array.
    matches = np.where(
        np.isclose(lons, 0.1, atol=1e-9) & np.isclose(lats, 60.0, atol=1e-9)
    )[0]
    assert matches.size >= 1


def test_densify_rejects_bad_input() -> None:
    one = [Waypoint(longitude_deg=0.0, latitude_deg=60.0)]
    with pytest.raises(ValueError):
        densify_great_circle(one, spacing_m=100.0)
    with pytest.raises(ValueError):
        densify_great_circle(
            [Waypoint(0.0, 60.0), Waypoint(0.1, 60.0)], spacing_m=0.0
        )


# ---------------------------------------------------------------------------
# OpenTopoData backend (mocked HTTP)
# ---------------------------------------------------------------------------


def _mock_urlopen(payloads: list[dict[str, Any]]):
    """Build a urlopen replacement that returns ``payloads`` in order."""
    iterator = iter(payloads)

    def fake_urlopen(req, timeout=None):  # noqa: ARG001
        payload = next(iterator)
        body = json.dumps(payload).encode("utf-8")
        ctx = MagicMock()
        ctx.__enter__.return_value = io.BytesIO(body)
        ctx.__exit__.return_value = False
        return ctx

    return fake_urlopen


def test_opentopodata_round_trip(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = {
        "status": "OK",
        "results": [
            {"elevation": -120.0, "location": {"lat": 60.0, "lng": 0.0}},
            {"elevation": -125.5, "location": {"lat": 60.0, "lng": 0.001}},
        ],
    }
    monkeypatch.setattr(
        "fabot.tools.bathymetry_fetcher.urllib.request.urlopen",
        _mock_urlopen([payload]),
    )
    sampler = OpenTopoDataSampler(rate_limit_s=0.0)
    out = sampler.sample(
        np.array([0.0, 0.001]), np.array([60.0, 60.0])
    )
    assert out.tolist() == [-120.0, -125.5]
    assert sampler.source == "opentopodata:gebco2020"


def test_opentopodata_batches_at_100(monkeypatch: pytest.MonkeyPatch) -> None:
    # 250 points → 3 batches: 100, 100, 50.
    n = 250
    sleep_calls: list[float] = []
    monkeypatch.setattr(
        "fabot.tools.bathymetry_fetcher.time.sleep",
        lambda s: sleep_calls.append(s),
    )
    batch_sizes: list[int] = []

    def fake_urlopen(req, timeout=None):  # noqa: ARG001
        body = req.data.decode("utf-8")
        # form is "locations=lat,lon|lat,lon|..."
        n_locs = body.count("|") + 1
        batch_sizes.append(n_locs)
        payload = {
            "status": "OK",
            "results": [
                {"elevation": float(-100 - i), "location": {}}
                for i in range(n_locs)
            ],
        }
        ctx = MagicMock()
        ctx.__enter__.return_value = io.BytesIO(
            json.dumps(payload).encode("utf-8")
        )
        ctx.__exit__.return_value = False
        return ctx

    monkeypatch.setattr(
        "fabot.tools.bathymetry_fetcher.urllib.request.urlopen", fake_urlopen
    )
    sampler = OpenTopoDataSampler(rate_limit_s=0.5)
    out = sampler.sample(
        np.linspace(0.0, 1.0, n), np.full(n, 60.0)
    )
    assert out.size == n
    assert batch_sizes == [100, 100, 50]
    # 2 inter-batch sleeps of 0.5 s (after batch 0 and after batch 1).
    assert sleep_calls == [0.5, 0.5]


def test_opentopodata_null_elevation_to_nan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = {
        "status": "OK",
        "results": [
            {"elevation": -10.0, "location": {}},
            {"elevation": None, "location": {}},
        ],
    }
    monkeypatch.setattr(
        "fabot.tools.bathymetry_fetcher.urllib.request.urlopen",
        _mock_urlopen([payload]),
    )
    sampler = OpenTopoDataSampler(rate_limit_s=0.0)
    with pytest.warns(UserWarning, match="null elevations"):
        out = sampler.sample(
            np.array([0.0, 0.001]), np.array([60.0, 60.0])
        )
    assert out[0] == pytest.approx(-10.0)
    assert np.isnan(out[1])


def test_opentopodata_http_error_surfaces(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import urllib.error as urlerr

    def fake_urlopen(req, timeout=None):  # noqa: ARG001
        raise urlerr.HTTPError(
            url="http://x", code=400, msg="Bad", hdrs=None, fp=io.BytesIO(b"bad input")
        )

    monkeypatch.setattr(
        "fabot.tools.bathymetry_fetcher.urllib.request.urlopen", fake_urlopen
    )
    sampler = OpenTopoDataSampler(rate_limit_s=0.0)
    with pytest.raises(RuntimeError, match="HTTP 400"):
        sampler.sample(np.array([0.0]), np.array([60.0]))


# ---------------------------------------------------------------------------
# Local raster backend (gated on rasterio)
# ---------------------------------------------------------------------------


def test_local_raster_round_trip(tmp_path) -> None:
    rasterio = pytest.importorskip("rasterio")
    from rasterio.transform import from_origin

    # 10x10 grid covering lon 0..1, lat 60..61, with elevation = -100 - i - 10*j.
    width, height = 10, 10
    pixel = 0.1
    transform = from_origin(0.0, 61.0, pixel, pixel)
    data = np.array(
        [[-100.0 - i - 10 * j for i in range(width)] for j in range(height)],
        dtype="float32",
    )
    raster_path = tmp_path / "synthetic.tif"
    with rasterio.open(
        raster_path,
        "w",
        driver="GTiff",
        width=width,
        height=height,
        count=1,
        dtype="float32",
        crs="EPSG:4326",
        transform=transform,
        nodata=-9999.0,
    ) as ds:
        ds.write(data, 1)

    sampler = LocalRasterSampler(raster_path=raster_path)
    # Sample at the centre of cell (col=2, row=3) → lon=0.25, lat=60.65.
    lons = np.array([0.25])
    lats = np.array([60.65])
    out = sampler.sample(lons, lats)
    assert out[0] == pytest.approx(data[3, 2], abs=1e-3)
    assert sampler.source.startswith("local-raster:")


def test_local_raster_missing_file(tmp_path) -> None:
    with pytest.raises(FileNotFoundError):
        LocalRasterSampler(raster_path=tmp_path / "nope.tif")


# ---------------------------------------------------------------------------
# fetch_bathymetry orchestration + factory
# ---------------------------------------------------------------------------


class _StubSampler:
    source = "stub:test"

    def sample(
        self, longitudes_deg: np.ndarray, latitudes_deg: np.ndarray
    ) -> np.ndarray:
        # Synthetic depth: linear with longitude.
        return -100.0 - 1000.0 * longitudes_deg


def test_fetch_bathymetry_end_to_end() -> None:
    waypoints = [
        Waypoint(longitude_deg=0.0, latitude_deg=60.0),
        Waypoint(longitude_deg=0.05, latitude_deg=60.0),
    ]
    result = fetch_bathymetry(waypoints, _StubSampler(), spacing_m=200.0)

    assert isinstance(result, BathymetryFetchResult)
    assert result.distance_m.size == result.elevation_m.size
    assert result.distance_m[0] == pytest.approx(0.0)
    assert result.source == "stub:test"
    assert result.n_nan == 0

    chain_input = result.to_process_input()
    assert chain_input.keys() == {"distance_m", "elevation_m"}
    assert len(chain_input["distance_m"]) == result.n_samples

    meta = result.meta()
    assert meta["source"] == "stub:test"
    assert meta["min_elevation_m"] is not None
    assert meta["bbox_lon_deg"][0] == pytest.approx(0.0)


def test_build_sampler_dispatches() -> None:
    s_otd = build_sampler("opentopodata", dataset="etopo1")
    assert isinstance(s_otd, OpenTopoDataSampler)
    assert s_otd.dataset == "etopo1"

    s_emod = build_sampler("emodnet")
    assert isinstance(s_emod, EmodnetSampler)

    s_default = build_sampler("emodnet+opentopodata")
    assert isinstance(s_default, FallbackSampler)
    assert isinstance(s_default.primary, EmodnetSampler)
    assert isinstance(s_default.secondary, OpenTopoDataSampler)
    assert s_default.source.startswith("emodnet:")
    assert "opentopodata" in s_default.source

    with pytest.raises(ValueError, match="unknown backend"):
        build_sampler("nope")
    with pytest.raises(ValueError, match="raster_path"):
        build_sampler("local-raster")


# ---------------------------------------------------------------------------
# EMODnet backend
# ---------------------------------------------------------------------------


def _mock_emodnet_sequence(bodies: list[str]):
    """Replace urlopen with a stub returning ``bodies[i]`` for the i-th call."""
    iterator = iter(bodies)

    def fake_urlopen(req_or_url, timeout=None):  # noqa: ARG001
        body = next(iterator).encode("utf-8")
        ctx = MagicMock()
        ctx.__enter__.return_value = io.BytesIO(body)
        ctx.__exit__.return_value = False
        return ctx

    return fake_urlopen


def test_emodnet_in_scope_returns_avg(monkeypatch: pytest.MonkeyPatch) -> None:
    body = json.dumps(
        {
            "avg": -57.5,
            "smoothed": -57.4,
            "reference": {"identifier": "GEBCO2024", "type": "DTM"},
        }
    )
    monkeypatch.setattr(
        "fabot.tools.bathymetry_fetcher.urllib.request.urlopen",
        _mock_emodnet_sequence([body]),
    )
    sampler = EmodnetSampler(rate_limit_s=0.0)
    out = sampler.sample(np.array([5.17]), np.array([56.79]))
    assert out[0] == pytest.approx(-57.5)
    assert sampler.source == "emodnet:depth_sample"


def test_emodnet_out_of_scope_returns_nan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Empty body == EMODnet's "out of scope" signal.
    monkeypatch.setattr(
        "fabot.tools.bathymetry_fetcher.urllib.request.urlopen",
        _mock_emodnet_sequence(["", ""]),
    )
    sampler = EmodnetSampler(rate_limit_s=0.0)
    with pytest.warns(UserWarning, match="out-of-scope"):
        out = sampler.sample(
            np.array([-150.0, -149.5]), np.array([0.0, 0.0])
        )
    assert np.isnan(out).all()


def test_emodnet_per_point_rate_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bodies = [json.dumps({"avg": -10.0 - i}) for i in range(3)]
    sleeps: list[float] = []
    monkeypatch.setattr(
        "fabot.tools.bathymetry_fetcher.time.sleep", lambda s: sleeps.append(s)
    )
    monkeypatch.setattr(
        "fabot.tools.bathymetry_fetcher.urllib.request.urlopen",
        _mock_emodnet_sequence(bodies),
    )
    sampler = EmodnetSampler(rate_limit_s=0.25)
    sampler.sample(
        np.array([5.0, 5.001, 5.002]), np.array([56.0, 56.0, 56.0])
    )
    # 2 inter-point sleeps (between sample 0→1 and 1→2).
    assert sleeps == [0.25, 0.25]


# ---------------------------------------------------------------------------
# FallbackSampler composite
# ---------------------------------------------------------------------------


class _MaskedSampler:
    """Stub: maps each (lon, lat) to a value via lookup; mask cells → NaN."""

    def __init__(
        self, source: str, lookup: dict[float, float], mask_lons: set[float]
    ):
        self.source = source
        self._lookup = lookup
        self._mask = mask_lons

    def sample(
        self, longitudes_deg: np.ndarray, latitudes_deg: np.ndarray  # noqa: ARG002
    ) -> np.ndarray:
        out = np.empty(longitudes_deg.size, dtype=float)
        for i, lon in enumerate(longitudes_deg.tolist()):
            out[i] = float("nan") if lon in self._mask else self._lookup[lon]
        return out


def test_fallback_fills_primary_gaps() -> None:
    primary = _MaskedSampler(
        "primary",
        lookup={0.0: -10.0, 1.0: -20.0, 2.0: -30.0},
        mask_lons={1.0},
    )
    secondary = _MaskedSampler(
        "secondary",
        lookup={0.0: -100.0, 1.0: -200.0, 2.0: -300.0},
        mask_lons=set(),
    )
    composite = FallbackSampler(primary=primary, secondary=secondary)
    assert composite.source == "primary+secondary"

    with pytest.warns(UserWarning, match="1 cells absent"):
        out = composite.sample(
            np.array([0.0, 1.0, 2.0]), np.array([0.0, 0.0, 0.0])
        )
    # Primary's two valid cells are kept; the gap is filled from secondary.
    assert out.tolist() == [-10.0, -200.0, -30.0]


def test_fallback_skips_secondary_when_primary_complete() -> None:
    primary = _MaskedSampler(
        "primary",
        lookup={0.0: -10.0, 1.0: -20.0},
        mask_lons=set(),
    )
    secondary_calls: list[int] = []

    class _Counted:
        source = "secondary"

        def sample(self, lons, lats):
            secondary_calls.append(int(lons.size))
            return np.full(lons.size, np.nan)

    composite = FallbackSampler(primary=primary, secondary=_Counted())
    out = composite.sample(np.array([0.0, 1.0]), np.array([0.0, 0.0]))
    assert out.tolist() == [-10.0, -20.0]
    assert secondary_calls == []  # secondary never called when no gaps
