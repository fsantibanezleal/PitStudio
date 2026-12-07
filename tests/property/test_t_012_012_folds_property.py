"""T-012-012 - P-012-08, FR-012-04, FR-012-05: partition invariants of the fold file for any seed.

Oracles (independent of the code under test): the invariants of P-012-08 checked directly on the lists (the five test
lists partition {1, ..., 240}, the dihedral copies of an original share its group, the validation subset of a fold is
whole groups of its training pool, no group in two roles of a fold), with the groups read from the spec 008 split file
and cross-checked against the hand union-find of spec 012 section 7 (scene components {29, 39},
{32, 34, 36, 37, 38, 41, 49}, {59, 60}).

Example count: `property_tests.ci_examples_per_test` of specs/000-foundation/thresholds.yaml.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

import pytest
import yaml
from hypothesis import given, settings
from hypothesis import strategies as st

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "pipeline" / "src"))  # pipeline lane package (uv `package = false`)
sys.path.insert(0, str(ROOT / "src"))

from pitstudio_pipeline import splits as split008  # noqa: E402
from pitstudio_pipeline.fragmentation import splits  # noqa: E402

EXAMPLES = yaml.safe_load((ROOT / "specs" / "000-foundation" / "thresholds.yaml").read_text(encoding="utf-8"))[
    "property_tests"
]["ci_examples_per_test"]
ORIGINALS = set(range(1, 241))
SCENE_COMPONENTS = [{29, 39}, {32, 34, 36, 37, 38, 41, 49}, {59, 60}]


def _hand_group(file_number: int) -> int:
    scene = (file_number - 1) % 80 + 1
    for comp in SCENE_COMPONENTS:
        if scene in comp:
            return min(comp)
    return scene


@pytest.mark.req("P-012-08")
@settings(max_examples=EXAMPLES, deadline=None)
@given(split_seed=st.integers(0, 10**6), validation_seed=st.integers(0, 10**6))
def test_fold_partition_invariants(split_seed: int, validation_seed: int) -> None:
    with tempfile.TemporaryDirectory(dir=None) as tmp:
        path, out = Path(tmp) / "split.json", Path(tmp) / "folds.json"
        split008.write_mendeley_split(path, seed=split_seed)
        doc = splits.build_fold_file(path, out, validation_seed=validation_seed)
        sp = split008.load_split(path)
        group_of = {int(m): g["id"] for g in sp["groups"] for m in g["members"]}
        # the dihedral copies of an original share its group, and the groups are the hand-computed ones
        for k in range(1, 961):
            assert group_of[k] == group_of[(k - 1) % 240 + 1]
        for a in ORIGINALS:
            for b in ORIGINALS:
                if a < b and a % 80 == b % 80 or (a < b and _hand_group(a) == _hand_group(b)):
                    assert group_of[a] == group_of[b]
        tests: list[int] = []
        for f in range(5):
            lists = splits.fold_files(sp, doc, f)
            tests += lists["test"]
            roles = {"test": lists["test"], "validation": lists["validation"], "train": lists["train"]}
            by_group: dict[str, set[str]] = {}
            for role, files in roles.items():
                for k in files:
                    by_group.setdefault(group_of[k], set()).add(role)
            assert all(len(r) == 1 for r in by_group.values())  # no group in two roles of a fold
            val_groups = {g for g, r in by_group.items() if r == {"validation"}}
            # whole groups: every file of a validation group is a validation file
            assert {k for k in range(1, 961) if group_of[k] in val_groups} == set(lists["validation"])
        assert sorted(tests) == sorted(ORIGINALS)  # the five test lists partition 1..240
