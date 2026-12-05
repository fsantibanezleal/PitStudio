"""Duplicate scan over the synthetic tiles and the real files (spec 012, FR-012-36).

A pair is flagged when its SHA-256 is equal, its 64-bit perceptual hashes (`ImageHash` pHash) differ in at most 4 bits,
or the cosine similarity of its DINOv2 embeddings is at least 0.95. A flag linking a real test original to a real
training or validation file of another group stops the run with `split-leak`; flags inside one group (crops of one
scene) are expected and allowed.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from typing import Any

import imagehash
import numpy as np
from PIL import Image

HAMMING_MAX = 4
COSINE_MIN = 0.95
BLOCK = 1024


class DuplicateLeak(Exception):
    """`split-leak`: a duplicate flag links a real test original to a real training or validation file elsewhere."""

    code = "split-leak"

    def __init__(self, message: str) -> None:
        super().__init__(f"split-leak: {message}")


def phash64(image: np.ndarray) -> int:
    """The 64-bit perceptual hash (pHash, 8 x 8 DCT) of an H x W x 3 uint8 image as an integer."""
    arr = np.asarray(image)
    if arr.ndim != 3 or arr.shape[2] != 3 or arr.dtype != np.uint8:
        raise ValueError(f"image must be H x W x 3 uint8, got {arr.dtype} {arr.shape}")
    bits = imagehash.phash(Image.fromarray(arr)).hash.flatten()
    return int("".join("1" if b else "0" for b in bits), 2)


def hamming(a: int, b: int) -> int:
    return int(a ^ b).bit_count()


def _pairs(records: Sequence[Mapping[str, Any]], emb: np.ndarray) -> dict[tuple[int, int], set[str]]:
    n = len(records)
    flagged: dict[tuple[int, int], set[str]] = defaultdict(set)
    by_sha: dict[str, list[int]] = defaultdict(list)
    for i, r in enumerate(records):
        by_sha[r["sha256"]].append(i)
    for members in by_sha.values():
        for k, i in enumerate(members):
            for j in members[k + 1 :]:
                flagged[(i, j)].add("sha256")
    hashes = np.array([r["phash"] for r in records], dtype=np.uint64)
    unit = emb / np.maximum(np.linalg.norm(emb, axis=1, keepdims=True), 1e-12)
    for start in range(0, n, BLOCK):
        stop = min(start + BLOCK, n)
        dist = np.bitwise_count(hashes[start:stop, None] ^ hashes[None, :])
        cos = unit[start:stop] @ unit.T
        rows, cols = np.nonzero((dist <= HAMMING_MAX) | (cos >= COSINE_MIN))
        for r, c in zip(rows.tolist(), cols.tolist(), strict=True):
            i, j = start + r, c
            if j <= i:
                continue
            if dist[r, c] <= HAMMING_MAX:
                flagged[(i, j)].add("phash")
            if cos[r, c] >= COSINE_MIN:
                flagged[(i, j)].add("cosine")
    return flagged


def scan_duplicates(records: Sequence[Mapping[str, Any]], *, embeddings: np.ndarray) -> dict[str, Any]:
    """Flag the duplicate pairs of `records` (see the module docstring); `embeddings` is [N, D] aligned with them."""
    emb = np.asarray(embeddings, dtype=np.float64)
    if emb.ndim != 2 or emb.shape[0] != len(records):
        raise ValueError(f"embeddings must be [N, D] with one row per record, got {emb.shape} for {len(records)}")
    if not np.isfinite(emb).all():
        raise ValueError("embeddings must be finite")
    ids = [r["id"] for r in records]
    if len(set(ids)) != len(ids):
        raise ValueError("record id must be unique")
    flagged = _pairs(records, emb)
    order = ("sha256", "phash", "cosine")
    pairs, synthetic_real, train_test = [], 0, 0
    for (i, j), reasons in sorted(flagged.items()):
        a, b = records[i], records[j]
        pairs.append({"a": a["id"], "b": b["id"], "reasons": [r for r in order if r in reasons]})
        if {a["origin"], b["origin"]} == {"synthetic", "real"}:
            synthetic_real += 1
        if a["origin"] == b["origin"] == "synthetic" and a["group"] != b["group"]:
            roles = {a["role"], b["role"]}
            if "held_out" in roles and roles & {"train", "validation"}:
                train_test += 1
        if a["origin"] == b["origin"] == "real" and a["group"] != b["group"]:
            roles = {a["role"], b["role"]}
            if "test" in roles and roles & {"train", "validation"}:
                raise DuplicateLeak(
                    f"{a['id']} ({a['role']}) and {b['id']} ({b['role']}) are duplicates of different groups "
                    f"({'+'.join(order_reason for order_reason in order if order_reason in reasons)})"
                )
    return {"pairs": pairs, "synthetic_real_flags": synthetic_real, "train_test_flags": train_test, "cross_group_leaks": 0}
