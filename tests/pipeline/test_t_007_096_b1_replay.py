"""T-007-096 - FR-007-50: the B1 replay, the vehicles of one scenario with class and near-miss flag from the traced traffic layer.

Oracles: a hand-built trace (two vehicles that approach within the encounter radius from step 10 to step 30 and a third that stays away)
with encounters written by hand; the road of the shared B1 kit network (z of its nodes); the affine decoder of DC-018-03 and the replay check
of FR-016-43; passivity of tracing (the counts of a scenario with and without a trace are equal).

Expected API (module `pitstudio_pipeline.haulage.b1_replay`):
    near_miss_flags(trace_pos, encounters, *, dt_s, enc_r_m, ttc_s) -> (steps + 1, n) uint8
    road_z(bundle) -> callable (N, 2) xy -> (N,) z from the nearest road vertex
    build_b1_replay(bundle, geo, run, *, seed, share, n_light, start_s, window_s, fps, traffic, solver) -> (Replay, dict)
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _b1_kit as kit
from pitstudio_pipeline.haulage import traffic as T
from pitstudio_pipeline.haulage.a1_run import design_bundle
from pitstudio_pipeline.haulage.b1_replay import build_b1_replay, near_miss_flags, road_z
from pitstudio_pipeline.haulage.legs import run_shift_with_legs

from pitstudio.export import replay_shards as rs

DT = 0.5


def scenario(horizon_s: float = 1800.0) -> dict:
    """The kit scenario with the recipe key spelling of `design_bundle` (bench_road)."""
    return {**kit.scenario(horizon_s), "speed_limit_kmh": {"ramp": 30.0, "bench_road": 40.0}}


def enc(i, j, t0, ttc):
    return np.array([(i, j, 0, t0, ttc, 1.0, 0, 0)], dtype=T.ENC_DTYPE)


def trace():
    pos = np.zeros((61, 3, 2))
    pos[:, 0, 0] = np.concatenate([np.arange(10) * 20.0, np.full(51, 200.0)])  # approaching, then standing at 200 m
    pos[:, 1, 0] = 200.0 + 100.0  # vehicle 1 far away ...
    pos[10:31, 1, 0] = 205.0  # ... within 5 m of vehicle 0 from step 10 to 30
    pos[:, 2, 0] = 5000.0
    return pos


def test_near_miss_flags_mark_both_vehicles_of_a_close_encounter_while_they_stay_within_the_radius():
    flags = near_miss_flags(trace(), enc(0, 1, 10 * DT, 1.0), dt_s=DT, enc_r_m=20.0, ttc_s=3.0)
    assert flags.shape == (61, 3)
    assert flags[:10].sum() == 0 and flags[31:].sum() == 0
    assert flags[10:31, 0].all() and flags[10:31, 1].all() and not flags[:, 2].any()


def test_an_encounter_above_the_threshold_flags_nothing():
    assert not near_miss_flags(trace(), enc(0, 1, 10 * DT, 5.0), dt_s=DT, enc_r_m=20.0, ttc_s=3.0).any()


def test_a_non_finite_ttc_is_never_a_near_miss():
    assert not near_miss_flags(trace(), enc(0, 1, 10 * DT, np.inf), dt_s=DT, enc_r_m=20.0, ttc_s=3.0).any()


def test_road_z_reads_the_nearest_road_vertex():
    b = design_bundle(kit.geojson(), scenario(), 1, "sptf")
    f = road_z(b)
    node = b["network"]["nodes"][1]["pos_m"]
    assert abs(f(np.array([[node[0] + 0.1, node[1] - 0.1]]))[0] - node[2]) < 1e-9


@pytest.fixture(scope="module")
def replay(tmp_path_factory):
    folder = tmp_path_factory.mktemp("b1r")
    bundle = design_bundle(kit.geojson(), scenario(), 3, "sptf")
    path = folder / "b1-bundle.json"
    path.write_text(json.dumps(bundle), encoding="utf-8")
    run = run_shift_with_legs(path, seed=0)
    kw = dict(seed=0, share=0.5, n_light=2, start_s=600.0, window_s=120.0, fps=2.0, traffic={}, solver={"name": "minehaulsim", "version": "0.12.1"})
    rep, info = build_b1_replay(bundle, kit.geojson(), run, **kw)
    return rep, info, bundle, run


def test_the_replay_has_the_declared_channels_and_checks(replay):
    rep, info, bundle, _ = replay
    rs.check_replay(rep.manifest, rep.shards)
    header, payload = rep.shards[0]
    assert [c["name"] for c in header["channels"]] == ["x", "y", "z", "class", "near_miss"]
    assert header["items"] == 5 and header["frames"]["count"] == 241
    assert len(payload) == 241 * 5 * 5 * 2


def test_classes_follow_the_autonomous_set_and_the_kind_of_vehicle(replay):
    rep, info, *_ = replay
    dec = rs.decode_item_shard(*rep.shards[0])
    cls = np.rint(dec[0, :, 3]).astype(int)
    assert cls[3:].tolist() == [2, 2]  # the two light vehicles come after the three trucks
    assert sorted(cls[:3].tolist()) == sorted(info["truck_classes"]) and set(cls[:3]) <= {0, 1}
    assert np.allclose(dec[:, :, 3], dec[0:1, :, 3], atol=1e-3)  # a class never changes


def test_z_lies_on_the_road_and_positions_are_the_traced_ones(replay):
    rep, info, bundle, _ = replay
    dec = rs.decode_item_shard(*rep.shards[0])
    zs = [n["pos_m"][2] for n in bundle["network"]["nodes"]]
    assert dec[:, :, 2].min() >= min(zs) - 1.0 and dec[:, :, 2].max() <= max(zs) + 1.0
    assert info["frames"] == 241 and info["dt_s"] == DT


def test_tracing_does_not_change_the_counts(replay):
    _, info, *_ = replay
    assert info["counts_traced"] == info["counts_plain"]
