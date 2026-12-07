# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: E501
"""T-014-072: the IL-1 evaluation pose traces become a pose replay shard set of the truck on its ramp, policy and baseline side by side.

Requirements: FR-014-32, FR-014-35, FR-007-48.

Spec: FR-014-32 (both arms play the same evaluation seeds) and FR-014-35 (the published run shows the policy against its baseline) need a
replay the 3D view can play: the first N evaluation episodes of each arm as pose items in the road-network frame, the policy items first
and then the baseline items of the same seeds in the same order. The task frame of the ramp window (origin and heading in the route
provenance) is mapped back to the site frame, an episode that ended holds its last pose with `active` 0, and the shards are the 16-bit
pose shards of `haulage.replay_shard` (FR-007-48, at most 10 x 10^6 bytes each).

Oracle: hand-built traces of known poses (heading pi/2, origin (100, 200, 50): task (1, 0) is site (100, 201), yaw pi/2; an episode alive for two of
four frames holds frame 1), the quantisation step of the shard channel ranges, the contract schema `contracts/replay-shard.schema.json`.

Expected API: `pitstudio_isaaclab.il1_replay.replay_from_traces(policy, baseline, *, n_seeds, fps, solver)` -> `haulage.replay_shard.Replay`; a trace is
a mapping with `pose` (frames, envs, 5: x, y, z of the chassis centre in the task frame, yaw, speed), `alive` (frames, envs), `seeds`, `payload`
(fraction of the rated payload), `frame_origin` (3, site), `frame_heading`, `cg_height`. Channels in order: x, y, z, loaded, yaw, speed, active, policy.
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "studio" / "isaaclab" / "src"))

from pitstudio_isaaclab import il1_replay  # noqa: E402
from pitstudio_pipeline.haulage import replay_shard  # noqa: E402

SOLVER = {"name": "isaaclab", "version": "17.0.2"}


def _trace(seeds: list[int], frames: int = 4, *, heading: float = math.pi / 2, yaw: float = 0.0, alive_until: list[int] | None = None, payload: list[float] | None = None) -> dict:
    n = len(seeds)
    pose = np.zeros((frames, n, 5), dtype=np.float32)
    for k in range(frames):
        pose[k, :, 0] = float(k)  # x in the task frame
        pose[k, :, 1] = 0.0
        pose[k, :, 2] = 3.0
        pose[k, :, 3] = yaw
        pose[k, :, 4] = 2.0
    last = alive_until if alive_until is not None else [frames - 1] * n
    alive = np.zeros((frames, n), dtype=bool)
    for e, end in enumerate(last):
        alive[: end + 1, e] = True
    return {
        "pose": pose, "alive": alive, "seeds": np.array(seeds, dtype=np.int64), "payload": np.array(payload or [1.0] * n),
        "frame_origin": np.array([100.0, 200.0, 50.0]), "frame_heading": np.array(heading), "cg_height": np.array(2.4),
    }  # fmt: skip


def _decode(replay: replay_shard.Replay) -> np.ndarray:
    parts = []
    for header, payload in replay.shards:
        codes = np.frombuffer(payload, dtype="<u2").reshape(header["frames"]["count"], header["items"], len(header["channels"])).astype(np.float64)
        out = np.empty_like(codes)
        for k, ch in enumerate(header["channels"]):
            out[:, :, k] = ch["min"] + codes[:, :, k] / replay_shard.CODES * (ch["max"] - ch["min"])
        parts.append(out)
    return np.concatenate(parts, axis=0)


def _step(replay: replay_shard.Replay, k: int) -> float:
    ch = replay.shards[0][0]["channels"][k]
    return (ch["max"] - ch["min"]) / replay_shard.CODES


def test_items_are_the_policy_episodes_then_the_baseline_episodes_of_the_same_seeds() -> None:
    p, b = _trace([10, 11, 12]), _trace([10, 11, 12])
    r = il1_replay.replay_from_traces(p, b, n_seeds=2, fps=20.0, solver=SOLVER)
    assert r.manifest["items"] == 4
    assert r.manifest["frames"] == 4
    assert r.manifest["fps"] == 20.0
    assert r.manifest["kind"] == "pose"
    assert [c["name"] for c in r.shards[0][0]["channels"]] == ["x", "y", "z", "loaded", "yaw", "speed", "active", "policy"]
    d = _decode(r)
    policy_flag = d[0, :, 7]
    assert policy_flag.round().tolist() == [1.0, 1.0, 0.0, 0.0]


def test_the_task_frame_is_mapped_back_to_the_site_frame() -> None:
    r = il1_replay.replay_from_traces(_trace([1]), _trace([1]), n_seeds=1, fps=20.0, solver=SOLVER)
    d = _decode(r)
    # frame 1: task (1, 0, 3) with heading pi/2 and origin (100, 200, 50) is site (100, 201); z = 50 + 3 - cg height 2.4
    assert d[1, 0, 0] == pytest.approx(100.0, abs=2 * _step(r, 0))
    assert d[1, 0, 1] == pytest.approx(201.0, abs=2 * _step(r, 1))
    assert d[1, 0, 2] == pytest.approx(50.6, abs=2 * _step(r, 2))
    assert d[1, 0, 4] == pytest.approx(math.pi / 2, abs=2 * _step(r, 4))  # yaw 0 in the task frame is the heading in the site frame
    assert d[1, 0, 5] == pytest.approx(2.0, abs=2 * _step(r, 5))


def test_an_episode_that_ended_holds_its_last_pose_and_is_not_active() -> None:
    p = _trace([5, 6], alive_until=[1, 3])
    r = il1_replay.replay_from_traces(p, _trace([5, 6]), n_seeds=2, fps=20.0, solver=SOLVER)
    d = _decode(r)
    assert d[:, 0, 6].round().tolist() == [1.0, 1.0, 0.0, 0.0]  # active of policy item 0
    assert d[2, 0, 1] == pytest.approx(d[1, 0, 1], abs=2 * _step(r, 1))  # the held pose is frame 1
    assert d[3, 0, 1] == pytest.approx(d[1, 0, 1], abs=2 * _step(r, 1))
    assert d[:, 1, 6].round().tolist() == [1.0, 1.0, 1.0, 1.0]


def test_the_loaded_flag_is_the_payload_and_the_yaw_is_unwrapped_through_pi() -> None:
    p = _trace([1, 2], payload=[0.9, 0.1])
    p["pose"][1, 0, 3], p["pose"][0, 0, 3] = -3.0, 3.0  # crosses +-pi between frames 0 and 1
    r = il1_replay.replay_from_traces(p, _trace([1, 2]), n_seeds=2, fps=20.0, solver=SOLVER)
    d = _decode(r)
    assert d[0, :2, 3].round().tolist() == [1.0, 0.0]
    step = _step(r, 4)
    assert d[1, 0, 4] - d[0, 0, 4] == pytest.approx(2 * math.pi - 6.0, abs=3 * step)  # a small turn, not a jump of 2 pi


def test_the_shards_are_valid_pose_shards_within_the_byte_limit(tmp_path: Path) -> None:
    p, b = _trace([1, 2, 3], frames=60), _trace([1, 2, 3], frames=60)
    r = il1_replay.replay_from_traces(p, b, n_seeds=3, fps=20.0, solver=SOLVER)
    assert all(len(payload) <= replay_shard.MAX_SHARD_BYTES for _h, payload in r.shards)
    written = replay_shard.write_replay(r, tmp_path)
    assert "replay-manifest.json" in written
    jsonschema = pytest.importorskip("jsonschema")
    schema = json.loads((ROOT / "contracts" / "replay-shard.schema.json").read_text(encoding="utf-8"))
    jsonschema.validate(json.loads((tmp_path / "replay-manifest.json").read_text(encoding="utf-8")), schema)
    for header, _payload in r.shards:
        jsonschema.validate(header, schema)


def test_arms_on_different_seeds_are_refused() -> None:
    with pytest.raises(ValueError, match="seeds"):
        il1_replay.replay_from_traces(_trace([1, 2]), _trace([1, 3]), n_seeds=2, fps=20.0, solver=SOLVER)


def test_hostile_arguments_are_refused_with_the_reason() -> None:
    p = _trace([1, 2])
    with pytest.raises(ValueError, match="n_seeds"):
        il1_replay.replay_from_traces(p, _trace([1, 2]), n_seeds=3, fps=20.0, solver=SOLVER)
    with pytest.raises(ValueError, match="n_seeds"):
        il1_replay.replay_from_traces(p, _trace([1, 2]), n_seeds=0, fps=20.0, solver=SOLVER)
    with pytest.raises(ValueError, match="fps"):
        il1_replay.replay_from_traces(p, _trace([1, 2]), n_seeds=1, fps=0.0, solver=SOLVER)
    bad = _trace([1, 2])
    bad["pose"][1, 0, 0] = np.nan
    with pytest.raises(ValueError, match="finite"):
        il1_replay.replay_from_traces(bad, _trace([1, 2]), n_seeds=1, fps=20.0, solver=SOLVER)
    never = _trace([1, 2], alive_until=[-1, 3])  # episode 0 has no frame at all
    with pytest.raises(ValueError, match="no frame"):
        il1_replay.replay_from_traces(never, _trace([1, 2]), n_seeds=1, fps=20.0, solver=SOLVER)
