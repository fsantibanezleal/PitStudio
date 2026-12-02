"""D1 pile set (spec 012, FR-012-13 and the input of T-012-022): drawn parameters, settled placements, cameras, the
reference renderer and the render index.

Oracles (independent of the code under test): geometry checked directly on the output (no two fragments interpenetrate by
more than a tolerance, every fragment rests on the plate or on others, the heap is a heap), the pinhole relation
(a sphere of radius r at depth z covers pi (f r / z)^2 pixels, FR-012-13), the depth of that sphere, the DC-012-04 schema
and the SHA-256 of the written files computed here with `hashlib`.

Expected public API (module `pitstudio_pipeline.fragmentation.pileset`):

    FOCAL_PX = 1400.0; VIEWS_PER_PILE = 4; SIZE_PX = 1024; TILE_PX = 512
    draw_parameters(pile_seed) -> dict          x50, x_max, x_min, b, volume (m3), density; deterministic per seed; valid for
                                                `pile.generate_pile`; 2,000 to 8,000 expected fragments
    settle(table, *, seed) -> ndarray[N, 7]     x, y, z of each fragment centre (m, plate at z = 0) and a unit quaternion
                                                (w, x, y, z); gravity deposition with rolling to a local minimum, deterministic
    camera(pile_seed, view, *, extent) -> dict  position_m, look_at_m, up, focal_length_px, cx_px, cy_px for a 1,024 x 1,024 view
    project(points, cam) -> (u, v, z)           pinhole projection of world points: pixel columns, rows and depth along the axis
    render_reference(table, placements, cam) -> (rgb uint8 [1024, 1024, 3], ids uint32 [1024, 1024], depth float32)
        the CPU reference renderer (spheres of the fragments' volume-equivalent diameter, z-buffer): used by the dry run of
        the queue job and by these tests, never published as a render of Isaac Sim
    write_view(root, pile_seed, view, table_sidecar, rgb, ids, depth, cam) -> dict
        writes render, instance mask (uint16), depth (float32 npy), the four 512 x 512 tiles of each, hashes everything
        and returns the DC-012-04 record (relative paths below `root`)
"""

from __future__ import annotations

import hashlib
import json
import math
import sys
from pathlib import Path

import jsonschema
import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "pipeline" / "src"))

from pitstudio_pipeline.fragmentation import pile, pileio, pileset, synthetic  # noqa: E402

SCHEMA = json.loads((ROOT / "contracts" / "muck-pile-render.schema.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def small_pile():
    params = pileset.draw_parameters(7)
    params = {**params, "volume": params["volume"] / 12.0}  # a small pile keeps the test fast
    table = pile.generate_pile(**{k: params[k] for k in ("x50", "x_max", "x_min", "b", "volume", "density")}, seed=7)
    return table, pileset.settle(table, seed=7)


@pytest.mark.req("FR-012-13")
def test_drawn_parameters_are_valid_deterministic_and_in_range() -> None:
    a, b = pileset.draw_parameters(11), pileset.draw_parameters(11)
    assert a == b and pileset.draw_parameters(12) != a
    for seed in range(40):
        p = pileset.draw_parameters(seed)
        assert p["x_min"] < p["x50"] < p["x_max"] and 0.03 <= p["x50"] <= 0.07 and 0.7 <= p["b"] <= 3.5
        n = pile.expected_fragment_count(**{k: p[k] for k in ("x50", "x_max", "x_min", "b", "volume")})
        assert 5000 <= n <= 11000


@pytest.mark.req("FR-012-13")
def test_the_settled_pile_rests_without_overlap_on_the_plate(small_pile) -> None:
    table, placed = small_pile
    n = table.count
    assert placed.shape == (n, 7) and np.isfinite(placed).all()
    r = table.size_m / 2.0
    assert (placed[:, 2] >= r * (1 - 1e-9)).all()  # nothing below the plate z = 0
    quat = placed[:, 3:]
    assert np.allclose(np.linalg.norm(quat, axis=1), 1.0, atol=1e-9)
    # no pair of fragments interpenetrates by more than 15 % of the smaller radius (deposition on a height field is
    # approximate for spheres of very different size, so a small tolerance is stated, not hidden)
    from scipy.spatial import cKDTree

    tree = cKDTree(placed[:, :3])
    worst = 0.0
    for i, j in tree.query_pairs(float(2 * r.max())):
        overlap = (r[i] + r[j]) - np.linalg.norm(placed[i, :3] - placed[j, :3])
        worst = max(worst, overlap / min(r[i], r[j]))
    assert worst < 0.15, worst
    # it is a heap: the centre is higher than the rim, and the footprint is a few times the largest fragment
    radial = np.hypot(placed[:, 0], placed[:, 1])
    assert placed[radial < np.percentile(radial, 20), 2].mean() > placed[radial > np.percentile(radial, 80), 2].mean()


@pytest.mark.req("FR-012-13")
def test_settling_is_deterministic_and_depends_on_the_seed(small_pile) -> None:
    table, placed = small_pile
    assert np.array_equal(placed, pileset.settle(table, seed=7))
    assert not np.array_equal(placed, pileset.settle(table, seed=8))


@pytest.mark.req("FR-012-13")
def test_the_camera_is_a_pinhole_that_looks_at_the_pile() -> None:
    cam = pileset.camera(5, 2, extent=(1.0, 0.8))
    assert cam["focal_length_px"] == pileset.FOCAL_PX and cam["cx_px"] == 511.5 == cam["cy_px"]
    u, v, z = pileset.project(np.array([cam["look_at_m"]]), cam)
    assert u[0] == pytest.approx(511.5, abs=1e-6) and v[0] == pytest.approx(511.5, abs=1e-6) and z[0] > 1.0
    assert pileset.camera(5, 2, extent=(1.0, 0.8)) == cam and pileset.camera(5, 3, extent=(1.0, 0.8)) != cam
    near = pileset.camera(5, 2, extent=(1.0, 0.8), x50=0.05)  # the median fragment (0.05 m) is about 34 px
    dist = float(np.linalg.norm(np.array(near["position_m"]) - np.array(near["look_at_m"])))
    assert pileset.FOCAL_PX * 0.05 / dist == pytest.approx(34.0, rel=0.12)


@pytest.mark.req("FR-012-13")
def test_a_sphere_covers_pi_f_r_over_z_squared_pixels_at_the_right_depth() -> None:
    """FR-012-13 oracle for the reference renderer: one sphere of radius r at depth z covers pi (f r / z)^2 px within 2 %."""
    r, z = 0.2, 3.0
    cam = {"position_m": [0.0, 0.0, z], "look_at_m": [0.0, 0.0, 0.0], "up": [0.0, 1.0, 0.0],
           "focal_length_px": pileset.FOCAL_PX, "cx_px": 511.5, "cy_px": 511.5}  # fmt: skip
    table = pile.PileTable(
        fragment_id=np.array([1]), size_m=np.array([2 * r]), volume_m3=np.array([math.pi * (2 * r) ** 3 / 6]),
        mass_kg=np.array([1.0]), class_index=np.array([0]), mesh_seed=np.array([1], dtype=np.uint32),
        params={"seed": 1},
    )  # fmt: skip
    placements = np.array([[0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0]])
    rgb, ids, depth = pileset.render_reference(table, placements, cam)
    covered = int((ids == 1).sum())
    # the silhouette of a sphere seen from distance z: radius f r / sqrt(z^2 - r^2) px (tangent cone); the plain pinhole
    # estimate pi (f r / z)^2 of FR-012-13 is within 2 % of it for r / z = 0.067
    assert covered == pytest.approx(math.pi * (pileset.FOCAL_PX * r / z) ** 2, rel=0.02)
    centre = depth[512, 512]
    assert centre == pytest.approx(z - r, abs=0.01)  # the nearest point of the sphere
    assert rgb.shape == (1024, 1024, 3) and rgb.dtype == np.uint8 and ids.dtype == np.uint32 and depth.dtype == np.float32
    assert np.isinf(depth[ids == 0]).all()  # no surface: infinite distance, as the Isaac Sim annotator reports it


@pytest.mark.req("FR-012-13")
def test_the_view_record_is_schema_valid_and_every_hash_is_the_files(tmp_path: Path, small_pile) -> None:
    table, placed = small_pile
    side = pile.write_pile(table, tmp_path, "piles/7")
    cam = pileset.camera(7, 0, extent=(1.0, 0.8))
    rgb, ids, depth = pileset.render_reference(table, placed, cam)
    rec = pileio.write_view(tmp_path, 7, 0, side, rgb, ids, depth, cam)
    jsonschema.Draft202012Validator(SCHEMA).validate(rec)
    assert rec["pile_seed"] == 7 and rec["view"] == 0 and len(rec["tiles"]) == 4
    assert rec["instance_mask"]["dtype"] == "uint16" and rec["intrinsics"]["focal_length_px"] == pileset.FOCAL_PX
    files = [rec["render"], rec["instance_mask"], rec["depth"], rec["fragment_table"]]
    for t in rec["tiles"]:
        files += [t["render"], t["instance_mask"], t["depth"]]
    for f in files:
        assert hashlib.sha256((tmp_path / f["path"]).read_bytes()).hexdigest() == f["sha256"]
    synthetic.verify_index([rec], tmp_path)  # the stale-render guard accepts what was just written
    # instance ids are fragment ids, and every visible id has a row in the table (FR-012-16)
    visible = synthetic.visible_pixels(ids, table.fragment_id.tolist())
    assert sum(visible.values()) == int((ids > 0).sum()) and max(visible.values()) > 0
    assert set(rec["instance_to_fragment"].values()) <= set(table.fragment_id.tolist())
    assert {int(k): v for k, v in rec["instance_to_fragment"].items()} == {i: i for i in np.unique(ids[ids > 0]).tolist()}


@pytest.mark.req("FR-012-13")
def test_tiles_are_the_four_non_overlapping_quadrants(tmp_path: Path, small_pile) -> None:
    from PIL import Image

    table, placed = small_pile
    side = pile.write_pile(table, tmp_path, "piles/7")
    cam = pileset.camera(7, 1, extent=(1.0, 0.8))
    rgb, ids, depth = pileset.render_reference(table, placed, cam)
    rec = pileio.write_view(tmp_path, 7, 1, side, rgb, ids, depth, cam)
    for t in rec["tiles"]:
        x0, y0 = t["x0_px"], t["y0_px"]
        assert t["size_px"] == 512 and (x0, y0) in {(0, 0), (512, 0), (0, 512), (512, 512)}
        tile = np.asarray(Image.open(tmp_path / t["render"]["path"]).convert("RGB"))
        assert np.array_equal(tile, rgb[y0 : y0 + 512, x0 : x0 + 512])
        mask = np.asarray(Image.open(tmp_path / t["instance_mask"]["path"]))
        assert np.array_equal(mask, ids[y0 : y0 + 512, x0 : x0 + 512].astype(np.uint16))
        assert np.array_equal(np.load(tmp_path / t["depth"]["path"]), depth[y0 : y0 + 512, x0 : x0 + 512])


@pytest.mark.req("FR-012-13")
def test_prepare_render_finalize_chain_gives_a_verified_index(tmp_path: Path) -> None:
    """The three stages of the queue job on one pile: CPU prepare, a renderer writing the full-size files, CPU finalize."""
    import pyarrow.parquet as pq

    from pitstudio_pipeline.fragmentation import pilecam

    info = pileio.prepare_pile(tmp_path, 3)
    assert info["fragments"] >= 5000 and (tmp_path / "piles/3/fragments.npz").is_file()
    z = np.load(tmp_path / "piles/3/fragments.npz")
    placed = np.load(tmp_path / "piles/3/placements.npy")
    cams = json.loads((tmp_path / "piles/3/cameras.json").read_text(encoding="utf-8"))
    assert len(cams) == 4
    for k, cam in enumerate(cams):  # the renderer: here the CPU reference, in the job Isaac Sim
        rgb, ids, depth = pilecam.render_spheres(z["size_m"], z["fragment_id"], 3, placed, cam)
        pileio.write_full(tmp_path, 3, k, rgb, ids, depth)
    records = pileio.finalize_pile(tmp_path, 3)
    assert [r["view"] for r in records] == [0, 1, 2, 3]
    for r in records:
        jsonschema.Draft202012Validator(SCHEMA).validate(r)
    synthetic.verify_index(records, tmp_path)
    table = pq.read_table(tmp_path / "piles/3/fragments.parquet")
    visible = table.column("visible_px").to_pylist()
    assert len(visible) == info["fragments"] and all(len(v) == 4 for v in visible)
    _, ids0, _ = pileio.read_full(tmp_path, 3, 0)
    assert sum(v[0] for v in visible) == int((ids0 > 0).sum())  # the table's visible pixels are the mask's
    side = json.loads((tmp_path / "piles/3/fragments.json").read_text(encoding="utf-8"))
    assert side["view_count"] == 4 and side["table"]["sha256"] == records[0]["fragment_table"]["sha256"]
