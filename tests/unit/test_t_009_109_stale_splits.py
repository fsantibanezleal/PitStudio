# ruff: noqa: PT018, E501
"""T-009-109: the parameter table build refuses splits that do not match its own cameras (FR-009-63).

Requirements: FR-009-63 (and FR-009-16, FR-009-17 which it serves).

Cause found on 2026-11-30 (report b2-dataset-2026-11-30): `build` trusted a splits file made from an earlier plan. The
table was rebuilt after the camera redraw of FR-009-56, 227 seeds changed layout, and 24 layouts spanned two or three
splits. The guard computes the layout of every planned seed from the table's own geometry and stops before it writes a
row. The three-edge scene of the param-table tests gives three layouts, so the oracle is a hand count of seeds per layout.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "studio" / "src"))
sys.path.insert(0, str(ROOT / "studio" / "isaac" / "src"))
sys.path.insert(0, str(ROOT / "tests" / "unit"))
from pitstudio_studio.sdg import table  # noqa: E402
from pitstudio_studio.sdg.scene_inputs import load_scene_inputs  # noqa: E402
from test_t_009_016_param_table import RECIPE, make_scene  # noqa: E402

COUNT = 30


@pytest.fixture(scope="module")
def scene_inputs(tmp_path_factory: pytest.TempPathFactory):
    return load_scene_inputs(make_scene(tmp_path_factory.mktemp("scene")))


def _layouts(scene_inputs) -> dict[int, str]:
    return {
        s: table.scenario_geometry(scene_inputs, RECIPE["seed"], s)["layout_id"]
        for s in (table.scenario_seed(RECIPE["seed"], i) for i in range(COUNT))
    }


def _grouped(layouts: dict[int, str]) -> dict[str, list[int]]:
    """Whole layouts to train, validation and test in turn."""
    names = sorted(set(layouts.values()))
    out: dict[str, list[int]] = {"train": [], "validation": [], "test": []}
    for seed, layout in layouts.items():
        out[("train", "validation", "test")[names.index(layout) % 3]].append(seed)
    return out


@pytest.mark.req("FR-009-63")
def test_the_scene_has_a_layout_with_several_seeds(scene_inputs) -> None:
    counts = {}
    for layout in _layouts(scene_inputs).values():
        counts[layout] = counts.get(layout, 0) + 1
    assert len(counts) >= 2 and max(counts.values()) >= 2  # the oracle below needs a layout that can be split


@pytest.mark.req("FR-009-63")
def test_splits_that_hold_whole_layouts_pass(scene_inputs) -> None:
    table.check_splits(scene_inputs, RECIPE, _grouped(_layouts(scene_inputs)), COUNT)


def _leak_one_seed(layouts: dict[int, str]) -> tuple[dict[str, list[int]], str]:
    """Grouped splits with one seed moved to a split that holds no other seed of its layout; the layout id."""
    splits = _grouped(layouts)
    layout = next(layout for layout in layouts.values() if sum(1 for v in layouts.values() if v == layout) >= 2)
    seed = next(s for s, lay in layouts.items() if lay == layout)
    home = next(name for name, members in splits.items() if seed in members)
    splits[home].remove(seed)
    splits[next(name for name in splits if name != home)].append(seed)
    return splits, layout


@pytest.mark.req("FR-009-63")
def test_a_layout_in_two_splits_is_refused_and_listed(scene_inputs) -> None:
    splits, victim = _leak_one_seed(_layouts(scene_inputs))
    with pytest.raises(table.SplitLeak) as caught:
        table.check_splits(scene_inputs, RECIPE, splits, COUNT)
    assert caught.value.code == "split-leak" and victim in caught.value.layouts and victim in str(caught.value)


@pytest.mark.req("FR-009-63")
def test_a_seed_missing_from_the_splits_or_not_planned_is_refused(scene_inputs) -> None:
    splits = _grouped(_layouts(scene_inputs))
    short = {k: list(v) for k, v in splits.items()}
    short["train"].pop()
    with pytest.raises(table.SplitLeak):
        table.check_splits(scene_inputs, RECIPE, short, COUNT)
    extra = {k: list(v) for k, v in splits.items()}
    extra["train"].append(12345)
    with pytest.raises(table.SplitLeak):
        table.check_splits(scene_inputs, RECIPE, extra, COUNT)


@pytest.mark.req("FR-009-63")
def test_a_seed_in_two_splits_is_refused(scene_inputs) -> None:
    splits = _grouped(_layouts(scene_inputs))
    splits["test"].append(splits["train"][0])
    with pytest.raises(table.SplitLeak):
        table.check_splits(scene_inputs, RECIPE, splits, COUNT)


@pytest.mark.req("FR-009-63")
def test_the_build_command_stops_before_it_writes_a_row(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data = tmp_path / "data"
    scene_dir = make_scene(data / "processed" / "scene" / "a1-bingham" / "st45_validate")
    recipe = data / "processed" / "perception" / "recipe.json"
    recipe.parent.mkdir(parents=True)
    recipe.write_text(json.dumps(RECIPE), encoding="utf-8")
    # the hand-built scene has no carved surface: the build reads it without the real run's requirement
    monkeypatch.setattr(
        table, "load_scene_inputs", lambda directory, require_carved=False: load_scene_inputs(directory)
    )
    splits, _ = _leak_one_seed(_layouts(load_scene_inputs(scene_dir)))
    counts = {"structured": COUNT, "unstructured": 5}
    plan = tmp_path / "plan.json"
    plan.write_text(
        json.dumps({"recipe_seed": RECIPE["seed"], "counts": counts, "skipped": [], "scenarios": []}), encoding="utf-8"
    )
    (tmp_path / "splits.json").write_text(json.dumps(splits), encoding="utf-8")
    out = tmp_path / "table"
    argv = [
        "build",
        "--data",
        str(data),
        "--plan",
        str(plan),
        "--splits",
        str(tmp_path / "splits.json"),
        "--out-dir",
        str(out),
    ]
    assert table.main(argv) == 2
    assert not list(out.glob("*.jsonl*")) and not (out / "table.manifest.json").exists()


# ---------------------------------------------------------------------------------------------------------------
# finalize leaves the excluded frames out of the index (FR-009-61, FR-009-62)
# ---------------------------------------------------------------------------------------------------------------
def _rendered_chain(tmp_path: Path) -> tuple[Path, Path, Path]:
    import hashlib

    from pitstudio_isaac.sdg import driver
    from pitstudio_isaac.sdg.cpu_renderer import CpuRenderer

    scene_dir = make_scene(tmp_path)
    scene = load_scene_inputs(scene_dir)
    table_dir = tmp_path / "root" / "param_table"
    table_dir.mkdir(parents=True)
    counts = {"structured": 12, "unstructured": 6}
    seeds = [table.scenario_seed(RECIPE["seed"], i) for i in range(12)]
    splits = {"train": seeds[:9], "validation": seeds[9:10], "test": seeds[10:]}
    files = {}
    for arm in counts:
        path = table_dir / f"pit-{arm}.jsonl"
        rows = [r for r in table.build_rows(scene, RECIPE, splits, counts) if r["arm"] == arm]
        path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        files[arm] = {"path": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "rows": len(rows)}
    (table_dir / "table.manifest.json").write_text(
        json.dumps(
            {
                "scene_manifest_id": scene.manifest_id,
                "recipe_sha256": "0" * 64,
                "recipe_seed": RECIPE["seed"],
                "files": files,
                "skipped_arms": [],
                "assumptions": {},
            }
        ),
        encoding="utf-8",
    )
    root = tmp_path / "root"
    driver.run(rows=driver.read_rows(table_dir), root=root, renderer_factory=CpuRenderer, session=driver.no_gpu_session)
    return root, table_dir, scene_dir


@pytest.mark.req("FR-009-61")
@pytest.mark.req("FR-009-62")
def test_finalize_leaves_the_listed_frames_out_of_the_index_and_counts_them(tmp_path: Path) -> None:
    from pitstudio_studio.sdg import finalize

    root, table_dir, scene_dir = _rendered_chain(tmp_path)
    assert finalize.finalize(root, table_dir, scene_dir)["indexed"] == 18
    (root / "exclusions.json").write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "excluded": [
                    {"record_id": "pit-u-00003", "reason": "seed-not-training", "scenario_seed": 1},
                    {"record_id": "pit-s-00001", "reason": "phash-near-duplicate", "partners": ["pit-s-00011"]},
                ],
                "pairs": [{"train_or_validation": "pit-s-00001", "test": "pit-s-00011", "hamming": 2}],
            }
        ),
        encoding="utf-8",
    )
    counts = finalize.finalize(root, table_dir, scene_dir)
    ids = [json.loads(line)["record_id"] for line in (root / "index.jsonl").read_text(encoding="utf-8").splitlines()]
    assert counts["indexed"] == 16 and counts["excluded"] == 2 and len(ids) == 16
    assert "pit-u-00003" not in ids and "pit-s-00001" not in ids and "pit-s-00011" in ids
    card = json.loads((root / "sdg-card.json").read_text(encoding="utf-8"))
    assert card["indexed_frames"] == 16
    assert card["exclusions"]["by_reason"] == {"phash-near-duplicate": 1, "seed-not-training": 1}
    assert card["exclusions"]["hamming_limit"] == 4 and len(card["exclusions"]["sha256"]) == 64
