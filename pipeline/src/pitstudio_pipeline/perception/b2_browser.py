"""The B2 browser run: 24 held-out frames of the Isaac Sim set with their ground truth and predictions in the pixels of the shipped frame.

The detector runs on a 640 x 640 letterboxed frame (spec 009, `train_dfine.letterbox`: scale of the long side, grey padding,
the 1280 x 720 render centred between two bands). The browser engine answers in the pixels of that frame, so the published
frames, the ground truth and the recorded predictions are all expressed in them: the visitor sees the recorded boxes and the
live boxes on the same image (decision 1 of track M1). Predictions of the evaluation job are in the pixels of the original
render; `recorded_to_frame` moves them. Nothing here reads a checkpoint or runs a model.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from pitstudio_pipeline.perception.classes import CLASSES

SIZE = 640
CLASS_IDS = tuple(cid for cid, _ in CLASSES)
DETECTORS = ("d-fine-n", "d-fine-s", "rf-detr-seg-n")


@dataclass(frozen=True)
class Letterbox:
    """Placement of an original frame inside the square frame: `x_frame = x * scale + left`, `y_frame = y * scale + top`."""

    scale: float
    left: int
    top: int
    size: int = SIZE


def letterbox_params(width: int, height: int, size: int = SIZE) -> Letterbox:
    """The geometry of `train_dfine.letterbox` for an image of `width` x `height`."""
    scale = size / max(width, height)
    nh, nw = round(height * scale), round(width * scale)
    return Letterbox(scale, (size - nw) // 2, (size - nh) // 2, size)


def to_frame_xywh(box: Sequence[float], p: Letterbox) -> list[float]:
    x, y, w, h = (float(v) for v in box)
    return [x * p.scale + p.left, y * p.scale + p.top, w * p.scale, h * p.scale]


def _clip_xywh(x: float, y: float, w: float, h: float, size: int) -> list[float] | None:
    x0, y0, x1, y1 = max(x, 0.0), max(y, 0.0), min(x + w, float(size)), min(y + h, float(size))
    if x1 - x0 <= 0.0 or y1 - y0 <= 0.0:
        return None
    return [round(x0, 3), round(y0, 3), round(x1 - x0, 3), round(y1 - y0, 3)]


def recorded_to_frame(
    detections: Sequence[Mapping[str, Any]], image_map: Mapping[int, int], p: Letterbox
) -> list[dict[str, Any]]:
    """Predictions of the evaluation job (original pixels, evaluation image ids) as COCO results on the shipped frames.

    `image_map` maps an evaluation image id to its frame id; detections of any other image are dropped, boxes are clipped to
    the frame and a box with no area left is dropped.
    """
    out: list[dict[str, Any]] = []
    for d in detections:
        frame_id = image_map.get(int(d["image_id"]))
        if frame_id is None:
            continue
        x, y, w, h = to_frame_xywh(d["bbox"], p)
        box = _clip_xywh(x, y, w, h, p.size)
        if box is None:
            continue
        out.append({"image_id": frame_id, "category_id": int(d["category_id"]), "bbox": box, "score": round(float(d["score"]), 6)})
    return out


def results_from_graph(
    image_id: int, labels: Sequence[int], boxes: np.ndarray, scores: Sequence[float], threshold: float
) -> list[dict[str, Any]]:
    """COCO results of one graph output (labels 0..4, xyxy boxes in frame pixels): rows with a score above the threshold."""
    out: list[dict[str, Any]] = []
    for label, b, score in zip(labels, np.asarray(boxes, dtype=np.float64).reshape(-1, 4), scores, strict=True):
        if not float(score) > threshold:
            continue
        box = _clip_xywh(b[0], b[1], b[2] - b[0], b[3] - b[1], SIZE)
        if box is None:
            continue
        out.append({"image_id": int(image_id), "category_id": int(label) + 1, "bbox": box, "score": round(float(score), 6)})
    return out


def _polygon_to_frame(poly: Sequence[float], p: Letterbox) -> list[float]:
    return [
        round(float(v) * p.scale + (p.left if i % 2 == 0 else p.top), 3) for i, v in enumerate(poly)
    ]


def ground_truth_document(
    frames: Sequence[tuple[str, int]], annotations: Sequence[Mapping[str, Any]], p: Letterbox
) -> dict[str, Any]:
    """A `coco-instances` document of the shipped frames: `frames` is (file name, source image id) in frame order (ids 1..n)."""
    ids = {src: k for k, (_, src) in enumerate(frames, start=1)}
    images = [{"id": k, "file_name": name, "width": p.size, "height": p.size} for k, (name, _) in enumerate(frames, start=1)]
    out: list[dict[str, Any]] = []
    for a in annotations:
        frame_id = ids.get(int(a["image_id"]))
        if frame_id is None:
            continue
        box = [round(v, 3) for v in to_frame_xywh(a["bbox"], p)]
        out.append(
            {
                "id": len(out) + 1,
                "image_id": frame_id,
                "category_id": int(a["category_id"]),
                "bbox": box,
                "segmentation": [_polygon_to_frame(poly, p) for poly in a["segmentation"]],
                "area": round(float(a["area"]) * p.scale * p.scale, 3),
                "iscrowd": 0,
            }
        )
    return {"images": images, "annotations": out, "categories": [{"id": cid, "name": name} for cid, name in CLASSES]}


def class_coverage(frames: Sequence[Mapping[str, Any]]) -> dict[int, int]:
    """Number of the frames that show each class (1..5)."""
    return {cid: sum(1 for f in frames if cid in f["classes"]) for cid in CLASS_IDS}


def select_frames(
    candidates: Sequence[Mapping[str, Any]], *, n: int = 24, seed: int, per_class: int = 4, layout_cap: int = 2
) -> list[dict[str, Any]]:
    """`n` frames of the held-out pool, stratified over the classes and the scenario layouts, deterministic in `seed`.

    A candidate is `{"record_id", "image_id", "layout_id", "classes": {category id: instance count}}`. Greedy: each step takes the
    candidate that shows most classes still under their quota (`per_class`, or every frame of a class that has fewer),
    then the layout used least, then the first in a seeded order; no layout is used more than `layout_cap` times while another
    candidate remains. The result is sorted by image id.
    """
    if n < 1:
        raise ValueError("n must be at least 1")
    if len(candidates) < n:
        raise ValueError(f"the pool holds {len(candidates)} frames, {n} are needed")
    order = np.random.default_rng(seed).permutation(len(candidates))
    pool = [dict(candidates[int(i)]) for i in order]
    available = {cid: sum(1 for c in pool if cid in c["classes"]) for cid in CLASS_IDS}
    quota = {cid: min(per_class, available[cid]) for cid in CLASS_IDS}
    chosen: list[dict[str, Any]] = []
    taken: set[int] = set()
    coverage = dict.fromkeys(CLASS_IDS, 0)
    layouts: dict[str, int] = {}
    for _ in range(n):
        best: tuple[tuple[int, int], int] | None = None
        for strict in (True, False):
            for k, c in enumerate(pool):
                if k in taken or (strict and layouts.get(c["layout_id"], 0) >= layout_cap):
                    continue
                gain = sum(1 for cid in c["classes"] if cid in quota and coverage[cid] < quota[cid])
                score = (gain, -layouts.get(c["layout_id"], 0))
                if best is None or score > best[0]:
                    best = (score, k)
            if best is not None:
                break
        assert best is not None
        k = best[1]
        taken.add(k)
        c = pool[k]
        chosen.append(c)
        layouts[c["layout_id"]] = layouts.get(c["layout_id"], 0) + 1
        for cid in c["classes"]:
            if cid in coverage:
                coverage[cid] += 1
    return sorted(chosen, key=lambda f: int(f["image_id"]))


def frame_candidates(records: Sequence[Mapping[str, Any]], root: Path) -> list[dict[str, Any]]:
    """Candidates of the held-out pit test records (evaluation image id = position in `infer.test_records`)."""
    from pitstudio_pipeline.perception import infer

    out: list[dict[str, Any]] = []
    cache: dict[str, dict[int, list[dict[str, Any]]]] = {}
    for k, rec in enumerate(infer.test_records(records), start=1):
        path = rec["coco"]["path"]
        if path not in cache:
            doc = json.loads((Path(root) / path).read_text(encoding="utf-8"))
            by_image: dict[int, list[dict[str, Any]]] = {}
            for a in doc["annotations"]:
                by_image.setdefault(int(a["image_id"]), []).append(a)
            cache[path] = by_image
        counts: dict[int, int] = {}
        for a in cache[path].get(int(rec["coco_image_id"]), []):
            counts[int(a["category_id"])] = counts.get(int(a["category_id"]), 0) + 1
        out.append({"record_id": rec["record_id"], "image_id": k, "layout_id": rec["layout_id"], "classes": counts})
    return out


def winning_model(evaluation: Mapping[str, Any]) -> tuple[str, str]:
    """(model, arm) of the best detector of the evaluation by its pit box mAP50; the unstructured-arm ablation never wins."""
    best: tuple[float, str, str] | None = None
    for row in evaluation.get("summary", []):
        if (
            row.get("training_arm") != "S"
            or row.get("family") != "pit"
            or row.get("task") != "box"
            or row.get("model") not in DETECTORS
            or not isinstance(row.get("value"), int | float)
        ):
            continue
        key = (float(row["value"]), str(row["model"]), "S")
        if best is None or key[0] > best[0] or (key[0] == best[0] and key[1] < best[1]):
            best = key
    if best is None:
        raise ValueError("the evaluation has no evaluated structured-arm detector with a pit mAP50")
    return best[1], best[2]


def ap_table(evaluation: Mapping[str, Any], model: str, arm: str) -> list[dict[str, Any]]:
    """The per-class box AP rows of one detector, in class order, with the synthetic labels of every row."""
    rows = {
        r["class"]: r
        for r in evaluation.get("per_class", [])
        if r.get("model") == model and r.get("training_arm") == arm and r.get("family") == "pit" and r.get("task") == "box"
    }
    if not rows:
        raise ValueError(f"the evaluation has no rows for {model} (arm {arm})")
    keys = ("class", "support", "ap50", "ap50_95", "ap50_interval", "ap50_95_interval", "honesty_label", "sim_to_real")
    return [{k: rows[name][k] for k in keys if k in rows[name]} for _, name in CLASSES if name in rows]
