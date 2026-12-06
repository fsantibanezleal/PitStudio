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


# ---------------------------------------------------------------------------------------------------------------------
# the files of the run
# ---------------------------------------------------------------------------------------------------------------------
LANE_GATE_BYTES = 25_000_000


def _write_json(path: Path, doc: Any) -> None:
    path.write_text(json.dumps(doc, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")


def build_bundle(
    *,
    out: Path,
    records: Sequence[Mapping[str, Any]],
    root: Path,
    frames: Sequence[Mapping[str, Any]],
    recorded: Sequence[Mapping[str, Any]],
    live: Sequence[Mapping[str, Any]],
    winner: tuple[str, str],
    evaluation: Mapping[str, Any],
    letterbox: Letterbox,
    size: int = SIZE,
    threshold: float,
    live_model: Mapping[str, Any],
) -> dict[str, Any]:
    """Write the files of the B2 browser run into `out`.

    `frames` are the chosen candidates (`select_frames`), `recorded` the predictions of the winning detector from the evaluation
    job (original pixels, evaluation image ids) and `live` the predictions of the shipped browser model on the same frames
    (ONNX Runtime CPU, frame pixels, frame ids 1..n). A report computed on a fixture index, a model file that is a fixture or over
    the lane gate, and an empty frame list are refused: nothing of a pretrained or fixture model is ever published.
    """
    from PIL import Image

    from pitstudio_pipeline.perception import honesty

    if evaluation.get("fixture"):
        raise ValueError("the evaluation comes from a fixture index: no metric is published from a fixture")
    if live_model.get("fixture"):
        raise ValueError("the live model is a fixture (pretrained checkpoint): fixtures are never published")
    if int(live_model["bytes"]) > LANE_GATE_BYTES:
        raise ValueError(f"the live model is over the lane gate of {LANE_GATE_BYTES} bytes")
    if not frames:
        raise ValueError("no frames were chosen: a run shows at least one held-out frame")
    out = Path(out)
    (out / "frames").mkdir(parents=True, exist_ok=True)
    by_id = {r["record_id"]: r for r in records}
    names: list[tuple[str, int]] = []
    annotations: list[dict[str, Any]] = []
    index_frames: list[dict[str, Any]] = []
    coco_cache: dict[str, dict[int, list[dict[str, Any]]]] = {}
    for k, c in enumerate(frames, start=1):
        rec = by_id[c["record_id"]]
        name = f"frames/frame-{k:02d}.webp"
        Image.fromarray(frame_pixels(Path(root) / rec["image"]["path"], size=size)).save(out / name, "WEBP", lossless=True)
        path = rec["coco"]["path"]
        if path not in coco_cache:
            doc = json.loads((Path(root) / path).read_text(encoding="utf-8"))
            grouped: dict[int, list[dict[str, Any]]] = {}
            for a in doc["annotations"]:
                grouped.setdefault(int(a["image_id"]), []).append(a)
            coco_cache[path] = grouped
        for a in coco_cache[path].get(int(rec["coco_image_id"]), []):
            annotations.append({**a, "image_id": int(c["image_id"])})
        names.append((name, int(c["image_id"])))
        index_frames.append(
            {"id": k, "file_name": name, "record_id": c["record_id"], "layout_id": c["layout_id"], "classes": {str(cid): n for cid, n in sorted(c["classes"].items())}}
        )
    _write_json(out / "ground-truth.coco.json", ground_truth_document(names, annotations, letterbox))
    image_map = {int(c["image_id"]): k for k, c in enumerate(frames, start=1)}
    _write_json(out / "predictions-recorded.coco-results.json", recorded_to_frame(recorded, image_map, letterbox))
    _write_json(out / "predictions-d-fine-n-ort-cpu.coco-results.json", [dict(r) for r in live])
    model, arm = winner
    rows = ap_table(evaluation, model, arm)
    labels = {"honesty_label": honesty.HONESTY_LABEL, "sim_to_real": honesty.NOT_MEASURED, "test_data": "synthetic held-out"}
    models = [
        {"model": r["model"], "arm": r["training_arm"], "map50": r["value"], "interval": r.get("interval")}
        for r in evaluation.get("summary", [])
        if r.get("family") == "pit" and r.get("task") == "box" and r.get("training_arm") == "S"
    ]
    _write_json(
        out / "ap-table.json",
        {**labels, "model": model, "arm": arm, "rows": rows, "models_map50": models, "protocol": "pycocotools box AP, IoU 0.50 and 0.50:0.95, pit family, held-out test split"},
    )
    index = {
        **labels,
        "kind": "b2-held-out-frames",
        "coordinates": "pixels of the shipped 640 x 640 letterboxed frame (the long side of the render scaled to 640, grey 114 bands)",
        "score_threshold": threshold,
        "recorded_model": {"model": model, "arm": arm},
        "live_model": {k: live_model[k] for k in ("file", "sha256", "bytes", "precision")},
        "class_coverage": {str(cid): n for cid, n in class_coverage(frames).items()},
        "frames": index_frames,
    }
    _write_json(out / "frames-index.json", index)
    best = next((m for m in models if m["model"] == model), None)
    _write_json(
        out / "results-summary.json",
        {
            **labels,
            "headline": [
                {"name": "Held-out frames shown", "value": len(frames), "unit": "frames", "note": "stratified over the scenario layouts and the classes; synthetic held-out, sim-to-real not measured"},
                {"name": f"Box mAP50 of {model} on the held-out split", "value": None if best is None else best["map50"], "unit": "mAP50", "note": "pit family, synthetic held-out; sim-to-real not measured"},
                {"name": "Browser model", "value": int(live_model["bytes"]), "unit": "bytes", "note": f"{live_model['file']} ({live_model['precision']}), run in the page with ONNX Runtime Web (WASM)"},
            ],
            "extra": {"frames": len(frames), "recorded_model": model, "live_model": live_model["file"]},
        },
    )
    return {"frames": len(frames), "files": sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file())}


# ---------------------------------------------------------------------------------------------------------------------
# golden frames of the parity run (FR-018-58, FR-018-57)
# ---------------------------------------------------------------------------------------------------------------------
GOLDEN_MIN = 200


def golden_record_ids(records: Sequence[Mapping[str, Any]], *, n: int = GOLDEN_MIN, seed: int) -> list[str]:
    """`n` seeded record ids of the held-out pit test records, sorted; a golden set never reaches into training data."""
    if n < GOLDEN_MIN:
        raise ValueError(f"a golden set holds at least {GOLDEN_MIN} inputs, {n} requested")
    pool = sorted(r["record_id"] for r in records if r["split"] == "test" and r["family"] == "pit")
    if len(pool) < n:
        raise ValueError(f"only {len(pool)} test records are available, {n} needed")
    picks = np.random.default_rng(seed).choice(len(pool), size=n, replace=False)
    return sorted(pool[int(i)] for i in picks)


def frame_pixels(path: Path, *, size: int = SIZE) -> np.ndarray:
    """The shipped frame of a render: RGB, letterboxed to `size` x `size` (grey 114 padding, bilinear), the detector input."""
    from PIL import Image

    image = np.asarray(Image.open(path).convert("RGB"))
    h, w = image.shape[:2]
    scale = size / max(h, w)
    nh, nw = round(h * scale), round(w * scale)
    canvas = np.full((size, size, 3), 114, dtype=np.uint8)
    top, left = (size - nh) // 2, (size - nw) // 2
    canvas[top : top + nh, left : left + nw] = np.asarray(Image.fromarray(image).resize((nw, nh), Image.BILINEAR))
    return canvas


def write_detector_golden(
    folder: Path,
    name: str,
    frames: np.ndarray,
    outputs: Mapping[str, np.ndarray],
    *,
    record_ids: Sequence[str],
    model_sha256: str,
) -> dict[str, Any]:
    """The golden bundle of a detector file: frames (uint8 [N, 640, 640, 3]) and the ONNX Runtime CPU outputs, hashed."""
    from pitstudio_pipeline.export.browser_models import write_golden_bundle

    meta = {"record_ids": list(record_ids), "model_sha256": model_sha256, "reference": "ONNX Runtime CPU", "n": int(frames.shape[0])}
    return write_golden_bundle(Path(folder), name, {"frames_u8": frames, **dict(outputs)}, meta)


def detector_reference(onnx_path: Path, frames: np.ndarray) -> dict[str, np.ndarray]:
    """ONNX Runtime CPU outputs of a detector file on uint8 frames [N, 640, 640, 3]: labels, boxes and scores of the 300 queries."""
    import onnxruntime as ort

    session = ort.InferenceSession(str(onnx_path), providers=["CPUExecutionProvider"])
    sizes = np.array([[SIZE, SIZE]], dtype=np.int64)
    labels, boxes, scores = [], [], []
    for frame in frames:
        # float32(i) / float32(255): the spec 009 preprocessing and the u8 table of the browser (FR-018-58)
        x = (np.transpose(frame, (2, 0, 1)).astype(np.float32) / np.float32(255.0))[None]
        lab, box, sc = session.run(["labels", "boxes", "scores"], {"images": x, "orig_target_sizes": sizes})
        labels.append(lab[0])
        boxes.append(box[0])
        scores.append(sc[0])
    return {"labels": np.stack(labels), "boxes": np.stack(boxes), "scores": np.stack(scores)}


def golden_stage(onnx_path: Path, data: Path, out: Path, *, n: int = GOLDEN_MIN, seed: int = 20261007) -> dict[str, Any]:
    """Write the golden bundle of a detector file: `n` held-out test frames and the ONNX Runtime CPU outputs on them."""
    from pitstudio_pipeline.export.browser_models import sha256_of
    from pitstudio_pipeline.perception.loader import read_index

    root = Path(data) / "processed" / "perception"
    records = [dict(r) for r in read_index(root / "index.jsonl").records]
    ids = golden_record_ids(records, n=n, seed=seed)
    by_id = {r["record_id"]: r for r in records}
    frames = np.stack([frame_pixels(root / by_id[i]["image"]["path"]) for i in ids])
    outputs = detector_reference(Path(onnx_path), frames)
    return write_detector_golden(Path(out), Path(onnx_path).stem, frames, outputs, record_ids=ids, model_sha256=sha256_of(onnx_path))


def frame_xyxy_to_original_xywh(box: Sequence[float], p: Letterbox, width: int, height: int) -> list[float] | None:
    """A graph box (xyxy, frame pixels) as `[x, y, w, h]` in the pixels of the original render, clipped to it; None without area."""
    x0, y0, x1, y1 = (float(v) for v in box)
    ox0, oy0 = min(max((x0 - p.left) / p.scale, 0.0), float(width)), min(max((y0 - p.top) / p.scale, 0.0), float(height))
    ox1, oy1 = min(max((x1 - p.left) / p.scale, 0.0), float(width)), min(max((y1 - p.top) / p.scale, 0.0), float(height))
    if ox1 - ox0 <= 0.0 or oy1 - oy0 <= 0.0:
        return None
    return [ox0, oy0, ox1 - ox0, oy1 - oy0]


def check_export_record(record: Mapping[str, Any]) -> None:
    """The bundle is built only from an export of a trained checkpoint whose fp16 file passed the layer-2 gate and fits the lane gate."""
    if record.get("fixture") is not False:
        raise ValueError("the export record is a fixture (a pretrained checkpoint): fixtures are never published")
    layer2 = record.get("layer2")
    if not isinstance(layer2, Mapping) or "verdict" not in layer2:
        raise ValueError("the export record has no layer-2 verdict")
    if layer2["verdict"] != "pass":
        raise ValueError(f"the fp16 file was rejected by the layer-2 gate: {layer2.get('reason', 'no reason recorded')}")
    if int(record.get("fp16", {}).get("bytes", 0)) > LANE_GATE_BYTES:
        raise ValueError(f"the fp16 file is over the lane gate of {LANE_GATE_BYTES} bytes")


def onnx_test_detections(onnx_path: Path, records: Sequence[Mapping[str, Any]], root: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """(ground truth, detections) of a detector file on the held-out pit test split by ONNX Runtime CPU: boxes in the pixels of the original render,
    evaluation image ids as in `infer.test_records`, every one of the 300 graph rows kept (the evaluation job's protocol)."""
    import onnxruntime as ort

    from pitstudio_pipeline.perception import infer

    gt, _, _ = infer.build_test_gt(records, root)
    session = ort.InferenceSession(str(onnx_path), providers=["CPUExecutionProvider"])
    sizes = np.array([[SIZE, SIZE]], dtype=np.int64)
    detections: list[dict[str, Any]] = []
    for k, rec in enumerate(infer.test_records(records), start=1):
        w, h = int(rec["image"]["width_px"]), int(rec["image"]["height_px"])
        p = letterbox_params(w, h)
        x = (np.transpose(frame_pixels(root / rec["image"]["path"]), (2, 0, 1)).astype(np.float32) / np.float32(255.0))[None]
        lab, box, sc = session.run(["labels", "boxes", "scores"], {"images": x, "orig_target_sizes": sizes})
        for label, b, score in zip(lab[0], box[0], sc[0], strict=True):
            xywh = frame_xyxy_to_original_xywh(b, p, w, h)
            if xywh is not None:
                detections.append({"image_id": k, "category_id": int(label) + 1, "bbox": xywh, "score": float(score)})
    return gt, detections


def evaluation_doc(gt: Mapping[str, Any], detections: Sequence[Mapping[str, Any]], *, model: str, arm: str = "S") -> dict[str, Any]:
    """An evaluation document (per-class rows and one summary row, with the synthetic labels) of one detector on the held-out split, by the
    evaluation job's own AP code; it stands in for `detection-eval.json` until job 9b has run."""
    from pitstudio_pipeline.perception import evaluate, honesty

    result = evaluate.evaluate_boxes(gt, detections)
    names = dict(CLASSES)
    rows = []
    for cid, m in result.per_class.items():
        row: dict[str, Any] = {
            "model": model,
            "precision": "fp32",
            "training_arm": arm,
            "family": "pit",
            "task": "box",
            "class": names[cid],
            "support": int(m.support),
            "descriptive": cid not in result.classes_included,
            "honesty_label": honesty.HONESTY_LABEL,
            "sim_to_real": honesty.NOT_MEASURED,
        }
        if m.ap50 is not None:
            row["ap50"], row["ap50_95"] = float(m.ap50), float(m.ap50_95)
        rows.append(row)
    summary = {
        "model": model,
        "precision": "fp32",
        "training_arm": arm,
        "family": "pit",
        "task": "box",
        "metric": "map50",
        "classes_included": [names[c] for c in result.classes_included],
        "descriptive": False,
    }
    if result.map50 is not None:
        summary["value"] = float(result.map50)
    return {"per_class": rows, "summary": [summary]}


def onnx_map50(onnx_path: Path, records: Sequence[Mapping[str, Any]], root: Path) -> float:
    """Box mAP50 of a detector file on the held-out pit test split, by ONNX Runtime CPU, with the evaluation job's matching."""
    gt, detections = onnx_test_detections(onnx_path, records, root)
    value = evaluation_doc(gt, detections, model="d-fine-n")["summary"][0].get("value")
    if value is None:
        raise ValueError("the held-out split has no class with enough instances for a mAP50")
    return float(value)


def export_stage(checkpoint: Path, data: Path, out: Path) -> dict[str, Any]:
    """Export a TRAINED D-FINE-N checkpoint (FR-009-35), make its fp16 variant and gate it by the mAP50 on the held-out split (FR-009-39)."""
    from pitstudio_pipeline.export import browser_models as bm
    from pitstudio_pipeline.export.precision import layer2_gate
    from pitstudio_pipeline.perception.loader import read_index

    checkpoint, out = Path(checkpoint), Path(out)
    record_path = checkpoint.parent / "training_record.json"
    if not record_path.is_file():
        raise ValueError(f"{record_path} is absent: a checkpoint without a training record is a pretrained fixture and is never exported for the site")
    training = json.loads(record_path.read_text(encoding="utf-8"))
    out.mkdir(parents=True, exist_ok=True)
    fp32 = bm.export_detector(checkpoint, out / "d-fine-n-fp32.onnx")
    fp16 = out / "d-fine-n-fp16.onnx"
    bm.make_fp16(Path(fp32["path"]), fp16)
    root = Path(data) / "processed" / "perception"
    records = [dict(r) for r in read_index(root / "index.jsonl").records]
    map32, map16 = onnx_map50(Path(fp32["path"]), records, root), onnx_map50(fp16, records, root)
    gate = layer2_gate(metric_fp32=100.0 * map32, metric_variant=100.0 * map16)
    record = {
        "fixture": False,
        "checkpoint_sha256": training.get("checkpoint_sha256"),
        "training_set_sha256": training.get("training_set_sha256"),
        "fp32": fp32,
        "fp16": {"path": str(fp16), "sha256": bm.sha256_of(fp16), "bytes": fp16.stat().st_size},
        "layer2": {"map50_fp32": map32, "map50_fp16": map16, "delta_pp": gate.delta_pp, "verdict": gate.verdict, "reason": gate.reason},
    }
    (out / "export-record.json").write_text(json.dumps(record, indent=1, sort_keys=True), encoding="utf-8")
    return record


def bundle_stage(data: Path, models: Path, export_dir: Path, out: Path, *, n: int = 24, seed: int = 20261203, threshold: float = 0.3) -> dict[str, Any]:
    """Build the files of the B2 browser run from the evaluation job, its predictions and the exported fp16 file (after `export_stage`)."""
    from pitstudio_pipeline.perception.loader import read_index

    record = json.loads((Path(export_dir) / "export-record.json").read_text(encoding="utf-8"))
    check_export_record(record)
    root = Path(data) / "processed" / "perception"
    records = [dict(r) for r in read_index(root / "index.jsonl").records]
    by_id = {r["record_id"]: r for r in records}
    eval_path = Path(models) / "perception" / "detection-eval.json"
    if eval_path.is_file():
        evaluation = json.loads(eval_path.read_text(encoding="utf-8"))
        winner = winning_model(evaluation)
        body = json.loads((Path(models) / "perception" / "predictions" / f"{winner[0]}-{winner[1]}-fp32.json").read_text(encoding="utf-8"))
        if body.get("fixture"):
            raise ValueError("the predictions of the winning detector come from a fixture")
        recorded = body["detections"]
    else:
        # job 9b has not run: the run states that it shows D-FINE-N (the browser model) and is superseded when 9b names the best model
        gt, recorded = onnx_test_detections(Path(record["fp32"]["path"]), records, root)
        evaluation = evaluation_doc(gt, recorded, model="d-fine-n")
        winner = ("d-fine-n", "S")
    chosen = select_frames(frame_candidates(records, root), n=n, seed=seed)
    frames = np.stack([frame_pixels(root / by_id[c["record_id"]]["image"]["path"]) for c in chosen])
    # the live browser file is the fp32 D-FINE-N (the fp16 file failed the golden parity); its ONNX Runtime CPU boxes are the live reference
    outputs = detector_reference(Path(record["fp32"]["path"]), frames)
    live: list[dict[str, Any]] = []
    for k in range(len(chosen)):
        live.extend(results_from_graph(k + 1, outputs["labels"][k], outputs["boxes"][k], outputs["scores"][k], threshold=0.05))
    first = by_id[chosen[0]["record_id"]]
    live_model = {"file": "d-fine-n-fp32.onnx", "sha256": record["fp32"]["sha256"], "bytes": record["fp32"]["bytes"], "precision": "fp32", "fixture": False}
    manifest = build_bundle(
        out=Path(out),
        records=records,
        root=root,
        frames=chosen,
        recorded=recorded,
        live=live,
        winner=winner,
        evaluation=evaluation,
        letterbox=letterbox_params(int(first["image"]["width_px"]), int(first["image"]["height_px"])),
        threshold=threshold,
        live_model=live_model,
    )
    return {**manifest, "winner": winner}


def mark_not_live(bundle: Path, reason: str) -> None:
    """A model that fails its parity is not shown live: the model file leaves the bundle and the index says why (recorded predictions only)."""
    bundle = Path(bundle)
    index_path = bundle / "frames-index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    name = index["live_model"]["file"]
    (bundle / name).unlink(missing_ok=True)
    index["live_model"] = {**index["live_model"], "live": False, "reason": reason}
    _write_json(index_path, index)
    summary_path = bundle / "results-summary.json"
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    summary["extra"]["live_model"] = None
    summary["extra"]["live_model_withheld"] = reason
    summary["headline"] = [h for h in summary["headline"] if h["name"] != "Browser model"]
    _write_json(summary_path, summary)


def main(argv: Sequence[str] | None = None) -> int:
    import argparse
    import sys

    ap = argparse.ArgumentParser(description="B2 browser run tools (CPU)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("golden", help="golden frames and ONNX Runtime CPU outputs of a detector file")
    g.add_argument("--onnx", required=True)
    g.add_argument("--data", required=True)
    g.add_argument("--out", required=True)
    g.add_argument("--n", type=int, default=GOLDEN_MIN)
    e = sub.add_parser("export", help="export a trained D-FINE-N checkpoint (fp32, fp16) and gate the fp16 file by mAP50 on the held-out split")
    e.add_argument("--checkpoint", required=True)
    e.add_argument("--data", required=True)
    e.add_argument("--out", required=True)
    b = sub.add_parser("bundle", help="the files of the B2 browser run (24 held-out frames, ground truth, predictions, AP table, model)")
    b.add_argument("--data", required=True)
    b.add_argument("--models", required=True)
    b.add_argument("--export", required=True)
    b.add_argument("--out", required=True)
    b.add_argument("--n", type=int, default=24)
    b.add_argument("--withhold-live", default=None, help="reason: the model file fails its parity and is not shown live")
    args = ap.parse_args(argv)
    if args.cmd == "golden":
        manifest = golden_stage(Path(args.onnx), Path(args.data), Path(args.out), n=args.n)
        print(json.dumps({"name": manifest["name"], "n": manifest["n"], "model_sha256": manifest["model_sha256"]}))
    elif args.cmd == "export":
        record = export_stage(Path(args.checkpoint), Path(args.data), Path(args.out))
        print(json.dumps(record["layer2"]))
    else:
        result = bundle_stage(Path(args.data), Path(args.models), Path(args.export), Path(args.out), n=args.n)
        if args.withhold_live:
            mark_not_live(Path(args.out), args.withhold_live)
        print(json.dumps(result))
    return 0


if __name__ == "__main__":
    import sys

    sys.exit(main())
