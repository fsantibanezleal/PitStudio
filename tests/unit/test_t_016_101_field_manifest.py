"""T-016-101 - FR-016-44, FR-016-42: the replay manifest of a field replay, written from the tiles on disk (schema version 1.1 of DC-018-03).

Oracles: the schema `contracts/replay-shard.schema.json` (manifest definition, kind `field`, no code type, schema_version 1.1), SHA-256 of the
payload bytes by `hashlib`, hand arithmetic on frame counts, the replay checker of FR-016-43.

Expected API (module `pitstudio.export.replay_shards`):
    write_field_manifest(out_dir, headers, *, solver, seed, name="replay-manifest.json") -> dict
        `headers`: header paths relative to `out_dir` (payloads sit beside them as the headers say); writes and returns the manifest.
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
BBOX = {"min": [-10.0, -20.0, 0.0], "max": [30.0, 20.0, 5.0]}


def _validator():
    from jsonschema import Draft202012Validator

    return Draft202012Validator({"$ref": "#/$defs/replay_manifest", "$defs": SCHEMA["$defs"]})


def _tiles(tmp_path, frames=5, per_shard=2):
    block = np.random.default_rng(2).uniform(0, 3, (frames, 4, 6, 1)).astype("float32")
    rep = rs.build_field_replay("field", block, [("depth", "m")], fps=0.5, bbox_m=BBOX, max_payload_bytes=4 * 6 * 4 * per_shard)
    rs.write_replay(rep, tmp_path, stem="fld")
    return [f"shards/fld-{n:03d}.json" for n in range(len(rep.shards))], rep


def test_the_manifest_validates_and_describes_the_tiles(tmp_path):
    heads, rep = _tiles(tmp_path)
    manifest = rs.write_field_manifest(tmp_path, heads, solver=SOLVER, seed=7)
    _validator().validate(manifest)
    assert manifest["kind"] == "field" and manifest["schema_version"] == "1.1" and "code_type" not in manifest
    assert manifest["frames"] == 5 and manifest["items"] == 24 and manifest["fps"] == 0.5 and manifest["seed"] == 7
    assert manifest["bbox_m"] == BBOX and manifest["units"] == "m"
    assert [e["frames"] for e in manifest["shards"]] == [{"start": 0, "count": 2}, {"start": 2, "count": 2}, {"start": 4, "count": 1}]
    for e, (h, payload) in zip(manifest["shards"], rep.shards, strict=True):
        assert e["sha256"] == hashlib.sha256(payload).hexdigest() and e["bytes"] == len(payload)
        assert (tmp_path / e["header"]).is_file() and (tmp_path / e["payload"]).read_bytes() == payload
    on_disk = json.loads((tmp_path / "replay-manifest.json").read_text(encoding="utf-8"))
    assert on_disk == manifest


def test_the_manifest_passes_the_replay_check(tmp_path):
    heads, _ = _tiles(tmp_path)
    manifest = rs.write_field_manifest(tmp_path, heads, solver=SOLVER, seed=0)
    shards = [(json.loads((tmp_path / e["header"]).read_text(encoding="utf-8")), (tmp_path / e["payload"]).read_bytes()) for e in manifest["shards"]]
    rs.check_replay(manifest, shards)


def test_the_file_name_is_the_callers(tmp_path):
    heads, _ = _tiles(tmp_path)
    rs.write_field_manifest(tmp_path, heads, solver=SOLVER, seed=0, name="replay-manifest-dz.json")
    assert (tmp_path / "replay-manifest-dz.json").is_file() and not (tmp_path / "replay-manifest.json").exists()


def test_an_item_shard_header_is_refused(tmp_path):
    rep = rs.build_item_replay("particle", np.zeros((2, 3, 3)) + np.arange(3), [("x", "m"), ("y", "m"), ("z", "m")], fps=1.0, seed=0, solver=SOLVER)
    rs.write_replay(rep, tmp_path)
    with pytest.raises(rs.ShardError, match="field"):
        rs.write_field_manifest(tmp_path, ["shards/shard-000.json"], solver=SOLVER, seed=0)


def test_tiles_that_do_not_start_at_zero_or_leave_a_gap_are_refused(tmp_path):
    heads, _ = _tiles(tmp_path)
    with pytest.raises(rs.ShardError, match="contiguous"):
        rs.write_field_manifest(tmp_path, heads[1:], solver=SOLVER, seed=0)
    with pytest.raises(rs.ShardError, match="contiguous"):
        rs.write_field_manifest(tmp_path, [heads[0], heads[2]], solver=SOLVER, seed=0)


def test_no_tile_or_a_missing_payload_is_refused(tmp_path):
    with pytest.raises(rs.ShardError):
        rs.write_field_manifest(tmp_path, [], solver=SOLVER, seed=0)
    heads, _ = _tiles(tmp_path)
    (tmp_path / "shards" / "fld-000.bin").unlink()
    with pytest.raises(rs.ShardError, match="payload"):
        rs.write_field_manifest(tmp_path, heads, solver=SOLVER, seed=0)
