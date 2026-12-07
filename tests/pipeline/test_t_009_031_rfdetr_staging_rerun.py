# ruff: noqa: E501
"""T-009-031 - NFR-009-03: the RF-DETR training dataset staging is idempotent, so a rerun after any failure works.

Job 98r (2026-12-05) failed with `shutil.SameFileError`: the first run (job 98) had hard-linked the frames into the staging folder, and the
rerun copied a frame onto a hard link of itself. Oracles (independent of the code under test): the staging folder is read back with
`pathlib` and compared with the file set and COCO document computed in this file from the fixture records; the originals are compared by
SHA-256 taken before staging and by `os.path.samefile`, never through the staging code.

Expected behaviour of `pitstudio_pipeline.perception.train_rfdetr.build_dataset(records, root, out)`: a second call into the same `out`
(after a first call that hard-linked, after a first call that copied, or after the `valid/` copy of the first call exists) succeeds, yields
the same file set and the same COCO documents as the first call, and never modifies or deletes a source frame; a file of an earlier
staging that the new record list no longer names is removed from `out` only.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "pipeline" / "src"))  # pipeline lane package (uv `package = false`)

from pitstudio_pipeline.perception import train_rfdetr as rf  # noqa: E402

N = 4


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _fixture(root: Path, n: int = N) -> list[dict]:
    """`n` records: distinct small frames under `frames/` and one shared COCO file with one box per image."""
    (root / "frames").mkdir(parents=True, exist_ok=True)
    images, annotations, records = [], [], []
    for i in range(1, n + 1):
        (root / "frames" / f"f{i}.png").write_bytes(f"frame-{i}-".encode() + bytes([i]) * (50 + i))
        images.append({"id": i, "file_name": f"f{i}.png", "width": 64, "height": 48})
        annotations.append({"id": i, "image_id": i, "category_id": 1, "bbox": [1, 2, 3, 4], "area": 12, "iscrowd": 0})
        records.append(
            {
                "image": {"path": f"frames/f{i}.png", "width_px": 64, "height_px": 48},
                "coco": {"path": "coco.json"},
                "coco_image_id": i,
            }
        )
    (root / "coco.json").write_text(json.dumps({"images": images, "annotations": annotations}), encoding="utf-8")
    return records


def _tree(out: Path) -> dict[str, str]:
    """Relative path -> SHA-256 of every file below `out`."""
    return {p.relative_to(out).as_posix(): _sha(p) for p in sorted(out.rglob("*")) if p.is_file()}


def _originals(root: Path) -> dict[str, str]:
    return {p.name: _sha(p) for p in sorted((root / "frames").glob("*.png"))}


def test_second_staging_after_a_hard_linked_first_one_succeeds_with_the_same_files(tmp_path: Path) -> None:
    root, out = tmp_path / "src", tmp_path / "stage"
    records = _fixture(root)
    before = _originals(root)
    rf.build_dataset(records, root, out)
    first = _tree(out)
    assert (out / "train" / "000001.png").exists()
    assert (out / "valid" / "000001.png").exists()
    rf.build_dataset(records, root, out)
    assert _tree(out) == first
    assert _originals(root) == before
    assert sorted(p.name for p in (root / "frames").glob("*")) == [f"f{i}.png" for i in range(1, N + 1)]


def test_a_hard_linked_frame_in_the_staging_folder_is_not_copied_onto_itself(tmp_path: Path) -> None:
    root, out = tmp_path / "src", tmp_path / "stage"
    records = _fixture(root)
    (out / "train").mkdir(parents=True)
    os.link(root / "frames" / "f1.png", out / "train" / "000001.png")  # what the failed job 98 left behind
    assert os.path.samefile(root / "frames" / "f1.png", out / "train" / "000001.png")
    before = _originals(root)
    rf.build_dataset(records, root, out)
    assert _tree(out)["train/000001.png"] == before["f1.png"]
    assert _originals(root) == before


def test_staging_after_a_copy_only_first_pass_succeeds(tmp_path: Path) -> None:
    root, out = tmp_path / "src", tmp_path / "stage"
    records = _fixture(root)
    (out / "train").mkdir(parents=True)
    for i in range(1, N + 1):
        shutil.copyfile(root / "frames" / f"f{i}.png", out / "train" / f"{i:06d}.png")
    before = _originals(root)
    rf.build_dataset(records, root, out)
    tree = _tree(out)
    assert [tree[f"train/{i:06d}.png"] for i in range(1, N + 1)] == [before[f"f{i}.png"] for i in range(1, N + 1)]
    assert _originals(root) == before


def test_a_stale_frame_of_the_staging_folder_is_replaced_by_the_current_source(tmp_path: Path) -> None:
    root, out = tmp_path / "src", tmp_path / "stage"
    records = _fixture(root)
    (out / "train").mkdir(parents=True)
    (out / "train" / "000002.png").write_bytes(b"old content of an earlier staging")
    before = _originals(root)
    rf.build_dataset(records, root, out)
    assert _tree(out)["train/000002.png"] == before["f2.png"]
    assert _originals(root) == before


def test_files_of_an_earlier_longer_staging_are_removed_from_the_staging_folder_only(tmp_path: Path) -> None:
    root, out = tmp_path / "src", tmp_path / "stage"
    records = _fixture(root)
    rf.build_dataset(records, root, out)
    before = _originals(root)
    rf.build_dataset(records[:2], root, out)
    names = sorted(p.name for p in (out / "train").glob("*.png"))
    assert names == ["000001.png", "000002.png"]
    assert _originals(root) == before  # the dropped links never touch the sources behind them


def test_the_annotation_documents_of_the_second_staging_equal_the_first(tmp_path: Path) -> None:
    root, out = tmp_path / "src", tmp_path / "stage"
    records = _fixture(root)
    rf.build_dataset(records, root, out)
    train_doc = json.loads((out / "train" / "_annotations.coco.json").read_text(encoding="utf-8"))
    valid_doc = json.loads((out / "valid" / "_annotations.coco.json").read_text(encoding="utf-8"))
    rf.build_dataset(records, root, out)
    assert json.loads((out / "train" / "_annotations.coco.json").read_text(encoding="utf-8")) == train_doc
    assert json.loads((out / "valid" / "_annotations.coco.json").read_text(encoding="utf-8")) == valid_doc
    assert [i["file_name"] for i in train_doc["images"]] == [f"{i:06d}.png" for i in range(1, N + 1)]
    assert [i["file_name"] for i in valid_doc["images"]] == ["000001.png"]


def test_a_missing_source_frame_is_reported_and_nothing_is_deleted(tmp_path: Path) -> None:
    root, out = tmp_path / "src", tmp_path / "stage"
    records = _fixture(root)
    before = _originals(root)
    (root / "frames" / "f3.png").unlink()
    before.pop("f3.png")
    with pytest.raises(FileNotFoundError):
        rf.build_dataset(records, root, out)
    assert _originals(root) == before
