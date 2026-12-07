"""The ground surface of unclassified airborne lidar: PDAL's Simple Morphological Filter, gridded with a no-data rule
(FR-017-54).

The 2006 USGS tiles of the Bingham Canyon area carry no ground class, no return numbers and no CRS record, so the ground
is found here: `filters.outlier` (statistical, marks isolated points as noise, class 7), then `filters.smrf` (Pingel,
Clarke and McBride 2013, ISPRS Journal of Photogrammetry and Remote Sensing 77:21-30) which classifies the ground (class
2), then the ground points are written to a LAS file and binned here by the cell they fall in (`writers.gdal` averages
over a disc around each cell centre, not over the cell, so it is not used). The cell value is the mean of the ground
points of the cell; a cell with fewer than `min_points` ground points is no data: nothing is interpolated. PDAL runs as
a command line process of its own per-user environment (conda-forge), found by `find_pdal`; the pipeline is written
to a file and run with `pdal pipeline`, so the Python environments of the repository never import it.

Every filter parameter is an argument of the call and is returned in the report together with the pipeline, the PDAL
version, the points read, the noise points and the ground points.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import shutil
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

SMRF_KEYS = ("cell", "slope", "window", "threshold", "scalar")
OUTLIER_KEYS = ("mean_k", "multiplier")
TIMEOUT_S = 3600
Tile = Path | tuple[Path, tuple[float, float, float, float] | None]


class GroundFilterError(ValueError):
    """A call the ground filter refuses (bad parameter, no tile) or a PDAL run that failed."""


@dataclass(frozen=True)
class GroundGrid:
    z: np.ndarray  # (ny, nx) float64, mean elevation of the ground points of the cell, NaN for no data
    count: np.ndarray  # (ny, nx) int64, ground points per cell (kept below `min_points` too)
    report: dict[str, Any]


def find_pdal() -> Path:
    """The PDAL executable: `PITSTUDIO_PDAL`, else `pdal` on PATH, else the per-user environment by the data root."""
    named = os.environ.get("PITSTUDIO_PDAL")
    if named:
        p = Path(named)
        for cand in (p, p / "Library" / "bin" / "pdal.exe", p / "bin" / "pdal"):
            if cand.is_file():
                return cand
        raise GroundFilterError("PITSTUDIO_PDAL does not name a PDAL executable or environment")
    found = shutil.which("pdal")
    if found:
        return Path(found)
    data = os.environ.get("PITSTUDIO_DATA")
    if data:
        env = Path(data).parent / "_venvs" / "pdal-e2"
        for cand in (env / "Library" / "bin" / "pdal.exe", env / "bin" / "pdal"):
            if cand.is_file():
                return cand
    raise GroundFilterError(
        "PDAL is not installed: set PITSTUDIO_PDAL to its executable or environment "
        "(requirements/pdal-e2/ holds the conda-forge lock of the environment)"
    )


def _validate(params: Mapping[str, Any], transform: Sequence[float], shape: tuple[int, int]) -> None:
    smrf = params.get("smrf")
    outlier = params.get("outlier")
    if not isinstance(smrf, Mapping) or not isinstance(outlier, Mapping):
        raise GroundFilterError("params need the groups `smrf` and `outlier`")
    if set(smrf) != set(SMRF_KEYS):
        raise GroundFilterError(f"smrf parameters must be exactly {', '.join(SMRF_KEYS)}; got {sorted(smrf)}")
    if set(outlier) != set(OUTLIER_KEYS):
        raise GroundFilterError(f"outlier parameters must be exactly {', '.join(OUTLIER_KEYS)}; got {sorted(outlier)}")
    for k in ("cell", "slope", "window", "threshold"):
        if not isinstance(smrf[k], (int, float)) or isinstance(smrf[k], bool) or not smrf[k] > 0:
            raise GroundFilterError(f"smrf {k} must be a positive number")
    if not isinstance(smrf["scalar"], (int, float)) or isinstance(smrf["scalar"], bool) or smrf["scalar"] < 0:
        raise GroundFilterError("smrf scalar must not be negative")
    if not isinstance(outlier["mean_k"], int) or outlier["mean_k"] < 1 or not outlier["multiplier"] > 0:
        raise GroundFilterError("outlier mean_k must be a positive integer and multiplier positive")
    mp = params.get("min_points")
    if not isinstance(mp, int) or isinstance(mp, bool) or mp < 1:
        raise GroundFilterError("min_points must be an integer of at least 1")
    a, b, _c, d, e, _f = transform
    if not (a > 0 and b == 0 and d == 0 and e == -a):
        raise GroundFilterError("the grid must be north-up with square cells")
    if len(shape) != 2 or min(shape) < 1:
        raise GroundFilterError("the grid shape must be (ny, nx) with both positive")


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _public(pipeline: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The pipeline as recorded: file names without their folder."""
    out = copy.deepcopy(pipeline)
    for stage in out:
        if "filename" in stage:
            stage["filename"] = Path(stage["filename"]).name
    return out


def _bounds_text(b: Sequence[float]) -> str:
    return f"([{b[0]!r},{b[1]!r}],[{b[2]!r},{b[3]!r}])"


def build_pipeline(
    tiles: Sequence[tuple[Path, tuple[float, float, float, float] | None]],
    *,
    params: Mapping[str, Any],
    out_las: Path,
    crs: str,
) -> list[dict[str, Any]]:
    """The PDAL pipeline: readers (CRS set, optional clip), merge, outlier, SMRF, class counts, ground only, LAS out."""
    pipe: list[dict[str, Any]] = []
    tags: list[str] = []
    for i, (path, clip) in enumerate(tiles):
        pipe.append({"type": "readers.las", "filename": str(path), "override_srs": crs, "tag": f"read{i}"})
        tags.append(f"read{i}")
        if clip is not None:  # a clip window belongs to one tile: the crop takes only that reader as input
            pipe.append({"type": "filters.crop", "bounds": _bounds_text(clip), "inputs": [tags[-1]], "tag": f"crop{i}"})
            tags[-1] = f"crop{i}"
    if len(tiles) > 1:
        pipe.append({"type": "filters.merge", "inputs": tags, "tag": "merged"})
    pipe.append({"type": "filters.outlier", "method": "statistical", **{k: params["outlier"][k] for k in OUTLIER_KEYS}})
    pipe.append({"type": "filters.smrf", "ignore": "Classification[7:7]", **{k: params["smrf"][k] for k in SMRF_KEYS}})
    pipe.append({"type": "filters.stats", "dimensions": "Classification", "count": "Classification"})
    pipe.append({"type": "filters.range", "limits": "Classification[2:2]"})
    pipe.append(
        {
            "type": "writers.las",
            "filename": str(out_las),
            "scale_x": 0.001,
            "scale_y": 0.001,
            "scale_z": 0.001,
            "offset_x": "auto",
            "offset_y": "auto",
            "offset_z": "auto",
        }
    )
    return pipe


def _pdal_version(pdal: Path) -> str:
    done = subprocess.run([str(pdal), "--version"], capture_output=True, text=True, timeout=120, check=False)
    for line in done.stdout.splitlines():
        if line.startswith("pdal "):
            return line.strip()
    raise GroundFilterError("could not read the PDAL version")


def _class_counts(meta: Mapping[str, Any]) -> tuple[int, dict[int, int]]:
    """Points read and points per classification value, from the `filters.stats` metadata (`counts`: "value/n")."""
    for dim in meta["stages"]["filters.stats"]["statistic"]:
        if dim["name"] == "Classification":
            counts = {}
            for item in dim["counts"]:
                value, n = str(item).split("/")
                counts[int(float(value))] = int(n)
            return int(dim["count"]), counts
    raise GroundFilterError("the PDAL metadata has no classification counts")


def _las_count(path: Path) -> int:
    import laspy

    with laspy.open(path) as f:
        return int(f.header.point_count)


def _bin_ground(path: Path, transform: Sequence[float], shape: tuple[int, int]) -> tuple[np.ndarray, np.ndarray]:
    """Ground points per cell and their mean elevation (NaN where a cell holds none); the file is read in chunks."""
    import laspy

    cell, _b, x0, _d, _e, y1 = transform
    ny, nx = shape
    total = np.zeros(ny * nx, dtype=np.float64)
    count = np.zeros(ny * nx, dtype=np.int64)
    with laspy.open(path) as f:
        for chunk in f.chunk_iterator(2_000_000):
            col = np.floor((np.asarray(chunk.x) - x0) / cell).astype(np.int64)
            row = np.floor((y1 - np.asarray(chunk.y)) / cell).astype(np.int64)
            keep = (col >= 0) & (col < nx) & (row >= 0) & (row < ny)
            idx = row[keep] * nx + col[keep]
            total += np.bincount(idx, weights=np.asarray(chunk.z)[keep], minlength=ny * nx)
            count += np.bincount(idx, minlength=ny * nx)
    with np.errstate(invalid="ignore", divide="ignore"):
        mean = np.where(count > 0, total / np.maximum(count, 1), np.nan)
    return count.reshape(ny, nx), mean.reshape(ny, nx)


def ground_grid(
    tiles: Sequence[Tile],
    *,
    transform: Sequence[float],
    shape: tuple[int, int],
    params: Mapping[str, Any],
    scratch: Path,
    crs: str = "EPSG:26912",
    pdal: Path | None = None,
) -> GroundGrid:
    """Classify the ground of `tiles` with SMRF and grid it on the north-up grid (`transform`, `shape`)."""
    _validate(params, transform, shape)
    if not tiles:
        raise GroundFilterError("no tile to read")
    norm = [(Path(t), None) if isinstance(t, (str, Path)) else (Path(t[0]), t[1]) for t in tiles]
    for path, _clip in norm:
        if not path.is_file():
            raise GroundFilterError(f"tile {path.name} does not exist")
    exe = Path(pdal) if pdal is not None else find_pdal()
    scratch = Path(scratch)
    scratch.mkdir(parents=True, exist_ok=True)
    out_las = scratch / "ground.las"
    out_las.unlink(missing_ok=True)
    pipeline = build_pipeline(norm, params=params, out_las=out_las, crs=crs)
    pipe_file = scratch / "pipeline.json"
    meta_file = scratch / "pipeline-metadata.json"
    pipe_file.write_text(json.dumps(pipeline, indent=1), encoding="utf-8")
    done = subprocess.run(
        [str(exe), "pipeline", str(pipe_file), "--metadata", str(meta_file)],
        capture_output=True,
        text=True,
        timeout=TIMEOUT_S,
        check=False,
        cwd=scratch,
    )
    if done.returncode != 0 or not out_las.is_file():
        tail = (done.stderr or done.stdout)[-600:].replace(str(scratch), "<scratch>")
        raise GroundFilterError(f"PDAL failed with exit code {done.returncode}: {tail}")
    meta = json.loads(meta_file.read_text(encoding="utf-8"))
    total, classes = _class_counts(meta)

    count, mean = _bin_ground(out_las, transform, shape)
    z = np.where(count >= int(params["min_points"]), mean, np.nan)
    if int(classes.get(2, 0)) != _las_count(out_las):
        raise GroundFilterError("the ground file does not hold the ground points PDAL counted")
    report = {
        "method": (
            "PDAL filters.outlier (statistical) then filters.smrf (Pingel, Clarke and McBride 2013), "
            "mean of the ground points per cell"
        ),
        "pdal_version": _pdal_version(exe),
        "pipeline": _public(pipeline),
        "params": copy.deepcopy(dict(params)),
        "crs_assumed": crs,
        "points_read": total,
        "points_noise": classes.get(7, 0),
        "points_ground": classes.get(2, 0),
        "points_ground_in_grid": int(count.sum()),
        "cells_with_data": int(np.isfinite(z).sum()),
        "cells_total": int(z.size),
        "tiles": [{"name": p.name, "bytes": p.stat().st_size, "sha256": _sha256(p)} for p, _ in norm],
    }
    return GroundGrid(z=z, count=count, report=report)
