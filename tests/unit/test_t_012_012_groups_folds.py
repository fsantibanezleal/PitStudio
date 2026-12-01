"""T-012-012 - FR-012-04, FR-012-05, FR-012-06, FR-012-44, NFR-012-04: the fold file on top of the spec 008 split file.

Spec 012 consumes the spec 008 split file (DC-008-04: 72 groups, 5 grouped folds of 48 originals) and records only the
per-fold validation subsets (DC-012-02). It recomputes no group and builds no split.

Oracles (independent of the code under test):
- hand calculation of the 72 source groups from spec 012 section 7: scene s(k) = ((k - 1) mod 80) + 1, components
  {29, 39}, {32, 34, 36, 37, 38, 41, 49}, {59, 60} over the scenes, every other scene alone; 80 - 8 = 72;
- hand calculation of the validation size: round-half-up of 10 % of the number of training-pool groups of the fold;
- hand-built folds with one planted leak each (FR-012-06) and altered split files (FR-012-44).

Expected public API (module `pitstudio_pipeline.fragmentation.splits`, package under `pipeline/src/`):

    SplitError(Exception)   .code "split-leak" or "split-changed"; str(err) contains the code; .files tuple[int, ...]
    validation_count(n_pool_groups: int, fraction: float = 0.1) -> int     round-half-up of fraction * n
    build_fold_file(split_path: Path, out_path: Path, *, validation_seed: int = 20261004) -> dict
        load the split file (absent, unreadable or failing load_split -> SplitError "split-changed", nothing written),
        carve for each fold the validation originals (a seeded draw of whole groups of that fold's training pool),
        check, write the DC-012-02 document (kind "folds") as JSON, byte-identical for identical inputs.
    check_folds(split_doc: Mapping, fold_doc: Mapping) -> None
        SplitError "split-leak" (files = offending originals) when a group is in the test list and in the validation
        list of a fold, a test list holds a file above 240, or the five test lists do not partition 1..240.
    fold_files(split_doc: Mapping, fold_doc: Mapping, fold: int) -> dict[str, list[int]]
        {"test": originals, "validation": files k + 240 m, "train": the other files of the training pool}, ascending.
    read_fold_file(fold_path: Path, split_path: Path) -> dict
        the fold file, after checking its recorded membership SHA-256 against the split file ("split-changed").
"""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "pipeline" / "src"))  # pipeline lane package (uv `package = false`)
sys.path.insert(0, str(ROOT / "src"))

from pitstudio_pipeline import splits as split008  # noqa: E402
from pitstudio_pipeline.fragmentation import splits  # noqa: E402

ARCHIVE_SHA256 = "7f4336a4fe1f83e3c828eed4c73e036d7694f94076b6f040e6211315693f402d"  # FR-012-01
SPLIT_SEED = 20261004
COMPONENTS = [{29, 39}, {32, 34, 36, 37, 38, 41, 49}, {59, 60}]  # scenes, spec 012 section 7 (hand union-find)
ORIGINALS = set(range(1, 241))


def _hand_group(original: int) -> int:
    scene = (original - 1) % 80 + 1
    for comp in COMPONENTS:
        if scene in comp:
            return min(comp)
    return scene


HAND_GROUPS: dict[int, set[int]] = {}
for _o in sorted(ORIGINALS):
    HAND_GROUPS.setdefault(_hand_group(_o), set()).add(_o)


def _schema() -> dict:
    return json.loads((ROOT / "contracts" / "fragment-split.schema.json").read_text(encoding="utf-8"))


@pytest.fixture()
def split_file(tmp_path: Path) -> Path:
    path = tmp_path / "split.json"
    split008.write_mendeley_split(path, seed=SPLIT_SEED)
    return path


def _test_originals(split_doc: dict, f: int) -> set[int]:
    return {int(r) for r in split_doc["folds"][f]["test"]}


def _group_of_original(split_doc: dict) -> dict[int, str]:
    return {int(m): g["id"] for g in split_doc["groups"] for m in g["members"] if int(m) <= 240}


# ---------------------------------------------------------------- hand oracle of the groups (the premise of every test)


def test_hand_groups_are_72() -> None:
    assert len(HAND_GROUPS) == 72  # 80 scenes - 8 merges
    sizes = sorted(len(v) for v in HAND_GROUPS.values())
    assert sizes.count(3) == 69 and sizes[-3:] == [6, 6, 21]  # 3 crops per scene; 2, 2 and 7 merged scenes


def test_split_file_groups_equal_hand_groups(split_file: Path) -> None:
    doc = split008.load_split(split_file)
    groups = {frozenset(int(m) for m in g["members"] if int(m) <= 240) for g in doc["groups"]}
    assert groups == {frozenset(v) for v in HAND_GROUPS.values()}


# ---------------------------------------------------------------- FR-012-05 the validation subset


@pytest.mark.req("FR-012-05")
def test_validation_count_is_round_half_up() -> None:
    # hand calculation: 0.1 * 57 = 5.7 -> 6; 0.1 * 55 = 5.5 -> 6 (half up); 0.1 * 54 = 5.4 -> 5; 0.1 * 4 = 0.4 -> 0
    assert splits.validation_count(57) == 6
    assert splits.validation_count(55) == 6
    assert splits.validation_count(54) == 5
    assert splits.validation_count(4) == 0
    assert splits.validation_count(5) == 1  # 0.5 rounds up


@pytest.mark.req("FR-012-05")
def test_fold_file_is_valid_and_carved_by_whole_groups(split_file: Path, tmp_path: Path) -> None:
    import jsonschema

    out = tmp_path / "folds.json"
    doc = splits.build_fold_file(split_file, out)
    jsonschema.Draft202012Validator(_schema()).validate(doc)
    assert json.loads(out.read_text(encoding="utf-8")) == doc
    sp = split008.load_split(split_file)
    assert doc["split_id"] == sp["id"]
    assert doc["split_membership_sha256"] == sp["membership_sha256"]
    assert doc["archive_sha256"] == ARCHIVE_SHA256
    group_of = _group_of_original(sp)
    for f, fold in enumerate(doc["folds"]):
        assert fold["fold"] == f
        test = _test_originals(sp, f)
        val = set(fold["validation_originals"])
        assert len(test) == 48
        assert val.isdisjoint(test)
        test_groups = {group_of[o] for o in test}
        pool_groups = {g["id"] for g in sp["groups"]} - test_groups
        val_groups = {group_of[o] for o in val}
        assert val_groups <= pool_groups  # validation groups come from the training pool
        assert len(val_groups) == splits.validation_count(len(pool_groups))  # hand-computed count
        for g in val_groups:  # whole groups: every original of a chosen group is listed
            assert {o for o in ORIGINALS if group_of[o] == g} <= val


@pytest.mark.req("FR-012-04")
def test_the_test_lists_are_those_of_the_split_file_and_partition_the_originals(split_file: Path, tmp_path: Path) -> None:
    sp = split008.load_split(split_file)
    doc = splits.build_fold_file(split_file, tmp_path / "folds.json")
    seen: set[int] = set()
    for f in range(5):
        lists = splits.fold_files(sp, doc, f)
        assert lists["test"] == sorted(_test_originals(sp, f))  # the split file's test originals, unchanged
        assert not seen & set(lists["test"])
        seen |= set(lists["test"])
    assert seen == ORIGINALS


@pytest.mark.req("FR-012-05")
def test_fold_files_expand_the_dihedral_copies(split_file: Path, tmp_path: Path) -> None:
    sp = split008.load_split(split_file)
    doc = splits.build_fold_file(split_file, tmp_path / "folds.json")
    lists = splits.fold_files(sp, doc, 0)
    val_originals = doc["folds"][0]["validation_originals"]
    assert lists["validation"] == sorted(o + 240 * m for o in val_originals for m in range(4))
    test_files = set(lists["test"])
    assert not (test_files & set(lists["train"])) and not (test_files & set(lists["validation"]))
    assert not set(lists["train"]) & set(lists["validation"])
    pool = {int(r) for r in sp["folds"][0]["train_pool"]}
    assert set(lists["train"]) | set(lists["validation"]) == pool  # the whole training pool is used, no file lost
    group_of = {int(m): g["id"] for g in sp["groups"] for m in g["members"]}
    test_groups = {group_of[o] for o in lists["test"]}
    assert not test_groups & {group_of[k] for k in lists["train"] + lists["validation"]}  # no group in two roles


# ---------------------------------------------------------------- NFR-012-04 determinism


@pytest.mark.req("NFR-012-04")
def test_two_runs_write_identical_bytes_and_the_seed_matters(split_file: Path, tmp_path: Path) -> None:
    a, b, c = tmp_path / "a.json", tmp_path / "b.json", tmp_path / "c.json"
    splits.build_fold_file(split_file, a)
    splits.build_fold_file(split_file, b)
    splits.build_fold_file(split_file, c, validation_seed=7)
    assert a.read_bytes() == b.read_bytes()
    assert a.read_bytes() != c.read_bytes()


# ---------------------------------------------------------------- FR-012-44 split-changed


@pytest.mark.req("FR-012-44")
def test_absent_split_file_is_split_changed_and_writes_nothing(tmp_path: Path) -> None:
    out = tmp_path / "folds.json"
    with pytest.raises(splits.SplitError, match="split-changed") as err:
        splits.build_fold_file(tmp_path / "missing.json", out)
    assert err.value.code == "split-changed"
    assert not out.exists()


@pytest.mark.req("FR-012-44")
def test_altered_membership_is_split_changed(split_file: Path, tmp_path: Path) -> None:
    doc = json.loads(split_file.read_text(encoding="utf-8"))
    doc["membership_sha256"] = "0" * 64  # the digest no longer matches the lists
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(doc), encoding="utf-8")
    out = tmp_path / "folds.json"
    with pytest.raises(splits.SplitError, match="split-changed"):
        splits.build_fold_file(bad, out)
    assert not out.exists()


@pytest.mark.req("FR-012-44")
def test_fold_file_of_another_split_is_split_changed(split_file: Path, tmp_path: Path) -> None:
    out = tmp_path / "folds.json"
    splits.build_fold_file(split_file, out)
    other = tmp_path / "other.json"
    split008.write_mendeley_split(other, seed=SPLIT_SEED + 1)  # another valid split: other lists, other digest
    with pytest.raises(splits.SplitError, match="split-changed"):
        splits.read_fold_file(out, other)
    assert splits.read_fold_file(out, split_file)["kind"] == "folds"


# ---------------------------------------------------------------- FR-012-06 split-leak


def _folds_for_check(split_file: Path, tmp_path: Path) -> tuple[dict, dict]:
    doc = splits.build_fold_file(split_file, tmp_path / "folds.json")
    return split008.load_split(split_file), doc


@pytest.mark.req("FR-012-06")
def test_clean_folds_pass_the_check(split_file: Path, tmp_path: Path) -> None:
    sp, doc = _folds_for_check(split_file, tmp_path)
    splits.check_folds(sp, doc)


@pytest.mark.req("FR-012-06")
def test_a_group_in_test_and_validation_is_a_leak(split_file: Path, tmp_path: Path) -> None:
    sp, doc = _folds_for_check(split_file, tmp_path)
    bad = copy.deepcopy(doc)
    leaked = sorted(_test_originals(sp, 0))[0]
    bad["folds"][0]["validation_originals"] = sorted({*bad["folds"][0]["validation_originals"], leaked})
    with pytest.raises(splits.SplitError, match="split-leak") as err:
        splits.check_folds(sp, bad)
    assert leaked in err.value.files and err.value.code == "split-leak"


@pytest.mark.req("FR-012-06")
def test_a_test_file_above_240_is_a_leak(split_file: Path, tmp_path: Path) -> None:
    sp, doc = _folds_for_check(split_file, tmp_path)
    bad = copy.deepcopy(sp)
    bad["folds"][2]["test"] = sorted([*bad["folds"][2]["test"], "241"])
    with pytest.raises(splits.SplitError, match="split-leak") as err:
        splits.check_folds(bad, doc)
    assert 241 in err.value.files


@pytest.mark.req("FR-012-06")
def test_test_lists_that_miss_an_original_are_a_leak(split_file: Path, tmp_path: Path) -> None:
    sp, doc = _folds_for_check(split_file, tmp_path)
    bad = copy.deepcopy(sp)
    dropped = bad["folds"][4]["test"].pop()
    with pytest.raises(splits.SplitError, match="split-leak") as err:
        splits.check_folds(bad, doc)
    assert int(dropped) in err.value.files
