"""Frame-state enrichment for the VLM questions (spec 015, FR-015-57 to FR-015-59): fields the rendered frames can give back.

The verified B2 dataset is never rewritten. This module recomputes, from what the render recorded, the inputs of the
ground truth that the frame states of spec 009 left empty, and writes them to a new folder next to the dataset:

- the dust field (question type 4): the renderer applied a uniform fog of `fog_density_per_km` (recorded per frame in
  `frame.json`, `measured.render_settings`), so the field is a uniform extinction `fog / 1000` per metre in a box that
  holds the whole site; it is the field the pixels were rendered with, not the AP-42 plume the scenario table drew;
- the terrain grid (type 6): the `.npz` the truth reads (`x0_m`, `y0_m`, `spacing_m`, `z_m[iy, ix]`, south-up) from the
  carved design surface the objects were placed on (the DEM carved by the pit design);
- the depth convention: the rendered depth is the distance to the image plane (`index.jsonl`, `depth.quantity`), the truth
  wants the distance along the ray, so `plane_to_range` converts it before the optical depth is integrated.

Not rebuilt, and so not asked (with the reason in `NOT_ASKED`): type 2, because the scene has one design with a windrow on
every road edge and no frame has the berm off, so the answer "no" cannot occur; type 5, because the truck asset carries
no cab position or visibility geometry from which a blind-zone polygon could follow.
"""
# ruff: noqa: E501

from __future__ import annotations

import json
import math
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import numpy as np

from pitstudio.reason import queries, truth
from pitstudio_pipeline.download.hashing import sha256_file

DUST_SPACING_M = 4000.0
DUST_ORIGIN_M = (-4000.0, -4000.0, -1000.0)
DUST_SHAPE = (2, 2, 2)
GROUND_TOLERANCE_M = 1.0  # one DEM cell
AGREEMENT_THRESHOLD = 0.90  # share of background pixels within the tolerance, per frame
SAMPLE_PASS_SHARE = 0.90  # share of the sampled frames that must reach it (set after the first run, see the report)
PIXEL_STRIDE = 16
NOT_ASKED = {
    2: "the scene has one design with a windrow on every road edge: no frame has the berm off, so the answer 'no' cannot occur",
    5: "the truck asset carries no cab position or visibility geometry, so no blind-zone polygon follows from the recorded parameters",
}


class EnrichError(ValueError):
    """A recorded parameter is missing or not usable; nothing is guessed."""


def dust_arrays(fog_per_km: float) -> dict[str, np.ndarray]:
    """The uniform dust field of a frame: extinction `fog_per_km / 1000` per metre in the site box."""
    if (
        isinstance(fog_per_km, bool)
        or not isinstance(fog_per_km, int | float)
        or not math.isfinite(fog_per_km)
        or fog_per_km < 0
    ):
        raise EnrichError(f"fog density must be a finite non-negative number, got {fog_per_km!r}")
    return {
        "origin_m": np.asarray(DUST_ORIGIN_M, dtype=float),
        "spacing_m": np.asarray(DUST_SPACING_M, dtype=float),
        "sigma_per_m": np.full(DUST_SHAPE, fog_per_km / 1000.0, dtype=float),
    }


def terrain_arrays(
    elevation: np.ndarray, *, x_min_m: float, y_max_m: float, cell_size_m: float
) -> dict[str, np.ndarray]:
    """The truth's terrain grid from a north-up elevation raster (row 0 at `y_max_m`): rows flipped to south-up."""
    z = np.asarray(elevation, dtype=float)
    if z.ndim != 2 or min(z.shape) < 2 or not np.isfinite(z).all():
        raise EnrichError("the elevation grid must be a finite 2-D array of at least 2 x 2 cells")
    rows = z.shape[0]
    return {
        "x0_m": np.asarray(float(x_min_m)),
        "y0_m": np.asarray(float(y_max_m) - (rows - 1) * float(cell_size_m)),
        "spacing_m": np.asarray(float(cell_size_m)),
        "z_m": z[::-1].copy(),
    }


def plane_to_range(depth_plane: np.ndarray, intrinsics: Mapping[str, float]) -> np.ndarray:
    """Distance along each pixel's ray from the distance to the image plane: z sqrt(1 + ((u-cx)/fx)^2 + ((v-cy)/fy)^2)."""
    z = np.asarray(depth_plane, dtype=float)
    rows, cols = z.shape
    a = ((np.arange(cols) + 0.5)[None, :] - intrinsics["cx_px"]) / intrinsics["fx_px"]
    b = ((np.arange(rows) + 0.5)[:, None] - intrinsics["cy_px"]) / intrinsics["fy_px"]
    return z * np.sqrt(1.0 + a * a + b * b)


def enrich_frame_state(
    frame: Mapping[str, Any], *, fog_per_km: float, terrain_ref: Mapping[str, str], root: Path, dust_relpath: str
) -> dict[str, Any]:
    """A copy of the frame state with the dust field written under `root` at `dust_relpath` and the terrain grid referenced."""
    arrays = dust_arrays(fog_per_km)
    target = Path(root) / dust_relpath
    target.parent.mkdir(parents=True, exist_ok=True)
    np.savez(target, **arrays)
    out = json.loads(json.dumps(frame))
    out["dust_field"] = {"path": dust_relpath, "sha256": sha256_file(target)}
    out["terrain"] = {"path": terrain_ref["path"], "sha256": terrain_ref["sha256"]}
    return out


def terrain_agreement(
    frame: Mapping[str, Any],
    depth_plane: np.ndarray,
    background: np.ndarray,
    terrain: Callable[[float, float], float],
    *,
    stride: int = PIXEL_STRIDE,
) -> float:
    """Share of background pixels whose back-projected height is within `GROUND_TOLERANCE_M` of the terrain grid.

    Pixels with a non-finite or non-positive depth, or outside the grid, are not counted. The camera is OpenGL/USD:
    it looks along -Z, +Y up, +X right; the point of pixel (u, v) at plane distance z is
    `t + R [(u - cx) z / fx, -(v - cy) z / fy, -z]`."""
    k = frame["camera"]["intrinsics"]
    rot = truth.quat_to_matrix(frame["camera"]["pose"]["rotation_xyzw"])
    origin = np.asarray(frame["camera"]["pose"]["translation_m"], dtype=float)
    hit = total = 0
    for v in range(0, depth_plane.shape[0], stride):
        for u in range(0, depth_plane.shape[1], stride):
            z = float(depth_plane[v, u])
            if not (math.isfinite(z) and z > 0) or not bool(background[v, u]):
                continue
            ray = np.array([(u + 0.5 - k["cx_px"]) * z / k["fx_px"], -(v + 0.5 - k["cy_px"]) * z / k["fy_px"], -z])
            p = origin + rot @ ray
            try:
                ground = terrain(float(p[0]), float(p[1]))
            except queries.TruthInputError:
                continue
            total += 1
            hit += abs(float(p[2]) - ground) <= GROUND_TOLERANCE_M
    if total == 0:
        raise EnrichError("no background pixel with a finite depth inside the terrain grid")
    return hit / total


class EnrichedTruth(queries.SceneTruth):
    """The truth of the enriched frame states: the depth is converted to a ray distance, types 2 and 5 are not asked."""

    def _grid_terrain(self, frame: Mapping[str, Any]) -> Callable[[float, float], float] | None:
        """The terrain of the frame, read and verified once per path and digest (FR-015-61)."""
        ref = frame["terrain"]
        key = (ref["path"], ref["sha256"])
        cache = self.__dict__.setdefault("_terrain_cache", {})
        if key not in cache:
            cache[key] = super()._grid_terrain(frame)
        return cache[key]

    def _type4(self, frame: Mapping[str, Any]) -> str | None:
        depth = np.load(queries._to_buffer(queries._read_verified(self.root, frame["depth"])), allow_pickle=False)
        ranges = plane_to_range(depth, frame["camera"]["intrinsics"])
        if frame["dust_field"] is None:
            return truth.truth_type4(frame, depth_m=ranges, dust=None)
        blob = np.load(queries._to_buffer(queries._read_verified(self.root, frame["dust_field"])), allow_pickle=False)
        dust = {"origin_m": blob["origin_m"], "spacing_m": float(blob["spacing_m"]), "sigma_per_m": blob["sigma_per_m"]}
        return truth.truth_type4(frame, depth_m=ranges, dust=dust)

    def __call__(self, frame: Mapping[str, Any], qtype: int) -> str | None:
        if qtype in NOT_ASKED:
            return None
        return super().__call__(frame, qtype)
