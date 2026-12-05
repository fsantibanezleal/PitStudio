"""T-010-121: the C1 slope-radar run over the wall sector (C1-U6 of the 2026-11-23 plan): the sector from a DEM, the
radar
positions at psi 0, 45 and 70 degrees, the LOS series and map with the phase-wrapping mask, and the S4b errors.

Requirements: FR-010-34, FR-010-35, FR-010-36, FR-010-37, FR-010-41, FR-020-55.
Spec: specs/010-slope/spec.md section 3.4 and the radar row of section 7 (psi 0, 45, 70 at the peak pixel, 6 min scans,
lambda 17.4 mm illustrative). Runs in the `pipeline/` environment.

Expected API (module `pitstudio_pipeline.slope.c1_radar`):
- `make_sector(dem, *, peak_xy, half_m, step_m, slope_min_deg) -> Sector`: the pixels of a square sector of a DEM whose
  facet slope is at least `slope_min_deg`; per pixel the position (x, y, z), the unit down-dip vector (steepest descent
  along the surface) and the slope; the peak pixel is the pixel nearest to `peak_xy`. A sector with no wall facet raises
  `SectorError`.
- `radar_position(peak_position, dip_peak, psi_deg, range_m) -> ndarray`: the radar at `range_m` from the peak pixel
such
  that the angle between the unit down-dip vector and the unit vector from the radar to the pixel is `psi_deg`.
- `scan_times(doc, scan_min) -> ndarray`: the scan grid k * scan_min / 60 hours of an event, up to the time of its last
  sample (t_f (1 - 1 / n)).
- `event_omega(doc, t) -> ndarray`: the noise-free full-vector displacement of a synthetic event at times t (mm).
- `peak_series(doc, sector, psi_deg, *, snr, run_seed, wavelength_mm, scan_min, range_m) -> PixelSeries`: the LOS series
  of the peak pixel (`radar.build_radar_series`), the displacement being omega(t) along the pixel's down-dip vector.
- `usable_at(series, t, t_c) -> bool`: the forecast at the cut-off time t_c reads only samples before the first
  ambiguous scan (FR-010-36: ambiguous "from that scan on"); False when an ambiguous scan lies inside the window.
- `s4b_errors(docs, sector, forecasters, *, psis, cutoffs, seed, ...) -> S4bErrors`: relative errors per (psi, method,
  cut-off) on the LOS series, per (method, cut-off) on the noise-free full-vector series, the number of events excluded
  per psi because of phase wrapping inside the window, and the number excluded by the stricter whole-series reading.
- `sector_map(doc, sector, psi_deg, ...) -> dict`: LOS displacement of every sector pixel at the last scan (noise-free),
  the ambiguity flag of each pixel (an increment between two scans reached lambda / 4), the radar position.

Oracles (independent of the code under test): the plane z = -tan(30 deg) x has the down-dip vector (cos 30, 0, -sin 30)
everywhere; a displacement of 10 mm along the down-dip vector seen by a radar at angle psi is 10 cos(psi) away from it
(sign convention FR-010-41); the forecasts of inverse velocity are invariant under a positive scaling (P-010-10), so on
noise-free series every psi reproduces the full-vector forecast; the first ambiguous scan of a planted series is found
by hand.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pytest
from jsonschema import Draft202012Validator

from pitstudio.slope import events, radar
from pitstudio_pipeline.slope import c1_radar, sections

ROOT = Path(__file__).resolve().parents[2]
SCHEMA = json.loads((ROOT / "specs/020-web-knowledge/contracts/chart-series.schema.json").read_text(encoding="utf-8"))
VALID = Draft202012Validator(SCHEMA)


def plane_dem(slope_deg: float = 30.0, n: int = 80, cell: float = 2.0) -> sections.Dem:
    """A DEM of the plane z = -tan(slope) (x - x0) descending towards +x, north-up."""
    x0, y0 = 1000.0, 5000.0
    xs = x0 + (np.arange(n) + 0.5) * cell
    z = np.tile(-math.tan(math.radians(slope_deg)) * (xs - x0), (n, 1))
    return sections.Dem(z, x0, y0, cell, "EPSG:26912", None, "0" * 64)


def sector_of(dem: sections.Dem) -> c1_radar.Sector:
    return c1_radar.make_sector(dem, peak_xy=(1080.0, 4920.0), half_m=40.0, step_m=4.0, slope_min_deg=10.0)


@pytest.mark.req("FR-010-34")
def test_the_down_dip_vector_of_a_plane_is_the_steepest_descent_along_its_surface() -> None:
    s = sector_of(plane_dem(30.0))
    expect = np.array([math.cos(math.radians(30.0)), 0.0, -math.sin(math.radians(30.0))])
    assert s.dip.shape == (s.positions.shape[0], 3)
    assert np.allclose(np.linalg.norm(s.dip, axis=1), 1.0, atol=1e-12)
    assert np.allclose(s.dip, expect[None, :], atol=1e-9)
    assert np.allclose(s.slope_deg, 30.0, atol=1e-9)


@pytest.mark.req("FR-010-34")
def test_the_peak_pixel_is_the_wall_pixel_nearest_to_the_requested_point() -> None:
    s = sector_of(plane_dem(30.0))
    peak = s.positions[s.peak_index]
    assert math.hypot(peak[0] - 1080.0, peak[1] - 4920.0) <= 4.0 * math.sqrt(2) / 2 + 1e-9


@pytest.mark.req("FR-010-37")
def test_a_sector_without_a_wall_facet_is_refused_never_an_empty_map() -> None:
    with pytest.raises(c1_radar.SectorError, match="slope"):
        sector_of(plane_dem(3.0))  # every facet is below the 10 degree wall threshold


@pytest.mark.req("FR-010-37")
def test_a_sector_outside_the_dem_is_refused() -> None:
    with pytest.raises(c1_radar.SectorError, match="outside"):
        c1_radar.make_sector(plane_dem(), peak_xy=(5000.0, 4920.0), half_m=40.0, step_m=4.0, slope_min_deg=10.0)


@pytest.mark.req("FR-010-41")
@pytest.mark.parametrize("psi", [0.0, 45.0, 70.0])
def test_a_radar_at_psi_sees_a_ten_millimetre_motion_as_ten_cos_psi_away_from_it(psi: float) -> None:
    s = sector_of(plane_dem(30.0))
    peak, dip = s.positions[s.peak_index], s.dip[s.peak_index]
    r = c1_radar.radar_position(peak, dip, psi, 1000.0)
    e = (peak - r) / np.linalg.norm(peak - r)
    assert math.isclose(float(np.linalg.norm(peak - r)), 1000.0, rel_tol=1e-12)
    assert math.isclose(math.degrees(math.acos(float(dip @ e))), psi, abs_tol=1e-9)
    d = radar.project_los(10.0 * dip[None, :], r, peak[None, :])[0]
    assert math.isclose(d, 10.0 * math.cos(math.radians(psi)), rel_tol=1e-12)  # positive = away from the radar
    assert d >= 0.0


def _event(seed: int = 2000810, stratum: str = "nominal_30") -> dict:
    cfg = events.default_config(None)
    cfg["n_samples"] = 2000
    snr = None
    return events.synthesize_event(seed, stratum=stratum, snr_obs=snr, n_samples=2000, split="test", config=cfg)


@pytest.mark.req("FR-010-34")
def test_the_scan_grid_is_six_minutes_and_ends_at_the_last_sample_of_the_record() -> None:
    doc = _event()
    t = c1_radar.scan_times(doc, 6.0)
    assert np.allclose(np.diff(t), 0.1)
    assert t[0] == 0.0
    last = doc["t_f_h"] * (1 - 1 / 2000)
    assert last - 0.1 < t[-1] <= last + 1e-9


@pytest.mark.req("FR-010-34")
def test_the_noise_free_full_vector_displacement_is_the_one_the_event_was_drawn_from() -> None:
    doc = _event()
    t = np.asarray(doc["t_h"])
    omega = c1_radar.event_omega(doc, t)
    cos_psi = math.cos(math.radians(doc["parameters"]["psi_deg"]))
    clean = events.synthesize_event(
        doc["seed"], stratum=doc["stratum"], snr_obs=None, n_samples=2000, split="test", noise=False, config=_cfg()
    )
    assert np.allclose(cos_psi * omega, clean["los_displacement_mm"], rtol=1e-12, atol=1e-12)


def _cfg() -> dict:
    cfg = events.default_config(None)
    cfg["n_samples"] = 2000
    return cfg


@pytest.mark.req("FR-010-41")
@pytest.mark.parametrize("psi", [0, 45, 70])
def test_the_noise_free_peak_series_is_cos_psi_times_the_displacement_and_the_unwrapped_phase_follows_it(
    psi: int,
) -> None:
    doc = _event()
    s = sector_of(plane_dem(30.0))
    t = c1_radar.scan_times(doc, 6.0)
    series = c1_radar.peak_series(
        doc, s, psi, snr=None, run_seed=1, wavelength_mm=17.4, scan_min=6.0, range_m=1000.0, t=t
    )
    omega = c1_radar.event_omega(doc, t)
    assert np.allclose(series.d_mm, math.cos(math.radians(psi)) * omega, rtol=1e-9, atol=1e-9)
    if series.evaluable:  # no increment reached lambda / 4: the unwrapped phase is the displacement itself
        assert np.allclose(series.measured_mm, series.d_mm - series.d_mm[0], atol=1e-9)
    assert series.record["sign_convention"] == "positive = away from the radar"


@pytest.mark.req("FR-010-36")
def test_a_forecast_window_that_ends_before_the_first_ambiguous_scan_is_usable() -> None:
    t = np.arange(0.0, 10.0, 0.1)
    d = np.zeros_like(t)
    d[60:] = 5.0  # a jump of 5 mm >= lambda / 4 = 4.35 mm at scan 60 (t = 6.0 h)
    assert radar.first_ambiguous_scan(d, 17.4) == 60
    series = radar.PixelSeries({"ambiguous_from_scan": 60}, d, d, d, d, False)
    assert c1_radar.usable_at(series, t, 5.85) is True  # the window reads samples 0 .. 59: the sample after the cut-off
    assert c1_radar.usable_at(series, t, 5.95) is False  # the sample after this cut-off is the ambiguous one (index 60)
    assert c1_radar.usable_at(series, t, 6.0) is False
    assert c1_radar.usable_at(series, t, 8.0) is False
    clean = radar.PixelSeries({}, d, d, d, d, True)
    assert c1_radar.usable_at(clean, t, 8.0) is True


@pytest.mark.req("FR-010-35")
def test_on_noise_free_series_every_psi_reproduces_the_full_vector_forecast_of_inverse_velocity() -> None:
    docs = [_event(2000810), _event(2000613)]
    s = sector_of(plane_dem(30.0))
    out = c1_radar.s4b_errors(
        docs,
        s,
        {},
        psis=(0, 45, 70),
        cutoffs=(0.5, 0.8),
        seed=7,
        noise=False,
        wavelength_mm=17.4,
        scan_min=6.0,
        range_m=1000.0,
    )
    for psi in (0, 45, 70):
        for c in (0.5, 0.8):
            los = out.los_errors[(psi, "inverse_velocity", c)]
            full = out.full_vector_errors[("inverse_velocity", c)]
            assert set(los) <= set(full)
            for event_id, e in los.items():
                assert math.isclose(
                    e, full[event_id], rel_tol=2e-3, abs_tol=2e-3
                )  # 6 min grid against the 2000-sample record


@pytest.mark.req("FR-010-35")
def test_the_s4b_rows_carry_no_threshold_verdict_interval_or_rank() -> None:
    docs = [_event(2000810), _event(2000613), _event(2000601)]
    s = sector_of(plane_dem(30.0))
    out = c1_radar.s4b_errors(
        docs,
        s,
        {},
        psis=(0, 45, 70),
        cutoffs=(0.5, 0.8),
        seed=7,
        noise=True,
        wavelength_mm=17.4,
        scan_min=6.0,
        range_m=1000.0,
    )
    rows = c1_radar.s4b_table(out)
    assert rows
    assert {r["psi_deg"] for r in rows} == {0, 45, 70}
    forbidden = {"threshold", "verdict", "interval", "rank", "pass"}
    assert all(not (forbidden & set(r)) for r in rows)
    assert all(r["series"] in ("los", "full-vector-noise-free") for r in rows)


@pytest.mark.req("FR-010-36")
def test_the_map_marks_the_pixels_whose_increment_reaches_a_quarter_wavelength() -> None:
    doc = _event(2001320)  # a large event: millimetres per scan at the end
    s = sector_of(plane_dem(30.0))
    m = c1_radar.sector_map(doc, s, 45, wavelength_mm=17.4, scan_min=6.0, range_m=1000.0)
    amb = np.asarray(m["ambiguous"], dtype=bool)
    los = np.asarray(m["los_mm"], dtype=float)
    assert amb.shape == los.shape == (s.positions.shape[0],)
    assert amb.any()  # the peak pixel moves more than lambda / 4 between two scans near the failure
    assert amb[s.peak_index]
    assert m["sign_convention"] == "positive = away from the radar"
    # a pixel is ambiguous exactly when weight * cos(angle) * max |d omega| reaches lambda / 4 (closed form per pixel)
    t = c1_radar.scan_times(doc, 6.0)
    step = float(np.max(np.abs(np.diff(c1_radar.event_omega(doc, t)))))
    w = radar.gaussian_weight(s.positions, s.positions[s.peak_index])
    e = radar.los_unit_vectors(np.asarray(m["radar_position_m"]), s.positions)
    c = np.abs(np.einsum("nc,nc->n", s.dip, e))
    assert np.array_equal(amb, w * c * step >= 17.4 / 4.0)


def _check(chart: dict) -> dict:
    problems = [e.message[:140] for e in VALID.iter_errors(chart)]
    assert not problems, (chart["id"], problems[:2])
    return chart


@pytest.mark.req("FR-020-55")
def test_the_radar_charts_are_valid_chart_series_documents_with_units_and_the_label() -> None:
    doc = _event(2001320)
    s = sector_of(plane_dem(30.0))
    prod = c1_radar.producer()
    m = c1_radar.sector_map(doc, s, 45, wavelength_mm=17.4, scan_min=6.0, range_m=1000.0)
    maps = c1_radar.map_charts(m, s, psi=45, producer=prod)
    assert [c["chart_type"] for c in maps] == ["raster", "raster"]
    los, mask = (_check(c) for c in maps)
    assert los["raster"]["colour"]["colormap"] == "viridis"
    assert los["raster"]["colour"]["unit"] == "mm"
    assert "away from the radar" in json.dumps(los["caption"])
    assert set(v for v in mask["raster"]["values"] if v is not None) <= {0, 1}
    assert "wrapping" in json.dumps(mask["title"]).lower()
    for c in maps:
        assert c["producer"]["label"].startswith("synthetic")  # the data label travels with every chart
