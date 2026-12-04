"""T-017-109: the E1 run writes the ultimate pit by period as one point shard (pipeline environment).

Requirements: FR-017-56, FR-016-41.

Oracles (none of them is the code under test):
- the ultimate-pit mask decoded from the written shell bitset, and the centroid of each of its blocks computed by hand from the
  block index (index = (iz * ny + iy) * nx + ix, centre (i + 0.5) times the block size): every block appears exactly once;
- the tonnage of the deposit read from `oreblocks` (`twin_instance`): the tonnage of the blocks of period t equals the tonnage the
  written schedule mines in period t, and the blocks of period 0 are exactly the pit blocks whose unit the schedule leaves out;
- the pit value written by the run: the block values (cents of the block-value rule at revenue factor 1) add up to it, the shard
  values within the quantisation (n times half a step);
- the replay schema and the byte-length rule of FR-018-45 through the public replay checker.

Expected API: `run_e1(..., schedule=...)` writes `shards/e1-blocks-000.json` and `shards/e1-blocks-000.bin` (one point shard of
one frame, 1 frame per second, channels x, y, z in m, `period` and `value_usd` of unit 1), and
`pitstudio_pipeline.planning.e1_replay.block_points(doc, inst)` returns the (blocks, 5) array of those channels.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import numpy as np
import pytest
from pitstudio_pipeline.planning.e1_replay import block_points
from pitstudio_pipeline.planning.e1_run import run_e1
from pitstudio_pipeline.planning.oreblocks_io import twin_instance

from pitstudio.export import replay_shards as rs
from pitstudio.planning.bev import block_values, to_cents
from pitstudio.planning.shells import decode_bitset

DIMS = (8, 8, 6)
SCHEDULE = {
    "periods": 8,
    "mining_capacity_t": 400_000.0,
    "processing_capacity_t": 150_000.0,
    "discount_rate": 0.1,
    "time_limit_s": 60.0,
    "mip_rel_gap": 0.0,
}


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    out = tmp_path_factory.mktemp("e1-shard")
    run_e1(
        out,
        archetype="porphyry",
        dims=DIMS,
        seed=3,
        t_min_t=300_000.0,
        section_lambdas=[1.0],
        schedule=SCHEDULE,
        road_network=None,
        clock=time,
    )
    doc = json.loads((out / "e1-shells.json").read_text("utf-8"))
    header = json.loads((out / "shards" / "e1-blocks-000.json").read_text("utf-8"))
    payload = (out / "shards" / "e1-blocks-000.bin").read_bytes()
    return out, doc, header, payload, twin_instance("porphyry", DIMS, 3)


def _pit_mask(doc, inst):
    return decode_bitset(doc["shells"][doc["ultimate_pit"]["shell"]]["blocks"], inst.n_blocks)


def _centroids(idx: np.ndarray, inst) -> np.ndarray:
    nx, ny, _ = DIMS
    dx, dy, dz = inst.block_size_m
    ix, iy, iz = idx % nx, (idx // nx) % ny, idx // (nx * ny)
    return np.stack([(ix + 0.5) * dx, (iy + 0.5) * dy, (iz + 0.5) * dz], axis=1)


def test_the_shard_is_one_valid_point_frame_with_the_declared_length(run):
    _, doc, header, payload, inst = run
    rs.check_shard(header, payload)
    pit = _pit_mask(doc, inst)
    assert header["kind"] == "point" and header["encoding"] == "raw16"
    assert header["frames"] == {"start": 0, "count": 1} and header["items"] == int(pit.sum())
    assert [c["name"] for c in header["channels"]] == ["x", "y", "z", "period", "value_usd"]
    assert len(payload) == 1 * int(pit.sum()) * 5 * 2


def test_every_block_of_the_ultimate_pit_appears_once_at_its_centroid(run):
    _, doc, header, payload, inst = run
    pit = np.flatnonzero(_pit_mask(doc, inst))
    dec = rs.decode_item_shard(header, payload)[0]
    want = _centroids(pit, inst)
    step = max(c["max"] - c["min"] for c in header["channels"][:3]) / 65535.0
    order = np.lexsort((dec[:, 0], dec[:, 1], dec[:, 2]))
    order_w = np.lexsort((want[:, 0], want[:, 1], want[:, 2]))
    assert np.abs(dec[order][:, :3] - want[order_w]).max() <= step
    rounded = {tuple(np.round(r / 5.0).astype(int)) for r in dec[:, :3]}  # a block is 10 m: half-block cells never collide
    assert len(rounded) == int(pit.sum())


def test_the_blocks_of_each_period_have_the_tonnage_the_schedule_mines_in_it(run):
    _, doc, header, payload, inst = run
    pit = np.flatnonzero(_pit_mask(doc, inst))
    pts = block_points(doc, inst)
    assert pts.shape == (pit.size, 5)
    period = np.rint(pts[:, 3]).astype(int)
    tonnes = inst.tonnage[pit]
    for p in doc["schedule"]["periods"]:
        got = float(tonnes[period == p["t"]].sum())
        assert abs(got - p["mined_t"]) <= 1.0e-6 * max(p["mined_t"], 1.0)
    unmined_units = {u["id"] for u in doc["units"]} - {i for p in doc["schedule"]["periods"] for i in p["units"]}
    scheduled_t = sum(p["mined_t"] for p in doc["schedule"]["periods"])
    assert abs(float(tonnes[period > 0].sum()) - scheduled_t) <= 1.0e-6 * scheduled_t
    nx, ny, _ = DIMS
    level = pit // (nx * ny)
    pushback = np.full(inst.n_blocks, -1)
    for k, pb in enumerate(doc["pushbacks"]):
        pushback[decode_bitset(pb["blocks"], inst.n_blocks)] = k
    left_out = {u["id"] for u in doc["units"] if u["id"] in unmined_units}
    keys = {(u["pushback"], u["bench"]) for u in doc["units"] if u["id"] in left_out}
    expect_zero = np.array([(int(pushback[b]), int(lv)) in keys or pushback[b] < 0 for b, lv in zip(pit, level, strict=True)])
    assert np.array_equal(period == 0, expect_zero)
    dec = rs.decode_item_shard(header, payload)[0]
    assert np.abs(dec[:, 3] - pts[:, 3]).max() <= (header["channels"][3]["max"] - header["channels"][3]["min"]) / 65535.0


def test_the_values_add_up_to_the_value_of_the_ultimate_pit(run):
    _, doc, header, payload, inst = run
    econ = inst.econ
    cents = to_cents(
        block_values(
            inst.tonnage,
            inst.grade,
            lam=1.0,
            recovery=econ["recovery"],
            net_price=econ["price"],
            processing_cost=econ["processing_cost"],
            mining_cost=econ["mining_cost"],
        )
    )
    pit = np.flatnonzero(_pit_mask(doc, inst))
    pts = block_points(doc, inst)
    assert abs(float(pts[:, 4].sum()) - doc["ultimate_pit"]["value_cents"] / 100.0) <= 1.0
    assert abs(float(cents[pit].sum()) - doc["ultimate_pit"]["value_cents"]) == 0
    dec = rs.decode_item_shard(header, payload)[0]
    ch = header["channels"][4]
    half_step = (ch["max"] - ch["min"]) / 65535.0 / 2.0
    assert abs(float(dec[:, 4].sum()) - doc["ultimate_pit"]["value_cents"] / 100.0) <= pit.size * half_step + 1.0


def test_the_shard_is_in_the_block_model_frame_not_the_bingham_site_frame(run):
    _, _, header, _, inst = run
    nx, ny, nz = DIMS
    dx, dy, dz = inst.block_size_m
    lo, hi = header["bbox_m"]["min"], header["bbox_m"]["max"]
    assert lo[0] >= 0 and lo[1] >= 0 and lo[2] >= 0
    assert hi[0] <= nx * dx and hi[1] <= ny * dy and hi[2] <= nz * dz


def test_a_document_without_a_schedule_or_for_another_deposit_is_refused(run):
    _, doc, _, _, inst = run
    bare = {k: v for k, v in doc.items() if k not in ("schedule", "units")}
    with pytest.raises(ValueError, match="schedule"):
        block_points(bare, inst)
    other = twin_instance("porphyry", (6, 6, 5), 3)
    with pytest.raises(ValueError, match="block model"):
        block_points(doc, other)


def test_the_run_without_a_schedule_writes_no_shard(tmp_path):
    run_e1(
        Path(tmp_path),
        archetype="porphyry",
        dims=DIMS,
        seed=3,
        t_min_t=300_000.0,
        section_lambdas=[1.0],
        schedule=None,
        road_network=None,
        clock=time,
    )
    assert not (tmp_path / "shards").exists()
