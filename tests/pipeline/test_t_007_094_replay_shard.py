# ruff: noqa: E501, PT018
"""T-007-094: the A1 haulage run exports the truck positions of one shift as 16-bit replay shards (FR-007-48, FR-016-19, DC-018-03).

Requirements: FR-007-48, FR-016-19, FR-018-45.

Spec: specs/007-haulage-dispatch/spec.md FR-007-48 (the positions of every truck over a window of a recorded shift are exported as replay shards of at most 10 x 10^6 bytes, quantised to 16 bits over the bounding box of the data, listed by a replay manifest with the SHA-256 of every payload; the positions are the recorded
engine events (the cycle log: arrive at a loader, depart loaded, arrive at the dump, depart empty) interpolated along the road segments, never invented: a recorded move between two nodes that no segment joins is refused) and the contracts `replay-shard.schema.json` (`$defs/shard_header`, `$defs/replay_manifest`).

Oracles: a hand-built two-node network with a hand-written event list (positions by linear interpolation along one segment, computed by hand: halfway at 50 m after a 20 s leg of 10 s elapsed), an independent affine decoder written in this file, the byte arithmetic frames x items x channels x 2,
and the engine itself: at every recorded cycle event of a real traffic-mode shift of the oracle family the truck stands on the node the event names.

Expected API, module `pitstudio_pipeline.haulage.replay_shard`:
    ReplayError(ValueError)
    truck_positions(bundle, cyclelog, times) -> numpy array (len(times), n_trucks, 4): x, y, z in m and the loaded flag (1 from the departure loaded to the departure empty), trucks in fleet order
    build_replay(bundle, cyclelog, *, t0_s, window_s, fps, seed, solver (a dict with the slug `name` and the `version`), max_payload_bytes=10_000_000) -> Replay with `.manifest` (a replay manifest), `.shards` (a list of (header dict, payload bytes))
    write_replay(replay, out_dir) -> list of written paths relative to out_dir: `replay-manifest.json`, `shards/shard-<n>.json` and `shards/shard-<n>.bin`
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "support"))
import p007_kit as kit
from pitstudio_pipeline.haulage import oracles
from pitstudio_pipeline.haulage.adapter import run_shift
from pitstudio_pipeline.haulage.replay_shard import ReplayError, build_replay, truck_positions, write_replay

HEADER = kit.schema_validator("replay-shard", "shard_header")
MANIFEST = kit.schema_validator("replay-shard", "replay_manifest")

SOLVER = {"name": "minehaulsim", "version": "0.12.1"}  # the schema asks for a slug and a version
A, B, C = [0.0, 0.0, 0.0], [100.0, 0.0, 10.0], [100.0, 50.0, 10.0]


def bundle(trucks=(1,)):
    nodes = [
        {"id": 1, "kind": "face", "pos_m": A},
        {"id": 2, "kind": "dump", "pos_m": B},
        {"id": 3, "kind": "waypoint", "pos_m": C},
        {"id": 4, "kind": "waypoint", "pos_m": [500.0, 500.0, 0.0]},  # joined to no segment
    ]
    seg = lambda i, a, b, pa, pb: {"id": i, "a": a, "b": b, "polyline_m": [pa, pb]}  # noqa: E731
    return {
        "network": {"nodes": nodes, "segments": [seg(1, 1, 2, A, B), seg(2, 2, 3, B, C)]},
        "fleet": [{"id": t, "truck_class": "X", "start_loader": 1} for t in trucks],
        "horizon_s": 100.0,
    }


def ev(t, event, node, truck=1):
    return {"t_s": float(t), "truck": truck, "node": node, "event": event, "payload_t": 0.0}


EVENTS = [ev(0, "load", 1), ev(10, "haul", 1), ev(30, "dump", 2), ev(40, "return", 2), ev(60, "load", 1)]


def decode(header, payload):
    """Independent affine decoder of a raw16 shard: min + (code - code_min) * (max - min) / (code_max - code_min)."""
    dtype = "<i2" if header["code_type"] == "int16" else "<u2"
    codes = np.frombuffer(payload, dtype=dtype).astype(np.float64)
    codes = codes.reshape(header["frames"]["count"], header["items"], len(header["channels"]))
    lo, hi = header["code_range"]["min"], header["code_range"]["max"]
    out = np.empty_like(codes)
    for k, ch in enumerate(header["channels"]):
        out[:, :, k] = ch["min"] + (codes[:, :, k] - lo) * (ch["max"] - ch["min"]) / (hi - lo)
    return out


def test_positions_follow_the_recorded_events_along_the_segments():
    times = np.array([0, 5, 10, 20, 30, 35, 40, 50, 60, 70], dtype=float)
    p = truck_positions(bundle(), EVENTS, times)
    assert p.shape == (10, 1, 4)
    assert p[:, 0, 0].tolist() == pytest.approx([0, 0, 0, 50, 100, 100, 100, 50, 0, 0])
    assert p[:, 0, 2].tolist() == pytest.approx([0, 0, 0, 5, 10, 10, 10, 5, 0, 0])
    assert p[:, 0, 3].tolist() == [0, 0, 1, 1, 1, 1, 0, 0, 0, 0]


def test_a_recorded_move_to_a_node_that_no_route_reaches_is_refused_not_invented():
    events = [ev(0, "load", 1), ev(10, "haul", 1), ev(30, "dump", 4)]
    with pytest.raises(ReplayError, match="route"):
        truck_positions(bundle(), events, np.array([0.0, 20.0]))


def test_an_event_of_a_truck_outside_the_fleet_or_out_of_time_order_is_refused():
    with pytest.raises(ReplayError, match="truck"):
        truck_positions(bundle(), [ev(0, "load", 1, truck=9)], np.array([0.0]))
    with pytest.raises(ReplayError, match="order"):
        truck_positions(bundle(), [ev(10, "haul", 1), ev(5, "haul", 1)], np.array([0.0]))


def test_trucks_are_in_fleet_order_and_each_follows_its_own_events():
    events = [*EVENTS, ev(0, "load", 1, truck=2), ev(10, "haul", 1, truck=2)]
    p = truck_positions(bundle((1, 2)), sorted(events, key=lambda e: (e["t_s"], e["truck"])), np.array([20.0]))
    assert p.shape == (1, 2, 4)
    assert p[0, 0, 0] == pytest.approx(50.0)  # truck 1 is halfway
    assert p[0, 1, 0] == pytest.approx(0.0)  # truck 2 has no later event: it stays at the node of its last event


def test_the_shard_is_16_bit_quantised_over_the_data_range_and_checks_against_its_digest(tmp_path):
    r = build_replay(bundle(), EVENTS, t0_s=0.0, window_s=60.0, fps=2.0, seed=0, solver=SOLVER)
    assert len(r.shards) == 1
    header, payload = r.shards[0]
    assert not list(HEADER.iter_errors(header))
    assert not list(MANIFEST.iter_errors(r.manifest))
    assert header["kind"] == "pose" and header["encoding"] == "raw16" and header["fps"] == 2.0
    assert [c["name"] for c in header["channels"]] == ["x", "y", "z", "loaded"]
    assert header["frames"] == {"start": 0, "count": 121}
    assert len(payload) == 121 * 1 * 4 * 2 == header["payload"]["bytes"]
    assert hashlib.sha256(payload).hexdigest() == header["payload"]["sha256"] == r.manifest["shards"][0]["sha256"]
    # decoding is within half a code step of the exact positions
    exact = truck_positions(bundle(), EVENTS, np.arange(121) / 2.0)
    got = decode(header, payload)
    for k, ch in enumerate(header["channels"]):
        half_step = (ch["max"] - ch["min"]) / 65535 / 2 + 1e-12
        assert np.abs(got[:, :, k] - exact[:, :, k]).max() <= half_step
    # codes stay inside the declared code range
    codes = np.frombuffer(payload, dtype="<u2")
    assert codes.min() >= header["code_range"]["min"] and codes.max() <= header["code_range"]["max"]


def test_a_shard_never_exceeds_the_byte_limit_and_the_shards_cover_the_window_in_order():
    r = build_replay(bundle(), EVENTS, t0_s=0.0, window_s=60.0, fps=2.0, seed=0, solver=SOLVER, max_payload_bytes=400)
    assert len(r.shards) > 1
    start = 0
    for (header, payload), entry in zip(r.shards, r.manifest["shards"], strict=True):
        assert len(payload) <= 400
        assert header["frames"]["start"] == start == entry["frames"]["start"]
        start += header["frames"]["count"]
    assert start == 121 == r.manifest["frames"]
    assert not list(MANIFEST.iter_errors(r.manifest))
    whole = build_replay(bundle(), EVENTS, t0_s=0.0, window_s=60.0, fps=2.0, seed=0, solver=SOLVER)
    joined = np.concatenate([decode(h, p) for h, p in r.shards])
    assert joined.shape == decode(*whole.shards[0]).shape
    # each shard quantises over its own range, so compare to the exact values within the coarser of the two steps
    exact = truck_positions(bundle(), EVENTS, np.arange(121) / 2.0)
    assert np.abs(joined[:, :, 0] - exact[:, :, 0]).max() <= 100 / 65535 / 2 + 1e-9


def test_the_production_limit_is_ten_million_bytes():
    with pytest.raises(ReplayError, match="10"):
        build_replay(
            bundle(), EVENTS, t0_s=0.0, window_s=60.0, fps=2.0, seed=0, solver=SOLVER, max_payload_bytes=10_000_001
        )


def test_a_window_outside_the_recorded_shift_or_with_a_bad_rate_is_refused():
    for kwargs in ({"t0_s": -1.0}, {"window_s": 0.0}, {"window_s": 500.0}, {"fps": 0.0}, {"fps": 1000.0}):
        args = {"t0_s": 0.0, "window_s": 60.0, "fps": 2.0, "seed": 0, "solver": "s", **kwargs}
        with pytest.raises(ReplayError):
            build_replay(bundle(), EVENTS, **args)


def test_the_files_are_written_with_the_manifest_naming_every_shard(tmp_path):
    r = build_replay(bundle(), EVENTS, t0_s=0.0, window_s=60.0, fps=2.0, seed=0, solver=SOLVER, max_payload_bytes=400)
    written = write_replay(r, tmp_path)
    assert "replay-manifest.json" in written
    manifest = json.loads((tmp_path / "replay-manifest.json").read_text(encoding="utf-8"))
    for entry in manifest["shards"]:
        assert (tmp_path / entry["header"]).is_file() and (tmp_path / entry["payload"]).is_file()
        assert hashlib.sha256((tmp_path / entry["payload"]).read_bytes()).hexdigest() == entry["sha256"]
        assert entry["payload"] in written and entry["header"] in written
    assert manifest["document"] == "replay-manifest" and manifest["seed"] == 0


def test_on_a_real_shift_every_truck_stands_on_the_node_each_recorded_event_names(tmp_path):
    b = oracles.exponential_family_bundle(3, profile="engine", horizon_s=7200.0, warmup_s=0.0)
    path = tmp_path / "family.json"
    path.write_text(json.dumps(b), encoding="utf-8")
    run = run_shift(path, seed=0)
    nodes = {n["id"]: n["pos_m"] for n in b["network"]["nodes"]}
    assert run.cyclelog
    for e in run.cyclelog:
        p = truck_positions(b, run.cyclelog, np.array([e["t_s"]]))
        row = [t["id"] for t in b["fleet"]].index(e["truck"])
        assert p[0, row, :3].tolist() == pytest.approx(nodes[e["node"]], abs=1e-6), e
    r = build_replay(b, run.cyclelog, t0_s=1800.0, window_s=600.0, fps=2.0, seed=0, solver=SOLVER)
    assert r.manifest["items"] == 3 and r.manifest["frames"] == 1201
    assert not list(MANIFEST.iter_errors(r.manifest))
