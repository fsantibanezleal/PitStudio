"""T-012-021 - FR-012-12: volume-exact convex rock meshes.

Oracles (independent of the code under test): the sphere volume pi x^3 / 6; the divergence-theorem volume of a unit
cube (1) and of a regular tetrahedron of edge a (a^3 / (6 sqrt 2)) computed by hand in this file; convexity checked
with scipy's hull equations; closed manifold checked by counting edge incidences.

Expected public API (module `pitstudio_pipeline.fragmentation.mesh`):

    mesh_volume(vertices, faces) -> float          divergence-theorem volume of a closed, outward-oriented triangle mesh
    rock_mesh(size_m, seed) -> (vertices float64 [n, 3], faces int [m, 3])
        a seeded procedural convex rock centred on the origin, outward-oriented, enclosed volume pi size^3 / 6
        (rtol 1e-3 after float32 vertex storage)
"""

from __future__ import annotations

import math
import sys
from collections import Counter
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "pipeline" / "src"))

from pitstudio_pipeline.fragmentation import mesh  # noqa: E402

CUBE_V = np.array([[x, y, z] for x in (0, 1) for y in (0, 1) for z in (0, 1)], dtype=float)
# triangles of the unit cube (vertex index = 4 x + 2 y + z), listed clockwise seen from outside and flipped below
CUBE_F = np.array(
    [[0, 2, 1], [1, 2, 3], [4, 5, 6], [5, 7, 6], [0, 1, 4], [1, 5, 4], [2, 6, 3], [3, 6, 7], [0, 4, 2], [2, 4, 6], [1, 3, 5], [3, 7, 5]]
)
A = 2.0
TET_V = np.array([[A, A, A], [A, -A, -A], [-A, A, -A], [-A, -A, A]], dtype=float) / 2.0  # a regular tetrahedron
TET_EDGE = float(np.linalg.norm(TET_V[0] - TET_V[1]))
TET_F = np.array([[0, 2, 1], [0, 1, 3], [0, 3, 2], [1, 2, 3]])
CUBE_F = CUBE_F[:, ::-1].copy()  # hand-checked: the signed volume of the listed order is -1, flipped it is +1
TET_F = TET_F[:, ::-1].copy()  # hand-checked: -8 sqrt 2 / 3 as listed, + after the flip


@pytest.mark.req("FR-012-12")
def test_divergence_theorem_volume_of_the_unit_cube_and_the_regular_tetrahedron() -> None:
    assert mesh.mesh_volume(CUBE_V, CUBE_F) == pytest.approx(1.0, rel=1e-12)
    assert mesh.mesh_volume(TET_V, TET_F) == pytest.approx(TET_EDGE**3 / (6.0 * math.sqrt(2.0)), rel=1e-12)


@pytest.mark.req("FR-012-12")
def test_a_translation_does_not_change_the_volume() -> None:
    assert mesh.mesh_volume(CUBE_V + np.array([5.0, -3.0, 2.0]), CUBE_F) == pytest.approx(1.0, rel=1e-12)


@pytest.mark.req("FR-012-12")
@pytest.mark.parametrize("size", [0.005, 0.03, 0.1, 0.25, 0.8, 2.5])
@pytest.mark.parametrize("seed", [0, 1, 99, 4294967295])
def test_rock_volume_is_the_equivalent_sphere_volume(size: float, seed: int) -> None:
    v, f = mesh.rock_mesh(size, seed)
    target = math.pi * size**3 / 6.0
    assert mesh.mesh_volume(v, f) == pytest.approx(target, rel=1e-9)
    v32 = v.astype(np.float32).astype(np.float64)  # the render mesh is stored in float32
    assert mesh.mesh_volume(v32, f) == pytest.approx(target, rel=1e-3)


@pytest.mark.req("FR-012-12")
def test_rock_mesh_is_seeded_closed_convex_and_not_a_sphere() -> None:
    from scipy.spatial import ConvexHull

    v, f = mesh.rock_mesh(0.2, 17)
    v2, f2 = mesh.rock_mesh(0.2, 17)
    v3, _ = mesh.rock_mesh(0.2, 18)
    assert np.array_equal(v, v2) and np.array_equal(f, f2)  # same seed, same rock
    assert v.shape != v3.shape or not np.allclose(v, v3)  # another seed, another rock
    edges = Counter(tuple(sorted(e)) for tri in f for e in ((tri[0], tri[1]), (tri[1], tri[2]), (tri[2], tri[0])))
    assert set(edges.values()) == {2}  # a closed manifold: every edge borders two faces
    hull = ConvexHull(v)
    assert hull.volume == pytest.approx(mesh.mesh_volume(v, f), rel=1e-9)  # the mesh is its own convex hull
    assert len(set(map(tuple, v.round(12)))) == len(v)
    radii = np.linalg.norm(v - v.mean(axis=0), axis=1)
    assert radii.max() / radii.min() > 1.05  # a rock, not a sphere
    assert f.shape[1] == 3 and f.min() == 0 and f.max() == len(v) - 1


@pytest.mark.req("FR-012-12")
def test_mesh_inputs_are_checked() -> None:
    for bad in (0.0, -1.0, float("nan"), float("inf")):
        with pytest.raises(ValueError, match="size_m"):
            mesh.rock_mesh(bad, 1)
    with pytest.raises(ValueError, match="seed"):
        mesh.rock_mesh(0.1, -1)
    with pytest.raises(ValueError, match="faces"):
        mesh.mesh_volume(CUBE_V, np.array([[0, 1, 99]]))
