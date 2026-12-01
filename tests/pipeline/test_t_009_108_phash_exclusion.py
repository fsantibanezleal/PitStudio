# ruff: noqa: PT018, E501
"""T-009-108: near-duplicate pairs of a test frame and a training or validation frame (FR-009-62, FR-009-17).

Requirements: FR-009-62.

Cause found on 2026-11-30 (report b2-dataset-2026-11-30): after the layouts were put in one split each, 191 pairs of a
test frame and a training or validation frame were still within Hamming distance 4. The 71 layouts of the dataset are one
connected component of the near-duplicate graph (1,762 pairs over all frames), so moving whole layouts to remove the pairs
would move every layout into one split. The rule keeps the training or validation frame of each pair out of the index,
never the test frame, and lists every pair: nothing is dropped without a listed reason.

Oracles: hand-built 64-bit hashes at Hamming distance 3, 4 and 5, real PNG files whose `imagehash.phash` is computed by
the library, and the SHA-256 keyed hash cache (a second run opens no image file).
"""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path

import numpy as np
import pytest
from PIL import Image
from pitstudio_pipeline.perception import sdg_job, splits


def _rec(rid: str, split: str, arm: str = "structured") -> dict:
    return {"record_id": rid, "split": split, "arm": arm, "scenario_seed": int(rid[-5:]), "layout_id": f"edge-{split}"}


def _flip(value: int, bits: int) -> int:
    return value ^ ((1 << bits) - 1)  # exactly `bits` differing bits


BASE = 0x0F0F_0F0F_0F0F_0F0F


# ---------------------------------------------------------------------------------------------------------------
# the rule
# ---------------------------------------------------------------------------------------------------------------
@pytest.mark.req("FR-009-62")
@pytest.mark.parametrize(("bits", "leaks"), [(0, True), (3, True), (4, True), (5, False), (32, False)])
def test_a_pair_leaks_at_hamming_distance_four_or_less(bits: int, leaks: bool) -> None:
    records = [_rec("pit-s-00000", "train"), _rec("pit-s-00001", "test")]
    hashes = {"pit-s-00000": BASE, "pit-s-00001": _flip(BASE, bits)}
    pairs, excluded = splits.phash_exclusions(records, hashes)
    assert (len(pairs) == 1) is leaks and (excluded == ["pit-s-00000"]) is leaks


@pytest.mark.req("FR-009-62")
def test_the_training_or_validation_frame_is_excluded_never_the_test_frame() -> None:
    records = [
        _rec("pit-s-00000", "train"),
        _rec("pit-s-00001", "validation"),
        _rec("pit-u-00000", "train", arm="unstructured"),
        _rec("pit-s-00002", "test"),
        _rec("pit-s-00003", "test"),
    ]
    hashes = {
        "pit-s-00000": BASE,
        "pit-s-00001": _flip(BASE, 2),
        "pit-u-00000": _flip(BASE, 4),
        "pit-s-00002": BASE,
        "pit-s-00003": 0xAAAA_AAAA_AAAA_AAAA,
    }
    pairs, excluded = splits.phash_exclusions(records, hashes)
    assert excluded == ["pit-s-00000", "pit-s-00001", "pit-u-00000"]
    assert [(a, b) for a, b, *_ in pairs] == [
        ("pit-s-00000", "pit-s-00002"),
        ("pit-s-00001", "pit-s-00002"),
        ("pit-u-00000", "pit-s-00002"),
    ]
    assert all(distance <= 4 for *_, distance in pairs)


@pytest.mark.req("FR-009-62")
def test_a_frame_with_two_test_partners_is_excluded_once_and_pairs_among_training_frames_are_left_alone() -> None:
    records = [
        _rec("pit-s-00000", "train"),
        _rec("pit-s-00001", "train"),
        _rec("pit-s-00002", "test"),
        _rec("pit-s-00003", "test"),
    ]
    hashes = {"pit-s-00000": BASE, "pit-s-00001": BASE, "pit-s-00002": BASE, "pit-s-00003": _flip(BASE, 1)}
    pairs, excluded = splits.phash_exclusions(records, hashes)
    assert excluded == ["pit-s-00000", "pit-s-00001"] and len(pairs) == 4  # train-train twins are not a leak


@pytest.mark.req("FR-009-62")
def test_the_result_is_independent_of_the_record_order_and_empty_without_a_test_frame() -> None:
    records = [_rec(f"pit-s-{i:05d}", ("train", "validation", "test")[i % 3]) for i in range(30)]
    hashes = {r["record_id"]: BASE if i % 2 else _flip(BASE, 3) for i, r in enumerate(records)}
    first = splits.phash_exclusions(records, hashes)
    assert splits.phash_exclusions(list(reversed(records)), hashes) == first
    assert splits.phash_exclusions([r for r in records if r["split"] != "test"], hashes) == ([], [])


@pytest.mark.req("FR-009-62")
def test_a_record_without_a_hash_is_refused() -> None:
    with pytest.raises(splits.SplitError) as caught:
        splits.phash_exclusions([_rec("pit-s-00000", "train"), _rec("pit-s-00001", "test")], {"pit-s-00000": 1})
    assert caught.value.code == "scenario-invalid"


# ---------------------------------------------------------------------------------------------------------------
# the files
# ---------------------------------------------------------------------------------------------------------------
def _png(seed: int) -> bytes:
    rng = np.random.default_rng(seed)
    yy, xx = np.mgrid[0:72, 0:128]
    pattern = (np.sin(xx / (4.0 + seed % 5)) * 60 + np.cos(yy / (3.0 + seed % 7)) * 60 + 128).astype(np.uint8)
    img = np.stack([pattern, pattern // 2, np.roll(pattern, seed, axis=1)], axis=-1)
    img = np.clip(img.astype(int) + rng.integers(-2, 3, img.shape), 0, 255).astype(np.uint8)
    buf = io.BytesIO()
    Image.fromarray(img).save(buf, format="PNG")
    return buf.getvalue()


def _index(root: Path, items: list[tuple[str, str, str, bytes]]) -> list[dict]:
    records = []
    for rid, arm, split, data in items:
        path = root / "frames" / rid / "rgb" / "000000.png"
        path.parent.mkdir(parents=True)
        path.write_bytes(data)
        records.append(
            {
                "record_id": rid,
                "arm": arm,
                "split": split,
                "scenario_seed": len(records),
                "layout_id": f"edge-{split}",
                "image": {"path": f"frames/{rid}/rgb/000000.png", "sha256": hashlib.sha256(data).hexdigest()},
            }
        )
    (root / "index.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    return records


@pytest.mark.req("FR-009-62")
def test_dedup_lists_the_pairs_and_writes_the_exclusions_next_to_the_seed_exclusions(tmp_path: Path) -> None:
    twin = _png(1)
    _index(
        tmp_path,
        [
            ("pit-s-00000", "structured", "train", twin),
            ("pit-s-00001", "structured", "test", twin),  # the same picture
            ("pit-s-00002", "structured", "validation", _png(9)),
            ("pit-u-00000", "unstructured", "train", twin),
        ],
    )
    (tmp_path / "exclusions.json").write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "excluded": [{"record_id": "pit-u-00007", "reason": "seed-not-training"}],
                "pairs": [],
            }
        )
    )
    report = sdg_job.dedup(tmp_path, workers=1)
    doc = json.loads((tmp_path / "exclusions.json").read_text(encoding="utf-8"))
    assert report["pairs"] == 2 and report["excluded"] == 2
    assert [(e["record_id"], e["reason"]) for e in doc["excluded"]] == [
        ("pit-s-00000", "phash-near-duplicate"),
        ("pit-u-00000", "phash-near-duplicate"),
        ("pit-u-00007", "seed-not-training"),
    ]
    assert {(p["train_or_validation"], p["test"]) for p in doc["pairs"]} == {
        ("pit-s-00000", "pit-s-00001"),
        ("pit-u-00000", "pit-s-00001"),
    }
    assert all(p["hamming"] <= 4 for p in doc["pairs"])


@pytest.mark.req("FR-009-62")
def test_a_second_dedup_run_is_identical_and_opens_no_image(tmp_path: Path) -> None:
    twin = _png(2)
    records = _index(
        tmp_path, [("pit-s-00000", "structured", "train", twin), ("pit-s-00001", "structured", "test", twin)]
    )
    sdg_job.dedup(tmp_path, workers=1)
    first = (tmp_path / "exclusions.json").read_bytes()
    for r in records:
        (tmp_path / r["image"]["path"]).unlink()  # the cache is keyed by the SHA-256 of the record, not by the file
    sdg_job.dedup(tmp_path, workers=1)
    assert (tmp_path / "exclusions.json").read_bytes() == first


@pytest.mark.req("FR-009-62")
def test_a_changed_image_is_hashed_again(tmp_path: Path) -> None:
    records = _index(
        tmp_path, [("pit-s-00000", "structured", "train", _png(3)), ("pit-s-00001", "structured", "test", _png(3))]
    )
    assert sdg_job.dedup(tmp_path, workers=1)["pairs"] == 1
    other = _png(40)
    (tmp_path / records[1]["image"]["path"]).write_bytes(other)
    records[1]["image"]["sha256"] = hashlib.sha256(other).hexdigest()
    (tmp_path / "index.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    assert sdg_job.dedup(tmp_path, workers=1)["pairs"] == 0
    assert json.loads((tmp_path / "exclusions.json").read_text(encoding="utf-8"))["excluded"] == []


# ---------------------------------------------------------------------------------------------------------------
# verify
# ---------------------------------------------------------------------------------------------------------------
@pytest.mark.req("FR-009-62")
def test_verify_fails_while_a_perceptual_hash_pair_remains(tmp_path: Path) -> None:
    twin = _png(5)
    _index(tmp_path, [("pit-s-00000", "structured", "train", twin), ("pit-s-00001", "structured", "test", twin)])
    report = sdg_job.verify_hashes(tmp_path, workers=1)
    assert report["phash_leak_pairs"] == 1
    assert sdg_job.main(["dedup", "--root", str(tmp_path), "--workers", "1"]) == 0


@pytest.mark.req("FR-009-62")
def test_verify_counts_zero_pairs_once_the_excluded_frames_are_out_of_the_index(tmp_path: Path) -> None:
    twin = _png(6)
    records = _index(
        tmp_path, [("pit-s-00000", "structured", "train", twin), ("pit-s-00001", "structured", "test", twin)]
    )
    sdg_job.dedup(tmp_path, workers=1)
    kept = [r for r in records if r["record_id"] != "pit-s-00000"]
    (tmp_path / "index.jsonl").write_text("".join(json.dumps(r) + "\n" for r in kept), encoding="utf-8")
    assert sdg_job.verify_hashes(tmp_path, workers=1)["phash_leak_pairs"] == 0
