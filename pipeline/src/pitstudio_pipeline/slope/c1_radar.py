"""The slope-radar (GB-InSAR, S4b) run of case C1 over the wall sector of the 3DEP 2018 DEM (C1-U6, FR-010-34 to
FR-010-36,
FR-010-41).

A seeded synthetic Voight event moves a Gaussian patch of the wall (peak weight 1, sigma_w 30 m) along each facet's
down-dip unit vector. For a radar at angle psi (0, 45 and 70 degrees) from that vector at the peak pixel, 1,000 m
away, the
displacement is projected on the unit vector from the radar to each pixel (``pitstudio.slope.radar``: positive =
away from
the radar), noise is added at the nominal SNR of the event stratum, the phase is wrapped at lambda = 17.4 mm
(illustrative,
UNVERIFIED) on a scan grid of 6 minutes and unwrapped in time. A pixel whose increment between two scans reaches
lambda / 4
is "ambiguous (phase wrapping)" from that scan on.

Outputs: the LOS map of the sector at the last scan with its ambiguity mask, the LOS series of the peak pixel, and
the S4b
table: the median relative TTF error of every method on the LOS series of the test events at the cut-offs 0.5 and 0.8,
next to the same methods on the noise-free full-vector series (no threshold, interval, rank or verdict).

Reading of FR-010-36: the series is flagged "from that scan on" and a forecast at a cut-off reads only the samples
before
the window end (the sample after the cut-off, as ``data.window_at``); a forecast is excluded when an ambiguous scan lies
inside its window, and not when the ambiguity starts after it. The number of events the stricter reading (any ambiguous
scan in the whole series) would exclude is reported next to it.

CLI (pipeline environment)::

    python -m pitstudio_pipeline.slope.c1_radar run --dem TIF --onnx DIR --out DIR [--stratum nominal_30] [--events 500]
    python -m pitstudio_pipeline.slope.c1_radar assemble --data DIR --out DIR --specs DIR --schema FILE
"""

# ruff: noqa: E501  (bilingual chart text lines)

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
from jsonschema import Draft202012Validator

from pitstudio.export.replay_shards import Replay, build_field_replay, check_shard, write_field_manifest, write_replay
from pitstudio.slope import evaluate as ev
from pitstudio.slope import events, radar
from pitstudio_pipeline.slope import c1_charts, data, s50, sections

WAVELENGTH_MM = 17.4  # illustrative Ku-band value, UNVERIFIED (spec 010 section 7, no test depends on it)
SCAN_MIN = 6.0
RANGE_M = 1000.0
PSIS = (0, 45, 70)
CUTOFFS = (0.5, 0.8)
SLOPE_MIN_DEG = 10.0  # a facet flatter than this is not a wall facet (its down-dip direction is not defined)
STEP_M = 4.0
HALF_M = 120.0
PEAK_XY = (
    401729.0,
    4486966.67,
)  # the middle of the face of wall section 3, the lowest-FoS section of the published run
GRADIENT_OFFSET_M = 2.0
SEED = 20261007
JOB_SEED = 20261012  # the seed of the GPU job that scored the rows (its Bayesian draws), as c1_results
SLUG = "c1-radar-los"
SYNTH = "synthetic radar series from a seeded event over the 3DEP 2018 DEM wall sector, not validated against real data"
MAP_FRACTION = (
    0.02,
    0.5,
)  # the map event: a share of the sector's pixels ambiguous, so the mask is neither empty nor full


class SectorError(ValueError):
    """The sector cannot be built from the DEM (outside it, or without a wall facet)."""


@dataclass
class Sector:
    positions: np.ndarray  # (N, 3) x, y, z of the wall pixels
    dip: np.ndarray  # (N, 3) unit down-dip vectors
    slope_deg: np.ndarray
    pixel_id: np.ndarray
    grid_index: np.ndarray  # (N, 2) row (0 = top) and column
    nx: int
    ny: int
    extent: dict[str, float]
    step_m: float
    peak_index: int
    peak_xy: tuple[float, float]
    half_m: float
    slope_min_deg: float


@dataclass
class S4bErrors:
    los_errors: dict[tuple[int, str, float], dict[str, float]] = field(default_factory=dict)
    full_vector_errors: dict[tuple[str, float], dict[str, float]] = field(default_factory=dict)
    excluded_ambiguous: dict[int, int] = field(default_factory=dict)
    excluded_by_cutoff: dict[tuple[int, float], int] = field(default_factory=dict)
    whole_series_excluded: dict[int, int] = field(default_factory=dict)
    n_events: int = 0


# ----------------------------------------------------------------------------------------------------------------------
# the sector


def _bilinear(dem: sections.Dem, x: np.ndarray, y: np.ndarray) -> np.ndarray:
    """Bilinear DEM heights at (x, y); SectorError when a point lies outside the DEM; NaN on a nodata cell."""
    col = (x - dem.x0) / dem.cell - 0.5
    row = (dem.y0 - y) / dem.cell - 0.5
    rows, cols = dem.z.shape
    if np.any(col < 0.0) or np.any(row < 0.0) or np.any(col > cols - 1) or np.any(row > rows - 1):
        raise SectorError("the sector lies outside the DEM")
    c0 = np.minimum(np.floor(col).astype(int), cols - 2)
    r0 = np.minimum(np.floor(row).astype(int), rows - 2)
    fc, fr = col - c0, row - r0
    z = dem.z
    out = (
        z[r0, c0] * (1 - fc) * (1 - fr)
        + z[r0, c0 + 1] * fc * (1 - fr)
        + z[r0 + 1, c0] * (1 - fc) * fr
        + z[r0 + 1, c0 + 1] * fc * fr
    )
    if dem.nodata is not None:
        bad = np.zeros_like(out, dtype=bool)
        for dr in (0, 1):
            for dc in (0, 1):
                bad |= z[r0 + dr, c0 + dc] == dem.nodata
        out = np.where(bad, np.nan, out)
    return out


def make_sector(
    dem: sections.Dem, *, peak_xy: Sequence[float], half_m: float, step_m: float, slope_min_deg: float
) -> Sector:
    """The wall pixels of a square sector of the DEM (see the module docstring)."""
    n = round(half_m / step_m)
    cx, cy = float(peak_xy[0]), float(peak_xy[1])
    xs = cx + step_m * np.arange(-n, n + 1)
    ys = cy + step_m * np.arange(n, -n - 1, -1)  # the first row is the top (northern) row
    gx, gy = np.meshgrid(xs, ys)
    h = GRADIENT_OFFSET_M
    z = _bilinear(dem, gx, gy)
    zx = (_bilinear(dem, gx + h, gy) - _bilinear(dem, gx - h, gy)) / (2 * h)
    zy = (_bilinear(dem, gx, gy + h) - _bilinear(dem, gx, gy - h)) / (2 * h)
    g = np.hypot(zx, zy)
    slope = np.degrees(np.arctan(g))
    with np.errstate(all="ignore"):
        norm = g * np.sqrt(1.0 + g * g)
    # steepest descent along the surface: (-zx, -zy, -g^2) / (g sqrt(1 + g^2)); a flat facet (norm 0) has none and
    # stays out
    dip = np.stack([-zx, -zy, -(g * g)], axis=-1) / np.where(norm > 0, norm, np.nan)[..., None]
    wall = np.isfinite(z) & np.isfinite(slope) & (slope >= slope_min_deg) & np.all(np.isfinite(dip), axis=-1)
    if not wall.any():
        raise SectorError(f"no pixel of the sector has a facet slope of at least {slope_min_deg:g} degrees")
    rows, cols = np.nonzero(wall)
    positions = np.stack([gx[wall], gy[wall], z[wall]], axis=-1)
    nearest = int(np.argmin((positions[:, 0] - cx) ** 2 + (positions[:, 1] - cy) ** 2))
    return Sector(
        positions=positions,
        dip=dip[wall],
        slope_deg=slope[wall],
        pixel_id=(rows * (2 * n + 1) + cols).astype(int),
        grid_index=np.stack([rows, cols], axis=-1),
        nx=2 * n + 1,
        ny=2 * n + 1,
        extent={
            "x0": float(xs[0] - step_m / 2),
            "x1": float(xs[-1] + step_m / 2),
            "y0": float(ys[-1] - step_m / 2),
            "y1": float(ys[0] + step_m / 2),
        },
        step_m=float(step_m),
        peak_index=nearest,
        peak_xy=(cx, cy),
        half_m=float(half_m),
        slope_min_deg=float(slope_min_deg),
    )


def radar_position(peak_position: Any, dip_peak: Any, psi_deg: float, range_m: float) -> np.ndarray:
    """The radar ``range_m`` from the peak pixel, the unit vector from the radar to the pixel at ``psi_deg`` from
    the dip."""
    peak, dip = np.asarray(peak_position, dtype=float), np.asarray(dip_peak, dtype=float)
    strike = np.array([-dip[1], dip[0], 0.0])
    norm = float(np.linalg.norm(strike))
    if not norm > 1e-12:
        raise SectorError("the down-dip vector of the peak pixel is vertical: no horizontal strike direction")
    strike /= norm
    psi = math.radians(psi_deg)
    e = math.cos(psi) * dip + math.sin(psi) * strike
    return peak - range_m * e / np.linalg.norm(e)


# ----------------------------------------------------------------------------------------------------------------------
# events and series


def scan_times(doc: Mapping[str, Any], scan_min: float) -> np.ndarray:
    """The scan grid k * scan_min / 60 hours up to the time of the last sample of the event record."""
    dt = scan_min / 60.0
    n = int(doc["sampling"]["n_samples"])
    t_end = float(doc["t_f_h"]) * (1.0 - 1.0 / n)
    return np.arange(0.0, t_end + 1e-9 * dt, dt)


def event_omega(doc: Mapping[str, Any], t: Any) -> np.ndarray:
    """The noise-free full-vector displacement (mm) of a synthetic event at times ``t``."""
    p = doc["parameters"]
    q = {
        "alpha": p["alpha"],
        "terminal_duration_h": p["terminal_duration_h"],
        "onset_velocity_mm_per_day": p["onset_velocity_mm_per_day"],
        "steady_phase_fraction": p["steady_phase_fraction"],
        "regressive": bool(p["regressive"]),
        "regressive_velocity_reduction": p.get("regressive_velocity_reduction", 0.0),
        "regressive_duration_fraction": p.get("regressive_duration_fraction", 0.0),
    }
    return np.asarray(events._omega(np.asarray(t, dtype=float), q)[0])


def peak_series(
    doc: Mapping[str, Any],
    sector: Sector,
    psi_deg: float,
    *,
    snr: float | None,
    run_seed: int,
    wavelength_mm: float,
    scan_min: float,
    range_m: float,
    t: np.ndarray | None = None,
) -> radar.PixelSeries:
    """The LOS series of the peak pixel for a radar at ``psi_deg`` (``radar.build_radar_series``)."""
    t = scan_times(doc, scan_min) if t is None else t
    omega = event_omega(doc, t)
    i = sector.peak_index
    peak, dip = sector.positions[i], sector.dip[i]
    pixel = {"pixel_id": int(sector.pixel_id[i]), "position_m": peak, "displacement_mm": np.outer(omega, dip)}
    rpos = radar_position(peak, dip, psi_deg, range_m)
    out = radar.build_radar_series(
        event_id=str(doc["event_id"]),
        t_h=t,
        radar={"position_m": rpos, "wavelength_mm": wavelength_mm, "scan_interval_min": scan_min},
        pixels=[pixel],
        snr=snr,
        run_seed=run_seed,
        stratum=str(doc["stratum"]),
    )
    return out[pixel["pixel_id"]]


def usable_at(series: radar.PixelSeries, t: np.ndarray, t_c: float) -> bool:
    """False when an ambiguous scan lies inside the window of a forecast at the cut-off time ``t_c``."""
    first = series.record.get("ambiguous_from_scan")
    if first is None:
        return True
    end = min(int(np.searchsorted(t, t_c, side="right")) + 1, len(t))
    return int(first) >= end


# ----------------------------------------------------------------------------------------------------------------------
# S4b


def _score(
    doc: Mapping[str, Any], forecasters: Mapping[str, Callable[[np.ndarray], Any]], cutoffs: Sequence[float], seed: int
) -> list[dict[str, Any]]:
    return ev.score_events(data.predict_events([dict(doc)], forecasters, cutoffs=cutoffs, seed=seed))


def s4b_errors(
    docs: Sequence[Mapping[str, Any]],
    sector: Sector,
    forecasters: Mapping[str, Callable[[np.ndarray], Any]],
    *,
    psis: Sequence[int],
    cutoffs: Sequence[float],
    seed: int,
    noise: bool = True,
    wavelength_mm: float,
    scan_min: float,
    range_m: float,
    progress: Callable[[int, int], None] | None = None,
) -> S4bErrors:
    """The S4b errors of ``docs`` (see the module docstring); ``noise`` False builds the LOS series without noise."""
    out = S4bErrors(n_events=len(docs))
    for psi in psis:
        out.excluded_ambiguous[psi] = 0
        out.whole_series_excluded[psi] = 0
        for c in cutoffs:
            out.excluded_by_cutoff[(psi, c)] = 0
    cfg = events.default_config(None)
    for k, doc in enumerate(docs):
        n = int(doc["sampling"]["n_samples"])
        cfg["n_samples"] = n
        clean = events.synthesize_event(
            int(doc["seed"]),
            stratum=doc["stratum"],
            snr_obs=None,
            n_samples=n,
            split=doc["split"],
            noise=False,
            config=cfg,
        )
        for r in _score(clean, forecasters, cutoffs, seed):
            if "rel_error" in r:
                out.full_vector_errors.setdefault((r["method"], r["cutoff"]), {})[r["event_id"]] = r["rel_error"]
        t = scan_times(doc, scan_min)
        snr = float(doc["parameters"]["snr_target"]) if noise else None
        for psi in psis:
            s = peak_series(
                doc,
                sector,
                psi,
                snr=snr,
                run_seed=int(doc["seed"]),
                wavelength_mm=wavelength_mm,
                scan_min=scan_min,
                range_m=range_m,
                t=t,
            )
            if not s.evaluable:
                out.whole_series_excluded[psi] += 1
            los_doc = {
                "event_id": doc["event_id"],
                "stratum": doc["stratum"],
                "t_0_h": float(doc["t_0_h"]),
                "t_f_h": float(doc["t_f_h"]),
                "t_h": [float(v) for v in t],
                "los_displacement_mm": [float(v) for v in s.measured_mm],
            }
            dropped = set()
            for r in _score(los_doc, forecasters, cutoffs, seed):
                if "rel_error" not in r:
                    continue
                if not usable_at(s, t, float(r["t_c_h"])):
                    dropped.add(r["cutoff"])
                    continue
                out.los_errors.setdefault((psi, r["method"], r["cutoff"]), {})[r["event_id"]] = r["rel_error"]
            for c in dropped:
                out.excluded_by_cutoff[(psi, c)] += 1
            if dropped:
                out.excluded_ambiguous[psi] += 1
        if progress:
            progress(k + 1, len(docs))
    return out


def s4b_table(out: S4bErrors) -> list[dict[str, Any]]:
    """The S4b rows of ``s50.s4b_rows``: median relative error per psi, cut-off, method and series."""
    return s50.s4b_rows(
        los_errors=out.los_errors, full_vector_errors=out.full_vector_errors, excluded_ambiguous=out.excluded_ambiguous
    )


# ----------------------------------------------------------------------------------------------------------------------
# the map


def _ambiguity(
    doc: Mapping[str, Any], sector: Sector, psi: float, wavelength_mm: float, scan_min: float, range_m: float
):
    t = scan_times(doc, scan_min)
    omega = event_omega(doc, t)
    peak = sector.positions[sector.peak_index]
    rpos = radar_position(peak, sector.dip[sector.peak_index], psi, range_m)
    e = radar.los_unit_vectors(rpos, sector.positions)
    w = radar.gaussian_weight(sector.positions, peak)
    c = np.einsum("nc,nc->n", sector.dip, e)
    step = float(np.max(np.abs(np.diff(omega))))
    return t, omega, rpos, w, c, step


def sector_map(
    doc: Mapping[str, Any], sector: Sector, psi_deg: float, *, wavelength_mm: float, scan_min: float, range_m: float
) -> dict[str, Any]:
    """LOS displacement of every wall pixel at the last scan (noise-free) and its ambiguity flag (closed form per pixel:
    ``weight |cos| max |d omega|`` reaches lambda / 4, the rule of ``radar.first_ambiguous_scan``)."""
    t, omega, rpos, w, c, step = _ambiguity(doc, sector, psi_deg, wavelength_mm, scan_min, range_m)
    return {
        "event_id": doc["event_id"],
        "psi_deg": float(psi_deg),
        "t_end_h": float(t[-1]),
        "t_f_h": float(doc["t_f_h"]),
        "radar_position_m": [float(v) for v in rpos],
        "range_m": range_m,
        "wavelength_mm": wavelength_mm,
        "scan_interval_min": scan_min,
        "sign_convention": radar.SIGN_CONVENTION,
        "peak_pixel_id": int(sector.pixel_id[sector.peak_index]),
        "los_mm": [float(v) for v in w * c * (omega[-1] - omega[0])],
        "ambiguous": [bool(v) for v in w * np.abs(c) * step >= wavelength_mm / 4.0],
        "max_increment_mm": step,
    }


SITE_ORIGIN_M = (
    402500.0,
    4486500.0,
)  # the site frame of the A1 scene (UTM 12N easting, northing), as the other replays
SITE_Z0_M = 1800.0
FRAME_EVERY_SCANS = 3  # a frame every 18 minutes of event time: 368 frames of the 61 x 61 sector in two tiles


def sector_frames(
    doc: Mapping[str, Any],
    sector: Sector,
    psi_deg: float,
    *,
    wavelength_mm: float,
    scan_min: float,
    range_m: float,
    every_scans: int,
) -> dict[str, Any]:
    """The noise-free LOS displacement (mm) of every wall pixel at every ``every_scans``-th scan counted back from the last (FR-010-49): the
    closed form of ``sector_map`` at each scan (weight x cos(angle) x (omega(scan) - omega(first scan))), never between two scans."""
    t, omega, rpos, w, c, step = _ambiguity(doc, sector, psi_deg, wavelength_mm, scan_min, range_m)
    if not (isinstance(every_scans, int) and 0 < every_scans < len(t)):
        raise ValueError(f"every_scans must be a whole number of scans between 1 and {len(t) - 1}")
    idx = np.arange(len(t) - 1, -1, -every_scans)[::-1]
    return {
        "scan_index": [int(k) for k in idx],
        "t_h": [float(t[k]) for k in idx],
        "los_mm": np.outer(omega[idx] - omega[0], w * c),
        "ambiguous": w * np.abs(c) * step >= wavelength_mm / 4.0,
        "radar_position_m": [float(v) for v in rpos],
    }


def frames_replay(
    frames: Mapping[str, Any],
    sector: Sector,
    *,
    site_origin_m: Sequence[float],
    z0_m: float,
    scan_min: float,
    every_scans: int,
) -> Replay:
    """The field tile of the frames in the site frame: channels ``los`` (m, positive away from the radar) and ``ambiguous``; NaN for a pixel
    that is not a wall pixel; rows ascend in y (the sector grid counts its rows from the north edge, so they are reversed) (FR-010-49)."""
    los = np.asarray(frames["los_mm"], dtype=float) / 1000.0
    n_frames = los.shape[0]
    cube = np.full((n_frames, sector.ny, sector.nx, 2), np.nan, dtype=np.float32)
    r, c = sector.grid_index[:, 0], sector.grid_index[:, 1]
    cube[:, r, c, 0] = los
    cube[:, r, c, 1] = np.asarray(frames["ambiguous"], dtype=float)[None, :]
    cube = cube[:, ::-1]
    ox, oy = float(site_origin_m[0]), float(site_origin_m[1])
    z = sector.positions[:, 2]
    bbox = {
        "min": [sector.extent["x0"] - ox, sector.extent["y0"] - oy, float(z.min()) - z0_m],
        "max": [sector.extent["x1"] - ox, sector.extent["y1"] - oy, float(z.max()) - z0_m],
    }
    return build_field_replay(
        "field", cube, [("los", "m"), ("ambiguous", "1")], fps=1.0 / (every_scans * scan_min * 60.0), bbox_m=bbox
    )


def write_frames(
    doc: Mapping[str, Any], sector: Sector, out: Path, *, psi_deg: float = 45.0, every_scans: int = FRAME_EVERY_SCANS
) -> dict[str, Any]:
    """Writes ``shards/c1-los-<n>.json|bin`` and ``replay-manifest.json`` under ``out``; returns what the run states."""
    frames = sector_frames(
        doc, sector, psi_deg, wavelength_mm=WAVELENGTH_MM, scan_min=SCAN_MIN, range_m=RANGE_M, every_scans=every_scans
    )
    rep = frames_replay(
        frames, sector, site_origin_m=SITE_ORIGIN_M, z0_m=SITE_Z0_M, scan_min=SCAN_MIN, every_scans=every_scans
    )
    for header, payload in rep.shards:
        check_shard(header, payload)
    write_replay(rep, out, stem="c1-los")
    write_field_manifest(
        out,
        [f"shards/c1-los-{n:03d}.json" for n in range(len(rep.shards))],
        solver={"name": "pitstudio-slope-radar", "version": "1.0"},
        seed=int(doc["seed"]),
    )
    return {
        "psi_deg": float(psi_deg),
        "event_id": doc["event_id"],
        "frames": len(frames["scan_index"]),
        "every_scans": every_scans,
        "scan_min": SCAN_MIN,
        "fps": rep.shards[0][0]["fps"],
        "tiles": len(rep.shards),
        "site_origin_m": list(SITE_ORIGIN_M),
        "z0_m": SITE_Z0_M,
    }


def choose_map_event(
    docs: Sequence[Mapping[str, Any]],
    sector: Sector,
    *,
    psi: float = 45.0,
    wavelength_mm: float = WAVELENGTH_MM,
    scan_min: float = SCAN_MIN,
    range_m: float = RANGE_M,
) -> Mapping[str, Any]:
    """The first event (in seed order) whose map at ``psi`` has a share of ambiguous pixels within ``MAP_FRACTION``."""
    lo, hi = MAP_FRACTION
    for doc in docs:
        _, _, _, w, c, step = _ambiguity(doc, sector, psi, wavelength_mm, scan_min, range_m)
        share = float(np.mean(w * np.abs(c) * step >= wavelength_mm / 4.0))
        if lo <= share <= hi:
            return doc
    raise SectorError(f"none of the {len(docs)} events gives an ambiguous share within {MAP_FRACTION} at psi {psi}")


# ----------------------------------------------------------------------------------------------------------------------
# charts


def producer(label: str | None = None) -> dict[str, str]:
    return c1_charts.producer(
        "Slope-radar line of sight (Gaussian wall patch, phase wrapping at lambda, unwrap in time), forecasts of five methods",
        label or SYNTH,
    )


_t = c1_charts._t
_X = {"label": _t("Easting (EPSG:26912)", "Este (EPSG:26912)"), "unit": "m"}
_Y = {"label": _t("Northing (EPSG:26912)", "Norte (EPSG:26912)"), "unit": "m"}


def _grid(sector: Sector, values: Sequence[Any]) -> list[Any]:
    cells: list[Any] = [None] * (sector.nx * sector.ny)
    for (r, c), v in zip(sector.grid_index, values, strict=True):
        cells[int(r) * sector.nx + int(c)] = v
    return cells


def map_charts(m: Mapping[str, Any], sector: Sector, *, psi: int, producer: Mapping[str, str]) -> list[dict[str, Any]]:
    """The LOS map (viridis, mm, positive = away from the radar) and the phase-wrapping mask of one radar position."""
    los = np.asarray(m["los_mm"], dtype=float)
    amb = np.asarray(m["ambiguous"], dtype=bool)
    peak = sector.positions[sector.peak_index]
    lo, hi = float(np.floor(los.min() * 10) / 10), float(np.ceil(los.max() * 10) / 10)
    if not hi > lo:
        hi = lo + 0.1
    where = f"radar {m['range_m']:.0f} m from the peak pixel at {psi} degrees, lambda {m['wavelength_mm']:g} mm"
    where_es = f"radar a {m['range_m']:.0f} m del píxel pico a {psi} grados, lambda {m['wavelength_mm']:g} mm"
    chart = c1_charts._base(
        f"c1-radar-los-map-psi{psi}",
        "raster",
        _t(
            f"Slope-radar line-of-sight displacement, psi {psi} degrees",
            f"Desplazamiento en la línea de vista del radar, psi {psi} grados",
        ),
        producer,
        ["FR-010-34", "FR-010-41"],
    )
    chart["caption"] = _t(
        f"Wall sector at the last scan, {where}. Positive = away from the radar; toward it is the negative of this value.",
        f"Sector del muro en el último escaneo, {where_es}. Positivo = alejándose del radar; hacia él es el negativo.",
    )
    chart["x_axis"], chart["y_axis"] = dict(_X), dict(_Y)
    chart["raster"] = {
        "nx": sector.nx,
        "ny": sector.ny,
        "extent": dict(sector.extent),
        "values": _grid(sector, [round(float(v), 4) for v in los]),
        "colour": {
            "colormap": "viridis",
            "vmin": lo,
            "vmax": hi,
            "unit": "mm",
            "label": _t(
                "LOS displacement, positive = away from the radar", "Desplazamiento LOS, positivo = alejándose"
            ),
        },
    }
    chart["markers"] = [
        {
            "id": "peak-pixel",
            "label": _t("Peak pixel", "Píxel pico"),
            "value_text": f"{los[sector.peak_index]:.2f} mm"[:60],
            "orientation": "point",
            "x": float(peak[0]),
            "y": float(peak[1]),
        }
    ]
    mask = c1_charts._base(
        f"c1-radar-wrap-mask-psi{psi}",
        "raster",
        _t(
            f"Ambiguous (phase wrapping) pixels, psi {psi} degrees",
            f"Píxeles ambiguos (salto de fase), psi {psi} grados",
        ),
        producer,
        ["FR-010-36"],
    )
    mask["caption"] = _t(
        f"1 = an increment between two scans of {m['scan_interval_min']:g} min reaches lambda/4 = {m['wavelength_mm'] / 4:.2f} mm: "
        f"the phase is ambiguous from that scan on and the series is left out of the forecast. {int(amb.sum())} of {amb.size} pixels.",
        f"1 = un incremento entre dos escaneos de {m['scan_interval_min']:g} min llega a lambda/4 = {m['wavelength_mm'] / 4:.2f} mm: "
        f"la fase es ambigua desde ese escaneo y la serie se excluye. {int(amb.sum())} de {amb.size} píxeles.",
    )
    mask["x_axis"], mask["y_axis"] = dict(_X), dict(_Y)
    mask["raster"] = {
        "nx": sector.nx,
        "ny": sector.ny,
        "extent": dict(sector.extent),
        "values": _grid(sector, [int(v) for v in amb]),
        "colour": {
            "colormap": "viridis",
            "vmin": 0,
            "vmax": 1,
            "unit": "1",
            "label": _t("Ambiguous (phase wrapping)", "Ambiguo (salto de fase)"),
        },
    }
    return [chart, mask]


def _thin(x: np.ndarray, y: np.ndarray, limit: int = 600) -> tuple[list[float], list[float]]:
    if x.size <= limit:
        return [float(v) for v in x], [float(v) for v in y]
    idx = np.unique(np.round(np.linspace(0, x.size - 1, limit)).astype(int))
    return [float(v) for v in x[idx]], [float(v) for v in y[idx]]


def series_chart(
    doc: Mapping[str, Any],
    series: radar.PixelSeries,
    t: np.ndarray,
    *,
    psi: int,
    scan_min: float,
    producer: Mapping[str, str],
    first_ambiguous_h: float | None = None,
) -> dict[str, Any]:
    """The LOS series of the peak pixel: the model displacement and the unwrapped radar measurement, with the first
    ambiguous scan."""
    chart = c1_charts._base(
        f"c1-radar-los-series-psi{psi}",
        "line",
        _t(
            f"Peak-pixel line-of-sight series, psi {psi} degrees",
            f"Serie de línea de vista del píxel pico, psi {psi} grados",
        ),
        producer,
        ["FR-010-34", "FR-010-36", "FR-010-41"],
    )
    chart["caption"] = _t(
        f"Event {doc['event_id']}, scans every {scan_min:g} min. Model LOS displacement d and the radar's unwrapped phase; positive = away from the radar.",
        f"Evento {doc['event_id']}, escaneos cada {scan_min:g} min. Desplazamiento LOS del modelo d y fase desenrollada del radar; positivo = alejándose.",
    )
    chart["x_axis"] = {"label": _t("Time", "Tiempo"), "unit": "h"}
    chart["y_axis"] = {"label": _t("LOS displacement", "Desplazamiento LOS"), "unit": "mm"}
    x, d = _thin(t, series.d_mm - series.d_mm[0])
    _, mm = _thin(t, series.measured_mm)
    chart["series"] = [
        {"id": "model", "label": _t("Model d", "Modelo d"), "x": x, "y": d, "n": int(t.size)},
        {
            "id": "measured",
            "label": _t("Radar, unwrapped phase", "Radar, fase desenrollada"),
            "x": x,
            "y": mm,
            "n": int(t.size),
            "draw": "line",
        },
    ]
    chart["markers"] = [
        {
            "id": "failure",
            "label": _t("Failure time of the event", "Tiempo de falla del evento"),
            "value_text": f"{float(doc['t_f_h']):.1f} h",
            "orientation": "vertical",
            "x": float(doc["t_f_h"]),
        }
    ]
    first = series.record.get("ambiguous_from_scan")
    if first is not None:
        at = float(t[int(first)]) if first_ambiguous_h is None else float(first_ambiguous_h)
        chart["markers"].append(
            {
                "id": "first-ambiguous",
                "label": _t("First ambiguous scan (phase wrapping)", "Primer escaneo ambiguo (salto de fase)"),
                "value_text": f"{at:.1f} h",
                "orientation": "vertical",
                "x": at,
            }
        )
    return chart


def s4b_charts(
    rows: Sequence[Mapping[str, Any]], out_counts: Mapping[str, Any], *, producer: Mapping[str, str]
) -> list[dict[str, Any]]:
    """Per cut-off a bar chart of the median error by method for each psi and the noise-free full vector, and the
    table."""
    charts: list[dict[str, Any]] = []
    methods = [m for m in c1_charts.METHODS if any(r["method"] == m for r in rows)]
    for c in CUTOFFS:
        chart = c1_charts._base(
            f"c1-radar-s4b-cutoff-{c1_charts._cut(c)}",
            "bar",
            _t(
                f"Median TTF error on the radar series, cut-off {c}",
                f"Error mediano de TTF en la serie del radar, corte {c}",
            ),
            producer,
            ["FR-010-35"],
        )
        chart["caption"] = _t(
            "Median relative error |t_hat - t_f| / (t_f - t_c) on the line-of-sight series at psi 0, 45 and 70 degrees and on the noise-free full vector. No threshold applies.",
            "Error relativo mediano |t_hat - t_f| / (t_f - t_c) en la serie de línea de vista a psi 0, 45 y 70 grados y en el vector completo sin ruido. Sin umbral.",
        )
        chart["y_axis"] = {"label": _t("Median relative error", "Error relativo mediano"), "unit": "1"}
        chart["categories"] = [c1_charts._cat(m) for m in methods]
        series = []
        for psi in PSIS:
            by = {r["method"]: r for r in rows if r["psi_deg"] == psi and r["cutoff"] == c and r["series"] == "los"}
            series.append(
                {
                    "id": f"psi-{psi}",
                    "label": _t(f"LOS, psi {psi} degrees", f"LOS, psi {psi} grados"),
                    "y": [c1_charts._num(by[m]["median_rel_error"]) if m in by else None for m in methods],
                    "n": max((int(by[m]["n_events"]) for m in by), default=1),
                }
            )
        full = {
            r["method"]: r
            for r in rows
            if r["cutoff"] == c and r["series"] == "full-vector-noise-free" and r["psi_deg"] == PSIS[0]
        }
        series.append(
            {
                "id": "full-vector",
                "label": _t("Full vector, noise-free", "Vector completo, sin ruido"),
                "y": [c1_charts._num(full[m]["median_rel_error"]) if m in full else None for m in methods],
                "n": max((int(full[m]["n_events"]) for m in full), default=1),
            }
        )
        chart["series"] = series
        charts.append(chart)
    table = c1_charts._base(
        "c1-radar-s4b-table",
        "table",
        _t(
            "Slope-radar S4b: median TTF error and excluded events",
            "Radar de taludes S4b: error mediano de TTF y eventos excluidos",
        ),
        producer,
        ["FR-010-35", "FR-010-36"],
    )
    table["caption"] = _t(
        f"Events excluded because an ambiguous scan lies in the forecast window: {out_counts['excluded']}. "
        f"Whole-series reading would exclude {out_counts['whole_series']}.",
        f"Eventos excluidos por un escaneo ambiguo en la ventana del pronóstico: {out_counts['excluded']}. "
        f"Con la lectura de toda la serie serían {out_counts['whole_series']}.",
    )
    table["table"] = {
        "columns": [
            {"id": "psi", "label": _t("psi", "psi"), "type": "number", "unit": "deg"},
            {"id": "cutoff", "label": _t("Cut-off", "Corte"), "type": "number", "unit": "1"},
            {"id": "method", "label": _t("Method", "Método"), "type": "text"},
            {"id": "series", "label": _t("Series", "Serie"), "type": "text"},
            {"id": "n-events", "label": _t("Events", "Eventos"), "type": "number", "unit": "1"},
            {"id": "median-error", "label": _t("Median error", "Error mediano"), "type": "number", "unit": "1"},
            {"id": "excluded", "label": _t("Excluded events", "Eventos excluidos"), "type": "number", "unit": "1"},
        ],
        "rows": [
            [
                r["psi_deg"],
                r["cutoff"],
                c1_charts.NAMES[r["method"]][0],
                r["series"],
                r["n_events"],
                round(float(r["median_rel_error"]), 6),
                r["excluded_ambiguous_pixels"],
            ]
            for r in rows
        ],
    }
    charts.append(table)
    return charts


# ----------------------------------------------------------------------------------------------------------------------
# the run and its publication


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(obj, indent=1, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8", newline="\n"
    )


def _test_events(stratum: str, count: int) -> list[dict[str, Any]]:
    from pitstudio_pipeline.slope import c1_results

    cfg = c1_results._job_config()
    seeds = events.make_splits(cfg)["test"][stratum][:count]
    return [
        events.synthesize_event(
            s, stratum=stratum, snr_obs=None, n_samples=int(cfg["n_samples"]), split="test", config=cfg
        )
        for s in seeds
    ]


def run(dem_window: Path, onnx_dir: Path, out: Path, *, stratum: str, count: int) -> None:
    """Build the sector, the map event, the S4b errors of ``count`` test events; write ``radar-results.json`` under
    ``out``."""
    from pitstudio_pipeline.slope import c1_curves

    t0 = time.monotonic()
    dem = sections.read_dem(dem_window)
    sector = make_sector(dem, peak_xy=PEAK_XY, half_m=HALF_M, step_m=STEP_M, slope_min_deg=SLOPE_MIN_DEG)
    docs = _test_events(stratum, count)
    forecasters = c1_curves.load_onnx_forecasters(onnx_dir)
    map_doc = choose_map_event(docs, sector)
    maps = {
        psi: sector_map(map_doc, sector, psi, wavelength_mm=WAVELENGTH_MM, scan_min=SCAN_MIN, range_m=RANGE_M)
        for psi in PSIS
    }
    t = scan_times(map_doc, SCAN_MIN)
    series = {}
    for psi in PSIS:
        s = peak_series(
            map_doc,
            sector,
            psi,
            snr=float(map_doc["parameters"]["snr_target"]),
            run_seed=int(map_doc["seed"]),
            wavelength_mm=WAVELENGTH_MM,
            scan_min=SCAN_MIN,
            range_m=RANGE_M,
            t=t,
        )
        x, d = _thin(t, s.d_mm - s.d_mm[0])
        _, mm = _thin(t, s.measured_mm)
        series[psi] = {
            "t_h": x,
            "d_mm": d,
            "measured_mm": mm,
            "first_ambiguous_scan": s.record.get("ambiguous_from_scan"),
            "first_ambiguous_h": None
            if s.record.get("ambiguous_from_scan") is None
            else float(t[int(s.record["ambiguous_from_scan"])]),
        }
    errors = s4b_errors(
        docs,
        sector,
        forecasters,
        psis=PSIS,
        cutoffs=CUTOFFS,
        seed=JOB_SEED,
        noise=True,
        wavelength_mm=WAVELENGTH_MM,
        scan_min=SCAN_MIN,
        range_m=RANGE_M,
        progress=lambda k, n: (
            print(f"event {k}/{n} ({time.monotonic() - t0:.0f} s)", flush=True) if k % 25 == 0 else None
        ),
    )
    rows = s4b_table(errors)
    result = {
        "stratum": stratum,
        "events": [d["event_id"] for d in docs],
        "map_event": {k: map_doc[k] for k in ("event_id", "seed", "stratum", "t_f_h", "parameters")},
        "sector": {
            "peak_xy": list(PEAK_XY),
            "half_m": HALF_M,
            "step_m": STEP_M,
            "slope_min_deg": SLOPE_MIN_DEG,
            "pixels": int(sector.positions.shape[0]),
            "nx": sector.nx,
            "ny": sector.ny,
            "extent": sector.extent,
            "peak_pixel_id": int(sector.pixel_id[sector.peak_index]),
        },
        "pixel_ids": [int(v) for v in sector.pixel_id],
        "radar": {
            "range_m": RANGE_M,
            "wavelength_mm": WAVELENGTH_MM,
            "scan_interval_min": SCAN_MIN,
            "psi_deg": list(PSIS),
            "sigma_w_m": radar.SIGMA_W_M,
            "sign_convention": radar.SIGN_CONVENTION,
        },
        "maps": maps,
        "series": series,
        "s4b_rows": rows,
        "excluded_ambiguous": {str(k): v for k, v in errors.excluded_ambiguous.items()},
        "excluded_by_cutoff": {f"{k[0]}@{k[1]}": v for k, v in errors.excluded_by_cutoff.items()},
        "whole_series_excluded": {str(k): v for k, v in errors.whole_series_excluded.items()},
        "n_events": errors.n_events,
        "onnx_sha256": {a: _sha(onnx_dir / f) for a, f in c1_curves.ONNX_FILES.items()},
        "dem": json.loads(dem_window.with_suffix(".json").read_text(encoding="utf-8")),
        "zero_shot": "not run: the zero-shot Chronos-Bolt arm has no ONNX file (FR-010-30: baked forecasts only)",
        "seconds": round(time.monotonic() - t0, 1),
    }
    result["frames"] = write_frames(map_doc, sector, out)
    _write(out / "radar-results.json", result)
    print(f"done in {result['seconds']} s: {len(rows)} S4b rows", flush=True)


def _bi_headline(name: str, value: float, unit: str, note: str) -> dict[str, Any]:
    return {"name": name, "value": round(float(value), 4), "unit": unit, "note": note}


def assemble(data_dir: Path, out_dir: Path, specs_dir: Path, schema: Path) -> list[str]:
    """Write the run folder ``out_dir/c1-radar-los`` (charts, raw data, summary) and its import spec."""
    result = json.loads((data_dir / "radar-results.json").read_text(encoding="utf-8"))
    validator = Draft202012Validator(json.loads(schema.read_text(encoding="utf-8")))
    prod = producer()
    sector = _sector_from_result(result)
    charts: list[dict[str, Any]] = []
    for psi in PSIS:
        m = result["maps"][str(psi)]
        charts += map_charts(m, sector, psi=psi, producer=prod)
    for psi in PSIS:
        charts.append(_series_chart_from_result(result, psi, prod))
    counts = {
        "excluded": ", ".join(f"psi {k}: {v}" for k, v in result["excluded_ambiguous"].items()),
        "whole_series": ", ".join(f"psi {k}: {v}" for k, v in result["whole_series_excluded"].items()),
    }
    charts += s4b_charts(result["s4b_rows"], counts, producer=prod)
    run = out_dir / SLUG
    for chart in charts:
        problems = [e.message[:160] for e in validator.iter_errors(chart)]
        if problems:
            raise ValueError(f"{chart['id']}: {problems[:2]}")
        _write(run / "charts" / f"{chart['id']}.json", chart)
    _write(run / "radar-results.json", result)
    shard_files = (
        sorted(p.relative_to(data_dir).as_posix() for p in (data_dir / "shards").glob("c1-los-*"))
        if (data_dir / "shards").is_dir()
        else []
    )
    for rel in [*shard_files, *(["replay-manifest.json"] if shard_files else [])]:
        (run / rel).parent.mkdir(parents=True, exist_ok=True)
        (run / rel).write_bytes((data_dir / rel).read_bytes())
    rows = result["s4b_rows"]
    peak = result["maps"]["45"]
    summary = {
        "methods": ["M14"],
        "title": "C1 slope-radar line of sight over the wall sector, and the TTF error at radar angles 0, 45 and 70 degrees",
        "label": SYNTH,
        "verdict": "ok",
        "headline": [
            _bi_headline(
                "Wall pixels of the radar sector",
                result["sector"]["pixels"],
                "1",
                f"{result['sector']['step_m']:g} m pixels, facets of at least {result['sector']['slope_min_deg']:g} degrees",
            ),
            _bi_headline(
                "Ambiguous (phase wrapping) pixels of the map, psi 45",
                sum(peak["ambiguous"]),
                "1",
                f"event {peak['event_id']}, an increment of lambda/4 = {peak['wavelength_mm'] / 4:.2f} mm between two scans",
            ),
        ],
        "rows": [
            {
                "psi_deg": r["psi_deg"],
                "cutoff": r["cutoff"],
                "method": r["method"],
                "series": r["series"],
                "n_events": r["n_events"],
                "median_rel_error": round(r["median_rel_error"], 4),
            }
            for r in rows
            if r["series"] == "los"
        ][:30],
    }
    _write(run / "results-summary.json", summary)
    dem = result["dem"]
    inputs = [
        {"id": "usgs-3dep-bingham", "sha256": dem["source_sha256"], "kind": "source"},
        {"id": "usgs-3dep-bingham-window", "sha256": dem["window_sha256"], "kind": "source"},
    ] + [
        {"id": f"c1-onnx-{c1_charts.slug(a)}", "sha256": h, "kind": "source"} for a, h in result["onnx_sha256"].items()
    ]
    common = {"budget_class": "studio-showcase", "licence_class": "own", "spdx": "CC-BY-4.0"}
    outputs: list[dict[str, Any]] = [
        {
            "name": f"charts/{c['id']}.json",
            "from": f"charts/{c['id']}.json",
            "kind": "chart-series",
            "publish": True,
            "id": c["id"],
            "media_type": "application/json",
            "inputs": [dict(i) for i in inputs],
            **common,
        }
        for c in charts
    ]
    outputs.append(
        {"name": "radar-results.json", "from": "radar-results.json", "kind": "table", "publish": False, **common}
    )
    outputs.append(
        {
            "name": "results-summary.json",
            "from": "results-summary.json",
            "kind": "table",
            "publish": True,
            "id": f"{SLUG}-results",
            "media_type": "application/json",
            **common,
        }
    )
    attribution = "Synthetic radar series: a seeded Voight event moves a Gaussian wall patch of the 3DEP 2018 DEM sector (USGS, public domain); line of sight of a radar at 45 degrees, 1,000 m from the peak pixel, wavelength 17.4 mm (illustrative); noise-free, one frame every 18 minutes of event time, never between scans."
    outputs.extend(
        {
            "name": rel,
            "from": rel,
            "kind": "shard",
            "publish": True,
            "id": f"{SLUG}-{rel.replace('/', '-').replace('.', '-')}",
            "media_type": "application/octet-stream" if rel.endswith(".bin") else "application/json",
            "attribution": attribution,
            **common,
        }
        for rel in [*shard_files, *(["replay-manifest.json"] if shard_files else [])]
    )
    spec = {
        "supersedes": "20261201T025350Z-c1-radar-los",
        "job": SLUG,
        "kind": "cpu",
        "case": "C1",
        "recipe": "cases/c1.yaml",
        "slug": SLUG,
        "seed": SEED,
        "label": SYNTH[:300],
        "producer_paths": [
            "pipeline/src/pitstudio_pipeline/slope",
            "src/pitstudio/slope/radar.py",
            "studio/recipes/cases/c1.yaml",
        ],
        "notes": [
            "Produced on the CPU by pitstudio_pipeline.slope.c1_radar (not by the GPU queue); no GPU time is used.",
            "The forecasts use the ONNX files of GPU job 33-slope-forecasters; the events are rebuilt from their seeds.",
            "Radar wavelength 17.4 mm and the scan interval of 6 minutes are illustrative (spec 010 section 7), UNVERIFIED.",
        ],
        "stages": [{"id": "s50_evaluate", "tool": "pitstudio", "outputs": outputs}],
    }
    _write(specs_dir / f"{SLUG}.json", spec)
    return [c["id"] for c in charts]


def _sector_from_result(result: Mapping[str, Any]) -> Sector:
    """The grid geometry of the sector stored in the result: the pixel layout of the maps (row-major wall pixels)."""
    s = result["sector"]
    m = result["maps"]["45"]
    n = len(m["los_mm"])
    # the wall pixels are stored in the row-major order of make_sector; their grid cells are rebuilt from the pixel ids
    ids = np.asarray(result["pixel_ids"], dtype=int)
    if ids.size != n:
        raise ValueError("pixel ids and map values disagree")
    rows, cols = ids // s["nx"], ids % s["nx"]
    return Sector(
        positions=np.zeros((n, 3)),
        dip=np.zeros((n, 3)),
        slope_deg=np.zeros(n),
        pixel_id=ids,
        grid_index=np.stack([rows, cols], axis=-1),
        nx=s["nx"],
        ny=s["ny"],
        extent=s["extent"],
        step_m=s["step_m"],
        peak_index=int(np.flatnonzero(ids == s["peak_pixel_id"])[0]),
        peak_xy=tuple(s["peak_xy"]),
        half_m=s["half_m"],
        slope_min_deg=s["slope_min_deg"],
    )


def _series_chart_from_result(result: Mapping[str, Any], psi: int, prod: Mapping[str, str]) -> dict[str, Any]:
    s = result["series"][str(psi)]
    doc = {"event_id": result["map_event"]["event_id"], "t_f_h": result["map_event"]["t_f_h"]}
    t = np.asarray(s["t_h"])
    ps = radar.PixelSeries(
        {"ambiguous_from_scan": s["first_ambiguous_scan"]},
        np.asarray(s["d_mm"]),
        np.asarray(s["measured_mm"]),
        np.zeros_like(t),
        np.zeros_like(t),
        s["first_ambiguous_scan"] is None,
    )
    return series_chart(
        doc,
        ps,
        t,
        psi=psi,
        scan_min=result["radar"]["scan_interval_min"],
        producer=prod,
        first_ambiguous_h=s["first_ambiguous_h"],
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("run")
    p.add_argument("--dem", required=True)
    p.add_argument("--onnx", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--stratum", default="nominal_30")
    p.add_argument("--events", type=int, default=500)
    p = sub.add_parser("assemble")
    p.add_argument("--data", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--specs", required=True)
    p.add_argument("--schema", required=True)
    args = ap.parse_args(argv)
    if args.cmd == "run":
        run(Path(args.dem), Path(args.onnx), Path(args.out), stratum=args.stratum, count=args.events)
    else:
        ids = assemble(Path(args.data), Path(args.out), Path(args.specs), Path(args.schema))
        print(SLUG, len(ids), "charts")
    return 0


if __name__ == "__main__":
    sys.exit(main())
