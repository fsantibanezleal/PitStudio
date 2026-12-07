# ruff: noqa: PT018
"""T-009-111: the B2 dataset run, from the index and its card only (FR-009-65).

Requirements: FR-009-65 (and FR-009-64, FR-009-32 which it serves).

The dataset here is the hand-built one of the gallery test: 40 structured frames whose classes follow the index modulo 4
(each frame holds two instances) and 40 unstructured frames with one instance each, so every count is a hand count.

Oracles: the counts of the fixture, the chart-series contract (`chartkit.problems`), the honesty rules of FR-009-32
(`honesty.check_sim_to_real_labels`) and a scan for machine paths and detector metrics.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from pitstudio_pipeline import chartkit
from pitstudio_pipeline.perception import b2_dataset_run, honesty
from test_t_009_110_gallery import PRODUCER, _dataset


def _prepare(tmp_path: Path) -> tuple[list[dict], Path]:
    records = _dataset(tmp_path)
    card = {
        "schema_version": "1.0",
        "kind": "sdg-card",
        "synthetic": True,
        "family": "pit",
        "people_source": "mannequins",
        "people_licence_text": "procedural mannequins, no third-party character licence",
        "licence": {"spdx": "CC-BY-4.0", "licence_class": "own", "textures": "CC0-1.0"},
        "assumptions": {"dust": "AP-42 emission", "watering": "a pass every 1.5 to 5 h"},
        "label_notes": ["The boulder class has no instance in this dataset."],
        "skipped_arms": [{"family": "crusher", "arm": "structured", "reason": "handoff"}],
        "exclusions": {"by_reason": {"phash-near-duplicate": 3, "seed-not-training": 2}, "hamming_limit": 4},
        "index_sha256": "ab" * 32,
    }
    (tmp_path / "sdg-card.json").write_text(json.dumps(card), encoding="utf-8")
    (tmp_path / "index.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    return records, tmp_path


def _json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.req("FR-009-65")
def test_the_statistics_are_the_counts_of_the_index(tmp_path: Path) -> None:
    records, root = _prepare(tmp_path)
    stats = b2_dataset_run.dataset_stats(records, root)
    assert stats["frames_by_arm_split"] == {
        "structured": {"train": 40, "validation": 0, "test": 0},
        "unstructured": {"train": 40, "validation": 0, "test": 0},
    }
    assert stats["frames"] == 80
    # structured frame i holds classes 1 + i % 4 and 1 + (i + 1) % 4: ten frames per pair, so 20 instances per class
    assert stats["instances_by_class_arm"]["structured"] == {
        "haul_truck": 20,
        "shovel": 20,
        "light_vehicle": 20,
        "person": 20,
        "boulder": 0,
    }
    assert stats["instances_by_class_arm"]["unstructured"] == {
        "haul_truck": 10,
        "shovel": 10,
        "light_vehicle": 10,
        "person": 10,
        "boulder": 0,
    }
    assert sum(sum(v.values()) for v in stats["frames_by_sun_elevation"].values()) == 80


@pytest.mark.req("FR-009-65")
def test_the_run_writes_the_published_files_and_every_chart_meets_the_contract(tmp_path: Path) -> None:
    records, root = _prepare(tmp_path)
    out = tmp_path / "run"
    written = b2_dataset_run.build_run(records, root, out, producer=PRODUCER, per_arm_class=3, tile=(32, 18), columns=3)
    names = {p.relative_to(out).as_posix() for p in written}
    assert {
        "results-summary.json",
        "dataset-card.json",
        "gallery-index.json",
        "charts/b2-split-counts.json",
        "charts/b2-class-instances.json",
        "charts/b2-sun-elevation.json",
        "charts/b2-dataset-card.json",
    } <= names
    assert sum(1 for n in names if n.endswith(".webp")) == 8  # four classes in two arms
    for name in names:
        if name.startswith("charts/"):
            assert chartkit.problems(_json(out / name)) == [], name


@pytest.mark.req("FR-009-65")
def test_every_document_carries_the_honesty_labels_and_the_producer(tmp_path: Path) -> None:
    records, root = _prepare(tmp_path)
    out = tmp_path / "run"
    b2_dataset_run.build_run(records, root, out, producer=PRODUCER, per_arm_class=2, tile=(32, 18), columns=2)
    for name in ("results-summary.json", "dataset-card.json", "gallery-index.json"):
        honesty.check_sim_to_real_labels(_json(out / name))
    for chart in (out / "charts").glob("*.json"):
        doc = _json(chart)
        assert honesty.HONESTY_LABEL in doc["producer"]["label"]
        assert doc["producer"]["version"] == PRODUCER["version"] and "Replicator" in doc["producer"]["method"]
        assert doc["producer"]["tool"] == "isaac-sim-replicator"
    summary = _json(out / "results-summary.json")
    assert summary["verdict"] == "ok" and summary["title"] and summary["label"].startswith(honesty.HONESTY_LABEL)
    assert all("note" in h and h["unit"] for h in summary["headline"])


@pytest.mark.req("FR-009-65")
def test_the_published_counts_equal_the_index_counts(tmp_path: Path) -> None:
    records, root = _prepare(tmp_path)
    out = tmp_path / "run"
    b2_dataset_run.build_run(records, root, out, producer=PRODUCER, per_arm_class=2, tile=(32, 18), columns=2)
    summary = _json(out / "results-summary.json")
    head = {h["name"]: h["value"] for h in summary["headline"]}
    assert head["Rendered frames in the index"] == 80
    assert head["Structured frames"] == 40 and head["Unstructured frames"] == 40
    split = _json(out / "charts" / "b2-split-counts.json")
    by_series = {s["id"]: s["y"] for s in split["series"]}
    assert [c["id"] for c in split["categories"]] == ["train", "validation", "test"]
    assert by_series == {"structured": [40, 0, 0], "unstructured": [40, 0, 0]}
    classes = _json(out / "charts" / "b2-class-instances.json")
    assert {s["id"]: s["y"] for s in classes["series"]}["structured"] == [20, 20, 20, 20, 0]
    card = _json(out / "dataset-card.json")
    assert card["frames_by_arm_split"]["structured"]["train"] == 40
    assert card["exclusions"]["by_reason"] == {"phash-near-duplicate": 3, "seed-not-training": 2}
    assert card["classes_without_instance"] == ["boulder"] and card["people_source"] == "mannequins"


@pytest.mark.req("FR-009-65")
def test_no_machine_path_and_no_detector_metric_is_published(tmp_path: Path) -> None:
    records, root = _prepare(tmp_path)
    out = tmp_path / "run"
    b2_dataset_run.build_run(records, root, out, producer=PRODUCER, per_arm_class=2, tile=(32, 18), columns=2)
    for path in out.rglob("*.json"):
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"[A-Za-z]:[\\/]|/Users/|\\\\", text), path.name
        assert not re.search(r'"(ap50|ap50_95|map|f1|precision|recall)"', text), path.name
