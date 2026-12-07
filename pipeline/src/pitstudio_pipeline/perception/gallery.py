"""The B2 dataset gallery: annotated thumbnails by arm and class, at most 300 (FR-009-64, NFR-009-06).

`select_frames` takes, per arm and per class that has instances, a fixed number of frames that contain an instance of
the class, evenly spaced over the sun elevation of the candidates (the lowest and the highest included), so the gallery
shows the light range of the arm and not its first frames. `draw_annotations` blends every instance polygon of a frame
into the thumbnail (0.6 frame + 0.4 class colour) and draws its COCO box in the class colour. `build_gallery` writes one
lossy WebP sheet per arm and class, each with a header naming the producer (application, version, Replicator) and the
label `sim-to-real not measured`, and the index of every tile. No thumbnail is chosen by a metric of a detector.
"""

from __future__ import annotations

import json
import math
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from pitstudio_pipeline.perception.honesty import HONESTY_LABEL, NOT_MEASURED

MAX_THUMBNAILS = 300  # NFR-009-06
PER_ARM_CLASS = 37  # 37 x 4 classes x 2 arms = 296 (the boulder class has no instance in the B2 dataset)
ARMS = ("structured", "unstructured")
CLASS_NAMES = ("haul_truck", "shovel", "light_vehicle", "person", "boulder")  # COCO category ids 1 to 5 (FR-009-01)
CLASS_COLOURS: dict[str, tuple[int, int, int]] = {  # colour-blind-safe set, every channel a multiple of 5
    "haul_truck": (230, 160, 0),
    "shovel": (85, 180, 230),
    "light_vehicle": (0, 160, 115),
    "person": (240, 230, 65),
    "boulder": (205, 120, 165),
}
BLEND = 0.4  # share of the class colour inside an instance polygon


@dataclass(frozen=True, order=True)
class Pick:
    """One selected frame of a (arm, class) group."""

    arm: str
    class_index: int
    sun_elevation_deg: float
    record_id: str
    class_name: str
    split: str
    layout_id: str


def draw_annotations(image: Image.Image, annotations: Sequence[Mapping[str, Any]], *, scale: float) -> Image.Image:
    """`image` (a thumbnail at `scale` of the frame) with every instance polygon blended and every box outlined."""
    rgb = np.asarray(image.convert("RGB")).astype(np.float64)
    names = {k + 1: n for k, n in enumerate(CLASS_NAMES)}
    outlines: list[tuple[tuple[int, int, int, int], tuple[int, int, int]]] = []
    for a in annotations:
        colour = CLASS_COLOURS[names[int(a["category_id"])]]
        mask = Image.new("L", image.size, 0)
        for poly in a.get("segmentation") or []:
            pts = [(poly[i] * scale, poly[i + 1] * scale) for i in range(0, len(poly) - 1, 2)]
            if len(pts) >= 3:
                ImageDraw.Draw(mask).polygon(pts, fill=255)
        inside = np.asarray(mask) > 0
        rgb[inside] = (1.0 - BLEND) * rgb[inside] + BLEND * np.array(colour)
        x, y, w, h = (float(v) for v in a["bbox"])
        # a box below one thumbnail pixel is drawn as one pixel, inside the thumbnail
        x0 = min(max(round(x * scale), 0), image.width - 1)
        y0 = min(max(round(y * scale), 0), image.height - 1)
        x1 = min(max(round((x + w) * scale) - 1, x0), image.width - 1)
        y1 = min(max(round((y + h) * scale) - 1, y0), image.height - 1)
        outlines.append(((x0, y0, x1, y1), colour))
    out = Image.fromarray(np.round(rgb).astype(np.uint8))
    draw = ImageDraw.Draw(out)
    for box, colour in outlines:
        draw.rectangle(box, outline=colour, width=1)
    return out


def frame_annotations(root: Path, record: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The COCO annotations of the record's frame."""
    doc = json.loads((root / record["coco"]["path"]).read_text(encoding="utf-8"))
    image_id = record.get("coco_image_id", 1)
    return [a for a in doc["annotations"] if a["image_id"] == image_id]


def _categories(root: Path, records: Sequence[Mapping[str, Any]]) -> dict[str, set[int]]:
    return {r["record_id"]: {int(a["category_id"]) for a in frame_annotations(root, r)} for r in records}


def classes_without_instances(records: Sequence[Mapping[str, Any]], root: Path) -> list[str]:
    """Class names with no instance in any record (the boulder class on the B2 dataset)."""
    seen: set[int] = set().union(*_categories(Path(root), records).values()) if records else set()
    return [n for k, n in enumerate(CLASS_NAMES) if k + 1 not in seen]


def select_frames(
    records: Sequence[Mapping[str, Any]], root: Path, *, per_arm_class: int = PER_ARM_CLASS
) -> list[Pick]:
    """The picks of the gallery by arm, class and sun elevation; ValueError above 300 thumbnails (NFR-009-06)."""
    if per_arm_class < 1:
        raise ValueError(f"per_arm_class must be at least 1, got {per_arm_class}")
    cats = _categories(Path(root), records)
    present = [k for k in range(len(CLASS_NAMES)) if any(k + 1 in c for c in cats.values())]
    if len(ARMS) * len(present) * per_arm_class > MAX_THUMBNAILS:
        raise ValueError(
            f"{len(ARMS)} arms x {len(present)} classes x {per_arm_class} frames exceeds the {MAX_THUMBNAILS} "
            "thumbnails "
            "of the gallery (NFR-009-06)"
        )
    picks: list[Pick] = []
    for arm in ARMS:
        for k in present:
            held = sorted(
                (
                    (float(r["dr"]["sun_elevation_deg"]), r["record_id"], r)
                    for r in records
                    if r["arm"] == arm and k + 1 in cats[r["record_id"]]
                ),
                key=lambda item: (item[0], item[1]),
            )
            if len(held) > per_arm_class:
                idx = sorted({round(i) for i in np.linspace(0, len(held) - 1, per_arm_class)})
                held = [held[i] for i in idx]
            picks.extend(
                Pick(arm, k, el, rid, CLASS_NAMES[k], str(r["split"]), str(r["layout_id"])) for el, rid, r in held
            )
    return sorted(picks)


def header_text(producer: Mapping[str, str], arm: str, class_name: str) -> str:
    """The label drawn on the header of a sheet."""
    return (
        f"{producer['application']} {producer['version']} {producer['synthetic_data']} | {arm} arm | {class_name} | "
        "synthetic frames, sim-to-real not measured"
    )


def _sheet(
    picks: Sequence[Pick],
    records: Mapping[str, Mapping[str, Any]],
    root: Path,
    *,
    text: str,
    tile: tuple[int, int],
    columns: int,
    header_px: int,
) -> Image.Image:
    rows = math.ceil(len(picks) / columns)
    sheet = Image.new("RGB", (columns * tile[0], header_px + rows * tile[1]), (24, 24, 24))
    ImageDraw.Draw(sheet).text(
        (4, max(0, (header_px - 11) // 2)), text, fill=(235, 235, 235), font=ImageFont.load_default(size=11)
    )
    for n, pick in enumerate(picks):
        record = records[pick.record_id]
        with Image.open(root / record["image"]["path"]) as frame:
            scale = tile[0] / frame.width
            thumb = frame.convert("RGB").resize(tile, Image.Resampling.LANCZOS)
        thumb = draw_annotations(thumb, frame_annotations(root, record), scale=scale)
        sheet.paste(thumb, ((n % columns) * tile[0], header_px + (n // columns) * tile[1]))
    return sheet


def build_gallery(
    records: Sequence[Mapping[str, Any]],
    root: Path,
    out_dir: Path,
    *,
    producer: Mapping[str, str],
    per_arm_class: int = PER_ARM_CLASS,
    tile: tuple[int, int] = (320, 180),
    columns: int = 8,
    header_px: int = 22,
    quality: int = 80,
) -> dict[str, Any]:
    """Write the sheets and `gallery-index.json` below `out_dir`; the index (sheets, tiles, producer, labels)."""
    root, out_dir = Path(root), Path(out_dir)
    picks = select_frames(records, root, per_arm_class=per_arm_class)
    by_id = {r["record_id"]: r for r in records}
    out_dir.mkdir(parents=True, exist_ok=True)
    tiles: list[dict[str, Any]] = []
    sheets: list[dict[str, Any]] = []
    for arm in ARMS:
        for k, name in enumerate(CLASS_NAMES):
            group = [p for p in picks if p.arm == arm and p.class_index == k]
            if not group:
                continue
            file = f"gallery-{arm}-{name}.webp"
            sheet = _sheet(
                group,
                by_id,
                root,
                text=header_text(producer, arm, name),
                tile=tile,
                columns=columns,
                header_px=header_px,
            )
            tmp = out_dir / (file + ".tmp")
            sheet.save(tmp, format="WEBP", quality=quality, method=4)
            os.replace(tmp, out_dir / file)
            sheets.append(
                {
                    "file": file,
                    "arm": arm,
                    "class_name": name,
                    "tiles": len(group),
                    "bytes": (out_dir / file).stat().st_size,
                }
            )
            tiles.extend(
                {
                    "sheet": file,
                    "row": n // columns,
                    "column": n % columns,
                    "record_id": p.record_id,
                    "arm": p.arm,
                    "class_name": p.class_name,
                    "split": p.split,
                    "sun_elevation_deg": p.sun_elevation_deg,
                    "layout_id": p.layout_id,
                }
                for n, p in enumerate(group)
            )
    index: dict[str, Any] = {
        "schema_version": "1.0",
        "kind": "sdg-gallery",
        "synthetic": True,
        "sim_to_real": NOT_MEASURED,
        "honesty_label": HONESTY_LABEL,
        "producer": dict(producer),
        "thumbnail_count": len(tiles),
        "max_thumbnails": MAX_THUMBNAILS,
        "per_arm_class": per_arm_class,
        "tile_px": list(tile),
        "columns": columns,
        "classes_without_instance": classes_without_instances(records, root),
        "sheets": sheets,
        "tiles": tiles,
    }
    (out_dir / "gallery-index.json").write_text(
        json.dumps(index, indent=1, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8"
    )
    return index
