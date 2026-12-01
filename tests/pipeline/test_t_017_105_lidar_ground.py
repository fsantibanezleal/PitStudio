# ruff: noqa: E501, PT018
"""T-017-105: the ground surface of unclassified airborne lidar by PDAL's Simple Morphological Filter, gridded with a
no-data rule (pipeline test of the studio environment, PDAL in its own per-user environment).

Requirements: FR-017-31, FR-017-34, FR-017-51.

Spec: specs/017-planning-survey/spec.md FR-017-31 (grid preparation) and FR-017-34 (the E2 real result). The 2006 Bingham
tiles carry no ground class: the ground is the output of `filters.outlier` then `filters.smrf` (Pingel, Clarke and McBride
2013), gridded at the cell of the recipe by the mean of the ground points, a cell with fewer than `min_points` ground points
being no data.

Oracles (none of them is the code under test), on LAS tiles written by the test (tests/_lidar_fixtures.py):
- a flat plane z = 100 m with three 12 x 12 m boxes of 8 m: every cell whose centre is more than 6 m from a box holds the
  plane (mean of exact plane points, tolerance 1e-3 m) and no cell inside a box (shrunk by 2 m) holds a value above 100.5 m;
- a tilted plane (5 % and 2 %) with the same boxes: the mean absolute error of the grid against the plane at the cell centres
  is below 0.1 m and the largest below 0.5 m (the mean of points inside a cell differs from the centre value by the slope times
  the offset of the centroid);
- a 40 x 40 m hole without points: its cells are no data (count 0) and the rest of the grid is not;
- the parameters passed are the parameters recorded: the report holds the pipeline with the same `cell`, `slope`, `window`,
  `threshold` and `scalar`, the PDAL version, the number of points read and the number of ground points (equal to the sum of the
  per-cell counts of the grid);
- a hostile call: no tiles, a non-positive cell, an unknown parameter name all raise `GroundFilterError`.

Expected public API (module `pitstudio_studio.survey.lidar_ground`, studio environment):
    ground_grid(tiles, *, transform, shape, params, scratch, crs="EPSG:26912", pdal=None) -> GroundGrid
        transform: the 6-tuple (cell, 0, x_west, 0, -cell, y_north) of a north-up grid; shape: (ny, nx)
        params: {"smrf": {cell, slope, window, threshold, scalar}, "outlier": {mean_k, multiplier}, "min_points": int}
        GroundGrid: z (ny, nx) float64 with NaN for no data, count (ny, nx) int, report dict.
    find_pdal() -> Path   (PITSTUDIO_PDAL, then `pdal` on PATH, then the per-user environment under the data root)
"""

from __future__ import annotations

import copy
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "studio" / "src"))
sys.path.insert(0, str(ROOT / "tests"))

import _lidar_fixtures as fx  # noqa: E402
from pitstudio_studio.survey.lidar_ground import GroundFilterError, find_pdal, ground_grid  # noqa: E402

CELL = 4.0
NX = NY = 100
TRANSFORM = (CELL, 0.0, fx.X0, 0.0, -CELL, fx.Y0 + fx.SIDE)
PARAMS = {
    "smrf": {"cell": 2.0, "slope": 0.5, "window": 32.0, "threshold": 0.5, "scalar": 1.25},
    "outlier": {"mean_k": 8, "multiplier": 3.0},
    "min_points": 2,
}
BOXES = [
    (fx.X0 + 60, fx.Y0 + 60, fx.X0 + 72, fx.Y0 + 72, 8.0),
    (fx.X0 + 200, fx.Y0 + 120, fx.X0 + 212, fx.Y0 + 132, 8.0),
    (fx.X0 + 300, fx.Y0 + 300, fx.X0 + 312, fx.Y0 + 312, 8.0),
]
HOLE = (fx.X0 + 120, fx.Y0 + 240, fx.X0 + 160, fx.Y0 + 280)


def _centres() -> tuple[np.ndarray, np.ndarray]:
    xs = fx.X0 + (np.arange(NX) + 0.5) * CELL
    ys = fx.Y0 + fx.SIDE - (np.arange(NY) + 0.5) * CELL
    return np.meshgrid(xs, ys)


def _grid(tmp_path, ground, *, hole=None, params=PARAMS):
    x, y, z = fx.make_points(ground, boxes=BOXES, hole=hole)
    tiles = fx.split_tiles(tmp_path, x, y, z)
    return ground_grid(tiles, transform=TRANSFORM, shape=(NY, NX), params=params, scratch=tmp_path / "scratch")


def _near_boxes(gx, gy, margin):
    inside = np.zeros(gx.shape, dtype=bool)
    for bx0, by0, bx1, by1, _h in BOXES:
        inside |= (gx > bx0 - margin) & (gx < bx1 + margin) & (gy > by0 - margin) & (gy < by1 + margin)
    return inside


@pytest.mark.req("FR-017-54")
def test_the_pdal_executable_is_found():
    assert find_pdal().exists()


@pytest.mark.req("FR-017-54")
def test_flat_plane_with_boxes_gives_the_plane_and_no_roof(tmp_path):
    g = _grid(tmp_path, lambda x, y: np.full(np.shape(x), 100.0))
    gx, gy = _centres()
    away = ~_near_boxes(gx, gy, 6.0)
    assert (away & np.isfinite(g.z)).sum() > 0.9 * away.sum()
    assert np.allclose(g.z[away & np.isfinite(g.z)], 100.0, atol=1e-3)
    roof = _near_boxes(gx, gy, -2.0)
    assert not np.any(g.z[roof & np.isfinite(g.z)] > 100.5)


@pytest.mark.req("FR-017-54")
@pytest.mark.req("FR-017-31")
def test_tilted_plane_is_reproduced_within_the_centroid_error(tmp_path):
    g = _grid(tmp_path, fx.plane)
    gx, gy = _centres()
    ok = ~_near_boxes(gx, gy, 6.0) & np.isfinite(g.z)
    err = np.abs(g.z[ok] - fx.plane(gx, gy)[ok])
    assert ok.sum() > 6000
    assert err.mean() < 0.1
    assert err.max() < 0.5


@pytest.mark.req("FR-017-54")
def test_a_cell_without_ground_points_is_no_data(tmp_path):
    g = _grid(tmp_path, fx.plane, hole=HOLE)
    gx, gy = _centres()
    inside = (gx > HOLE[0] + 2) & (gx < HOLE[2] - 2) & (gy > HOLE[1] + 2) & (gy < HOLE[3] - 2)
    assert inside.sum() > 50
    assert np.all(np.isnan(g.z[inside])) and np.all(g.count[inside] == 0)
    outside = ~((gx > HOLE[0] - 6) & (gx < HOLE[2] + 6) & (gy > HOLE[1] - 6) & (gy < HOLE[3] + 6)) & ~_near_boxes(
        gx, gy, 6.0
    )
    assert np.isfinite(g.z[outside]).mean() > 0.95


@pytest.mark.req("FR-017-54")
def test_a_cell_below_the_minimum_point_count_is_no_data(tmp_path):
    params = {**PARAMS, "min_points": 10_000}
    g = _grid(tmp_path, fx.plane, params=params)
    assert np.all(np.isnan(g.z))
    assert g.count.sum() > 0  # the counts are kept: the rule hides the cells, not the points


@pytest.mark.req("FR-017-54")
def test_parameters_are_recorded_with_the_pdal_version_and_counts(tmp_path):
    g = _grid(tmp_path, fx.plane)
    rep = g.report
    smrf = [s for s in rep["pipeline"] if s.get("type") == "filters.smrf"]
    assert len(smrf) == 1
    for k, v in PARAMS["smrf"].items():
        assert smrf[0][k] == v
    out = [s for s in rep["pipeline"] if s.get("type") == "filters.outlier"]
    assert out[0]["mean_k"] == 8 and out[0]["multiplier"] == 3.0
    assert rep["pdal_version"].startswith("pdal ")
    x, _y, _z = fx.make_points(fx.plane, boxes=BOXES)
    assert rep["points_read"] == x.size
    assert rep["points_ground"] == int(g.count.sum())
    assert 0 < rep["points_ground"] < rep["points_read"]
    assert rep["params"] == PARAMS


@pytest.mark.parametrize(
    "mutate",
    [
        lambda p: p["smrf"].update(cell=0.0),
        lambda p: p["smrf"].update(bogus=1.0),
        lambda p: p.update(min_points=0),
    ],
)
@pytest.mark.req("FR-017-54")
def test_hostile_parameters_raise(tmp_path, mutate):
    params = copy.deepcopy(PARAMS)
    mutate(params)
    x, y, z = fx.make_points(fx.plane)
    tiles = fx.split_tiles(tmp_path, x, y, z)
    with pytest.raises(GroundFilterError):
        ground_grid(tiles, transform=TRANSFORM, shape=(NY, NX), params=params, scratch=tmp_path / "s")


@pytest.mark.req("FR-017-54")
def test_no_tiles_raises(tmp_path):
    with pytest.raises(GroundFilterError):
        ground_grid([], transform=TRANSFORM, shape=(NY, NX), params=PARAMS, scratch=tmp_path / "s")
