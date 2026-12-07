# ruff: noqa: E501
"""The E1 ultimate pit by period as one point shard (FR-017-56, FR-016-41).

One item per block of the ultimate pit, once: the centroid x, y, z in metres in the frame of the block model (origin at the lower
south-west corner of the grid, z up, centre of block (ix, iy, iz) at ((ix + 0.5) dx, (iy + 0.5) dy, (iz + 0.5) dz), block index
(iz ny + iy) nx + ix), `period` (the period in which the schedule mines the bench-phase unit of the block; 0 when the unit is not
mined within the horizon or the block belongs to no pushback) and `value_usd` (the block value at revenue factor 1, from the cents of
the block-value rule). The frame is the deposit's own: it is not the Bingham site frame, and nothing here places the pit on the terrain.
"""

from __future__ import annotations

from collections.abc import Mapping

import numpy as np

from pitstudio.export.replay_shards import Replay, build_item_replay
from pitstudio.planning.bev import block_values, to_cents
from pitstudio.planning.shells import decode_bitset

from .oreblocks_io import TwinInstance

CHANNELS = [("x", "m"), ("y", "m"), ("z", "m"), ("period", "1"), ("value_usd", "1")]


def block_points(doc: Mapping, inst: TwinInstance) -> np.ndarray:
    """(blocks of the ultimate pit, 5): x, y, z, period, value_usd, in block-index order."""
    if "schedule" not in doc or "units" not in doc:
        raise ValueError("the document has no schedule: the period of a block is not known")
    if doc["block_model"]["sha256"] != inst.sha256() or doc["block_model"]["n_blocks"] != inst.n_blocks:
        raise ValueError("the document is of another block model than the deposit given")
    n = inst.n_blocks
    nx, ny, _ = inst.dims
    dx, dy, dz = inst.block_size_m
    pit_shell = doc["shells"][doc["ultimate_pit"]["shell"]]
    pit = decode_bitset(pit_shell["blocks"], n)
    pushback = np.full(n, -1, dtype=np.int64)
    for k, pb in enumerate(doc["pushbacks"]):
        pushback[decode_bitset(pb["blocks"], n)] = k
    level = np.arange(n, dtype=np.int64) // (nx * ny)  # block index = (iz * ny + iy) * nx + ix
    when = {int(u): int(p["t"]) for p in doc["schedule"]["periods"] for u in p["units"]}
    period = np.zeros(n, dtype=np.int64)
    for u in doc["units"]:
        sel = (pushback == u["pushback"]) & (level == u["bench"])
        period[sel] = when.get(int(u["id"]), 0)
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
    idx = np.flatnonzero(pit)
    ix, iy, iz = idx % nx, (idx // nx) % ny, idx // (nx * ny)
    return np.stack(
        [(ix + 0.5) * dx, (iy + 0.5) * dy, (iz + 0.5) * dz, period[idx].astype(float), cents[idx] / 100.0], axis=1
    )


def blocks_replay(doc: Mapping, inst: TwinInstance, *, seed: int) -> Replay:
    """The point shard of the ultimate pit: one frame at one frame per second (a static set), channels of `CHANNELS`."""
    pts = block_points(doc, inst)
    return build_item_replay(
        "point",
        pts[None, :, :],
        CHANNELS,
        fps=1.0,
        seed=seed,
        solver={"name": "highs", "version": str(doc["schedule"]["solver"]["version"])},
    )
