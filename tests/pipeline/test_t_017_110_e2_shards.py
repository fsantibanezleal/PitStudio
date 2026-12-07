"""T-017-110: the E2 dz field, the change footprint volume and the sample of the earlier ground points as shards.

Requirements: FR-017-57, FR-016-41, FR-016-42.

Oracles (none of them is the code under test): a synthetic pair on a 4 m grid with hand-built changes: a 3 x 6 cell cut of 20 m inside
the pit outline, a 3 x 2 cell cut of 10 m outside the outline that touches it (the footprint), an isolated 2 x 2 fill of 5 m far from
the pit (not connected to it: outside the footprint), a field of 0.2 m noise below the survey uncertainty, and no-data cells; the volumes
by hand (cells x 16 m2 x depth); the field decoded from the Float32 tile; the points of a small LAS file written here and read back
from the shard through the affine decoder of DC-018-03.

Expected API (module `pitstudio_studio.survey.e2_shards`):
    change_footprint(dz, pit, threshold_m) -> bool array: the cells with |dz| above the threshold that are connected (8 neighbours)
        to a cell of `pit`; NaN cells are never in it.
    write_e2_shards(out_dir, *, before, after, transform, pit_polygon, sigma_m, site_origin_m, z0_m, las_path, sample_n, seed,
        offset_m, solver) -> dict   (north-up arrays; `transform` the six numbers of the affine grid; writes the field tile
        `shards/e2-dz-000.json|bin` and the point shard with its replay manifest `replay-manifest.json`,
        `shards/e2-ground-2006-000.json|bin`)
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "studio" / "src"))
sys.path.insert(0, str(ROOT / "src"))

laspy = pytest.importorskip("laspy")
from pitstudio_studio.survey import e2_shards as e2  # noqa: E402

from pitstudio.export import replay_shards as rs  # noqa: E402

NY, NX, CELL = 30, 40, 4.0
X0, Y1 = 402000.0, 4486000.0  # west edge and NORTH edge of the north-up grid
TRANSFORM = (CELL, 0.0, X0, 0.0, -CELL, Y1)
SITE = (402500.0, 4486500.0)
SIGMA = 0.4


def world():
    before = np.full((NY, NX), 100.0)
    after = before.copy()
    rng = np.random.default_rng(1)
    after += rng.uniform(-0.2, 0.2, after.shape)  # noise below the uncertainty
    after[5:8, 8:14] = 80.0  # cut of 20 m, 3 x 6 cells, inside the pit outline
    after[5:8, 14:16] = 90.0  # cut of 10 m, 3 x 2 cells, outside the outline, touching it
    after[22:24, 30:32] = 105.0  # fill of 5 m, 2 x 2 cells, far from the pit: not connected
    before[0, 0] = np.nan  # no data in the earlier surface
    return before, after


def pit_polygon():
    # the outline in UTM metres: columns 8..13 and rows 5..7 (north-up rows) of the grid
    x0, x1 = X0 + 8 * CELL, X0 + 14 * CELL
    y1, y0 = Y1 - 5 * CELL, Y1 - 8 * CELL
    return np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]])


def write_las(path: Path, n: int = 1000, seed: int = 4):
    rng = np.random.default_rng(seed)
    header = laspy.LasHeader(point_format=0, version="1.2")
    header.scales = np.array([0.01, 0.01, 0.01])
    header.offsets = np.array([X0, Y1 - NY * CELL, 90.0])
    las = laspy.LasData(header)
    las.x = X0 + rng.uniform(0, NX * CELL, n)
    las.y = Y1 - NY * CELL + rng.uniform(0, NY * CELL, n)
    las.z = rng.uniform(90.0, 110.0, n)
    las.write(str(path))
    return np.stack([np.asarray(las.x), np.asarray(las.y), np.asarray(las.z)], axis=1)


@pytest.fixture(scope="module")
def result(tmp_path_factory):
    out = tmp_path_factory.mktemp("e2s")
    before, after = world()
    pts = write_las(out / "ground.las")
    summary = e2.write_e2_shards(
        out,
        before=before,
        after=after,
        transform=TRANSFORM,
        pit_polygon=pit_polygon(),
        sigma_m=SIGMA,
        site_origin_m=SITE,
        z0_m=1800.0,
        las_path=out / "ground.las",
        sample_n=200,
        seed=7,
        offset_m=-0.021,
        solver={"name": "pdal", "version": "2.10.2"},
    )
    return out, summary, before, after, pts


def test_the_footprint_is_the_changed_cells_connected_to_the_pit_and_never_a_nan_cell():
    before, after = world()
    dz = after - before
    pit = np.zeros((NY, NX), dtype=bool)
    pit[5:8, 8:14] = True
    fp = e2.change_footprint(dz, pit, SIGMA)
    assert int(fp.sum()) == 3 * 6 + 3 * 2
    assert fp[5:8, 8:16].all() and not fp[22:24, 30:32].any() and not fp[0, 0]
    flat = np.where(np.abs(dz) > SIGMA, np.nan, dz)
    assert not e2.change_footprint(flat, pit, SIGMA).any()  # no changed cell: empty


def test_the_footprint_volume_is_the_hand_count_and_the_outline_row_is_beside_it(result):
    _, summary, *_ = result
    area = CELL * CELL
    fp = summary["footprint"]
    assert fp["cells"] == 24 and abs(fp["v_cut_m3"] - area * (18 * 20.0 + 6 * 10.0)) < 1.0e-6 * fp["v_cut_m3"]
    assert fp["v_fill_m3"] < 1.0e-6 and abs(fp["v_net_m3"] - (fp["v_fill_m3"] - fp["v_cut_m3"])) < 1.0e-6 * fp["v_cut_m3"]
    out = summary["outline"]
    assert abs(out["v_cut_m3"] - area * 18 * 20.0) <= 1.0e-9 * out["v_cut_m3"]
    assert out["v_cut_m3"] < fp["v_cut_m3"]
    assert abs(fp["threshold_m"] - SIGMA) < 1e-12


def test_the_field_tile_validates_has_the_declared_length_and_decodes_to_dz(result):
    out, summary, before, after, _ = result
    header = json.loads((out / "shards" / "e2-dz-000.json").read_text("utf-8"))
    payload = (out / "shards" / "e2-dz-000.bin").read_bytes()
    rs.check_shard(header, payload)
    assert header["kind"] == "field" and [c["name"] for c in header["channels"]] == ["dz", "footprint"]
    g = header["grid"]
    dec = rs.decode_field_shard(header, payload)[0]
    assert dec.shape == (g["height"], g["width"], 2) and len(payload) == g["height"] * g["width"] * 2 * 4
    # rows ascend in y: the first row is the south edge of the cropped window; locate the 20 m cut cell by its UTM position
    bbox = header["bbox_m"]
    cx = X0 + (8 + 0.5) * CELL - SITE[0]
    cy = (Y1 - (5 + 0.5) * CELL) - SITE[1]
    col = int((cx - bbox["min"][0]) // CELL)
    row = int((cy - bbox["min"][1]) // CELL)
    assert abs(dec[row, col, 0] - (-20.0)) < 1.0e-4 and dec[row, col, 1] == 1.0


def test_the_field_sum_over_the_footprint_equals_the_published_footprint_volume(result):
    out, summary, *_ = result
    header = json.loads((out / "shards" / "e2-dz-000.json").read_text("utf-8"))
    dec = rs.decode_field_shard(header, (out / "shards" / "e2-dz-000.bin").read_bytes())[0]
    inside = dec[..., 1] == 1.0
    net = float(np.nansum(dec[..., 0][inside].astype(np.float64))) * CELL * CELL
    assert abs(net - summary["footprint"]["v_net_m3"]) <= 1.0e-5 * abs(summary["footprint"]["v_net_m3"])
    assert int(inside.sum()) == summary["footprint"]["cells"]
    assert not np.isnan(dec[..., 0][inside]).any()


def test_the_ground_sample_is_seeded_in_order_inside_the_budget_and_stated(result):
    out, summary, _, _, pts = result
    manifest = json.loads((out / "replay-manifest.json").read_text("utf-8"))
    entry = manifest["shards"][0]
    header = json.loads((out / entry["header"]).read_text("utf-8"))
    payload = (out / entry["payload"]).read_bytes()
    rs.check_replay(manifest, [(header, payload)])
    assert header["kind"] == "point" and header["items"] == 200 and len(payload) == 200 * 3 * 2 and len(payload) <= 10_000_000
    s = summary["points"]
    assert s["n"] == 200 and s["of_total"] == 1000 and s["seed"] == 7 and s["without_replacement"] is True
    dec = rs.decode_item_shard(header, payload)[0]
    site = np.array([SITE[0], SITE[1], 1800.0 - (-0.021)])  # the offset moves the older surface onto the newer one
    back = dec + site
    step = max(c["max"] - c["min"] for c in header["channels"]) / 65535.0
    idx = []
    for p in back:
        d = np.abs(pts[:, 0] - p[0]) + np.abs(pts[:, 1] - p[1])
        j = int(np.argmin(d))
        assert abs(pts[j, 0] - p[0]) <= step and abs(pts[j, 1] - p[1]) <= step and abs(pts[j, 2] - p[2]) <= step + 0.011
        idx.append(j)
    assert idx == sorted(idx) and len(set(idx)) == 200


def test_the_same_seed_gives_the_same_sample_and_another_seed_another(tmp_path):
    before, after = world()
    write_las(tmp_path / "g.las")
    common = dict(
        before=before, after=after, transform=TRANSFORM, pit_polygon=pit_polygon(), sigma_m=SIGMA, site_origin_m=SITE,
        z0_m=0.0, las_path=tmp_path / "g.las", sample_n=100, offset_m=0.0, solver={"name": "pdal", "version": "2.10.2"},
    )  # fmt: skip
    a, b, c = tmp_path / "a", tmp_path / "b", tmp_path / "c"
    e2.write_e2_shards(a, seed=3, **common)
    e2.write_e2_shards(b, seed=3, **common)
    e2.write_e2_shards(c, seed=4, **common)
    pa = (a / "shards" / "e2-ground-2006-000.bin").read_bytes()
    assert pa == (b / "shards" / "e2-ground-2006-000.bin").read_bytes()
    assert pa != (c / "shards" / "e2-ground-2006-000.bin").read_bytes()


def test_hostile_arguments_are_refused(tmp_path):
    before, after = world()
    write_las(tmp_path / "g.las")
    base = dict(
        before=before, after=after, transform=TRANSFORM, pit_polygon=pit_polygon(), sigma_m=SIGMA, site_origin_m=SITE,
        z0_m=0.0, las_path=tmp_path / "g.las", sample_n=100, seed=1, offset_m=0.0, solver={"name": "pdal", "version": "2.10.2"},
    )  # fmt: skip
    with pytest.raises(ValueError, match="sigma"):
        e2.write_e2_shards(tmp_path / "x1", **{**base, "sigma_m": 0.0})
    with pytest.raises(ValueError, match="sample"):
        e2.write_e2_shards(tmp_path / "x2", **{**base, "sample_n": 0})
    with pytest.raises(ValueError, match="shape"):
        e2.write_e2_shards(tmp_path / "x3", **{**base, "after": after[:-1]})
    with pytest.raises(ValueError, match="footprint"):
        e2.write_e2_shards(tmp_path / "x4", **{**base, "after": before.copy()})  # no change at all: no footprint
