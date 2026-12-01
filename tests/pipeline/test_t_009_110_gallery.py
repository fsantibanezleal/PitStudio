# ruff: noqa: PT018, E501, PERF401
"""T-009-110: the B2 dataset gallery, at most 300 annotated thumbnails with the producer label (FR-009-64, NFR-009-06).

Requirements: FR-009-64, NFR-009-06.

Oracles: a hand-built 64 x 36 frame with one square instance whose blended colour is 0.6 x the frame colour plus 0.4 x the
class colour (integer rounding as stated in the module), the arithmetic of the sheet geometry (columns, rows, tile size,
header height), WebP files read back with Pillow, and the 300-thumbnail cap of NFR-009-06 as a refused request.
"""

from __future__ import annotations

import io
import json
from pathlib import Path

import numpy as np
import pytest
from PIL import Image
from pitstudio_pipeline.perception import gallery, honesty

CLASSES = ["haul_truck", "shovel", "light_vehicle", "person", "boulder"]
PRODUCER = {"application": "NVIDIA Isaac Sim", "version": "6.0.1", "synthetic_data": "Replicator"}


def _coco(annotations: list[tuple[int, list[float]]]) -> dict:
    return {
        "images": [{"id": 1, "file_name": "rgb/000000.png", "width": 64, "height": 36}],
        "annotations": [
            {
                "id": i + 1,
                "image_id": 1,
                "category_id": cat,
                "bbox": [x, y, w, h],
                "segmentation": [[x, y, x + w, y, x + w, y + h, x, y + h]],
                "area": w * h,
                "iscrowd": 0,
            }
            for i, (cat, (x, y, w, h)) in enumerate(annotations_to_boxes(annotations))
        ],
        "categories": [{"id": k + 1, "name": n} for k, n in enumerate(CLASSES)],
    }


def annotations_to_boxes(items: list[tuple[int, list[float]]]) -> list[tuple[int, tuple[float, ...]]]:
    return [(c, tuple(b)) for c, b in items]


def _record(root: Path, i: int, arm: str, cats: list[int], elevation: float, split: str = "train") -> dict:
    rid = f"pit-{arm[0]}-{i:05d}"
    base = root / "frames" / rid
    (base / "rgb").mkdir(parents=True)
    colour = (40 + i % 100, 90, 130)
    Image.fromarray(np.full((36, 64, 3), colour, dtype=np.uint8)).save(base / "rgb" / "000000.png")
    boxes = [(c, [4.0 + 12 * k, 6.0, 10.0, 12.0]) for k, c in enumerate(cats)]
    (base / "coco_instances.json").write_text(json.dumps(_coco(boxes)), encoding="utf-8")
    return {
        "record_id": rid,
        "arm": arm,
        "split": split,
        "family": "pit",
        "layout_id": f"edge-{i % 5}",
        "scenario_seed": i,
        "image": {"path": f"frames/{rid}/rgb/000000.png"},
        "coco": {"path": f"frames/{rid}/coco_instances.json"},
        "coco_image_id": 1,
        "dr": {"sun_elevation_deg": elevation},
    }


def _categories(root: Path, record: dict) -> set[int]:
    coco = json.loads((root / record["coco"]["path"]).read_text(encoding="utf-8"))
    return {a["category_id"] for a in coco["annotations"]}


def _dataset(root: Path) -> list[dict]:
    records = []
    for i in range(40):  # structured: classes 1..4 spread over elevations 5..60
        records.append(_record(root, i, "structured", [1 + i % 4, 1 + (i + 1) % 4], 5.0 + i * 1.4))
    for i in range(40):
        records.append(_record(root, i, "unstructured", [1 + i % 4], 5.0 + i))
    return records


# ---------------------------------------------------------------------------------------------------------------
# drawing
# ---------------------------------------------------------------------------------------------------------------
@pytest.mark.req("FR-009-64")
def test_the_instance_polygon_is_blended_and_the_box_is_drawn_in_the_class_colour() -> None:
    image = Image.fromarray(np.full((36, 64, 3), (100, 100, 100), dtype=np.uint8))
    ann = [
        {
            "category_id": 1,
            "bbox": [10.0, 8.0, 20.0, 12.0],
            "segmentation": [[10.0, 8.0, 30.0, 8.0, 30.0, 20.0, 10.0, 20.0]],
        }
    ]
    out = np.asarray(gallery.draw_annotations(image, ann, scale=1.0))
    colour = np.array(gallery.CLASS_COLOURS["haul_truck"])
    assert out.shape == (36, 64, 3)
    assert tuple(out[14, 20]) == tuple(
        np.round(0.6 * 100 + 0.4 * colour).astype(int)
    )  # inside the mask, off the border
    assert tuple(out[8, 10]) == tuple(colour) and tuple(out[19, 29]) == tuple(colour)  # the box outline
    assert tuple(out[30, 50]) == (100, 100, 100) and tuple(out[2, 2]) == (100, 100, 100)  # untouched elsewhere


@pytest.mark.req("FR-009-64")
def test_the_drawing_scales_the_annotations_with_the_thumbnail() -> None:
    image = Image.fromarray(np.full((18, 32, 3), (50, 50, 50), dtype=np.uint8))
    ann = [{"category_id": 4, "bbox": [20.0, 16.0, 20.0, 12.0], "segmentation": [[20, 16, 40, 16, 40, 28, 20, 28]]}]
    out = np.asarray(gallery.draw_annotations(image, ann, scale=0.5))  # a 64 x 36 frame shown at 32 x 18
    assert tuple(out[8, 10]) == tuple(gallery.CLASS_COLOURS["person"])  # the box top-left corner (10, 8)
    assert tuple(out[1, 1]) == (50, 50, 50)


# ---------------------------------------------------------------------------------------------------------------
# selection
# ---------------------------------------------------------------------------------------------------------------
@pytest.mark.req("FR-009-64")
def test_the_selection_takes_frames_with_the_class_per_arm_spread_over_the_sun_elevation(tmp_path: Path) -> None:
    records = _dataset(tmp_path)
    picks = gallery.select_frames(records, tmp_path, per_arm_class=5)
    assert {(p.arm, p.class_name) for p in picks} == {
        (arm, c) for arm in ("structured", "unstructured") for c in CLASSES[:4]
    }
    for arm in ("structured", "unstructured"):
        for name in CLASSES[:4]:
            chosen = [p for p in picks if p.arm == arm and p.class_name == name]
            assert len(chosen) == 5 and len({p.record_id for p in chosen}) == 5
            elevations = [p.sun_elevation_deg for p in chosen]
            assert elevations == sorted(elevations)
            held = [  # the frames of the arm that hold an instance of the class
                r["dr"]["sun_elevation_deg"]
                for r in records
                if r["arm"] == arm and CLASSES.index(name) + 1 in _categories(tmp_path, r)
            ]
            assert elevations[0] == min(held) and elevations[-1] == max(held)  # evenly spread, ends included
            by_id = {r["record_id"]: r for r in records}
            for p in chosen:  # the frame holds an instance of the class
                assert CLASSES.index(name) + 1 in _categories(tmp_path, by_id[p.record_id])


@pytest.mark.req("FR-009-64")
def test_the_selection_does_not_depend_on_the_record_order(tmp_path: Path) -> None:
    records = _dataset(tmp_path)
    first = gallery.select_frames(records, tmp_path, per_arm_class=4)
    assert gallery.select_frames(list(reversed(records)), tmp_path, per_arm_class=4) == first


@pytest.mark.req("NFR-009-06")
def test_a_request_above_three_hundred_thumbnails_is_refused(tmp_path: Path) -> None:
    records = _dataset(tmp_path)
    assert gallery.MAX_THUMBNAILS == 300
    with pytest.raises(ValueError, match="300"):
        gallery.select_frames(records, tmp_path, per_arm_class=38)  # 38 x 4 classes x 2 arms = 304
    assert len(gallery.select_frames(records, tmp_path, per_arm_class=37)) <= 296  # 37 x 8 = 296, fewer frames exist


@pytest.mark.req("FR-009-64")
def test_a_class_without_an_instance_is_listed_and_a_class_with_few_frames_gives_what_exists(tmp_path: Path) -> None:
    records = _dataset(tmp_path)
    picks = gallery.select_frames(records, tmp_path, per_arm_class=30)
    assert gallery.classes_without_instances(records, tmp_path) == ["boulder"]
    assert len([p for p in picks if p.arm == "structured" and p.class_name == "haul_truck"]) == 20  # 20 frames hold one


# ---------------------------------------------------------------------------------------------------------------
# the sheets
# ---------------------------------------------------------------------------------------------------------------
@pytest.mark.req("FR-009-64")
def test_the_sheets_hold_every_selected_tile_with_the_producer_label(tmp_path: Path) -> None:
    records = _dataset(tmp_path)
    out = tmp_path / "gallery"
    index = gallery.build_gallery(
        records, tmp_path, out, producer=PRODUCER, per_arm_class=5, tile=(32, 18), columns=3, header_px=14
    )
    assert index["thumbnail_count"] == len(index["tiles"]) == 40 and index["thumbnail_count"] <= 300
    assert index["producer"] == PRODUCER and index["sim_to_real"] == "not measured" and index["synthetic"] is True
    assert index["classes_without_instance"] == ["boulder"]
    honesty.check_sim_to_real_labels(index)  # the labels of FR-009-32 hold for the index
    sheets = {t["sheet"] for t in index["tiles"]}
    assert sheets == {f"gallery-{arm}-{c}.webp" for arm in ("structured", "unstructured") for c in CLASSES[:4]}
    for name in sheets:
        tiles = [t for t in index["tiles"] if t["sheet"] == name]
        with Image.open(out / name) as im:
            assert im.format == "WEBP"
            assert im.size == (3 * 32, 14 + 2 * 18)  # 5 tiles in 3 columns: 2 rows below the header
        assert sorted((t["row"], t["column"]) for t in tiles) == [(0, 0), (0, 1), (0, 2), (1, 0), (1, 1)]
    assert {"record_id", "arm", "class_name", "split", "sun_elevation_deg", "layout_id"} <= set(index["tiles"][0])


@pytest.mark.req("FR-009-64")
def test_the_header_names_the_producer_and_the_label_in_the_sheet_pixels(tmp_path: Path) -> None:
    records = _dataset(tmp_path)
    gallery.build_gallery(
        records, tmp_path, tmp_path / "g", producer=PRODUCER, per_arm_class=2, tile=(64, 36), columns=2, header_px=16
    )
    with Image.open(tmp_path / "g" / "gallery-structured-person.webp") as im:
        header = np.asarray(im.convert("RGB"))[:16]
        body = np.asarray(im.convert("RGB"))[16:]
    assert header.std() > 20  # text is drawn on the header strip (a flat strip has no spread)
    assert body.shape[0] == 36  # one row of two tiles
    text = gallery.header_text(PRODUCER, "structured", "person")
    assert "NVIDIA Isaac Sim 6.0.1" in text and "Replicator" in text and "sim-to-real not measured" in text
    assert "structured" in text and "person" in text


@pytest.mark.req("FR-009-64")
def test_the_default_gallery_never_exceeds_the_cap(tmp_path: Path) -> None:
    records = _dataset(tmp_path)
    index = gallery.build_gallery(records, tmp_path, tmp_path / "g", producer=PRODUCER, tile=(16, 9), columns=8)
    assert index["thumbnail_count"] <= 300
    data = json.dumps(index)
    assert "index.jsonl" not in data and "C:" not in data  # no machine path in the index
    buffer = io.BytesIO(data.encode())
    assert buffer.getbuffer().nbytes < 200_000
