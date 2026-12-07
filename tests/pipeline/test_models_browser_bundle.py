# ruff: noqa: E501, PT018
"""T-018-063 and T-009-070: the 24 held-out frames of the B2 browser run, their ground truth and predictions in the pixels of the shipped
letterboxed frame, and the per-class AP table (decision 2 of track M1).

Requirements: FR-018-58 (the shipped 640 x 640 frame, boxes in its pixels), FR-009-32 (the synthetic held-out label and sim-to-real
"not measured" travel with every class row), FR-009-22 (the held-out test split, image ids by record order).

Oracles: the letterbox arithmetic of a 1280 x 720 frame at 640 (scale 0.5, left 0, top 140) written out by hand, the closed COCO subset of
contracts/coco-instances.schema.json, and counting on small hand-built candidate sets.
"""

from __future__ import annotations

import numpy as np
import pytest
from pitstudio_pipeline._contracts import schema_errors
from pitstudio_pipeline.perception import b2_browser as b2

pytestmark = pytest.mark.req("FR-018-58")


def _candidates(n: int = 300, layouts: int = 12, with_boulder: bool = True, seed: int = 1) -> list[dict]:
    rng = np.random.default_rng(seed)
    out = []
    for k in range(1, n + 1):
        classes = {int(c): int(rng.integers(1, 4)) for c in rng.choice([1, 2, 3, 4], size=int(rng.integers(1, 4)), replace=False)}
        if with_boulder and k % 25 == 0:
            classes[5] = 2
        out.append({"record_id": f"pit-s-{k:05d}", "image_id": k, "layout_id": f"edge-{k % layouts}", "classes": classes})
    return out


def test_selection_is_deterministic_sorted_unique_and_of_the_requested_size() -> None:
    a = b2.select_frames(_candidates(), n=24, seed=11)
    b = b2.select_frames(_candidates(), n=24, seed=11)
    assert a == b and len(a) == 24
    assert [f["image_id"] for f in a] == sorted(f["image_id"] for f in a)
    assert len({f["record_id"] for f in a}) == 24
    assert a != b2.select_frames(_candidates(), n=24, seed=12)


def test_selection_covers_every_class_of_the_pool_and_spreads_over_layouts() -> None:
    chosen = b2.select_frames(_candidates(), n=24, seed=3, per_class=4, layout_cap=3)
    for cid in (1, 2, 3, 4, 5):
        assert sum(1 for f in chosen if cid in f["classes"]) >= 4, f"class {cid}"
    layouts: dict[str, int] = {}
    for f in chosen:
        layouts[f["layout_id"]] = layouts.get(f["layout_id"], 0) + 1
    assert max(layouts.values()) <= 3 and len(layouts) >= 8


def test_a_class_absent_from_the_pool_is_reported_not_invented() -> None:
    pool = _candidates(with_boulder=False)
    chosen = b2.select_frames(pool, n=24, seed=3)
    assert all(5 not in f["classes"] for f in chosen)
    assert b2.class_coverage(chosen)[5] == 0 and b2.class_coverage(chosen)[1] >= 4


def test_a_rare_class_with_fewer_frames_than_the_quota_takes_all_of_them() -> None:
    pool = _candidates(with_boulder=False)
    for k in (7, 77):  # two boulder frames only
        pool[k]["classes"][5] = 1
    chosen = b2.select_frames(pool, n=24, seed=3, per_class=4)
    assert b2.class_coverage(chosen)[5] == 2


def test_selection_refuses_a_pool_smaller_than_n_or_an_empty_request() -> None:
    with pytest.raises(ValueError, match="24"):
        b2.select_frames(_candidates(n=10), n=24, seed=1)
    with pytest.raises(ValueError):
        b2.select_frames(_candidates(), n=0, seed=1)


def test_letterbox_parameters_of_a_1280_by_720_frame() -> None:
    p = b2.letterbox_params(1280, 720)
    assert (p.scale, p.left, p.top) == (0.5, 0, 140)
    assert b2.to_frame_xywh([100.0, 50.0, 40.0, 20.0], p) == [50.0, 165.0, 20.0, 10.0]


def test_recorded_predictions_are_moved_into_the_frame_clipped_and_renumbered() -> None:
    p = b2.letterbox_params(1280, 720)
    recorded = [
        {"image_id": 40, "category_id": 1, "bbox": [100.0, 50.0, 40.0, 20.0], "score": 0.91234567},
        {"image_id": 40, "category_id": 3, "bbox": [1270.0, 710.0, 40.0, 40.0], "score": 0.5},  # one corner inside the frame
        {"image_id": 99, "category_id": 2, "bbox": [0.0, 0.0, 10.0, 10.0], "score": 0.9},  # not a shipped frame
    ]
    got = b2.recorded_to_frame(recorded, {40: 7}, p)
    assert [r["image_id"] for r in got] == [7, 7]
    assert got[0]["bbox"] == [50.0, 165.0, 20.0, 10.0] and got[0]["score"] == 0.912346
    x, y, w, h = got[1]["bbox"]
    assert x == 635.0 and y == 495.0 and x + w <= 640.0 and y + h <= 640.0
    assert all(r["category_id"] in (1, 2, 3, 4, 5) for r in got)


def test_graph_outputs_become_coco_results_above_the_threshold_with_boxes_clipped() -> None:
    labels = np.array([0, 3, 1, 4], dtype=np.int64)
    boxes = np.array([[10, 20, 110, 220], [630, 630, 700, 700], [5, 5, 5, 50], [1, 1, 3, 3]], dtype=np.float32)
    scores = np.array([0.9, 0.6, 0.8, 0.3], dtype=np.float32)
    got = b2.results_from_graph(5, labels, boxes, scores, threshold=0.4)
    assert [(r["category_id"], r["image_id"]) for r in got] == [(1, 5), (4, 5)]  # the zero-width box is dropped, 0.3 is below
    assert got[0]["bbox"] == [10.0, 20.0, 100.0, 200.0]
    assert got[1]["bbox"] == [630.0, 630.0, 10.0, 10.0]  # clipped to 640
    assert got[0]["score"] == pytest.approx(0.9, abs=1e-6)


def test_ground_truth_is_a_valid_coco_document_in_frame_pixels() -> None:
    p = b2.letterbox_params(1280, 720)
    annotations = [
        {"id": 1, "image_id": 40, "category_id": 1, "bbox": [100, 50, 40, 20], "area": 800, "iscrowd": 0, "segmentation": [[100, 50, 140, 50, 140, 70, 100, 70]]},
        {"id": 2, "image_id": 41, "category_id": 4, "bbox": [0, 0, 10, 10], "area": 100, "iscrowd": 0, "segmentation": [[0, 0, 10, 0, 10, 10, 0, 10]]},
    ]
    doc = b2.ground_truth_document([("frames/frame-01.webp", 40), ("frames/frame-02.webp", 41)], annotations, p)
    assert schema_errors("coco-instances.schema.json", doc) == []
    assert [im["id"] for im in doc["images"]] == [1, 2] and all(im["width"] == im["height"] == 640 for im in doc["images"])
    first = doc["annotations"][0]
    assert first["bbox"] == [50.0, 165.0, 20.0, 10.0] and first["segmentation"] == [[50.0, 165.0, 70.0, 165.0, 70.0, 175.0, 50.0, 175.0]]
    assert first["area"] == pytest.approx(200.0)
    assert [a["image_id"] for a in doc["annotations"]] == [1, 2]


def _eval_doc() -> dict:
    label = "calibrated synthetic — not validated against real data"

    def row(model: str, arm: str, cls: str, ap50: float) -> dict:
        return {"model": model, "precision": "fp32", "training_arm": arm, "family": "pit", "task": "box", "class": cls, "support": 130, "ap50": ap50, "ap50_95": ap50 / 2, "ap50_interval": [ap50 - 0.05, ap50 + 0.05], "descriptive": False, "honesty_label": label, "sim_to_real": "not measured"}

    classes = ["haul_truck", "shovel", "light_vehicle", "person", "boulder"]
    rows = [row("d-fine-s", "S", c, 0.8 - 0.1 * i) for i, c in enumerate(classes)]
    rows += [row("d-fine-n", "S", c, 0.7 - 0.1 * i) for i, c in enumerate(classes)]
    rows += [row("d-fine-s", "U", c, 0.1) for c in classes]
    summary = [
        {"model": "d-fine-s", "precision": "fp32", "training_arm": "S", "family": "pit", "task": "box", "metric": "map50", "value": 0.6, "interval": [0.55, 0.65], "classes_included": classes, "descriptive": False},
        {"model": "d-fine-n", "precision": "fp32", "training_arm": "S", "family": "pit", "task": "box", "metric": "map50", "value": 0.5, "interval": [0.45, 0.55], "classes_included": classes, "descriptive": False},
        {"model": "d-fine-s", "precision": "fp32", "training_arm": "U", "family": "pit", "task": "box", "metric": "map50", "value": 0.1, "interval": [0.05, 0.15], "classes_included": classes, "descriptive": False},
        {"model": "d-fine-n", "precision": "fp32", "training_arm": "S", "family": "pooled", "task": "box", "metric": "map50", "value": 0.5, "interval": [0.45, 0.55], "classes_included": classes, "descriptive": False},
    ]
    return {"per_class": rows, "summary": summary}


def test_the_winner_is_the_best_structured_arm_detector_by_pit_map50() -> None:
    doc = _eval_doc()
    assert b2.winning_model(doc) == ("d-fine-s", "S")
    doc["summary"][1]["value"] = 0.7  # d-fine-n now leads
    assert b2.winning_model(doc) == ("d-fine-n", "S")


def test_the_winner_ignores_the_unstructured_ablation_and_an_empty_report() -> None:
    doc = _eval_doc()
    doc["summary"][2]["value"] = 0.99  # the U arm must not win
    assert b2.winning_model(doc) == ("d-fine-s", "S")
    with pytest.raises(ValueError, match="no evaluated"):
        b2.winning_model({"per_class": [], "summary": []})


def test_the_ap_table_holds_one_row_per_class_with_the_synthetic_labels() -> None:
    rows = b2.ap_table(_eval_doc(), "d-fine-s", "S")
    assert [r["class"] for r in rows] == ["haul_truck", "shovel", "light_vehicle", "person", "boulder"]
    assert rows[0]["ap50"] == pytest.approx(0.8) and rows[0]["support"] == 130
    assert all(r["sim_to_real"] == "not measured" and r["honesty_label"].startswith("calibrated synthetic") for r in rows)
    with pytest.raises(ValueError, match="no rows"):
        b2.ap_table(_eval_doc(), "rf-detr-seg-n", "S")
