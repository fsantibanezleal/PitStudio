"""The B2 dataset run: results summary, gallery, dataset card and charts of the rendered perception dataset (FR-009-65).

`python -m pitstudio_pipeline.perception.b2_dataset_run --root R --out O` reads `R/index.jsonl`, `R/sdg-card.json` and the
frame annotations, and writes below `O` what `studio import-run` of the spec `b2-sdg-gallery` publishes on the CPU lane:
`results-summary.json`, `dataset-card.json`, the gallery sheets and `gallery-index.json` (FR-009-64), and the chart-series
files `charts/b2-split-counts.json`, `b2-class-instances.json`, `b2-sun-elevation.json` and `b2-dataset-card.json`.

Every count is a count of the index. Every document says `sim_to_real: "not measured"` and carries the honesty label of
FR-009-32; no metric of a detector is written (the detector evaluation is its own run), and no path of this machine.
"""
# ruff: noqa: E501

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from itertools import pairwise
from pathlib import Path
from typing import Any

from pitstudio_pipeline import chartkit
from pitstudio_pipeline.perception import gallery
from pitstudio_pipeline.perception.honesty import HONESTY_LABEL, NOT_MEASURED, check_sim_to_real_labels

CASE = "B2"
SPLITS = ("train", "validation", "test")
SERVES = ["FR-009-02", "FR-009-16", "FR-009-64", "FR-009-65"]
ELEVATION_EDGES = (0, 10, 20, 30, 40, 50, 60, 90)  # degrees; the structured arm has no elevation below 5 (FR-009-04)
PRODUCER = {
    "application": "NVIDIA Isaac Sim",
    "version": "6.1.0.0",
    "synthetic_data": "Replicator (omni.replicator.core 1.13.36)",
}
bi = chartkit.bi


def _bin(elevation: float) -> str:
    for lo, hi in pairwise(ELEVATION_EDGES):
        if lo <= elevation < hi:
            return f"{lo}-{hi}"
    return f"{ELEVATION_EDGES[-2]}-{ELEVATION_EDGES[-1]}"


def dataset_stats(records: Sequence[Mapping[str, Any]], root: Path) -> dict[str, Any]:
    """Frames by arm and split, instances by class and arm, frames by sun elevation, all from the index and its COCO files."""
    root = Path(root)
    arms = gallery.ARMS
    frames: dict[str, dict[str, int]] = {a: dict.fromkeys(SPLITS, 0) for a in arms}
    instances: dict[str, dict[str, int]] = {a: dict.fromkeys(gallery.CLASS_NAMES, 0) for a in arms}
    bins = [f"{lo}-{hi}" for lo, hi in pairwise(ELEVATION_EDGES)]
    elevation: dict[str, dict[str, int]] = {a: dict.fromkeys(bins, 0) for a in arms}
    for r in records:
        frames[r["arm"]][r["split"]] += 1
        elevation[r["arm"]][_bin(float(r["dr"]["sun_elevation_deg"]))] += 1
        for a in gallery.frame_annotations(root, r):
            instances[r["arm"]][gallery.CLASS_NAMES[int(a["category_id"]) - 1]] += 1
    return {
        "frames": len(records),
        "frames_by_arm_split": frames,
        "instances_by_class_arm": instances,
        "frames_by_sun_elevation": elevation,
    }


def _labels() -> dict[str, Any]:
    return {"sim_to_real": NOT_MEASURED, "honesty_label": HONESTY_LABEL, "synthetic": True}


def _producer(prod: Mapping[str, str]) -> dict[str, str]:
    return chartkit.producer(
        "isaac-sim-replicator",
        f"{prod['synthetic_data']} domain-randomised rendering, structured and unstructured arms",
        prod["version"],
        f"{HONESTY_LABEL}; sim-to-real not measured; counts of the dataset index",
    )


def _charts(stats: Mapping[str, Any], excluded: Mapping[str, int], prod: Mapping[str, str]) -> list[dict[str, Any]]:
    ax = chartkit.axis
    p = _producer(prod)
    arms = gallery.ARMS
    arm_label = {
        "structured": bi("Structured randomisation", "Aleatorizacion estructurada"),
        "unstructured": bi("Unstructured randomisation", "Aleatorizacion no estructurada"),
    }
    charts = [
        chartkit.chart(
            "b2-split-counts",
            CASE,
            "bar",
            bi("Rendered frames by arm and split", "Cuadros renderizados por brazo y particion"),
            p,
            SERVES,
            caption=bi(
                "Frames of the dataset index after the split repair and the near-duplicate exclusions; the unstructured arm is training only. Synthetic.",
                "Cuadros del indice tras la reparacion de particiones y las exclusiones de casi duplicados; el brazo no estructurado solo entrena. Sintetico.",
            ),
            y_axis=ax("Frames", "Cuadros", "frames"),
            categories=[{"id": s, "label": bi(s.capitalize(), s.capitalize())} for s in SPLITS],
            series=[
                chartkit.series(a, arm_label[a], None, [stats["frames_by_arm_split"][a][s] for s in SPLITS])
                for a in arms
            ],
        ),
        chartkit.chart(
            "b2-class-instances",
            CASE,
            "bar",
            bi("Annotated instances by class and arm", "Instancias anotadas por clase y brazo"),
            p,
            SERVES,
            caption=bi(
                "Instances in the COCO annotations of the indexed frames; the boulder class has no instance in this dataset. Synthetic.",
                "Instancias en las anotaciones COCO de los cuadros indexados; la clase roca no tiene instancias en este conjunto. Sintetico.",
            ),
            y_axis=ax("Instances", "Instancias", "instances"),
            categories=[
                {"id": c.replace("_", "-"), "label": bi(c.replace("_", " "), c.replace("_", " "))}
                for c in gallery.CLASS_NAMES
            ],
            series=[
                chartkit.series(
                    a, arm_label[a], None, [stats["instances_by_class_arm"][a][c] for c in gallery.CLASS_NAMES]
                )
                for a in arms
            ],
        ),
        chartkit.chart(
            "b2-sun-elevation",
            CASE,
            "bar",
            bi("Frames by sun elevation", "Cuadros por elevacion solar"),
            p,
            SERVES,
            caption=bi(
                "Structured: solar position over one year (5 degrees or more); unstructured: uniform over the upper hemisphere. Synthetic.",
                "Estructurado: posicion solar durante un ano (5 grados o mas); no estructurado: uniforme en el hemisferio superior. Sintetico.",
            ),
            x_axis=ax("Sun elevation", "Elevacion solar", "deg"),
            y_axis=ax("Frames", "Cuadros", "frames"),
            categories=[
                {"id": b, "label": bi(f"{b} deg", f"{b} deg")} for b in stats["frames_by_sun_elevation"]["structured"]
            ],
            series=[
                chartkit.series(a, arm_label[a], None, list(stats["frames_by_sun_elevation"][a].values())) for a in arms
            ],
        ),
    ]
    rows = [
        ["Rendered frames in the index", stats["frames"]],
        *[
            [f"{a} frames, {s}", stats["frames_by_arm_split"][a][s]]
            for a in arms
            for s in SPLITS
            if stats["frames_by_arm_split"][a][s]
        ],
        *[[f"excluded: {reason}", n] for reason, n in sorted(excluded.items())],
    ]
    cols = [
        {"id": "item", "label": bi("Item", "Elemento"), "type": "text"},
        {"id": "value", "label": bi("Value", "Valor"), "type": "number", "unit": "frames"},
    ]
    charts.append(
        chartkit.chart(
            "b2-dataset-card",
            CASE,
            "table",
            bi("Dataset card: frames and exclusions", "Ficha del conjunto: cuadros y exclusiones"),
            p,
            SERVES,
            caption=bi(
                "Counts of the dataset index; the excluded frames and their reasons are in the dataset card. Synthetic.",
                "Conteos del indice; los cuadros excluidos y sus razones estan en la ficha del conjunto. Sintetico.",
            ),
            table={"columns": cols, "rows": rows},
        )
    )
    return charts


def _write(path: Path, doc: Mapping[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=1, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8", newline="\n")
    return path


def build_run(
    records: Sequence[Mapping[str, Any]],
    root: Path,
    out: Path,
    *,
    producer: Mapping[str, str] = PRODUCER,
    per_arm_class: int = gallery.PER_ARM_CLASS,
    tile: tuple[int, int] = (320, 180),
    columns: int = 8,
) -> list[Path]:
    """Write the published files of the B2 dataset run below `out`; the paths written."""
    root, out = Path(root), Path(out)
    card_in = json.loads((root / "sdg-card.json").read_text(encoding="utf-8"))
    stats = dataset_stats(records, root)
    index = gallery.build_gallery(
        records, root, out, producer=producer, per_arm_class=per_arm_class, tile=tile, columns=columns
    )
    excluded = dict(card_in.get("exclusions", {}).get("by_reason", {}))
    arms = gallery.ARMS
    split_total = {a: sum(stats["frames_by_arm_split"][a].values()) for a in arms}
    card = {
        "schema_version": "1.0",
        "kind": "dataset-card",
        **_labels(),
        "family": card_in["family"],
        "producer": dict(producer),
        "frames": stats["frames"],
        "frames_by_arm_split": stats["frames_by_arm_split"],
        "instances_by_class_arm": stats["instances_by_class_arm"],
        "classes_without_instance": index["classes_without_instance"],
        "people_source": card_in["people_source"],
        "people_licence_text": card_in["people_licence_text"],
        "licence": card_in["licence"],
        "skipped_arms": card_in["skipped_arms"],
        "assumptions": card_in["assumptions"],
        "label_notes": card_in["label_notes"],
        "exclusions": {
            "by_reason": excluded,
            "hamming_limit": card_in.get("exclusions", {}).get("hamming_limit", 4),
            "rule": "the unstructured frames of a seed that is not a training seed are left out (FR-009-03, FR-009-16); the "
            "training or validation frame of every near-duplicate pair with a test frame is left out (FR-009-17)",
        },
        "index_sha256": card_in["index_sha256"],
        "thumbnails": index["thumbnail_count"],
    }
    notes = (
        f"{stats['frames']:,} frames of the dataset index, rendered with {producer['application']} "
        f"{producer['version']} ({producer['synthetic_data']}); calibrated synthetic, not validated against real data; "
        "sim-to-real not measured"
    )
    headline = [
        {"name": "Rendered frames in the index", "value": stats["frames"], "unit": "frames", "note": notes},
        {"name": "Structured frames", "value": split_total["structured"], "unit": "frames", "note": notes},
        {"name": "Unstructured frames", "value": split_total["unstructured"], "unit": "frames", "note": notes},
        {
            "name": "Held-out test frames",
            "value": sum(stats["frames_by_arm_split"][a]["test"] for a in arms),
            "unit": "frames",
            "note": notes,
        },
        {
            "name": "Gallery thumbnails",
            "value": index["thumbnail_count"],
            "unit": "thumbnails",
            "note": f"at most {gallery.MAX_THUMBNAILS}; {notes}",
        },
    ]
    rows = [
        {"arm": a, "split": s, "frames": stats["frames_by_arm_split"][a][s]}
        for a in arms
        for s in SPLITS
        if stats["frames_by_arm_split"][a][s]
    ] + [
        {"arm": a, "class_name": c, "instances": n} for a in arms for c, n in stats["instances_by_class_arm"][a].items()
    ]
    summary = {
        "title": "B2 synthetic perception dataset: rendered frames, annotated gallery and dataset card",
        "label": f"{HONESTY_LABEL}; sim-to-real not measured; the frames are renders of one procedural pit, no real image is in the set",
        "methods": ["M10"],
        "verdict": "ok",
        "sim_to_real": NOT_MEASURED,
        "honesty_label": HONESTY_LABEL,
        "headline": headline,
        "rows": rows,
        "extra": {
            "producer": dict(producer),
            "exclusions": excluded,
            "classes_without_instance": index["classes_without_instance"],
        },
    }
    written = [
        _write(out / "results-summary.json", summary),
        _write(out / "dataset-card.json", card),
        out / "gallery-index.json",
    ]
    written += [out / s["file"] for s in index["sheets"]]
    written += [chartkit.write(c, out / "charts") for c in _charts(stats, excluded, producer)]
    for name in ("results-summary.json", "dataset-card.json", "gallery-index.json"):
        check_sim_to_real_labels(json.loads((out / name).read_text(encoding="utf-8")))
    return written


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--per-arm-class", type=int, default=gallery.PER_ARM_CLASS)
    a = ap.parse_args(argv)
    records = [
        json.loads(line) for line in (a.root / "index.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()
    ]
    for path in build_run(records, a.root, a.out, per_arm_class=a.per_arm_class):
        print(path.relative_to(a.out).as_posix())
    return 0


if __name__ == "__main__":
    sys.exit(main())
