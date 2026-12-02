"""Files of the D1 pile set: the three stages of the render job and the DC-012-04 records (spec 012, FR-012-13).

Layout below a dataset root (every path relative, no machine path):

    piles/<seed>/fragments.npz, placements.npy, cameras.json, params.json     written by `prepare_pile` (CPU)
    renders/<seed>/vNN/rgb.png, instance.png (uint16 fragment ids), depth.npy  written by the renderer (Isaac Sim, or the
                                                                               CPU reference in the dry run)
    renders/<seed>/vNN/tK/{rgb.png, instance.png, depth.npy}                   the four 512 x 512 tiles, `finalize_pile`
    piles/<seed>/fragments.parquet, fragments.json, records.json               the exact fragment table with its visible
                                                                               pixels per view, its DC-012-01 sidecar and
                                                                               the DC-012-04 records, `finalize_pile`
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from pitstudio_pipeline.fragmentation import pile as pilemod
from pitstudio_pipeline.fragmentation.pilecam import SIZE_PX, camera
from pitstudio_pipeline.fragmentation.pileset import VIEWS_PER_PILE, draw_parameters, extent, settle

TILE_PX = 512


def _entry(root: Path, rel: str) -> dict[str, str]:
    return {"path": rel, "sha256": hashlib.sha256((root / rel).read_bytes()).hexdigest()}


def view_base(pile_seed: int, view: int) -> str:
    return f"renders/{int(pile_seed)}/v{int(view):02d}"


def pile_dir(root: Path, pile_seed: int) -> Path:
    return Path(root) / "piles" / str(int(pile_seed))


def write_full(root: Path, pile_seed: int, view: int, rgb: np.ndarray, ids: np.ndarray, depth: np.ndarray) -> None:
    """The three full-size files of a view: `rgb.png`, `instance.png` (uint16 fragment ids) and `depth.npy` (float32 m)."""
    folder = Path(root) / view_base(pile_seed, view)
    folder.mkdir(parents=True, exist_ok=True)
    if int(ids.max(initial=0)) > 65535:
        raise ValueError("instance ids above 65,535 need a uint32 mask")
    Image.fromarray(rgb).save(folder / "rgb.png")
    Image.fromarray(ids.astype(np.uint16)).save(folder / "instance.png")
    np.save(folder / "depth.npy", np.asarray(depth, dtype=np.float32))


def read_full(root: Path, pile_seed: int, view: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    folder = Path(root) / view_base(pile_seed, view)
    rgb = np.asarray(Image.open(folder / "rgb.png").convert("RGB"))
    ids = np.asarray(Image.open(folder / "instance.png")).astype(np.uint32)
    return rgb, ids, np.load(folder / "depth.npy")


def record_from_disk(root: Path, pile_seed: int, view: int, table_sidecar: dict[str, Any], cam: dict[str, Any]) -> dict[str, Any]:
    """Cut the four 512 x 512 tiles of a written view, hash every file and return its DC-012-04 record."""
    root = Path(root)
    base = view_base(pile_seed, view)
    rgb, ids, depth = read_full(root, pile_seed, view)
    tiles = []
    for k in range(4):
        x0, y0 = TILE_PX * (k % 2), TILE_PX * (k // 2)
        sl = (slice(y0, y0 + TILE_PX), slice(x0, x0 + TILE_PX))
        folder = root / base / f"t{k}"
        folder.mkdir(parents=True, exist_ok=True)
        Image.fromarray(rgb[sl]).save(folder / "rgb.png")
        Image.fromarray(ids[sl].astype(np.uint16)).save(folder / "instance.png")
        np.save(folder / "depth.npy", depth[sl])
        tiles.append(
            {
                "tile": k,
                "x0_px": x0,
                "y0_px": y0,
                "size_px": TILE_PX,
                "render": _entry(root, f"{base}/t{k}/rgb.png"),
                "instance_mask": _entry(root, f"{base}/t{k}/instance.png"),
                "depth": _entry(root, f"{base}/t{k}/depth.npy"),
            }
        )
    visible = np.unique(ids[ids > 0]).tolist()
    return {
        "synthetic": True,
        "stage": "st55_sdg",
        "pile_seed": int(pile_seed),
        "view": int(view),
        "image": {"width_px": SIZE_PX, "height_px": SIZE_PX, "colour_space": "sRGB"},
        "render": _entry(root, f"{base}/rgb.png"),
        "instance_mask": {**_entry(root, f"{base}/instance.png"), "dtype": "uint16"},
        "depth": {**_entry(root, f"{base}/depth.npy"), "dtype": "float32", "unit": "m"},
        "intrinsics": {
            "focal_length_px": float(cam["focal_length_px"]),
            "cx_px": float(cam["cx_px"]),
            "cy_px": float(cam["cy_px"]),
        },
        "tiles": tiles,
        "instance_to_fragment": {str(i): int(i) for i in visible},
        "fragment_table": {"path": table_sidecar["table"]["path"], "sha256": table_sidecar["table"]["sha256"]},
        "licence": {"spdx": "CC-BY-4.0", "licence_class": "own"},
    }


def write_view(
    root: Path,
    pile_seed: int,
    view: int,
    table_sidecar: dict[str, Any],
    rgb: np.ndarray,
    ids: np.ndarray,
    depth: np.ndarray,
    cam: dict[str, Any],
) -> dict[str, Any]:
    """Write one view with its tiles below `root` and return its DC-012-04 record."""
    write_full(root, pile_seed, view, rgb, ids, depth)
    return record_from_disk(root, pile_seed, view, table_sidecar, cam)


def table_for(pile_seed: int) -> pilemod.PileTable:
    """The fragment table of a pile seed (deterministic: the same seed always gives the same table)."""
    p = draw_parameters(pile_seed)
    return pilemod.generate_pile(**{k: p[k] for k in ("x50", "x_max", "x_min", "b", "volume", "density")}, seed=int(pile_seed))


def prepare_pile(root: Path, pile_seed: int) -> dict[str, Any]:
    """CPU stage: generate, settle and write what the renderer needs (`fragments.npz`, `placements.npy`, `cameras.json`)."""
    table = table_for(pile_seed)
    placements = settle(table, seed=int(pile_seed))
    ext = extent(placements, table)
    cams = [camera(int(pile_seed), k, extent=ext, x50=table.params["x50"]) for k in range(VIEWS_PER_PILE)]
    folder = pile_dir(root, pile_seed)
    folder.mkdir(parents=True, exist_ok=True)
    np.savez(folder / "fragments.npz", fragment_id=table.fragment_id, size_m=table.size_m, mesh_seed=table.mesh_seed)
    np.save(folder / "placements.npy", placements)
    (folder / "cameras.json").write_text(json.dumps(cams, indent=1) + "\n", encoding="utf-8")
    params = {**table.params, "extent_m": list(ext)}
    (folder / "params.json").write_text(json.dumps(params, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return {"pile_seed": int(pile_seed), "fragments": table.count, "extent_m": list(ext)}


def finalize_pile(root: Path, pile_seed: int) -> list[dict[str, Any]]:
    """CPU stage after the render: visible pixels per view into the fragment table, tiles, hashes and the records."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    root = Path(root)
    table = table_for(pile_seed)
    cams = json.loads((pile_dir(root, pile_seed) / "cameras.json").read_text(encoding="utf-8"))
    counts = []
    for k in range(len(cams)):
        _, ids, _ = read_full(root, pile_seed, k)
        counts.append(np.bincount(ids.ravel(), minlength=table.count + 1)[1 : table.count + 1])
    visible = [[int(c) for c in row] for row in zip(*counts, strict=True)]
    rel = f"piles/{int(pile_seed)}/fragments.parquet"
    path = root / rel
    pq.write_table(pa.table(pilemod.table_columns(table, visible)), path)
    sidecar = pilemod.sidecar(table, rel, hashlib.sha256(path.read_bytes()).hexdigest(), view_count=len(cams))
    (path.parent / "fragments.json").write_text(json.dumps(sidecar, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    records = [record_from_disk(root, pile_seed, k, sidecar, cam) for k, cam in enumerate(cams)]
    (path.parent / "records.json").write_text(json.dumps(records, indent=1) + "\n", encoding="utf-8")
    return records
