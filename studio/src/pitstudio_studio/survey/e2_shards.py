# ruff: noqa: E501
"""E2 shards: the dz field with its change footprint and a sample of the earlier ground points (FR-017-57, FR-016-41, FR-016-42).

Inputs are the north-up grids of the pair (the earlier surface already moved by the vertical offset of the run, the later surface), the six
numbers of their affine grid, the A1 pit outline in UTM metres, the survey uncertainty and the ground points of the earlier survey.

The field is dz = later minus earlier over the cells with a value in both surfaces (NaN elsewhere), with a second channel that is 1 inside the
change footprint: the cells whose |dz| exceeds the survey uncertainty and that are connected (8 neighbours) to a changed cell inside the pit
outline. It is cropped to the footprint with one cell of margin, rows ascending in y from the south edge (FR-016-42), in the site frame of the
scene (UTM metres minus the site origin; z of `bbox_m` minus `z0_m`). The cut and fill of the footprint, and beside them those of the A1 outline
over the same cells (a sensitivity row), are summed here with exactly rounded sums, so the field summed over the footprint reproduces them.

The point shard is a seeded sample without replacement of the ground points, kept in file order, with x, y, z in the site frame (z of the earlier
survey plus the offset of the run, minus `z0_m`); its size and seed are returned for the run to state.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np

from pitstudio.export.replay_shards import (
    build_field_replay,
    build_item_replay,
    check_replay,
    check_shard,
    write_field_manifest,
    write_replay,
)
from pitstudio.survey.difference import Surface, _inside_grid, difference

MAX_ITEMS = 1_666_666


def change_footprint(dz: np.ndarray, pit: np.ndarray, threshold_m: float) -> np.ndarray:
    """Cells with |dz| above the threshold that are connected (8 neighbours) to such a cell inside `pit`; NaN is never in it."""
    from scipy import ndimage

    with np.errstate(invalid="ignore"):
        changed = np.isfinite(dz) & (np.abs(dz) > threshold_m)
    labels, n = ndimage.label(changed, structure=np.ones((3, 3), dtype=int))
    if n == 0:
        return np.zeros(dz.shape, dtype=bool)
    touching = np.unique(labels[changed & pit])
    touching = touching[touching > 0]
    return np.isin(labels, touching)


def _exact(d: np.ndarray, area: float) -> tuple[float, float, float]:
    fill = area * math.fsum(np.maximum(d, 0.0).tolist())
    cut = area * math.fsum(np.maximum(-d, 0.0).tolist())
    return cut, fill, fill - cut


def write_e2_shards(
    out_dir: Path,
    *,
    before: np.ndarray,
    after: np.ndarray,
    transform: Sequence[float],
    pit_polygon: np.ndarray,
    sigma_m: float,
    site_origin_m: Sequence[float],
    z0_m: float,
    las_path: Path,
    sample_n: int,
    seed: int,
    offset_m: float,
    solver: Mapping[str, str],
) -> dict[str, Any]:
    """Writes `shards/e2-dz-000.*`, `shards/e2-ground-2006-000.*` and `replay-manifest.json`; returns what the run states."""
    if not (math.isfinite(sigma_m) and sigma_m > 0):
        raise ValueError("the survey uncertainty sigma must be a finite number above 0")
    if not (isinstance(sample_n, int) and 0 < sample_n <= MAX_ITEMS):
        raise ValueError(f"the sample must be 1 to {MAX_ITEMS} points")
    before, after = np.asarray(before, dtype=np.float64), np.asarray(after, dtype=np.float64)
    if before.shape != after.shape or before.ndim != 2:
        raise ValueError(f"the grids differ in shape: {before.shape} against {after.shape}")
    a, b, c, d, e, f = (float(v) for v in transform)
    if b != 0 or d != 0 or a != -e or a <= 0:
        raise ValueError("the grid must be north-up with square cells")
    out_dir = Path(out_dir)
    cell = a
    ox, oy = float(site_origin_m[0]), float(site_origin_m[1])
    ny, nx = before.shape
    x0, y0 = c, f + e * ny  # lower-left corner: rows of the arrays below ascend in y
    bs, as_ = before[::-1], after[::-1]
    common = np.isfinite(bs) & np.isfinite(as_)
    dz = np.where(common, as_ - bs, np.nan)
    pit = _inside_grid(np.asarray(pit_polygon, dtype=np.float64), x0, y0, cell, nx, ny)
    fp = change_footprint(dz, pit, sigma_m)
    if not fp.any():
        raise ValueError("no cell is in the change footprint: nothing changed beyond the survey uncertainty at the pit")
    area = cell * cell
    cut, fill, net = _exact(dz[fp], area)
    outline = difference(
        Surface(z=bs, origin_xy=(x0, y0), cell_size_m=cell),
        Surface(z=as_, origin_xy=(x0, y0), cell_size_m=cell),
        polygon=pit_polygon,
    )
    rows, cols = np.nonzero(fp)
    r0, r1 = max(int(rows.min()) - 1, 0), min(int(rows.max()) + 2, ny)
    c0, c1 = max(int(cols.min()) - 1, 0), min(int(cols.max()) + 2, nx)
    block = np.stack([dz[r0:r1, c0:c1], fp[r0:r1, c0:c1].astype(np.float64)], axis=-1)[None].astype("<f4")
    crop_after = as_[r0:r1, c0:c1]
    zc = crop_after[np.isfinite(crop_after)]
    bbox = {
        "min": [x0 + c0 * cell - ox, y0 + r0 * cell - oy, float(zc.min()) - z0_m],
        "max": [x0 + c1 * cell - ox, y0 + r1 * cell - oy, float(zc.max()) - z0_m],
    }
    field = build_field_replay("field", block, [("dz", "m"), ("footprint", "1")], fps=1.0, bbox_m=bbox)
    for header, payload in field.shards:
        check_shard(header, payload)
    write_replay(field, out_dir, stem="e2-dz")
    write_field_manifest(
        out_dir,
        [f"shards/e2-dz-{n:03d}.json" for n in range(len(field.shards))],
        solver={"name": "pitstudio-survey", "version": "1.0"},
        seed=0,
        name="replay-manifest-dz.json",
    )

    import laspy

    las = laspy.read(str(las_path))
    total = len(las.x)
    rng = np.random.default_rng(seed)
    idx = np.sort(rng.choice(total, size=min(sample_n, total), replace=False))
    pts = np.stack(
        [np.asarray(las.x)[idx] - ox, np.asarray(las.y)[idx] - oy, np.asarray(las.z)[idx] + float(offset_m) - z0_m],
        axis=1,
    )
    points = build_item_replay(
        "point", pts[None], [("x", "m"), ("y", "m"), ("z", "m")], fps=1.0, seed=int(seed), solver=dict(solver)
    )
    check_replay(points.manifest, points.shards)
    write_replay(points, out_dir, stem="e2-ground-2006")
    return {
        "footprint": {
            "cells": int(fp.sum()),
            "area_m2": float(fp.sum()) * area,
            "v_cut_m3": cut,
            "v_fill_m3": fill,
            "v_net_m3": net,
            "threshold_m": float(sigma_m),
            "rule": "cells of both surfaces with |dz| above the survey uncertainty, connected (8 neighbours) to a changed cell inside the A1 pit outline",
            "tile": {"rows": r1 - r0, "cols": c1 - c0, "bbox_m": bbox},
        },
        "outline": {
            "v_cut_m3": outline.v_cut,
            "v_fill_m3": outline.v_fill,
            "v_net_m3": outline.v_net,
            "cells": int(outline.n_valid),
            "note": "the A1 outline over the same pair, the sensitivity row of the area of interest",
        },
        "points": {
            "n": len(idx),
            "of_total": int(total),
            "seed": int(seed),
            "without_replacement": True,
            "ordered": "file order of the ground points",
            "offset_m": float(offset_m),
        },
    }
