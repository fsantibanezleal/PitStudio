"""Volume-exact procedural convex rock meshes (spec 012, FR-012-12).

A rock is the convex hull of a seeded cloud of points on a randomly proportioned ellipsoid with a radial jitter,
scaled uniformly so that its enclosed volume (divergence theorem over the outward-oriented triangles) equals the volume
pi x^3 / 6 of the sphere of diameter x. The mesh is centred on the mean of its vertices.
"""

from __future__ import annotations

import math

import numpy as np
from scipy.spatial import ConvexHull

POINTS = 40
JITTER = 0.12
SEED_MAX = 2**32 - 1


def mesh_volume(vertices: np.ndarray, faces: np.ndarray) -> float:
    """Signed volume (1/6) sum of v0 . (v1 x v2) over the triangles; positive for outward-oriented faces."""
    v = np.asarray(vertices, dtype=np.float64)
    f = np.asarray(faces)
    if v.ndim != 2 or v.shape[1] != 3 or f.ndim != 2 or f.shape[1] != 3:
        raise ValueError("vertices must be [n, 3] and faces [m, 3]")
    if f.size and (f.min() < 0 or f.max() >= len(v)):
        raise ValueError("faces index a vertex that does not exist")
    a, b, c = v[f[:, 0]], v[f[:, 1]], v[f[:, 2]]
    return float(np.einsum("ij,ij->i", a, np.cross(b, c)).sum() / 6.0)


def rock_mesh(size_m: float, seed: int) -> tuple[np.ndarray, np.ndarray]:
    """A seeded convex rock of volume pi size_m^3 / 6: (vertices float64 [n, 3], outward faces int64 [m, 3])."""
    if isinstance(size_m, bool) or not isinstance(size_m, int | float | np.integer | np.floating):
        raise ValueError(f"size_m must be a number, got {size_m!r}")
    if not math.isfinite(size_m) or size_m <= 0:
        raise ValueError(f"size_m must be finite and positive, got {size_m!r}")
    if isinstance(seed, bool) or not isinstance(seed, int | np.integer) or not 0 <= int(seed) <= SEED_MAX:
        raise ValueError(f"seed must be an integer in 0 ... {SEED_MAX}, got {seed!r}")
    rng = np.random.default_rng(int(seed))
    directions = rng.normal(size=(POINTS, 3))
    directions /= np.linalg.norm(directions, axis=1, keepdims=True)
    axes = rng.uniform(0.7, 1.3, 3)
    axes /= np.cbrt(np.prod(axes))
    cloud = directions * (1.0 + JITTER * rng.uniform(-1.0, 1.0, POINTS))[:, None] * axes
    hull = ConvexHull(cloud)
    used = np.unique(hull.simplices)
    remap = np.full(len(cloud), -1, dtype=np.int64)
    remap[used] = np.arange(used.size)
    vertices = cloud[used]
    faces = remap[hull.simplices].astype(np.int64)
    centre = vertices.mean(axis=0)
    vertices = vertices - centre
    a, b, c = (vertices[faces[:, k]] for k in range(3))
    outward = np.einsum("ij,ij->i", np.cross(b - a, c - a), (a + b + c) / 3.0) > 0
    faces[~outward] = faces[~outward][:, ::-1]
    scale = np.cbrt((math.pi * float(size_m) ** 3 / 6.0) / mesh_volume(vertices, faces))
    return vertices * scale, faces
