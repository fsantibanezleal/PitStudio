# ruff: noqa: E501
"""The B1 replay (FR-007-50): the vehicles of one seeded scenario of the traffic sweep as one pose shard.

Positions are those of the time-stepped traffic layer (`traffic.simulate` with a trace: the positions after the braking and holding of every step, taken
at the frame times, never interpolated), z is the z of the nearest road vertex of the bundle network. Channels: x, y, z in m, `class` (0 manned truck,
1 autonomous truck, 2 light vehicle) and `near_miss` (1 for both vehicles of an encounter whose minimum time to collision is under the threshold, from the
start of the encounter while the two stay within the encounter radius, FR-018-55).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import numpy as np

from pitstudio.export.replay_shards import MAX_SHARD_BYTES, Replay, build_item_replay

from . import traffic as T

CHANNELS = [("x", "m"), ("y", "m"), ("z", "m"), ("class", "1"), ("near_miss", "1")]


def near_miss_flags(
    trace_pos: np.ndarray, encounters: np.ndarray, *, dt_s: float, enc_r_m: float, ttc_s: float
) -> np.ndarray:
    """(steps + 1, n) flags: both vehicles of an encounter with a finite minimum TTC under `ttc_s`, from its start while within `enc_r_m`."""
    steps, n = trace_pos.shape[0], trace_pos.shape[1]
    flags = np.zeros((steps, n), dtype=np.uint8)
    for e in encounters:
        ttc = float(e["min_ttc"])
        if not (np.isfinite(ttc) and ttc < ttc_s):
            continue
        i, j = int(e["i"]), int(e["j"])
        s = int(round(float(e["t0"]) / dt_s))
        while s < steps and float(np.hypot(*(trace_pos[s, j] - trace_pos[s, i]))) <= enc_r_m:
            flags[s, i] = flags[s, j] = 1
            s += 1
    return flags


def road_z(bundle: dict) -> Callable[[np.ndarray], np.ndarray]:
    """z of the nearest road vertex (the polylines and nodes of the bundle network) for an (N, 2) array of x, y."""
    from scipy.spatial import cKDTree

    pts = [np.asarray(n["pos_m"], dtype=float) for n in bundle["network"]["nodes"]]
    for s in bundle["network"]["segments"]:
        pts.extend(np.asarray(p, dtype=float) for p in s["polyline_m"])
    arr = np.array(pts)
    tree = cKDTree(arr[:, :2])

    def lookup(xy: np.ndarray) -> np.ndarray:
        _, k = tree.query(np.asarray(xy, dtype=float))
        return arr[k, 2]

    return lookup


def build_b1_replay(
    bundle: dict,
    geo: dict,
    run: Any,
    *,
    seed: int,
    share: float,
    n_light: int,
    start_s: float,
    window_s: float,
    fps: float,
    traffic: dict | None,
    solver: dict[str, str],
    max_payload_bytes: int = MAX_SHARD_BYTES,
) -> tuple[Replay, dict[str, Any]]:
    """The replay of one scenario (autonomous share, light vehicles) of a seed over a window of the traced traffic layer."""
    net = T.road_net(bundle)
    tcfg = T._params(traffic)
    dt = float(tcfg["dt_s"])
    nodes = [f for f in geo["features"] if f["properties"]["kind"] == "node"]
    design_nodes = [i + 1 for i in range(len(nodes))]
    ids = [t["id"] for t in bundle["fleet"]]
    h, w = bundle["horizon_s"], bundle["kpi_window"]["warmup_s"]
    auton = T.autonomous_trucks(ids, share, seed)
    trucks = T.truck_vehicles(net, run, bundle, tcfg["lane_offset_m"], auton)
    lights = T.light_vehicles(net, design_nodes, seed, n_light, h, tcfg, 1000)
    vehicles = trucks + lights
    plain = T.simulate(vehicles, horizon_s=h, warmup_s=w, net=net, params=traffic)
    traced = T.simulate(vehicles, horizon_s=h, warmup_s=w, net=net, params=traffic, trace=True)
    stride = round(1.0 / (fps * dt))
    if abs(stride * fps * dt - 1.0) > 1e-9 or stride < 1:
        raise ValueError("fps must be a whole fraction of the traffic time step")
    frames = int(round(window_s * fps)) + 1
    first = int(round(start_s / dt))
    steps = first + stride * np.arange(frames)
    if start_s < 0 or steps[-1] >= traced.trace_pos.shape[0]:
        raise ValueError("the window is not inside the traced horizon")
    pos = traced.trace_pos[steps]  # (frames, n, 2)
    flags = near_miss_flags(
        traced.trace_pos,
        traced.encounters,
        dt_s=dt,
        enc_r_m=float(tcfg["encounter_radius_m"]),
        ttc_s=float(tcfg["near_miss_ttc_s"]),
    )[steps]
    z = road_z(bundle)(pos.reshape(-1, 2)).reshape(frames, len(vehicles))
    cls = np.array([2 if v.kind == T.LIGHT else (1 if v.autonomous else 0) for v in vehicles], dtype=float)
    block = np.concatenate(
        [pos, z[:, :, None], np.broadcast_to(cls, (frames, len(vehicles)))[:, :, None], flags[:, :, None]], axis=2
    )
    replay = build_item_replay(
        "pose", block, CHANNELS, fps=fps, seed=seed, solver=solver, max_payload_bytes=max_payload_bytes
    )

    def counts(r: Any) -> dict[str, int]:
        return {
            "near_misses": int(r.near_misses),
            "collisions": int(r.collisions),
            "encounters": int(len(r.encounters)),
        }

    info = {
        "frames": frames,
        "dt_s": dt,
        "vehicles": len(vehicles),
        "truck_classes": [int(c) for c in cls[: len(trucks)]],
        "near_miss_frame_flags": int(flags.sum()),
        "counts_plain": counts(plain),
        "counts_traced": counts(traced),
    }
    return replay, info
