# ruff: noqa: E501
"""Replay shards of a haulage shift (FR-007-48, FR-016-19, DC-018-03).

The positions of every truck over a window of one recorded shift, as 16-bit replay shards of at most 10 x 10^6 bytes with a replay
manifest. A position is not simulated again: it is the engine's own cycle log of the shift (`load`: arrival at a loader, `haul`: departure
loaded, `dump`: arrival at the dump, `return`: departure empty; each with its time, truck and node) interpolated at the uniform speed that
makes the recorded travel time along the shortest route over the segment polylines between the nodes of two consecutive events (the A1
road network is a tree, so the route is the only one). A truck stands still between two events at one node (queue, loading, dumping). A
recorded move to a node that no route reaches is refused, and so is an event of a truck outside the fleet: nothing is invented.

Channels (pose shard, one item per truck in fleet order): x, y, z in m (the road-network frame of the bundle) and `loaded`, 1 from a load
end to the next dump end, else 0.
"""

from __future__ import annotations

import hashlib
import heapq
import json
import math
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

MAX_SHARD_BYTES = 10_000_000
MAX_FPS = 240.0
CHANNELS = (("x", "m"), ("y", "m"), ("z", "m"), ("loaded", "1"))
CODES = 65535  # uint16: the codes 0..65535 map affinely onto [min, max] of each channel (DC-018-03)


class ReplayError(ValueError):
    """A refusal: the events cannot be turned into positions without inventing any, or an argument is out of range."""


@dataclass
class PathExtra:
    """Extra channels accumulated along the route polylines (FR-007-49): `cumulative(line, loaded)` gives (vertices, k) values that grow from 0 at
    the first vertex of a route polyline; with `reset_at_start` the replay counts them from its first frame."""

    channels: list[tuple[str, str]]
    cumulative: Callable[[np.ndarray, bool], np.ndarray]
    reset_at_start: bool = True


@dataclass
class Replay:
    manifest: dict[str, Any]
    shards: list[tuple[dict[str, Any], bytes]] = field(default_factory=list)


def _geometry(bundle: dict) -> tuple[dict[int, np.ndarray], dict[int, list[tuple[int, np.ndarray, float]]]]:
    nodes = {n["id"]: np.asarray(n["pos_m"], dtype=float) for n in bundle["network"]["nodes"]}
    adj: dict[int, list[tuple[int, np.ndarray, float]]] = {i: [] for i in nodes}
    for s in bundle["network"]["segments"]:
        line = np.asarray(s["polyline_m"], dtype=float)
        length = float(np.linalg.norm(np.diff(line, axis=0), axis=1).sum())
        adj[s["a"]].append((s["b"], line, length))
        adj[s["b"]].append((s["a"], line[::-1], length))
    return nodes, adj


def _route(adj: dict[int, list[tuple[int, np.ndarray, float]]], src: int, dst: int) -> np.ndarray | None:
    """The polyline of the shortest route by length from `src` to `dst`, or None when no route reaches it (Dijkstra)."""
    dist = {src: 0.0}
    prev: dict[int, tuple[int, np.ndarray]] = {}
    heap = [(0.0, src)]
    while heap:
        d, u = heapq.heappop(heap)
        if u == dst:
            break
        if d > dist.get(u, math.inf):
            continue
        for v, line, length in adj[u]:
            if d + length < dist.get(v, math.inf):
                dist[v] = d + length
                prev[v] = (u, line)
                heapq.heappush(heap, (d + length, v))
    if dst not in dist:
        return None
    parts: list[np.ndarray] = []
    at = dst
    while at != src:
        u, line = prev[at]
        parts.append(line)
        at = u
    # join the polylines of the segments, dropping the repeated joint
    joined = [parts[-1], *[line[1:] for line in reversed(parts[:-1])]] if parts else []
    return np.concatenate(joined) if joined else None


def _along(line: np.ndarray, frac: float) -> np.ndarray:
    """The point at `frac` of the arc length of a polyline."""
    seg = np.linalg.norm(np.diff(line, axis=0), axis=1)
    total = float(seg.sum())
    if total <= 0.0:
        return line[0].copy()
    target = min(max(frac, 0.0), 1.0) * total
    cum = np.concatenate([[0.0], np.cumsum(seg)])
    k = int(min(np.searchsorted(cum, target, side="right") - 1, len(seg) - 1))
    w = (target - cum[k]) / seg[k] if seg[k] > 0 else 0.0
    return line[k] + w * (line[k + 1] - line[k])


def _truck_events(bundle: dict, events: list[dict]) -> dict[int, list[dict]]:
    fleet = [int(t["id"]) for t in bundle["fleet"]]
    per: dict[int, list[dict]] = {t: [] for t in fleet}
    for e in events:
        if e.get("truck") is None:
            continue
        truck = int(e["truck"])
        if truck not in per:
            raise ReplayError(f"an event names truck {truck}, which is not in the fleet")
        if per[truck] and e["t_s"] < per[truck][-1]["t_s"]:
            raise ReplayError(f"the events of truck {truck} are not in time order at t = {e['t_s']}")
        per[truck].append(e)
    return per


_LOADED = {"load": 0, "haul": 1, "dump": 1, "return": 0}


def _leg_extra(extra: PathExtra, line: np.ndarray, loaded: bool) -> np.ndarray:
    k = len(extra.channels)
    cum = np.asarray(extra.cumulative(line, loaded), dtype=float)
    if cum.shape != (len(line), k):
        raise ReplayError(f"an extra channel set has the shape {cum.shape}, expected {(len(line), k)}")
    if not np.isfinite(cum).all():
        raise ReplayError("an extra channel is not finite along a route")
    return cum


def truck_positions(
    bundle: dict, cyclelog: list[dict], times: np.ndarray, extra: PathExtra | None = None
) -> np.ndarray:
    """(len(times), n_trucks, 4 + k): x, y, z in m, the loaded flag and the k extra channels, trucks in fleet order (FR-007-48, FR-007-49)."""
    nodes, adj = _geometry(bundle)
    times = np.asarray(times, dtype=float)
    per = _truck_events(bundle, cyclelog)
    n_extra = len(extra.channels) if extra is not None else 0
    out = np.zeros((len(times), len(per), 4 + n_extra))
    for col, (truck, evs) in enumerate(per.items()):
        start = int(next(t["start_loader"] for t in bundle["fleet"] if int(t["id"]) == truck))
        node_at = [start] + [int(e["node"]) for e in evs]
        t_at = np.array([-math.inf] + [float(e["t_s"]) for e in evs])
        loaded_at = [0] + [_LOADED.get(e["event"], 0) for e in evs]
        routes: dict[int, np.ndarray] = {}
        for k in range(1, len(node_at)):
            if node_at[k] == node_at[k - 1]:
                continue
            if k == 1:
                raise ReplayError(
                    f"truck {truck} is first recorded at node {node_at[1]}, not at its start node {node_at[0]}: no departure was recorded"
                )
            line = _route(adj, node_at[k - 1], node_at[k])
            if line is None:
                raise ReplayError(
                    f"truck {truck} is recorded moving from node {node_at[k - 1]} to node {node_at[k]}, and no route reaches it"
                )
            routes[k] = line
        base_at = np.zeros((len(node_at), n_extra))  # the extra value accumulated when the truck is at event i
        leg_cum: dict[int, np.ndarray] = {}
        if extra is not None:
            for k in range(1, len(node_at)):
                base_at[k] = base_at[k - 1]
                if k in routes:
                    leg_cum[k] = _leg_extra(extra, routes[k], bool(loaded_at[k - 1]))
                    base_at[k] = base_at[k - 1] + leg_cum[k][-1]
        idx = np.searchsorted(t_at, times, side="right") - 1
        for row, t in enumerate(times):
            i = int(idx[row])
            pos = nodes[node_at[i]]
            if (i + 1) in routes:
                span = t_at[i + 1] - t_at[i]
                pos = _along(routes[i + 1], (t - t_at[i]) / span if span > 0 else 1.0)
            out[row, col, :3] = pos
            out[row, col, 3] = loaded_at[i]
            if extra is not None:
                val = base_at[i].copy()
                if (i + 1) in routes:
                    line = routes[i + 1]
                    seg = np.linalg.norm(np.diff(line, axis=0), axis=1)
                    arc = np.concatenate([[0.0], np.cumsum(seg)])
                    frac = (t - t_at[i]) / span if span > 0 else 1.0
                    s = min(max(frac, 0.0), 1.0) * arc[-1]
                    val = val + np.array([np.interp(s, arc, leg_cum[i + 1][:, c]) for c in range(n_extra)])
                out[row, col, 4:] = val
    return out


def _check(bundle: dict, t0_s: float, window_s: float, fps: float, max_payload_bytes: int) -> int:
    horizon = float(bundle["horizon_s"])
    if not (isinstance(max_payload_bytes, int) and 0 < max_payload_bytes <= MAX_SHARD_BYTES):
        raise ReplayError(f"a shard holds at most {MAX_SHARD_BYTES} bytes (10 x 10^6, FR-016-19)")
    if not (math.isfinite(fps) and 0 < fps <= MAX_FPS):
        raise ReplayError(f"the frame rate must be in (0, {MAX_FPS:g}] frames per second")
    if not (
        math.isfinite(t0_s) and math.isfinite(window_s) and t0_s >= 0 and window_s > 0 and t0_s + window_s <= horizon
    ):
        raise ReplayError(f"the window [{t0_s}, {t0_s + window_s}] s is not inside the recorded shift [0, {horizon}] s")
    return math.floor(window_s * fps + 1e-9) + 1


def _quantise(block: np.ndarray, names: tuple | list = CHANNELS) -> tuple[bytes, list[dict[str, Any]]]:
    """The raw16 payload (frame, item, channel order) of a block and the channel ranges its codes map onto."""
    channels = []
    codes = np.zeros(block.shape, dtype="<u2")
    for k, (name, unit) in enumerate(names):
        lo, hi = float(block[:, :, k].min()), float(block[:, :, k].max())
        if hi <= lo:
            hi = lo + 1.0  # a flat channel: every code is 0 and decodes to `lo`
        codes[:, :, k] = np.rint((block[:, :, k] - lo) / (hi - lo) * CODES).astype("<u2")
        channels.append({"name": name, "unit": unit, "min": lo, "max": hi})
    return codes.tobytes(), channels


def build_replay(
    bundle: dict,
    events: list[dict],
    *,
    t0_s: float,
    window_s: float,
    fps: float,
    seed: int,
    solver: dict[str, str],
    max_payload_bytes: int = MAX_SHARD_BYTES,
    extra: PathExtra | None = None,
) -> Replay:
    """The replay of one window of a recorded shift: shards of at most `max_payload_bytes` and the replay manifest."""
    frames = _check(bundle, t0_s, window_s, fps, max_payload_bytes)
    items = len(bundle["fleet"])
    names = list(CHANNELS) + (list(extra.channels) if extra is not None else [])
    per_frame = items * len(names) * 2
    if per_frame > max_payload_bytes:
        raise ReplayError("one frame is larger than the shard limit")
    block = truck_positions(bundle, events, t0_s + np.arange(frames) / fps, extra=extra)
    if extra is not None and extra.reset_at_start:
        block[:, :, 4:] -= block[0:1, :, 4:]
    bbox = {
        "min": [float(block[:, :, k].min()) for k in range(3)],
        "max": [float(block[:, :, k].max()) for k in range(3)],
    }
    per_shard = max_payload_bytes // per_frame
    shards: list[tuple[dict[str, Any], bytes]] = []
    entries: list[dict[str, Any]] = []
    for n, start in enumerate(range(0, frames, per_shard)):
        part = block[start : start + per_shard]
        payload, channels = _quantise(part, names)
        digest = hashlib.sha256(payload).hexdigest()
        header = {
            "document": "replay-shard-header",
            "schema_version": "1.0",
            "kind": "pose",
            "encoding": "raw16",
            "code_type": "uint16",
            "code_range": {"min": 0, "max": CODES},
            "fps": float(fps),
            "frames": {"start": start, "count": int(part.shape[0])},
            "items": items,
            "channels": channels,
            "bbox_m": bbox,
            "payload": {"path": f"shard-{n:03d}.bin", "bytes": len(payload), "sha256": digest},
        }
        shards.append((header, payload))
        entries.append(
            {
                "header": f"shards/shard-{n:03d}.json",
                "payload": f"shards/shard-{n:03d}.bin",
                "bytes": len(payload),
                "sha256": digest,
                "frames": {"start": start, "count": int(part.shape[0])},
            }
        )
    manifest = {
        "document": "replay-manifest",
        "schema_version": "1.0",
        "kind": "pose",
        "units": "m",
        "bbox_m": bbox,
        "fps": float(fps),
        "frames": frames,
        "items": items,
        "code_type": "uint16",
        "solver": dict(solver),
        "seed": int(seed),
        "shards": entries,
    }
    return Replay(manifest=manifest, shards=shards)


def write_replay(replay: Replay, out_dir: Path) -> list[str]:
    """Writes `replay-manifest.json` and `shards/shard-<n>.json|bin`; returns the paths relative to `out_dir`."""
    out_dir = Path(out_dir)
    (out_dir / "shards").mkdir(parents=True, exist_ok=True)
    written: list[str] = []
    for (header, payload), entry in zip(replay.shards, replay.manifest["shards"], strict=True):
        (out_dir / entry["payload"]).write_bytes(payload)
        (out_dir / entry["header"]).write_text(
            json.dumps(header, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n"
        )
        written += [entry["header"], entry["payload"]]
    (out_dir / "replay-manifest.json").write_text(
        json.dumps(replay.manifest, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n"
    )
    return ["replay-manifest.json", *written]


def main(argv: list[str] | None = None) -> int:
    """`python -m pitstudio_pipeline.haulage.replay_shard`: the replay of one A1 shift of the recipe (FR-007-48)."""
    import argparse
    import shutil

    import yaml

    from . import a1_run
    from .adapter import load_pin, run_shift

    ap = argparse.ArgumentParser(description=main.__doc__)
    ap.add_argument("--recipe", type=Path, required=True)
    ap.add_argument("--data-root", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--work", type=Path, required=True, help="scratch folder for the bundle (removed afterwards)")
    ap.add_argument("--dispatcher", default="nearest")
    ap.add_argument("--fleet", type=int, default=12)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--start-s", type=float, default=3600.0, help="window start, after the warm-up hour")
    ap.add_argument("--window-s", type=float, default=1800.0)
    ap.add_argument("--fps", type=float, default=2.0)
    a = ap.parse_args(argv)
    params = yaml.safe_load(a.recipe.read_text(encoding="utf-8"))["stages"][0]["params"]
    geo = json.loads((a.data_root / params["inputs"]["road_network"]).read_text(encoding="utf-8"))
    scenario = dict(params["scenario"])
    # recipe keys are lower-case with underscores (bench_road); the road classes of the network file are bench-road: both are given
    limits = scenario["speed_limit_kmh"]
    scenario["speed_limit_kmh"] = {**limits, **{k.replace("_", "-"): v for k, v in limits.items()}}
    bundle = a1_run.design_bundle(geo, scenario, a.fleet, a.dispatcher)
    a.work.mkdir(parents=True, exist_ok=True)
    try:
        path = a.work / f"{a.dispatcher}-{a.fleet}.json"
        path.write_text(json.dumps(bundle), encoding="utf-8")
        result = run_shift(path, seed=a.seed)
    finally:
        shutil.rmtree(a.work, ignore_errors=True)
    pin = load_pin(None)
    replay = build_replay(
        bundle,
        result.cyclelog,
        t0_s=a.start_s,
        window_s=a.window_s,
        fps=a.fps,
        seed=a.seed,
        solver={"name": pin["package"], "version": pin["version"]},
    )
    for rel in write_replay(replay, a.out):
        print(rel)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
