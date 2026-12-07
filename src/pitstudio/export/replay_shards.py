# ruff: noqa: E501
"""The replay writer for particle, point, pose and field shards (FR-016-41, FR-016-42, FR-016-43; DC-018-03, DC-005-04).

Item shards (`pose`, `particle`, `point`): a block (frames, items, channels) is quantised per shard and per channel onto the 65,536
`uint16` codes, affinely over [min, max] of that channel in that shard (the value of code c is min + c / 65535 x (max - min); the largest
error of a value is half a step, (max - min) / 65535 / 2), written little-endian in frame, item, channel order. A non-finite value is
refused: nothing is quantised that has no value.

Field tiles (`field`): a block (frames, rows, cols, channels) written as little-endian Float32 in frame, row, column, channel order, rows
ascending in y from the south edge of `bbox_m` and columns ascending in x from its west edge (cell centres at bbox min + (i + 0.5) x cell
size). A cell with no value holds NaN, the Float32 no-data value; it is never quantised, and an infinite value is refused. The replay
manifest of DC-005-04 lists a field replay from schema version 1.1 (kind `field`, no code type): `write_field_manifest` writes it from the tiles on disk.

Every payload is at most 10 x 10^6 bytes (FR-016-19); a longer block splits by frames.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

MAX_SHARD_BYTES = 10_000_000
MAX_FPS = 240.0
CODES = 65535
ITEM_KINDS = ("pose", "particle", "point")
_SCHEMA_PATH = Path(__file__).resolve().parents[3] / "contracts" / "replay-shard.schema.json"


class ShardError(ValueError):
    """A refusal: an argument is out of range, a value cannot be written without inventing it, or a shard fails a check."""


@dataclass
class Replay:
    manifest: dict[str, Any] | None
    shards: list[tuple[dict[str, Any], bytes]] = field(default_factory=list)


def _schema() -> dict:
    return json.loads(_SCHEMA_PATH.read_text(encoding="utf-8"))


def _validator(defname: str):
    from jsonschema import Draft202012Validator

    return Draft202012Validator({"$ref": f"#/$defs/{defname}", "$defs": _schema()["$defs"]})


def _check_common(channels: list[tuple[str, str]], n_channels: int, fps: float, max_payload_bytes: int) -> None:
    if len(channels) != n_channels:
        raise ShardError(f"{len(channels)} channel names for {n_channels} channels")
    if not (isinstance(max_payload_bytes, int) and 0 < max_payload_bytes <= MAX_SHARD_BYTES):
        raise ShardError(f"a shard holds at most {MAX_SHARD_BYTES} bytes (10 x 10^6, FR-016-19)")
    if not (isinstance(fps, (int, float)) and math.isfinite(fps) and 0 < fps <= MAX_FPS):
        raise ShardError(f"the frame rate must be in (0, {MAX_FPS:g}] frames per second")


def _bbox(block: np.ndarray, channels: list[tuple[str, str]]) -> dict[str, list[float]]:
    names = [c[0] for c in channels]
    lo, hi = [], []
    for ax in ("x", "y", "z"):
        if ax not in names:
            raise ShardError(f"an item shard needs the channels x, y and z; `{ax}` is missing")
        v = block[:, :, names.index(ax)]
        lo.append(float(v.min()))
        hi.append(float(v.max()))
    return {"min": lo, "max": hi}


def _quantise(block: np.ndarray, channels: list[tuple[str, str]]) -> tuple[bytes, list[dict[str, Any]]]:
    out = []
    codes = np.zeros(block.shape, dtype="<u2")
    for k, (name, unit) in enumerate(channels):
        lo, hi = float(block[:, :, k].min()), float(block[:, :, k].max())
        if hi <= lo:
            hi = lo + 1.0  # a flat channel: every code is 0 and decodes to `lo`
        codes[:, :, k] = np.rint((block[:, :, k] - lo) / (hi - lo) * CODES).astype("<u2")
        out.append({"name": name, "unit": unit, "min": lo, "max": hi})
    return codes.tobytes(), out


def build_item_replay(
    kind: str,
    block: np.ndarray,
    channels: list[tuple[str, str]],
    *,
    fps: float,
    seed: int,
    solver: dict[str, str],
    max_payload_bytes: int = MAX_SHARD_BYTES,
) -> Replay:
    """Shards of at most `max_payload_bytes` and the replay manifest of a block (frames, items, channels) (FR-016-41)."""
    if kind not in ITEM_KINDS:
        raise ShardError(f"kind `{kind}` is not an item kind {ITEM_KINDS}")
    block = np.asarray(block, dtype=np.float64)
    if block.ndim != 3 or 0 in block.shape:
        raise ShardError("the block must be (frames, items, channels) with at least one of each")
    _check_common(channels, block.shape[2], fps, max_payload_bytes)
    if not np.isfinite(block).all():
        raise ShardError("the block holds a non-finite value; nothing is quantised that has no value")
    frames, items, n_ch = block.shape
    per_frame = items * n_ch * 2
    if per_frame > max_payload_bytes:
        raise ShardError("one frame is larger than the shard limit")
    bbox = _bbox(block, channels)
    per_shard = max_payload_bytes // per_frame
    shards: list[tuple[dict[str, Any], bytes]] = []
    entries: list[dict[str, Any]] = []
    for n, start in enumerate(range(0, frames, per_shard)):
        part = block[start : start + per_shard]
        payload, chans = _quantise(part, channels)
        codes = np.frombuffer(payload, dtype="<u2")
        digest = hashlib.sha256(payload).hexdigest()
        header = {
            "document": "replay-shard-header",
            "schema_version": "1.0",
            "kind": kind,
            "encoding": "raw16",
            "code_type": "uint16",
            "code_range": {"min": int(codes.min()), "max": int(codes.max())},
            "fps": float(fps),
            "frames": {"start": start, "count": int(part.shape[0])},
            "items": items,
            "channels": chans,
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
        "kind": kind,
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


def build_field_replay(
    kind: str,
    block: np.ndarray,
    channels: list[tuple[str, str]],
    *,
    fps: float,
    bbox_m: dict[str, list[float]],
    max_payload_bytes: int = MAX_SHARD_BYTES,
) -> Replay:
    """Float32 tiles of a field (frames, rows, cols, channels), split by frames, NaN as the no-data value (FR-016-42)."""
    if kind != "field":
        raise ShardError("a field replay has the kind `field`")
    block = np.asarray(block, dtype="<f4")
    if block.ndim != 4 or 0 in block.shape:
        raise ShardError("the block must be (frames, rows, cols, channels) with at least one of each")
    _check_common(channels, block.shape[3], fps, max_payload_bytes)
    if np.isinf(block).any():
        raise ShardError("the field holds an infinite value; use NaN for a cell with no value")
    frames, rows, cols, n_ch = block.shape
    if rows > 4096 or cols > 4096:
        raise ShardError("a tile is at most 4096 x 4096 cells")
    per_frame = rows * cols * n_ch * 4
    if per_frame > max_payload_bytes:
        raise ShardError("one frame is larger than the shard limit")
    per_shard = max_payload_bytes // per_frame
    chans = []
    for k, (name, unit) in enumerate(channels):
        v = block[..., k]
        finite = v[np.isfinite(v)]
        lo, hi = (float(finite.min()), float(finite.max())) if finite.size else (0.0, 1.0)
        chans.append({"name": name, "unit": unit, "min": lo, "max": hi if hi > lo else lo + 1.0})
    shards: list[tuple[dict[str, Any], bytes]] = []
    for n, start in enumerate(range(0, frames, per_shard)):
        part = np.ascontiguousarray(block[start : start + per_shard])
        payload = part.tobytes()
        shards.append(
            (
                {
                    "document": "replay-shard-header",
                    "schema_version": "1.0",
                    "kind": "field",
                    "encoding": "float32",
                    "fps": float(fps),
                    "frames": {"start": start, "count": int(part.shape[0])},
                    "items": rows * cols,
                    "channels": chans,
                    "bbox_m": {"min": [float(v) for v in bbox_m["min"]], "max": [float(v) for v in bbox_m["max"]]},
                    "grid": {"width": cols, "height": rows},
                    "payload": {
                        "path": f"shard-{n:03d}.bin",
                        "bytes": len(payload),
                        "sha256": hashlib.sha256(payload).hexdigest(),
                    },
                },
                payload,
            )
        )
    return Replay(manifest=None, shards=shards)


def decode_item_shard(header: dict[str, Any], payload: bytes) -> np.ndarray:
    """The values of a raw16 shard, (frames, items, channels), by the affine decoder of DC-018-03."""
    n = header["frames"]["count"]
    chans = header["channels"]
    codes = np.frombuffer(payload, dtype="<u2").reshape(n, header["items"], len(chans)).astype(np.float64)
    out = np.empty(codes.shape)
    for k, c in enumerate(chans):
        out[:, :, k] = c["min"] + codes[:, :, k] / CODES * (c["max"] - c["min"])
    return out


def decode_field_shard(header: dict[str, Any], payload: bytes) -> np.ndarray:
    """The values of a Float32 field tile, (frames, rows, cols, channels)."""
    g = header["grid"]
    return np.frombuffer(payload, dtype="<f4").reshape(
        header["frames"]["count"], g["height"], g["width"], len(header["channels"])
    )


def check_shard(header: dict[str, Any], payload: bytes) -> None:
    """Raises `ShardError` unless the header validates, the length is frames x items x channels x bytes, the codes lie in `code_range`
    and the SHA-256 matches (FR-016-43, FR-018-45)."""
    errors = sorted(_validator("shard_header").iter_errors(header), key=lambda e: list(e.path))
    if errors:
        raise ShardError(f"the header fails the schema: {errors[0].message}")
    if len(payload) > MAX_SHARD_BYTES or header["payload"]["bytes"] > MAX_SHARD_BYTES:
        raise ShardError("a payload exceeds 10 x 10^6 bytes")
    width = 4 if header["encoding"] == "float32" else 2
    want = header["frames"]["count"] * header["items"] * len(header["channels"]) * width
    if len(payload) != want or header["payload"]["bytes"] != want:
        raise ShardError(f"payload length {len(payload)} differs from frames x items x channels x {width} = {want}")
    if hashlib.sha256(payload).hexdigest() != header["payload"]["sha256"]:
        raise ShardError("the SHA-256 of the payload differs from the header")
    if header["encoding"] == "raw16":
        codes = np.frombuffer(payload, dtype="<u2")
        cr = header["code_range"]
        if int(codes.min()) < cr["min"] or int(codes.max()) > cr["max"]:
            raise ShardError("a code lies outside the declared code range")


def check_replay(manifest: dict[str, Any], shards: list[tuple[dict[str, Any], bytes]]) -> None:
    """Raises `ShardError` unless the manifest validates, every shard checks and its digest matches the manifest, and the shards cover
    the frames 0..frames-1 contiguously (FR-016-43)."""
    errors = sorted(_validator("replay_manifest").iter_errors(manifest), key=lambda e: list(e.path))
    if errors:
        raise ShardError(f"the manifest fails the schema: {errors[0].message}")
    if len(shards) != len(manifest["shards"]):
        raise ShardError("the manifest lists a different number of shards")
    at = 0
    for entry, (header, payload) in zip(manifest["shards"], shards, strict=True):
        check_shard(header, payload)
        if entry["sha256"] != hashlib.sha256(payload).hexdigest():
            raise ShardError("the SHA-256 of a payload differs from the manifest")
        if entry["frames"]["start"] != at or header["frames"] != entry["frames"]:
            raise ShardError(
                f"the frames are not contiguous: a shard starts at {entry['frames']['start']}, expected {at}"
            )
        at += entry["frames"]["count"]
    if at != manifest["frames"]:
        raise ShardError(f"the frames are not contiguous: the shards cover {at} of {manifest['frames']}")


def write_replay(replay: Replay, out_dir: Path, stem: str = "shard") -> list[str]:
    """Writes `replay-manifest.json` (when there is one) and `shards/<stem>-<n>.json|bin`; returns the relative paths.

    A stem other than `shard` renames the files (several replays can share one folder); the payload path of each header follows."""
    out_dir = Path(out_dir)
    (out_dir / "shards").mkdir(parents=True, exist_ok=True)
    written: list[str] = []
    for n, (header, payload) in enumerate(replay.shards):
        header_path, payload_path = f"shards/{stem}-{n:03d}.json", f"shards/{stem}-{n:03d}.bin"
        header = {**header, "payload": {**header["payload"], "path": f"{stem}-{n:03d}.bin"}}
        (out_dir / payload_path).write_bytes(payload)
        (out_dir / header_path).write_text(
            json.dumps(header, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n"
        )
        written += [header_path, payload_path]
    if replay.manifest is not None:
        manifest = {
            **replay.manifest,
            "shards": [
                {**e, "header": f"shards/{stem}-{n:03d}.json", "payload": f"shards/{stem}-{n:03d}.bin"}
                for n, e in enumerate(replay.manifest["shards"])
            ],
        }
        (out_dir / "replay-manifest.json").write_text(
            json.dumps(manifest, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n"
        )
        written.insert(0, "replay-manifest.json")
    return written


def write_field_manifest(
    out_dir: Path, headers: list[str], *, solver: dict[str, str], seed: int, name: str = "replay-manifest.json"
) -> dict[str, Any]:
    """Writes the replay manifest of field tiles already on disk (FR-016-44): kind `field`, schema_version 1.1, no code type.

    `headers` are tile header paths relative to `out_dir`, in frame order; each payload lies beside its header as the header says."""
    out_dir = Path(out_dir)
    if not headers:
        raise ShardError("no tile to list")
    entries: list[dict[str, Any]] = []
    first: dict[str, Any] | None = None
    at = 0
    for rel in headers:
        header = json.loads((out_dir / rel).read_text(encoding="utf-8"))
        if header.get("kind") != "field":
            raise ShardError(
                f"{rel} is not a field tile (kind {header.get('kind')!r}): a field manifest lists field tiles"
            )
        payload_path = (out_dir / rel).parent / header["payload"]["path"]
        if not payload_path.is_file():
            raise ShardError(f"the payload of {rel} is missing")
        payload = payload_path.read_bytes()
        check_shard(header, payload)
        first = first or header
        if header["frames"]["start"] != at:
            raise ShardError(
                f"the frames are not contiguous: {rel} starts at {header['frames']['start']}, expected {at}"
            )
        for key in ("fps", "items", "bbox_m"):
            if header[key] != first[key]:
                raise ShardError(f"the tiles disagree on {key}")
        at += header["frames"]["count"]
        rel_dir = Path(rel).parent.as_posix()
        entries.append(
            {
                "header": rel,
                "payload": f"{rel_dir}/{header['payload']['path']}" if rel_dir != "." else header["payload"]["path"],
                "bytes": len(payload),
                "sha256": hashlib.sha256(payload).hexdigest(),
                "frames": dict(header["frames"]),
            }
        )
    assert first is not None
    manifest = {
        "document": "replay-manifest",
        "schema_version": "1.1",
        "kind": "field",
        "units": "m",
        "bbox_m": first["bbox_m"],
        "fps": first["fps"],
        "frames": at,
        "items": first["items"],
        "solver": dict(solver),
        "seed": int(seed),
        "shards": entries,
    }
    (out_dir / name).write_text(json.dumps(manifest, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    return manifest
