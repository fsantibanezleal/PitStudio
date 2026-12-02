"""T-012-041 - FR-012-36: the duplicate scan over synthetic tiles and the real files.

Oracles (independent of the code under test): `ImageHash` (reference implementation, `imagehash.phash`, 64 bits) on a
JPEG re-encoded copy of an image (flagged, Hamming distance <= 4) and on an unrelated image (not flagged); the cosine of
identical embeddings is 1 (hand calculation); hand-built records.

Expected public API (module `pitstudio_pipeline.fragmentation.duplicates`):

    phash64(image) -> int                  64-bit perceptual hash of an H x W x 3 uint8 image (`imagehash.phash`, 8x8 DCT)
    hamming(a, b) -> int
    scan_duplicates(records, *, embeddings) -> dict
        records: a list of {"id": str, "sha256": str, "phash": int, "origin": "synthetic" | "real",
                            "role": "train" | "validation" | "test" | "held_out", "group": hashable}
        embeddings: float array [N, D] aligned with records (DINOv2 class tokens).
        Flags every pair with equal SHA-256, Hamming distance <= 4, or cosine similarity >= 0.95, and returns
        {"pairs": [{"a", "b", "reasons": [...]}], "synthetic_real_flags": int, "train_test_flags": int,
         "cross_group_leaks": 0}; where train_test_flags counts flagged pairs of two synthetic tiles of different
         piles (groups) with roles in {train, validation} and held_out.
        Raises DuplicateLeak (a SyntheticError-like, code "split-leak") when a flag links a real `test` original to a real
        `train` or `validation` file of another group; flags inside one group are allowed (crops of one scene).
"""

from __future__ import annotations

import io
import sys
from pathlib import Path

import imagehash
import numpy as np
import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "pipeline" / "src"))

from pitstudio_pipeline.fragmentation import duplicates  # noqa: E402


def _image(seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    base = rng.integers(0, 255, size=(8, 8, 3), dtype=np.uint8)
    return np.asarray(Image.fromarray(base).resize((128, 128), Image.BICUBIC))


def _reencode(img: np.ndarray, quality: int = 70) -> np.ndarray:
    buf = io.BytesIO()
    Image.fromarray(img).save(buf, format="JPEG", quality=quality)
    return np.asarray(Image.open(io.BytesIO(buf.getvalue())).convert("RGB"))


def _rec(name: str, sha: str, ph: int, origin: str, role: str, group: object) -> dict:
    return {"id": name, "sha256": sha, "phash": ph, "origin": origin, "role": role, "group": group}


UNIT = np.eye(8)


@pytest.mark.req("FR-012-36")
def test_phash_is_imagehash_64_bit_and_a_reencoded_copy_is_within_four_bits() -> None:
    img = _image(1)
    ref = imagehash.phash(Image.fromarray(img))
    assert duplicates.phash64(img) == int("".join("1" if b else "0" for b in ref.hash.flatten()), 2)
    near = duplicates.hamming(duplicates.phash64(img), duplicates.phash64(_reencode(img)))
    far = duplicates.hamming(duplicates.phash64(img), duplicates.phash64(_image(2)))
    assert near <= 4 < far
    assert duplicates.hamming(0b1011, 0b0001) == 2 and duplicates.hamming(2**64 - 1, 0) == 64


@pytest.mark.req("FR-012-36")
def test_equal_sha_close_hash_and_close_embedding_each_flag_a_pair() -> None:
    recs = [
        _rec("s0", "a" * 64, 0b0, "synthetic", "train", 1),
        _rec("r0", "a" * 64, 31 << 41, "real", "train", 10),  # equal SHA-256 only (5 bits from s0, 8 from r1)
        _rec("s1", "b" * 64, 0b1111, "synthetic", "train", 2),  # 4 bits from s0
        _rec("s2", "c" * 64, 2**63 + (31 << 22), "synthetic", "held_out", 3),  # 6 or more bits from every other hash
        _rec("r1", "d" * 64, 31 << 52, "real", "test", 11),  # 5 or more bits from every other hash
    ]
    emb = np.vstack([UNIT[0], UNIT[1], UNIT[2], UNIT[3], UNIT[3] * 0.96 + UNIT[4] * 0.1])  # s2 and r1: cosine ~0.99
    out = duplicates.scan_duplicates(recs, embeddings=emb)
    by = {(p["a"], p["b"]): set(p["reasons"]) for p in out["pairs"]}
    assert by[("s0", "r0")] == {"sha256"}
    assert by[("s0", "s1")] == {"phash"}
    assert by[("s2", "r1")] == {"cosine"}
    assert out["synthetic_real_flags"] == 2  # s0-r0 and s2-r1
    assert out["cross_group_leaks"] == 0 and len(out["pairs"]) == 3


@pytest.mark.req("FR-012-36")
def test_identical_embeddings_have_cosine_one_and_dissimilar_ones_are_not_flagged() -> None:
    recs = [_rec(f"s{i}", f"{i:064x}", (2**10 - 1) << (10 * i), "synthetic", "train", i) for i in range(3)]  # 10+ bits apart
    out = duplicates.scan_duplicates(recs, embeddings=np.vstack([UNIT[0], UNIT[0], UNIT[1]]))
    assert [(p["a"], p["b"]) for p in out["pairs"]] == [("s0", "s1")] and out["pairs"][0]["reasons"] == ["cosine"]
    clean = duplicates.scan_duplicates(recs, embeddings=np.vstack([UNIT[0], UNIT[1], UNIT[2]]))
    assert clean["pairs"] == [] and clean["synthetic_real_flags"] == 0 and clean["train_test_flags"] == 0


@pytest.mark.req("FR-012-36")
def test_train_test_flags_count_synthetic_pairs_across_the_split() -> None:
    recs = [
        _rec("t", "1" * 64, 0, "synthetic", "train", 1),
        _rec("h", "2" * 64, 1, "synthetic", "held_out", 2),  # 1 bit from t, another pile
        _rec("h_same", "3" * 64, 1, "synthetic", "held_out", 2),  # equal to h, same held-out pile
    ]
    out = duplicates.scan_duplicates(recs, embeddings=np.vstack([UNIT[0], UNIT[1], UNIT[2]]))
    assert out["train_test_flags"] == 2 and out["synthetic_real_flags"] == 0


@pytest.mark.req("FR-012-36")
def test_a_flag_between_a_real_test_original_and_a_training_file_of_another_group_stops_the_run() -> None:
    recs = [_rec("test", "1" * 64, 0, "real", "test", 5), _rec("train", "2" * 64, 3, "real", "train", 6)]
    with pytest.raises(duplicates.DuplicateLeak, match="split-leak") as err:
        duplicates.scan_duplicates(recs, embeddings=np.vstack([UNIT[0], UNIT[1]]))
    assert err.value.code == "split-leak" and "test" in str(err.value) and "train" in str(err.value)
    recs[1]["role"] = "validation"
    with pytest.raises(duplicates.DuplicateLeak, match="split-leak"):
        duplicates.scan_duplicates(recs, embeddings=np.vstack([UNIT[0], UNIT[1]]))


@pytest.mark.req("FR-012-36")
def test_flags_inside_one_group_are_allowed() -> None:
    recs = [_rec("test", "1" * 64, 0, "real", "test", 5), _rec("train", "2" * 64, 3, "real", "train", 5)]
    out = duplicates.scan_duplicates(recs, embeddings=np.vstack([UNIT[0], UNIT[1]]))
    assert len(out["pairs"]) == 1 and out["cross_group_leaks"] == 0


@pytest.mark.req("FR-012-36")
def test_hostile_input_is_rejected() -> None:
    recs = [_rec("a", "1" * 64, 0, "real", "train", 1), _rec("b", "2" * 64, 1, "real", "train", 2)]
    with pytest.raises(ValueError, match="embeddings"):
        duplicates.scan_duplicates(recs, embeddings=np.vstack([UNIT[0]]))
    with pytest.raises(ValueError, match="embeddings"):
        duplicates.scan_duplicates(recs, embeddings=np.array([[1.0, np.nan], [1.0, 0.0]]))
    dup = [recs[0], dict(recs[0])]
    with pytest.raises(ValueError, match="id"):
        duplicates.scan_duplicates(dup, embeddings=np.vstack([UNIT[0], UNIT[1]]))
    with pytest.raises(ValueError, match="image"):
        duplicates.phash64(np.zeros((4, 4), dtype=np.uint8))
