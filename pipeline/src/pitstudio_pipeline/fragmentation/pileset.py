"""D1 pile set: drawn parameters, settled placements, cameras, the reference renderer and the render index (spec 012).

Piles
    `draw_parameters` gives each pile seed its Swebrec parameters (the sizes are chosen so that the median fragment is
    about 30 px in a 1,024 x 1,024 view at the default camera distance, like the real photographs: p50 32 px in 512 px)
    and `pile.generate_pile` its exact fragment table. `settle` places the fragments by gravity deposition on a height
    field: every fragment is dropped at a seeded position near the axis, lands on the highest of the earlier fragments
    below its footprint and rolls to a lower neighbouring position until it rests (a few steps), which builds a heap of
    repose about 35 degrees without a physics engine. The height field is a conservative solid (columns under every
    surface point), so no two fragments interpenetrate; it can bridge a few cavities. The Warp DEM of spec 005 is not
    used because its time step follows the smallest fragment (hundreds of piles of up to 8,000 fragments of a 10:1 size
    range are out of reach); this deviation from "settled by st50_physics" is reported, not hidden.

Views and the reference renderer
    `camera` is a seeded pinhole look-at camera (focal length 1,400 px, 1,024 x 1,024). `render_reference` draws each
    fragment as the sphere of its volume-equivalent diameter with a z-buffer: the CPU reference of the dry run and of the
    unit tests. It is never published as a render of Isaac Sim. `write_view` writes the files of one view (render,
    instance mask, depth, four 512 x 512 tiles of each) and its DC-012-04 record.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import numpy as np

from pitstudio_pipeline.fragmentation import pile as pilemod
from pitstudio_pipeline.fragmentation.pilecam import FOCAL_PX, SIZE_PX, camera, project, render_spheres  # noqa: F401

VIEWS_PER_PILE = 4
TILE_PX = 512
REPOSE_DEG = 35.0
BULK_FRACTION = 0.6
ROLL_STEPS = 8


def draw_parameters(pile_seed: int) -> dict[str, float]:
    """Swebrec parameters of a pile seed: valid for `pile.generate_pile`, 6,000 to 10,000 expected fragments."""
    rng = np.random.default_rng([int(pile_seed), 20261201])
    x50 = float(rng.uniform(0.035, 0.06))
    x_max = min(0.5, x50 * float(rng.uniform(3.0, 6.0)))
    x_min = x50 * float(rng.uniform(0.25, 0.45))
    b = float(rng.uniform(0.8, 3.0))
    target = float(rng.uniform(6000.0, 10000.0))
    volume = target / pilemod.expected_fragment_count(x50=x50, x_max=x_max, x_min=x_min, b=b, volume=1.0)
    return {"x50": x50, "x_max": x_max, "x_min": x_min, "b": b, "volume": volume, "density": 2650.0}


def _window(h: np.ndarray, ix: int, iy: int, k: int) -> tuple[slice, slice, slice, slice]:
    """Clipped slices of the field and of the (2k + 1)^2 cap window around cell (ix, iy)."""
    x0, x1 = max(ix - k, 0), min(ix + k + 1, h.shape[1])
    y0, y1 = max(iy - k, 0), min(iy + k + 1, h.shape[0])
    return slice(y0, y1), slice(x0, x1), slice(y0 - (iy - k), y1 - (iy - k)), slice(x0 - (ix - k), x1 - (ix - k))


def settle(table: pilemod.PileTable, *, seed: int) -> np.ndarray:
    """Centres (m, plate at z = 0) and unit quaternions (w, x, y, z) of the fragments: array [N, 7]."""
    rng = np.random.default_rng([int(seed), 7003])
    n = table.count
    radius = table.size_m / 2.0
    r0 = (table.v_real / BULK_FRACTION / (math.pi / 3.0 * math.tan(math.radians(REPOSE_DEG)))) ** (1.0 / 3.0)
    half = 1.6 * r0 + 2.0 * float(radius.max()) + 0.1
    dx = max(float(radius.min()) / 6.0, 2.0 * half / 2500.0)  # fine enough that the contact error is a fraction of r_min
    cells = int(math.ceil(2.0 * half / dx)) + 1
    field = np.zeros((cells, cells))
    d2_cache: dict[int, np.ndarray] = {}
    order = rng.permutation(n)
    drop = rng.normal(0.0, 0.25 * r0, size=(n, 2))
    placed = np.zeros((n, 7))

    def cap_of(ri: float, k: int) -> tuple[np.ndarray, np.ndarray]:
        if k not in d2_cache:
            axis = np.arange(-k, k + 1) * dx
            d2_cache[k] = axis[None, :] ** 2 + axis[:, None] ** 2
        d2 = d2_cache[k]
        inside = d2 <= ri * ri
        return np.sqrt(np.maximum(ri * ri - d2, 0.0)), inside

    def snap(c: float) -> float:
        return round((c + half) / dx) * dx - half  # positions live on the cell centres, where the field is exact

    def land(x: float, y: float, ri: float, k: int, cap: np.ndarray, inside: np.ndarray) -> float:
        ix, iy = int(round((x + half) / dx)), int(round((y + half) / dx))
        sy, sx, wy, wx = _window(field, ix, iy, k)
        if sy.stop <= sy.start or sx.stop <= sx.start:
            return math.inf
        return float(np.max(np.where(inside[wy, wx], field[sy, sx] + cap[wy, wx], 0.0)))

    for idx in order:
        ri = float(radius[idx])
        k = max(1, int(math.ceil(ri / dx)))
        cap, inside = cap_of(ri, k)
        x, y = snap(float(drop[idx, 0])), snap(float(drop[idx, 1]))
        z = land(x, y, ri, k, cap, inside)
        step = 0.7 * ri
        for _ in range(ROLL_STEPS):
            best = (z, x, y)
            for ox, oy in ((step, 0.0), (-step, 0.0), (0.0, step), (0.0, -step)):
                nx, ny = snap(x + ox), snap(y + oy)
                if abs(nx) >= half - 2 * ri or abs(ny) >= half - 2 * ri:
                    continue
                nz = land(nx, ny, ri, k, cap, inside)
                if nz < best[0] - 0.02 * ri:
                    best = (nz, nx, ny)
            if best[1] == x and best[2] == y:
                break
            z, x, y = best
        ix, iy = int(round((x + half) / dx)), int(round((y + half) / dx))
        sy, sx, wy, wx = _window(field, ix, iy, k)
        top = np.where(inside[wy, wx], z + cap[wy, wx], 0.0)
        field[sy, sx] = np.maximum(field[sy, sx], top)
        placed[idx, :3] = (x, y, z)
    quat = rng.normal(size=(n, 4))
    placed[:, 3:] = quat / np.linalg.norm(quat, axis=1, keepdims=True)
    return placed


def extent(placed: np.ndarray, table: pilemod.PileTable) -> tuple[float, float]:
    """(footprint radius, height) of the settled pile."""
    r = table.size_m / 2.0
    return float(np.max(np.hypot(placed[:, 0], placed[:, 1]) + r)), float(np.max(placed[:, 2] + r))


def render_reference(
    table: pilemod.PileTable, placements: np.ndarray, cam: dict[str, Any]
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """CPU reference render of a table (see `pilecam.render_spheres`)."""
    return render_spheres(table.size_m, table.fragment_id, int(table.params.get("seed", 0)), placements, cam)
