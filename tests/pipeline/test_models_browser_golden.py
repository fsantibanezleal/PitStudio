# ruff: noqa: E501, PT018
"""T-018-063: the golden frames of the detector parity run (FR-018-58, FR-018-57): at least 200 held-out frames, seeded, letterboxed as the
detector input, with the reference outputs of ONNX Runtime CPU stored beside them.

Requirements: FR-018-58, FR-018-57 (golden set of at least 200 inputs from held-out data), FR-009-22 (the held-out test split).

Oracles: a hand-built 128 x 72 frame (letterbox to 64 gives scale 0.5, rows 14 to 50, grey 114 elsewhere), counting, and the manifest hashes
recomputed with hashlib.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
import pytest
from PIL import Image
from pitstudio_pipeline.perception import b2_browser as b2

pytestmark = pytest.mark.req("FR-018-58")


def _records(n: int, test_every: int = 2) -> list[dict]:
    return [
        {
            "record_id": f"pit-s-{k:05d}",
            "split": "test" if k % test_every == 0 else "train",
            "family": "pit",
            "layout_id": f"edge-{k % 5}",
            "image": {"path": f"frames/pit-s-{k:05d}/rgb/000000.png", "width_px": 128, "height_px": 72},
            "coco": {"path": "x", "sha256": "0"},
            "coco_image_id": 1,
        }
        for k in range(n)
    ]


def test_golden_ids_are_test_records_only_seeded_unique_and_at_least_200() -> None:
    recs = _records(1000)  # 500 test records
    a = b2.golden_record_ids(recs, n=200, seed=3)
    assert a == b2.golden_record_ids(recs, n=200, seed=3) and len(set(a)) == 200
    test_ids = {r["record_id"] for r in recs if r["split"] == "test"}
    assert set(a) <= test_ids
    assert a != b2.golden_record_ids(recs, n=200, seed=4)


def test_golden_ids_refuse_fewer_than_200_or_a_pool_that_is_too_small() -> None:
    with pytest.raises(ValueError, match="200"):
        b2.golden_record_ids(_records(1000), n=199, seed=1)
    with pytest.raises(ValueError, match="test"):
        b2.golden_record_ids(_records(300), n=200, seed=1)  # only 150 test records


def test_frame_pixels_are_the_letterboxed_square_with_grey_padding(tmp_path: Path) -> None:
    img = np.zeros((72, 128, 3), dtype=np.uint8)
    img[:, :, 0] = 200
    Image.fromarray(img).save(tmp_path / "f.png")
    px = b2.frame_pixels(tmp_path / "f.png", size=64)
    assert px.shape == (64, 64, 3) and px.dtype == np.uint8
    assert np.all(px[:14] == 114) and np.all(px[50:] == 114)
    assert np.all(px[14:50, :, 0] == 200) and np.all(px[14:50, :, 1] == 0)


def test_golden_bundle_manifest_hashes_match_the_files(tmp_path: Path) -> None:
    frames = np.random.default_rng(1).integers(0, 256, size=(3, 4, 4, 3), dtype=np.uint8)
    manifest = b2.write_detector_golden(
        tmp_path,
        "tiny",
        frames,
        {"labels": np.zeros((3, 5), dtype=np.int64), "boxes": np.zeros((3, 5, 4), dtype=np.float32), "scores": np.ones((3, 5), dtype=np.float32)},
        record_ids=["a", "b", "c"],
        model_sha256="0" * 64,
    )
    on_disk = json.loads((tmp_path / "tiny.json").read_text())
    assert on_disk == json.loads(json.dumps(manifest))
    for key, entry in on_disk["files"].items():
        assert hashlib.sha256((tmp_path / entry["file"]).read_bytes()).hexdigest() == entry["sha256"], key
    assert on_disk["files"]["frames_u8"]["shape"] == [3, 4, 4, 3] and on_disk["record_ids"] == ["a", "b", "c"]


def test_the_inverse_letterbox_returns_a_frame_box_to_the_original_pixels() -> None:
    p = b2.letterbox_params(1280, 720)
    original = [100.0, 50.0, 40.0, 20.0]
    frame = b2.to_frame_xywh(original, p)
    x0, y0, x1, y1 = frame[0], frame[1], frame[0] + frame[2], frame[1] + frame[3]
    assert b2.frame_xyxy_to_original_xywh([x0, y0, x1, y1], p, 1280, 720) == pytest.approx(original)
    # a box that leaves the render is clipped to it: the top band of the frame is padding
    assert b2.frame_xyxy_to_original_xywh([-5.0, 100.0, 50.0, 200.0], p, 1280, 720)[1] == 0.0
    assert b2.frame_xyxy_to_original_xywh([10.0, 10.0, 10.0, 90.0], p, 1280, 720) is None  # no width


def test_an_export_record_is_accepted_only_for_a_trained_passing_small_file() -> None:
    record = {"fixture": False, "layer2": {"verdict": "pass"}, "fp16": {"bytes": 8_000_000}}
    b2.check_export_record(record)
    for bad, text in (
        ({**record, "fixture": True}, "fixture"),
        ({**record, "layer2": {"verdict": "rejected", "reason": "mAP50 changed by -2 pp"}}, "rejected"),
        ({**record, "fp16": {"bytes": 25_000_001}}, "25000000"),
        ({"fixture": False}, "layer-2"),
    ):
        with pytest.raises(ValueError, match=text):
            b2.check_export_record(bad)
