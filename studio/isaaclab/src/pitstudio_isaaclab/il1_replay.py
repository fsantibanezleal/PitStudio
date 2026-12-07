# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: E501
"""The IL-1 pose replay: the evaluation episodes of the policy and of its baseline as 16-bit pose shards (T-014-072, FR-014-32, FR-014-35, FR-007-48).

``python -m pitstudio_isaaclab.il1_replay --trace DIR --out DIR [--n-seeds 8]`` reads ``trace_policy.npz`` and ``trace_baseline.npz`` written by
``pitstudio_isaaclab.rollout --trace`` (one pose per control step of the first episode of every evaluation seed, both arms on the same seeds)
and writes ``replay-manifest.json`` and ``shards/shard-<n>.json|bin``. It runs in the pipeline environment on the CPU: the shard quantiser, the
shard limit and the writer are those of ``pitstudio_pipeline.haulage.replay_shard`` (the A1 replays); only the source of the positions differs,
because ``build_replay`` of that module turns a haulage cycle log into positions and an IL rollout has recorded its poses directly.

Items, in order: the first N evaluation episodes of the policy arm, then the same N seeds of the baseline arm. Channels: x, y, z (m, site frame:
the road-network frame; z is the height of the chassis centre minus the centre-of-gravity height, so the ground under the centre), ``loaded``
(1 when the episode carries at least half of the rated payload), ``yaw`` (rad, site frame, unwrapped), ``speed`` (m/s), ``active`` (1 while the
episode runs; an ended episode holds its last pose) and ``policy`` (1 for the learned policy, 0 for pure pursuit + PID). The first N seeds are taken
in seed order, never picked by outcome.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import numpy as np

from pitstudio_pipeline.haulage import replay_shard
from pitstudio_pipeline.haulage.replay_shard import Replay

CHANNELS = (("x", "m"), ("y", "m"), ("z", "m"), ("loaded", "1"), ("yaw", "rad"), ("speed", "m/s"), ("active", "1"), ("policy", "1"))
LOADED_FRACTION = 0.5


def _arm(trace: Mapping[str, Any], n: int, policy: float) -> np.ndarray:
    """(frames, n, 8) channel block of the first ``n`` environments of one arm."""
    pose = np.asarray(trace["pose"], dtype=np.float64)[:, :n]
    alive = np.asarray(trace["alive"], dtype=bool)[:, :n]
    frames = pose.shape[0]
    origin = np.asarray(trace["frame_origin"], dtype=np.float64)
    heading = float(trace["frame_heading"])
    cg = float(trace["cg_height"])
    c, s = math.cos(heading), math.sin(heading)
    out = np.zeros((frames, n, len(CHANNELS)), dtype=np.float64)
    for e in range(n):
        live = np.flatnonzero(alive[:, e])
        if live.size == 0:
            raise ValueError(f"environment {e} (seed {int(np.asarray(trace['seeds'])[e])}) has no frame")
        last = int(live[-1])
        track = pose[: last + 1, e]
        if not np.isfinite(track).all():
            raise ValueError(f"the pose of seed {int(np.asarray(trace['seeds'])[e])} is not finite")
        held = np.concatenate([track, np.repeat(track[-1:], frames - last - 1, axis=0)])
        out[:, e, 0] = origin[0] + c * held[:, 0] - s * held[:, 1]
        out[:, e, 1] = origin[1] + s * held[:, 0] + c * held[:, 1]
        out[:, e, 2] = origin[2] + held[:, 2] - cg
        out[:, e, 3] = 1.0 if float(np.asarray(trace["payload"])[e]) >= LOADED_FRACTION else 0.0
        out[:, e, 4] = np.unwrap(held[:, 3]) + heading
        out[:, e, 5] = held[:, 4]
        out[:, e, 6] = alive[:, e]
        out[:, e, 7] = policy
    return out


def replay_from_traces(
    policy: Mapping[str, Any], baseline: Mapping[str, Any], *, n_seeds: int, fps: float, solver: dict[str, str],
    max_payload_bytes: int = replay_shard.MAX_SHARD_BYTES,
) -> Replay:  # fmt: skip
    """Shards and manifest of the first ``n_seeds`` evaluation episodes of both arms."""
    seeds_p, seeds_b = np.asarray(policy["seeds"]), np.asarray(baseline["seeds"])
    if not (isinstance(n_seeds, int) and 0 < n_seeds <= min(len(seeds_p), len(seeds_b))):
        raise ValueError(f"n_seeds must be an integer in [1, {min(len(seeds_p), len(seeds_b))}], got {n_seeds!r}")
    if not (math.isfinite(fps) and 0 < fps <= replay_shard.MAX_FPS):
        raise ValueError(f"fps must be in (0, {replay_shard.MAX_FPS:g}], got {fps!r}")
    if not np.array_equal(seeds_p[:n_seeds], seeds_b[:n_seeds]):
        raise ValueError(f"the two arms do not play the same seeds: {seeds_p[:n_seeds].tolist()} against {seeds_b[:n_seeds].tolist()}")
    pol, base = _arm(policy, n_seeds, 1.0), _arm(baseline, n_seeds, 0.0)
    frames = max(pol.shape[0], base.shape[0])
    if pol.shape[0] != base.shape[0]:  # an arm that stopped earlier holds its last frame, inactive
        pad = lambda a: np.concatenate([a, np.repeat(a[-1:], frames - a.shape[0], axis=0)]) if a.shape[0] < frames else a  # noqa: E731
        pol, base = pad(pol), pad(base)
        for a, src in ((pol, policy), (base, baseline)):
            a[np.asarray(src["alive"]).shape[0] :, :, 6] = 0.0
    block = np.concatenate([pol, base], axis=1)
    items = block.shape[1]
    per_frame = items * len(CHANNELS) * 2
    if per_frame > max_payload_bytes:
        raise ValueError("one frame is larger than the shard limit")
    bbox = {"min": [float(block[:, :, k].min()) for k in range(3)], "max": [float(block[:, :, k].max()) for k in range(3)]}
    per_shard = max_payload_bytes // per_frame
    shards: list[tuple[dict[str, Any], bytes]] = []
    entries: list[dict[str, Any]] = []
    for n, start in enumerate(range(0, frames, per_shard)):
        part = block[start : start + per_shard]
        payload, channels = replay_shard._quantise(part, CHANNELS)
        digest = hashlib.sha256(payload).hexdigest()
        header = {
            "document": "replay-shard-header", "schema_version": "1.0", "kind": "pose", "encoding": "raw16", "code_type": "uint16",
            "code_range": {"min": 0, "max": replay_shard.CODES}, "fps": float(fps), "frames": {"start": start, "count": int(part.shape[0])},
            "items": items, "channels": channels, "bbox_m": bbox, "payload": {"path": f"shard-{n:03d}.bin", "bytes": len(payload), "sha256": digest},
        }  # fmt: skip
        shards.append((header, payload))
        entries.append({
            "header": f"shards/shard-{n:03d}.json", "payload": f"shards/shard-{n:03d}.bin", "bytes": len(payload), "sha256": digest,
            "frames": {"start": start, "count": int(part.shape[0])},
        })  # fmt: skip
    manifest = {
        "document": "replay-manifest", "schema_version": "1.0", "kind": "pose", "units": "m", "bbox_m": bbox, "fps": float(fps), "frames": frames,
        "items": items, "code_type": "uint16", "solver": dict(solver), "seed": int(seeds_p[0]), "shards": entries,
    }  # fmt: skip
    return Replay(manifest=manifest, shards=shards)


def _load(path: Path) -> dict[str, Any]:
    with np.load(path, allow_pickle=False) as z:
        return {k: z[k] for k in z.files}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--trace", type=Path, required=True, help="folder of trace_policy.npz and trace_baseline.npz")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--n-seeds", type=int, default=8)
    parser.add_argument("--solver-version", default="unknown")
    args = parser.parse_args(argv)
    policy, baseline = _load(args.trace / "trace_policy.npz"), _load(args.trace / "trace_baseline.npz")
    fps = 1.0 / float(policy["dt"])
    replay = replay_from_traces(policy, baseline, n_seeds=args.n_seeds, fps=fps, solver={"name": "isaaclab", "version": args.solver_version})
    written = replay_shard.write_replay(replay, args.out)
    print(json.dumps({"written": written, "items": replay.manifest["items"], "frames": replay.manifest["frames"], "fps": fps}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
