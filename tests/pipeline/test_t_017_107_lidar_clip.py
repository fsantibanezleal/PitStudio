# ruff: noqa: E501
"""T-017-107: a clip window on one tile of the ground filter reads the overlap of two tiles once (pipeline test of the studio
environment, PDAL in its own per-user environment).

Requirements: FR-017-54.

Found by the first run on the real 2006 tiles: the 2X0M tiles end at x 403,521 m and the 1X4M tiles start at x 403,491 m, a 30 m
strip that both hold, and `readers.las` of PDAL 2.10.2 refuses a `bounds` option; the clip is a `filters.crop` whose only input is
the reader of its tile.

Oracle (not the code under test): two LAS tiles written by the test from one point set, the west tile with every point left of
x0 + 260 m and the east tile with every point from x0 + 200 m on (a 60 m strip in both). With the clip window `x >= x0 + 260 m`
on the east tile the points read equal the size of the point set; without it they equal the size plus the points of the strip.
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "studio" / "src"))
sys.path.insert(0, str(ROOT / "tests"))

import _lidar_fixtures as fx  # noqa: E402
from pitstudio_studio.survey.lidar_ground import ground_grid  # noqa: E402

CELL = 4.0
NX = NY = 100
TRANSFORM = (CELL, 0.0, fx.X0, 0.0, -CELL, fx.Y0 + fx.SIDE)
PARAMS = {
    "smrf": {"cell": 2.0, "slope": 0.5, "window": 32.0, "threshold": 0.5, "scalar": 1.25},
    "outlier": {"mean_k": 8, "multiplier": 3.0},
    "min_points": 2,
}
CUT = fx.X0 + 260.0


def _tiles(tmp: Path) -> tuple[list[Path], int, int]:
    x, y, z = fx.make_points(fx.plane)
    west, east = x < CUT, x >= fx.X0 + 200.0
    paths = [
        fx.write_las(tmp / "west.las", x[west], y[west], z[west]),
        fx.write_las(tmp / "east.las", x[east], y[east], z[east]),
    ]
    return paths, int(x.size), int(((x >= fx.X0 + 200.0) & (x < CUT)).sum())


@pytest.mark.req("FR-017-54")
def test_a_clip_window_reads_the_overlap_once(tmp_path):
    (west, east), total, strip = _tiles(tmp_path)
    clip = (CUT, fx.X0 + 500.0, fx.Y0 - 1.0, fx.Y0 + fx.SIDE + 1.0)
    g = ground_grid(
        [west, (east, clip)], transform=TRANSFORM, shape=(NY, NX), params=PARAMS, scratch=tmp_path / "clipped"
    )
    assert g.report["points_read"] == total
    assert strip > 1000
    assert np.isfinite(g.z).mean() > 0.95


@pytest.mark.req("FR-017-54")
def test_without_a_clip_window_the_overlap_is_read_twice(tmp_path):
    (west, east), total, strip = _tiles(tmp_path)
    g = ground_grid([west, east], transform=TRANSFORM, shape=(NY, NX), params=PARAMS, scratch=tmp_path / "plain")
    assert g.report["points_read"] == total + strip
