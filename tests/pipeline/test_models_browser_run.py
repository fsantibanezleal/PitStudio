# ruff: noqa: E501, PT018
"""T-018-063: the files of the B2 browser run (decision 2 of track M1): the 24 held-out frames as lossless images, their ground truth and the recorded
predictions as COCO files in the pixels of the shipped frame, the per-class AP table and the labelled index, written together and refused when
anything that must not ship is present.

Requirements: FR-018-58, FR-009-32 (every class row carries the synthetic label and sim-to-real "not measured"), FR-009-51 (a fixture is never published),
FR-018-65 (a model file over 25,000,000 bytes is not shipped).

Oracles: the closed COCO subset of contracts/coco-instances.schema.json, Pillow reading the written images back (lossless: the pixels equal the frame
the detector reads), and the labels of pitstudio_pipeline.perception.honesty.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest
from PIL import Image
from pitstudio_pipeline._contracts import schema_errors
from pitstudio_pipeline.perception import b2_browser as b2
from pitstudio_pipeline.perception import honesty

pytestmark = pytest.mark.req("FR-018-58")
SIZE = 64


def _make_data(tmp_path: Path, n: int = 4) -> tuple[list[dict], Path]:
    root = tmp_path / "perception"
    records = []
    for k in range(n):
        folder = root / f"frames/pit-s-{k:05d}"
        (folder / "rgb").mkdir(parents=True)
        img = np.full((72, 128, 3), 40 + 10 * k, dtype=np.uint8)
        Image.fromarray(img).save(folder / "rgb/000000.png")
        coco = {
            "images": [{"id": 1, "file_name": "rgb/000000.png", "width": 128, "height": 72}],
            "annotations": [
                {"id": 1, "image_id": 1, "category_id": 1 + k % 4, "bbox": [20, 10, 40, 20], "area": 800, "iscrowd": 0, "segmentation": [[20, 10, 60, 10, 60, 30, 20, 30]]}
            ],
            "categories": [{"id": i, "name": nm} for i, nm in b2.CLASSES],
        }
        (folder / "coco_instances.json").write_text(json.dumps(coco))
        records.append(
            {
                "record_id": f"pit-s-{k:05d}",
                "split": "test",
                "family": "pit",
                "layout_id": f"edge-{k}",
                "image": {"path": f"frames/pit-s-{k:05d}/rgb/000000.png", "width_px": 128, "height_px": 72},
                "coco": {"path": f"frames/pit-s-{k:05d}/coco_instances.json"},
                "coco_image_id": 1,
            }
        )
    return records, root


def _evaluation() -> dict:
    label = honesty.HONESTY_LABEL
    classes = [nm for _, nm in b2.CLASSES]
    rows = [
        {"model": "d-fine-s", "precision": "fp32", "training_arm": "S", "family": "pit", "task": "box", "class": c, "support": 120, "ap50": 0.7, "ap50_95": 0.4, "ap50_interval": [0.6, 0.8], "descriptive": False, "honesty_label": label, "sim_to_real": "not measured"}
        for c in classes
    ]
    summary = [{"model": "d-fine-s", "precision": "fp32", "training_arm": "S", "family": "pit", "task": "box", "metric": "map50", "value": 0.7, "interval": [0.6, 0.8], "classes_included": classes, "descriptive": False}]
    return {"per_class": rows, "summary": summary, "fixture": False}


def _bundle(tmp_path: Path, **over) -> dict:
    records, root = _make_data(tmp_path)
    cands = b2.frame_candidates(records, root)
    chosen = b2.select_frames(cands, n=3, seed=2, per_class=1, layout_cap=2)
    p = b2.letterbox_params(128, 72, SIZE)
    recorded = [{"image_id": c["image_id"], "category_id": 1, "bbox": [20.0, 10.0, 40.0, 20.0], "score": 0.9} for c in chosen]
    live = [{"image_id": k + 1, "category_id": 1, "bbox": [10.0, 40.0, 20.0, 10.0], "score": 0.8} for k in range(3)]
    args = {
        "out": tmp_path / "bundle",
        "records": records,
        "root": root,
        "frames": chosen,
        "recorded": recorded,
        "live": live,
        "winner": ("d-fine-s", "S"),
        "evaluation": _evaluation(),
        "letterbox": p,
        "size": SIZE,
        "threshold": 0.3,
        "live_model": {"file": "d-fine-n-fp16.onnx", "sha256": "a" * 64, "bytes": 8_000_000, "precision": "fp16"},
    }
    args.update(over)
    return b2.build_bundle(**args)


def test_the_bundle_holds_frames_ground_truth_predictions_table_and_index(tmp_path: Path) -> None:
    manifest = _bundle(tmp_path)
    out = tmp_path / "bundle"
    names = sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file())
    assert names == sorted(
        ["frames/frame-01.webp", "frames/frame-02.webp", "frames/frame-03.webp", "ground-truth.coco.json", "predictions-recorded.coco-results.json", "predictions-d-fine-n-ort-cpu.coco-results.json", "frames-index.json", "ap-table.json", "results-summary.json"]
    )
    assert manifest["frames"] == 3
    gt = json.loads((out / "ground-truth.coco.json").read_text())
    assert schema_errors("coco-instances.schema.json", gt) == []
    assert [im["file_name"] for im in gt["images"]] == ["frames/frame-01.webp", "frames/frame-02.webp", "frames/frame-03.webp"]


def test_the_shipped_frames_are_lossless_and_equal_to_the_detector_input(tmp_path: Path) -> None:
    _bundle(tmp_path)
    for k in range(1, 4):
        shipped = np.asarray(Image.open(tmp_path / "bundle" / f"frames/frame-{k:02d}.webp").convert("RGB"))
        index = json.loads((tmp_path / "bundle/frames-index.json").read_text())
        rec = next(f for f in index["frames"] if f["id"] == k)
        want = b2.frame_pixels(tmp_path / "perception" / f"frames/{rec['record_id']}/rgb/000000.png", size=SIZE)
        assert shipped.shape == (SIZE, SIZE, 3) and np.array_equal(shipped, want)


def test_the_index_and_the_table_carry_the_synthetic_labels_and_no_real_domain_field(tmp_path: Path) -> None:
    _bundle(tmp_path)
    for name in ("frames-index.json", "ap-table.json", "results-summary.json"):
        doc = json.loads((tmp_path / "bundle" / name).read_text())
        honesty.check_sim_to_real_labels(doc)
        text = json.dumps(doc)
        assert "synthetic held-out" in text and "not measured" in text, name
    table = json.loads((tmp_path / "bundle/ap-table.json").read_text())
    assert [r["class"] for r in table["rows"]] == [nm for _, nm in b2.CLASSES]
    assert all(r["sim_to_real"] == "not measured" and r["honesty_label"] == honesty.HONESTY_LABEL for r in table["rows"])
    index = json.loads((tmp_path / "bundle/frames-index.json").read_text())
    assert index["coordinates"].startswith("pixels of the shipped") and index["live_model"]["precision"] == "fp16"
    assert index["recorded_model"] == {"model": "d-fine-s", "arm": "S"} and index["score_threshold"] == 0.3


def test_the_predictions_are_in_frame_pixels_and_renumbered(tmp_path: Path) -> None:
    _bundle(tmp_path)
    rec = json.loads((tmp_path / "bundle/predictions-recorded.coco-results.json").read_text())
    assert [r["image_id"] for r in rec] == [1, 2, 3]
    assert rec[0]["bbox"][0] == 20 * 0.5 and 0 <= rec[0]["bbox"][1] <= SIZE  # original pixels moved into the 64 x 64 frame
    live = json.loads((tmp_path / "bundle/predictions-d-fine-n-ort-cpu.coco-results.json").read_text())
    assert len(live) == 3 and all(r["image_id"] in (1, 2, 3) for r in live)


def test_a_fixture_evaluation_a_missing_model_a_big_model_and_a_wrong_frame_count_are_refused(tmp_path: Path) -> None:
    fixture = _evaluation()
    fixture["fixture"] = True
    with pytest.raises(ValueError, match="fixture"):
        _bundle(tmp_path, evaluation=fixture)
    with pytest.raises(ValueError, match="25000000"):
        _bundle(tmp_path / "b", live_model={"file": "m.onnx", "sha256": "a" * 64, "bytes": 25_000_001, "precision": "fp16"})
    with pytest.raises(ValueError, match="frames"):
        _bundle(tmp_path / "c", frames=[])


def test_pretrained_fixture_predictions_are_refused_by_provenance(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="fixture"):
        _bundle(tmp_path, live_model={"file": "d-fine-n-fp16.onnx", "sha256": "a" * 64, "bytes": 8_000_000, "precision": "fp16", "fixture": True})


def test_a_real_report_has_no_fixture_key_and_is_accepted(tmp_path: Path) -> None:
    real = _evaluation()
    del real["fixture"]  # s50_evaluate writes the key only for a fixture index
    assert _bundle(tmp_path, evaluation=real)["frames"] == 3


def test_the_own_evaluation_has_labelled_rows_a_summary_and_names_its_model_the_winner() -> None:
    gt = {
        "images": [{"id": 1, "file_name": "a.png", "width": 128, "height": 72}],
        "annotations": [{"id": i + 1, "image_id": 1, "category_id": 1, "bbox": [10 + 20 * i, 10, 10, 10], "area": 100, "iscrowd": 0, "segmentation": [[0, 0, 1, 0, 1, 1]]} for i in range(3)],
        "categories": [{"id": c, "name": n} for c, n in b2.CLASSES],
    }
    det = [{"image_id": 1, "category_id": 1, "bbox": [10 + 20 * i, 10, 10, 10], "score": 0.9 - 0.1 * i} for i in range(3)]
    doc = b2.evaluation_doc(gt, det, model="d-fine-n", arm="S")
    assert [r["class"] for r in doc["per_class"]] == [n for _, n in b2.CLASSES]
    first = doc["per_class"][0]
    assert first["support"] == 3 and first["ap50"] == 1.0 and first["sim_to_real"] == "not measured" and first["honesty_label"] == honesty.HONESTY_LABEL
    assert doc["per_class"][4].get("ap50") is None and doc["per_class"][4]["support"] == 0  # a class without an instance has no AP
    assert b2.ap_table(doc, "d-fine-n", "S")[0]["class"] == "haul_truck"


def test_a_model_that_fails_its_parity_leaves_the_bundle_and_the_index_says_why(tmp_path: Path) -> None:
    _bundle(tmp_path)
    out = tmp_path / "bundle"
    (out / "d-fine-n-fp16.onnx").write_bytes(b"x")
    b2.mark_not_live(out, "boxes differ from ONNX Runtime CPU by 2.25 px, above 0.5 px")
    assert not (out / "d-fine-n-fp16.onnx").exists()
    index = json.loads((out / "frames-index.json").read_text())
    assert index["live_model"]["live"] is False and "2.25 px" in index["live_model"]["reason"]
    summary = json.loads((out / "results-summary.json").read_text())
    assert summary["extra"]["live_model"] is None and all(h["name"] != "Browser model" for h in summary["headline"])
