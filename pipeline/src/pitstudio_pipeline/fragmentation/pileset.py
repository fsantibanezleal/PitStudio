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

import hashlib
import json
import math
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from pitstudio_pipeline.fragmentation import pile as pilemod

FOCAL_PX = 1400.0
VIEWS_PER_PILE = 4
SIZE_PX = 1024
TILE_PX = 512
REPOSE_DEG = 35.0
BULK_FRACTION = 0.6
ROLL_STEPS = 8
LIGHT = np.array([0.35, -0.25, 0.9])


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


def camera(pile_seed: int, view: int, *, extent: tuple[float, float], x50: float | None = None) -> dict[str, Any]:
    """Seeded pinhole look-at camera of a view: position, look-at point, up vector and intrinsics (1,024 x 1,024).

    With the pile's median size `x50` the distance puts the median fragment at about 34 px (the real photographs: p50 32 px
    in 512 px), so the frame is filled by the pile; without it the distance is 3.0 to 3.6 m.
    """
    rng = np.random.default_rng([int(pile_seed), int(view), 4242])
    azimuth = math.radians(90.0 * view + float(rng.uniform(-20.0, 20.0)))
    elevation = math.radians(float(rng.uniform(35.0, 55.0)))
    if x50 is None:
        distance = float(rng.uniform(3.0, 3.6)) + 0.5 * max(0.0, extent[0] - 1.0)
    else:
        distance = FOCAL_PX * float(x50) / 34.0 * float(rng.uniform(0.9, 1.1))
    look_at = np.array([0.0, 0.0, 0.35 * extent[1]])
    direction = np.array([math.cos(elevation) * math.cos(azimuth), math.cos(elevation) * math.sin(azimuth), math.sin(elevation)])
    position = look_at + distance * direction
    return {
        "position_m": position.tolist(),
        "look_at_m": look_at.tolist(),
        "up": [0.0, 0.0, 1.0],
        "focal_length_px": FOCAL_PX,
        "cx_px": (SIZE_PX - 1) / 2.0,
        "cy_px": (SIZE_PX - 1) / 2.0,
    }


def _basis(cam: dict[str, Any]) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    pos, target, up = (np.asarray(cam[k], dtype=np.float64) for k in ("position_m", "look_at_m", "up"))
    forward = target - pos
    forward /= np.linalg.norm(forward)
    right = np.cross(forward, up)
    right /= np.linalg.norm(right)
    return pos, forward, right, np.cross(right, forward)


def project(points: np.ndarray, cam: dict[str, Any]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Pinhole projection of world points: pixel columns u, rows v and the depth z along the optical axis."""
    pos, forward, right, true_up = _basis(cam)
    d = np.asarray(points, dtype=np.float64) - pos
    z = d @ forward
    f = float(cam["focal_length_px"])
    return cam["cx_px"] + f * (d @ right) / z, cam["cy_px"] - f * (d @ true_up) / z, z


def render_reference(
    table: pilemod.PileTable, placements: np.ndarray, cam: dict[str, Any]
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """CPU reference render: fragments as spheres of their volume-equivalent diameter, z-buffered, Lambert shaded."""
    u, v, z = project(placements[:, :3], cam)
    f = float(cam["focal_length_px"])
    radius = table.size_m / 2.0
    rho = f * radius / z
    zbuf = np.full((SIZE_PX, SIZE_PX), np.inf, dtype=np.float32)
    ids = np.zeros((SIZE_PX, SIZE_PX), dtype=np.uint32)
    rgb = np.zeros((SIZE_PX, SIZE_PX, 3), dtype=np.float32)
    rng = np.random.default_rng(int(table.params.get("seed", 0)) + 99)
    albedo = rng.uniform(0.22, 0.5, size=(table.count, 1)) * np.array([[1.0, 0.92, 0.82]])
    light = LIGHT / np.linalg.norm(LIGHT)
    for i in np.argsort(-z):
        if z[i] <= radius[i] or rho[i] < 0.5:
            continue
        x0, x1 = max(int(math.floor(u[i] - rho[i])), 0), min(int(math.ceil(u[i] + rho[i])) + 1, SIZE_PX)
        y0, y1 = max(int(math.floor(v[i] - rho[i])), 0), min(int(math.ceil(v[i] + rho[i])) + 1, SIZE_PX)
        if x1 <= x0 or y1 <= y0:
            continue
        gx, gy = np.meshgrid(np.arange(x0, x1) - u[i], np.arange(y0, y1) - v[i])
        q = (gx * gx + gy * gy) / (rho[i] * rho[i])
        inside = q <= 1.0
        s = np.sqrt(np.maximum(1.0 - q, 0.0))
        depth = (z[i] - radius[i] * s).astype(np.float32)
        win = (slice(y0, y1), slice(x0, x1))
        take = inside & (depth < zbuf[win])
        if not take.any():
            continue
        shade = 0.35 + 0.65 * np.clip(light[0] * gx / rho[i] - light[1] * gy / rho[i] + light[2] * s, 0.0, 1.0)
        zbuf[win] = np.where(take, depth, zbuf[win])
        ids[win] = np.where(take, np.uint32(table.fragment_id[i]), ids[win])
        rgb[win] = np.where(take[..., None], shade[..., None] * albedo[i], rgb[win])
    sky = ids == 0
    rgb[sky] = 0.08
    rgb = rgb * 255.0 + rng.normal(0.0, 2.0, size=rgb.shape)
    return np.clip(rgb, 0, 255).astype(np.uint8), ids, zbuf


def _entry(root: Path, rel: str) -> dict[str, str]:
    return {"path": rel, "sha256": hashlib.sha256((root / rel).read_bytes()).hexdigest()}


def _save_view_files(root: Path, base: str, rgb: np.ndarray, ids: np.ndarray, depth: np.ndarray) -> dict[str, dict[str, str]]:
    folder = root / base
    folder.mkdir(parents=True, exist_ok=True)
    if int(ids.max(initial=0)) > 65535:
        raise ValueError("instance ids above 65,535 need a uint32 mask")
    Image.fromarray(rgb).save(folder / "rgb.png")
    Image.fromarray(ids.astype(np.uint16)).save(folder / "instance.png")
    np.save(folder / "depth.npy", np.asarray(depth, dtype=np.float32))
    return {
        "render": _entry(root, f"{base}/rgb.png"),
        "instance_mask": _entry(root, f"{base}/instance.png"),
        "depth": _entry(root, f"{base}/depth.npy"),
    }


def write_view(
    root: Path, pile_seed: int, view: int, table_sidecar: dict[str, Any], rgb: np.ndarray, ids: np.ndarray, depth: np.ndarray,
    cam: dict[str, Any],
) -> dict[str, Any]:
    """Write one view and its tiles below `root`; return its DC-012-04 record."""
    root = Path(root)
    base = f"renders/{int(pile_seed)}/v{int(view):02d}"
    whole = _save_view_files(root, base, rgb, ids, depth)
    tiles = []
    for k in range(4):
        x0, y0 = TILE_PX * (k % 2), TILE_PX * (k // 2)
        part = _save_view_files(
            root, f"{base}/t{k}", rgb[y0 : y0 + TILE_PX, x0 : x0 + TILE_PX], ids[y0 : y0 + TILE_PX, x0 : x0 + TILE_PX],
            depth[y0 : y0 + TILE_PX, x0 : x0 + TILE_PX],
        )  # fmt: skip
        tiles.append({"tile": k, "x0_px": x0, "y0_px": y0, "size_px": TILE_PX, **part})
    visible = np.unique(ids[ids > 0]).tolist()
    return {
        "synthetic": True,
        "stage": "st55_sdg",
        "pile_seed": int(pile_seed),
        "view": int(view),
        "image": {"width_px": SIZE_PX, "height_px": SIZE_PX, "colour_space": "sRGB"},
        "render": whole["render"],
        "instance_mask": {**whole["instance_mask"], "dtype": "uint16"},
        "depth": {**whole["depth"], "dtype": "float32", "unit": "m"},
        "intrinsics": {
            "focal_length_px": float(cam["focal_length_px"]), "cx_px": float(cam["cx_px"]), "cy_px": float(cam["cy_px"])
        },
        "tiles": tiles,
        "instance_to_fragment": {str(i): int(i) for i in visible},
        "fragment_table": {"path": table_sidecar["table"]["path"], "sha256": table_sidecar["table"]["sha256"]},
        "licence": {"spdx": "CC-BY-4.0", "licence_class": "own"},
    }


def write_pile_views(
    root: Path, table: pilemod.PileTable, placements: np.ndarray, views: list[tuple[np.ndarray, np.ndarray, np.ndarray, dict[str, Any]]]
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Write the fragment table with its visible pixels per view, then every view; (sidecar, records)."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    root = Path(root)
    seed = int(table.params["seed"])
    visible = [
        [int(c) for c in row]
        for row in zip(*(np.bincount(ids.ravel(), minlength=table.count + 1)[1 : table.count + 1] for _, ids, _, _ in views), strict=True)
    ]
    rel = f"piles/{seed}/fragments.parquet"
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.table(pilemod.table_columns(table, visible)), path)
    sidecar = pilemod.sidecar(table, rel, hashlib.sha256(path.read_bytes()).hexdigest(), view_count=len(views))
    np.save(path.parent / "placements.npy", placements)
    (path.parent / "fragments.json").write_text(json.dumps(sidecar, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    records = [write_view(root, seed, k, sidecar, rgb, ids, depth, cam) for k, (rgb, ids, depth, cam) in enumerate(views)]
    return sidecar, records
