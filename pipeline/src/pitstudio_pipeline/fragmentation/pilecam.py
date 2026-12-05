"""Pinhole cameras and the CPU reference renderer of the D1 piles (spec 012, FR-012-13); numpy only.

Kept free of every heavy dependency (no minephys, no pyarrow) so that the Isaac Sim environment (Python 3.12, numpy and
scipy only) imports it for its dry run: the reference renderer draws each fragment as the sphere of its volume-equivalent
diameter with a z-buffer. It is a CPU reference for the dry run of the queue job and for unit tests, never published as a
render of Isaac Sim.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np

FOCAL_PX = 1400.0
SIZE_PX = 1024
LIGHT = np.array([0.35, -0.25, 0.9])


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


def render_spheres(
    size_m: np.ndarray, fragment_id: np.ndarray, seed: int, placements: np.ndarray, cam: dict[str, Any]
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """CPU reference render: fragments as spheres of their volume-equivalent diameter, z-buffered, Lambert shaded."""
    u, v, z = project(placements[:, :3], cam)
    f = float(cam["focal_length_px"])
    radius = np.asarray(size_m) / 2.0
    count = len(radius)
    rho = f * radius / z
    zbuf = np.full((SIZE_PX, SIZE_PX), np.inf, dtype=np.float32)
    ids = np.zeros((SIZE_PX, SIZE_PX), dtype=np.uint32)
    rgb = np.zeros((SIZE_PX, SIZE_PX, 3), dtype=np.float32)
    rng = np.random.default_rng(int(seed) + 99)
    albedo = rng.uniform(0.22, 0.5, size=(count, 1)) * np.array([[1.0, 0.92, 0.82]])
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
        ids[win] = np.where(take, np.uint32(fragment_id[i]), ids[win])
        rgb[win] = np.where(take[..., None], shade[..., None] * albedo[i], rgb[win])
    sky = ids == 0
    rgb[sky] = 0.08
    rgb = rgb * 255.0 + rng.normal(0.0, 2.0, size=rgb.shape)
    return np.clip(rgb, 0, 255).astype(np.uint8), ids, zbuf


