"""Synthetic airborne lidar tiles with a known bare-earth surface, shared by T-017-105 and T-017-106.

Hand-checkable construction (no value here comes from the code under test): a 400 m square at UTM 12N metres, points on
a jittered grid of about 1.4 m spacing (about 0.5 points per m2, the density of the 2006 Bingham tiles), the ground a
tilted plane, a few boxes standing on it (the roof points are not ground) and an optional rectangular hole without any
point.
Classification, return number and intensity are all zero, as in the real 2006 files.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import numpy as np

X0, Y0, SIDE = 400_000.0, 4_484_000.0, 400.0
SPACING = 1.4


def plane(x, y, *, z0: float = 1500.0, sx: float = 0.05, sy: float = 0.02):
    return z0 + sx * (np.asarray(x) - X0) + sy * (np.asarray(y) - Y0)


def sample_xy(seed: int = 7, spacing: float = SPACING) -> tuple[np.ndarray, np.ndarray]:
    """Jittered-grid point positions over the square (jitter up to 0.45 of the spacing)."""
    rng = np.random.default_rng(seed)
    n = int(SIDE / spacing)
    gx, gy = np.meshgrid((np.arange(n) + 0.5) * spacing, (np.arange(n) + 0.5) * spacing)
    x = X0 + gx.ravel() + rng.uniform(-0.45, 0.45, gx.size) * spacing
    y = Y0 + gy.ravel() + rng.uniform(-0.45, 0.45, gy.size) * spacing
    return x, y


def write_las(path: Path, x: np.ndarray, y: np.ndarray, z: np.ndarray) -> Path:
    """LAS 1.2, point format 0, scale 0.01, every classification zero (the layout of the real 2006 tiles)."""
    import laspy

    header = laspy.LasHeader(version="1.2", point_format=0)
    header.scales = np.array([0.01, 0.01, 0.01])
    header.offsets = np.array([X0, Y0, 1000.0])
    las = laspy.LasData(header)
    las.x, las.y, las.z = x, y, z
    las.write(str(path))
    return path


def make_points(
    ground,
    *,
    boxes: Sequence[tuple[float, float, float, float, float]] = (),
    hole: tuple[float, float, float, float] | None = None,
    seed: int = 7,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Points of `ground(x, y)` with boxes (x0, y0, x1, y1, height) lifted and a hole (x0, y0, x1, y1) emptied."""
    x, y = sample_xy(seed)
    z = np.asarray(ground(x, y), dtype=np.float64)
    for bx0, by0, bx1, by1, h in boxes:
        z = np.where((x >= bx0) & (x < bx1) & (y >= by0) & (y < by1), z + h, z)
    if hole is not None:
        hx0, hy0, hx1, hy1 = hole
        keep = ~((x >= hx0) & (x < hx1) & (y >= hy0) & (y < hy1))
        x, y, z = x[keep], y[keep], z[keep]
    return x, y, z


def split_tiles(tmp: Path, x: np.ndarray, y: np.ndarray, z: np.ndarray, *, cut_x: float | None = None) -> list[Path]:
    """One tile, or two tiles split at `cut_x` (west first)."""
    tmp.mkdir(parents=True, exist_ok=True)
    if cut_x is None:
        return [write_las(tmp / "tile-a.las", x, y, z)]
    west = x < cut_x
    return [
        write_las(tmp / "tile-a.las", x[west], y[west], z[west]),
        write_las(tmp / "tile-b.las", x[~west], y[~west], z[~west]),
    ]
