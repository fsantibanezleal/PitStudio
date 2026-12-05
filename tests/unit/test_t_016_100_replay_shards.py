"""T-016-100 - FR-016-41, FR-016-42, FR-016-43: the replay writer for particle, point, pose and field shards.

Oracles: the affine decoder of DC-018-03 written out below (value = min + code / 65535 * (max - min)), the byte-length
rule of FR-018-45 (frames x items x channels x 2 for raw16, x 4 for Float32), the 10 x 10^6 byte limit of FR-016-19 and the
schema `contracts/replay-shard.schema.json`. No expected value is built with the code under test.

Expected public API (module `pitstudio.export.replay_shards`):

    ShardError                         ValueError raised for every refusal
    MAX_SHARD_BYTES = 10_000_000
    build_item_replay(kind, block, channels, *, fps, seed, solver, max_payload_bytes=MAX_SHARD_BYTES) -> Replay
        kind in pose, particle, point; block (frames, items, channels) finite floats; channels: list of (name, unit).
    build_field_replay(kind, block, channels, *, fps, bbox_m, max_payload_bytes=MAX_SHARD_BYTES) -> Replay
        block (frames, rows, cols, channels), NaN allowed as the no-data value; manifest is None.
    Replay.manifest (dict or None), Replay.shards: list of (header dict, payload bytes)
    write_replay(replay, out_dir) -> list of relative paths (replay-manifest.json when a manifest exists, shards/shard-NNN.json|bin)
    decode_item_shard(header, payload) -> float array (frames, items, channels)
    decode_field_shard(header, payload) -> float32 array (frames, rows, cols, channels)
    check_shard(header, payload) and check_replay(manifest, shards)   raise ShardError
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from pitstudio.export import replay_shards as rs  # noqa: E402

SCHEMA = json.loads((ROOT / "contracts" / "replay-shard.schema.json").read_text(encoding="utf-8"))
SOLVER = {"name": "warp", "version": "1.17.0"}


def _validator(defname: str):
    from jsonschema import Draft202012Validator

    return Draft202012Validator({"$ref": f"#/$defs/{defname}", "$defs": SCHEMA["$defs"]})


def _block(frames=7, items=5, channels=3, seed=3):
    rng = np.random.default_rng(seed)
    return rng.uniform(-40.0, 120.0, (frames, items, channels))


CH = [("x", "m"), ("y", "m"), ("z", "m")]


def test_particle_shard_header_validates_and_length_is_frames_items_channels_times_two():
    block = _block()
    rep = rs.build_item_replay("particle", block, CH, fps=10.0, seed=10, solver=SOLVER)
    _validator("replay_manifest").validate(rep.manifest)
    assert len(rep.shards) == 1
    header, payload = rep.shards[0]
    _validator("shard_header").validate(header)
    assert len(payload) == 7 * 5 * 3 * 2 == header["payload"]["bytes"]
    assert header["kind"] == "particle" and header["encoding"] == "raw16" and header["code_type"] == "uint16"
    assert header["payload"]["sha256"] == hashlib.sha256(payload).hexdigest()
    assert rep.manifest["frames"] == 7 and rep.manifest["items"] == 5 and rep.manifest["seed"] == 10


def test_decoded_values_are_within_half_a_quantisation_step_of_the_input():
    block = _block(frames=6, items=9)
    header, payload = rs.build_item_replay("point", block, CH, fps=1.0, seed=0, solver=SOLVER).shards[0]
    codes = np.frombuffer(payload, dtype="<u2").reshape(6, 9, 3).astype(float)
    for k, ch in enumerate(header["channels"]):
        lo, hi = ch["min"], ch["max"]
        decoded = lo + codes[:, :, k] / 65535.0 * (hi - lo)
        assert np.abs(decoded - block[:, :, k]).max() <= (hi - lo) / 65535.0 / 2 + 1e-9
    assert header["code_range"] == {"min": int(codes.min()), "max": int(codes.max())}
    dec = rs.decode_item_shard(header, payload)
    assert dec.shape == (6, 9, 3)
    assert np.abs(dec - block).max() <= max(c["max"] - c["min"] for c in header["channels"]) / 65535.0 / 2 + 1e-9


def test_a_large_block_splits_into_shards_of_at_most_the_limit_in_frame_order():
    block = _block(frames=23, items=4, channels=3)
    per_frame = 4 * 3 * 2
    rep = rs.build_item_replay("particle", block, CH, fps=5.0, seed=1, solver=SOLVER, max_payload_bytes=per_frame * 5)
    counts = [h["frames"]["count"] for h, _ in rep.shards]
    starts = [h["frames"]["start"] for h, _ in rep.shards]
    assert counts == [5, 5, 5, 5, 3] and starts == [0, 5, 10, 15, 20]
    assert all(len(p) <= per_frame * 5 for _, p in rep.shards)
    assert [e["frames"] for e in rep.manifest["shards"]][1] == {"start": 5, "count": 5}
    back = np.concatenate([rs.decode_item_shard(h, p) for h, p in rep.shards])
    assert np.abs(back - block).max() < 0.01 * 160.0
    rs.check_replay(rep.manifest, rep.shards)


def test_a_flat_channel_decodes_to_its_value_and_ranges_are_per_shard():
    block = _block(frames=4, items=3)
    block[:, :, 2] = 7.5
    header, payload = rs.build_item_replay("pose", block, CH, fps=2.0, seed=0, solver=SOLVER).shards[0]
    assert np.allclose(rs.decode_item_shard(header, payload)[:, :, 2], 7.5)
    _validator("shard_header").validate(header)


@pytest.mark.parametrize("bad", [np.nan, np.inf, -np.inf])
def test_a_non_finite_value_is_refused_never_quantised(bad):
    block = _block()
    block[2, 3, 1] = bad
    with pytest.raises(rs.ShardError, match="non-finite"):
        rs.build_item_replay("particle", block, CH, fps=10.0, seed=0, solver=SOLVER)


def test_hostile_arguments_are_refused():
    ok = _block()
    with pytest.raises(rs.ShardError):
        rs.build_item_replay("field", ok, CH, fps=10.0, seed=0, solver=SOLVER)  # a field is not an item kind
    with pytest.raises(rs.ShardError):
        rs.build_item_replay("particle", ok[:0], CH, fps=10.0, seed=0, solver=SOLVER)  # no frames
    with pytest.raises(rs.ShardError):
        rs.build_item_replay("particle", ok, CH[:2], fps=10.0, seed=0, solver=SOLVER)  # channel count differs
    with pytest.raises(rs.ShardError):
        rs.build_item_replay("particle", ok, CH, fps=0.0, seed=0, solver=SOLVER)
    with pytest.raises(rs.ShardError, match="one frame"):
        rs.build_item_replay("particle", ok, CH, fps=10.0, seed=0, solver=SOLVER, max_payload_bytes=29)
    with pytest.raises(rs.ShardError, match="10"):
        rs.build_item_replay("particle", ok, CH, fps=10.0, seed=0, solver=SOLVER, max_payload_bytes=10_000_001)


def test_field_tiles_are_float32_with_grid_nan_nodata_and_split_by_frames():
    rng = np.random.default_rng(5)
    block = rng.uniform(0.0, 12.0, (6, 4, 5, 1)).astype("float32")
    block[1, 0, 0, 0] = np.nan
    bbox = {"min": [100.0, 200.0, 0.0], "max": [200.0, 280.0, 12.0]}
    rep = rs.build_field_replay("field", block, [("depth", "m")], fps=2.0, bbox_m=bbox, max_payload_bytes=4 * 5 * 4 * 2)
    assert rep.manifest is None
    assert [h["frames"]["count"] for h, _ in rep.shards] == [2, 2, 2]
    for header, payload in rep.shards:
        _validator("shard_header").validate(header)
        assert header["kind"] == "field" and header["encoding"] == "float32" and "code_type" not in header
        assert header["grid"] == {"width": 5, "height": 4} and header["items"] == 20
        assert len(payload) == header["frames"]["count"] * 20 * 1 * 4
    dec = np.concatenate([rs.decode_field_shard(h, p) for h, p in rep.shards])
    assert dec.shape == (6, 4, 5, 1)
    assert int(np.isnan(dec).sum()) == 1 and np.isnan(dec[1, 0, 0, 0])
    assert np.array_equal(np.nan_to_num(dec, nan=-1.0), np.nan_to_num(block, nan=-1.0))


def test_a_field_with_an_infinite_value_is_refused():
    block = np.zeros((1, 3, 3, 1), dtype="float32")
    block[0, 1, 1, 0] = np.inf
    with pytest.raises(rs.ShardError, match="infinite"):
        rs.build_field_replay(
            "field", block, [("dz", "m")], fps=1.0, bbox_m={"min": [0, 0, -1], "max": [3, 3, 1]}
        )


def test_write_replay_writes_manifest_headers_and_payloads_that_check(tmp_path):
    rep = rs.build_item_replay("particle", _block(frames=9), CH, fps=4.0, seed=2, solver=SOLVER, max_payload_bytes=30 * 4)
    written = rs.write_replay(rep, tmp_path)
    assert "replay-manifest.json" in written and "shards/shard-000.bin" in written
    manifest = json.loads((tmp_path / "replay-manifest.json").read_text(encoding="utf-8"))
    shards = []
    for e in manifest["shards"]:
        header = json.loads((tmp_path / e["header"]).read_text(encoding="utf-8"))
        shards.append((header, (tmp_path / e["payload"]).read_bytes()))
    rs.check_replay(manifest, shards)


def _good():
    rep = rs.build_item_replay("particle", _block(frames=6), CH, fps=4.0, seed=2, solver=SOLVER, max_payload_bytes=36 * 3)
    return rep.manifest, [(dict(h), p) for h, p in rep.shards]


def test_check_rejects_a_payload_of_the_wrong_length():
    manifest, shards = _good()
    header, payload = shards[0]
    with pytest.raises(rs.ShardError, match="length"):
        rs.check_shard(header, payload[:-2])


def test_check_rejects_a_code_outside_the_declared_range():
    manifest, shards = _good()
    header, payload = shards[0]
    codes = np.frombuffer(payload, dtype="<u2")
    header["code_range"] = {"min": int(codes.min()), "max": int(codes.max()) - 1}
    with pytest.raises(rs.ShardError, match="code range"):
        rs.check_shard(header, payload)


def test_check_rejects_a_digest_that_differs():
    manifest, shards = _good()
    header, payload = shards[0]
    flipped = bytes([payload[0] ^ 1]) + payload[1:]
    with pytest.raises(rs.ShardError, match="SHA-256"):
        rs.check_shard(header, flipped)


def test_check_rejects_a_header_the_schema_refuses_and_a_payload_over_ten_megabytes():
    manifest, shards = _good()
    header, payload = shards[0]
    bad = dict(header)
    bad["kind"] = "mesh"
    with pytest.raises(rs.ShardError, match="schema"):
        rs.check_shard(bad, payload)
    big = dict(header)
    big["payload"] = {**header["payload"], "bytes": 10_000_001}
    with pytest.raises(rs.ShardError):
        rs.check_shard(big, payload)


def test_check_replay_rejects_gaps_in_the_frames_and_a_manifest_digest_that_differs():
    manifest, shards = _good()
    gappy = json.loads(json.dumps(manifest))
    gappy["shards"][1]["frames"]["start"] += 1
    with pytest.raises(rs.ShardError, match="contiguous"):
        rs.check_replay(gappy, shards)
    wrong = json.loads(json.dumps(manifest))
    wrong["shards"][0]["sha256"] = "0" * 64
    with pytest.raises(rs.ShardError, match="SHA-256"):
        rs.check_replay(wrong, shards)
    short = json.loads(json.dumps(manifest))
    short["frames"] += 1
    with pytest.raises(rs.ShardError, match="contiguous"):
        rs.check_replay(short, shards)
