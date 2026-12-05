# ruff: noqa: PT018, E501
"""T-009-107: the split repair of the SDG job gives every layout to one split (FR-009-61).

Requirements: FR-009-61 (and FR-009-03, FR-009-16, FR-009-17 which it serves).

Cause found on 2026-11-30 (report b2-dataset-2026-11-30): the parameter table of the 20,000 frames was rebuilt with the
camera redraw of FR-009-56 but with the splits of the earlier plan, so 227 seeds changed layout and 24 layouts held
frames of two or three splits (15,229 seed or layout leak pairs). The frames are rendered and are not drawn again: the
repair rewrites the split of the table rows and sidecars from the table's own (seed, layout) pairs.

Oracles: the partition properties of FR-009-17 (no seed and no layout in two splits), the plurality rule with the tie
order train, validation, test, the integer counts of hand-built tables, the SHA-256 of the rewritten table files, and
idempotence (a second run changes no byte).
"""

from __future__ import annotations

import hashlib
import itertools
import json
from pathlib import Path

import pytest
from pitstudio_pipeline.perception import sdg_job, splits


def _structured(i: int, seed: int, layout: str, split: str) -> dict:
    return {
        "record_id": f"pit-s-{i:05d}",
        "arm": "structured",
        "family": "pit",
        "split": split,
        "scenario_seed": seed,
        "layout_id": layout,
        "camera": {"position_m": [float(i), 0.0, 1.0]},
    }


def _unstructured(i: int, seed: int, layout: str) -> dict:
    return {
        "record_id": f"pit-u-{i:05d}",
        "arm": "unstructured",
        "family": "pit",
        "split": "train",
        "scenario_seed": seed,
        "layout_id": layout,
        "camera": {"position_m": [0.0, float(i), 1.0]},
    }


def _write_table(root: Path, structured: list[dict], unstructured: list[dict]) -> Path:
    table_dir = root / "param_table"
    table_dir.mkdir(parents=True)
    files = {}
    for arm, rows in (("structured", structured), ("unstructured", unstructured)):
        path = table_dir / f"pit-{arm}.jsonl"
        path.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in rows), encoding="utf-8")
        files[arm] = {"path": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "rows": len(rows)}
        for r in rows:
            sidecar = root / "frames" / r["record_id"] / "frame.json"
            sidecar.parent.mkdir(parents=True)
            sidecar.write_text(
                json.dumps({"record": {"record_id": r["record_id"], "split": r["split"]}, "measured": {}})
            )
            (sidecar.parent / "rgb.png").write_bytes(b"pixels of " + r["record_id"].encode())
    (table_dir / "table.manifest.json").write_text(
        json.dumps({"files": files, "splits": {"train": 0, "validation": 0, "test": 0}, "scene_manifest_id": "s"}),
        encoding="utf-8",
    )
    return table_dir


def _rows(table_dir: Path) -> list[dict]:
    manifest = json.loads((table_dir / "table.manifest.json").read_text(encoding="utf-8"))
    out = []
    for entry in manifest["files"].values():
        out += [json.loads(x) for x in (table_dir / entry["path"]).read_text(encoding="utf-8").splitlines()]
    return out


# ---------------------------------------------------------------------------------------------------------------
# the assignment
# ---------------------------------------------------------------------------------------------------------------
@pytest.mark.req("FR-009-61")
def test_a_layout_goes_to_the_split_that_holds_most_of_its_seeds() -> None:
    pairs = [
        (1, "edge-a", "test"),
        (2, "edge-a", "test"),
        (3, "edge-a", "train"),  # stray: the layout is a test layout
        (4, "edge-b", "train"),
        (5, "edge-b", "train"),
        (6, "edge-b", "validation"),
        (7, "edge-c", "validation"),
    ]
    assert splits.repair_splits(pairs) == {
        1: "test",
        2: "test",
        3: "test",
        4: "train",
        5: "train",
        6: "train",
        7: "validation",
    }


@pytest.mark.req("FR-009-61")
@pytest.mark.parametrize(
    ("held", "winner"),
    [
        (("train", "validation", "test"), "train"),
        (("validation", "test"), "validation"),
        (("test", "validation"), "validation"),
        (("test",), "test"),
    ],
)
def test_a_tie_goes_to_train_then_validation_then_test(held: tuple[str, ...], winner: str) -> None:
    pairs = [(i, "edge-a", s) for i, s in enumerate(held)]
    assert set(splits.repair_splits(pairs).values()) == {winner}


@pytest.mark.req("FR-009-61")
def test_the_assignment_is_independent_of_the_input_order_and_leaves_no_layout_in_two_splits() -> None:
    pairs = [(s, f"edge-{s % 4}", ("train", "validation", "test")[s % 3]) for s in range(60)]
    first = splits.repair_splits(pairs)
    for order in itertools.islice(itertools.permutations(pairs[:7]), 20):
        assert splits.repair_splits(list(order) + pairs[7:]) == first
    layout_of = {s: layout for s, layout, _ in pairs}
    assert set(first) == set(layout_of)  # every seed once
    where: dict[str, str] = {}
    for seed, split in first.items():
        assert where.setdefault(layout_of[seed], split) == split


@pytest.mark.req("FR-009-61")
@pytest.mark.parametrize(
    "pairs",
    [
        [],
        [(1, "edge-a", "dev")],
        [(1, "", "train")],
        [(1, "edge-a", "train"), (1, "edge-b", "train")],
        [(True, "edge-a", "train")],
    ],
)
def test_a_malformed_pair_list_is_refused(pairs: list) -> None:
    with pytest.raises(splits.SplitError) as caught:
        splits.repair_splits(pairs)
    assert caught.value.code == "scenario-invalid"


# ---------------------------------------------------------------------------------------------------------------
# the files
# ---------------------------------------------------------------------------------------------------------------
def _leaky_table(root: Path) -> Path:
    """Layouts a (6 seeds) and b (6 seeds) hold seeds of two splits each; the unstructured arm has one frame per seed."""
    structured = [
        _structured(0, 100, "edge-a", "train"),
        _structured(1, 101, "edge-a", "train"),
        _structured(2, 102, "edge-a", "train"),
        _structured(3, 103, "edge-a", "train"),
        _structured(4, 104, "edge-a", "test"),  # stray: moves to train
        _structured(5, 105, "edge-b", "test"),
        _structured(6, 106, "edge-b", "test"),
        _structured(7, 107, "edge-b", "test"),
        _structured(8, 108, "edge-b", "train"),  # stray: its layout is a test layout
        _structured(9, 109, "edge-c", "validation"),
        _structured(10, 110, "edge-c", "validation"),
    ]
    trained = [s for s in structured if s["split"] == "train"]
    unstructured = [_unstructured(k, s["scenario_seed"], s["layout_id"]) for k, s in enumerate(trained)]
    return _write_table(root, structured, unstructured)


@pytest.mark.req("FR-009-61")
def test_the_repair_leaves_no_seed_and_no_layout_in_two_splits(tmp_path: Path) -> None:
    table_dir = _leaky_table(tmp_path)
    with pytest.raises(splits.SplitError):  # the table as built leaks, as the verification found
        splits.check_leaks(_rows(table_dir))
    report = sdg_job.resplit(tmp_path, table_dir)
    rows = _rows(table_dir)
    out = {e["record_id"] for e in json.loads((tmp_path / "exclusions.json").read_text(encoding="utf-8"))["excluded"]}
    splits.check_leaks(
        [r for r in rows if r["record_id"] not in out]
    )  # no seed, no layout in two splits (raises otherwise)
    by_id = {r["record_id"]: r for r in rows}
    assert by_id["pit-s-00004"]["split"] == "train" and by_id["pit-s-00008"]["split"] == "test"
    assert report["moved"] == 2 and report["layouts"] == 3


@pytest.mark.req("FR-009-61")
def test_unstructured_frames_of_a_seed_that_left_training_are_excluded_with_their_reason(tmp_path: Path) -> None:
    table_dir = _leaky_table(tmp_path)
    sdg_job.resplit(tmp_path, table_dir)
    excluded = json.loads((tmp_path / "exclusions.json").read_text(encoding="utf-8"))["excluded"]
    assert [e["record_id"] for e in excluded] == ["pit-u-00004"]  # the unstructured frame of seed 108
    assert excluded[0]["reason"] == "seed-not-training" and excluded[0]["scenario_seed"] == 108
    kept = [r for r in _rows(table_dir) if r["arm"] == "unstructured" and r["record_id"] != "pit-u-00004"]
    assert {r["split"] for r in kept} == {"train"}
    train_seeds = {r["scenario_seed"] for r in _rows(table_dir) if r["arm"] == "structured" and r["split"] == "train"}
    assert {r["scenario_seed"] for r in kept} <= train_seeds  # FR-009-03: the unstructured arm reuses training seeds


@pytest.mark.req("FR-009-61")
def test_the_manifest_digests_and_counts_and_the_sidecars_follow_the_rewritten_rows(tmp_path: Path) -> None:
    table_dir = _leaky_table(tmp_path)
    frames_before = {p: p.read_bytes() for p in (tmp_path / "frames").rglob("rgb.png")}
    sdg_job.resplit(tmp_path, table_dir)
    manifest = json.loads((table_dir / "table.manifest.json").read_text(encoding="utf-8"))
    for entry in manifest["files"].values():
        assert hashlib.sha256((table_dir / entry["path"]).read_bytes()).hexdigest() == entry["sha256"]
    assert manifest["splits"] == {"train": 5, "validation": 2, "test": 4}
    for r in _rows(table_dir):
        doc = json.loads((tmp_path / "frames" / r["record_id"] / "frame.json").read_text(encoding="utf-8"))
        assert doc["record"]["split"] == r["split"] and doc["measured"] == {}
    assert {
        p: p.read_bytes() for p in (tmp_path / "frames").rglob("rgb.png")
    } == frames_before  # no frame is drawn again


@pytest.mark.req("FR-009-61")
def test_a_second_run_changes_no_byte(tmp_path: Path) -> None:
    table_dir = _leaky_table(tmp_path)
    sdg_job.resplit(tmp_path, table_dir)
    snapshot = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    report = sdg_job.resplit(tmp_path, table_dir)
    assert report["moved"] == 0
    assert {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()} == snapshot


@pytest.mark.req("FR-009-61")
def test_an_unstructured_frame_of_an_unknown_seed_is_refused_and_nothing_is_written(tmp_path: Path) -> None:
    table_dir = _write_table(
        tmp_path,
        [_structured(0, 1, "edge-a", "train")],
        [_unstructured(0, 1, "edge-a"), _unstructured(1, 999, "edge-z")],
    )
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    with pytest.raises(splits.SplitError) as caught:
        sdg_job.resplit(tmp_path, table_dir)
    assert caught.value.code == "scenario-invalid" and "999" in str(caught.value)
    assert {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()} == before


@pytest.mark.req("FR-009-61")
def test_the_command_reports_the_counts_and_exits_zero(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    table_dir = _leaky_table(tmp_path)
    assert sdg_job.main(["resplit", "--root", str(tmp_path), "--table-dir", str(table_dir)]) == 0
    out = capsys.readouterr().out
    assert out.startswith("[resplit] ") and '"moved": 2' in out and '"excluded": 1' in out
