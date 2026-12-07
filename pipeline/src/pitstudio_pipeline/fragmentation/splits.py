"""Fold file of D1 on top of the spec 008 split file (spec 012, FR-012-04, FR-012-05, FR-012-06, FR-012-44, DC-012-02).

The spec 008 split file (`pitstudio_pipeline.splits`, DC-008-04) stays the single source of the 72 groups, the five
folds, the test lists and the training pools. This module recomputes none of them: it carves, for each fold, the
validation originals (a seeded draw of whole groups from the fold's training pool, round-half-up of 10 % of their
number), records them with the split's id and membership SHA-256, and checks the partition.
"""

from __future__ import annotations

import hashlib
import json
import math
import random
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from pitstudio_pipeline import splits as split008
from pitstudio_pipeline.errors import SplitIntegrityError

ARCHIVE_SHA256 = "7f4336a4fe1f83e3c828eed4c73e036d7694f94076b6f040e6211315693f402d"  # FR-012-01
SOURCE_ID = split008.MENDELEY_ID
VALIDATION_FRACTION = 0.1
DEFAULT_VALIDATION_SEED = 20261004
N_ORIGINALS, N_COPIES = split008.N_ORIGINALS, 4


class SplitError(Exception):
    """`split-leak` (FR-012-06) or `split-changed` (FR-012-44); `files` lists the offending file numbers."""

    def __init__(self, code: str, message: str, files: tuple[int, ...] = ()) -> None:
        self.code = code
        self.files = tuple(sorted(set(files)))
        suffix = f" (files {list(self.files)})" if self.files else ""
        super().__init__(f"{code}: {message}{suffix}")


def validation_count(n_pool_groups: int, fraction: float = VALIDATION_FRACTION) -> int:
    """Whole groups held out for validation: `fraction` of the pool's groups, rounded half up."""
    if n_pool_groups < 0 or not 0.0 < fraction < 1.0:
        raise ValueError("n_pool_groups must be non-negative and fraction in (0, 1)")
    return math.floor(fraction * n_pool_groups + 0.5)


def _load(split_path: Path) -> dict[str, Any]:
    try:
        return split008.load_split(split_path)
    except SplitIntegrityError as exc:
        raise SplitError("split-changed", f"the split file is not usable: {exc}") from None
    except (OSError, ValueError) as exc:  # absent, unreadable
        raise SplitError("split-changed", f"the split file cannot be read: {exc}") from None


def _group_of(split_doc: Mapping[str, Any]) -> dict[int, str]:
    return {int(m): g["id"] for g in split_doc["groups"] for m in g["members"]}


def _members(split_doc: Mapping[str, Any]) -> dict[str, list[int]]:
    return {g["id"]: sorted(int(m) for m in g["members"]) for g in split_doc["groups"]}


def _carve(split_doc: Mapping[str, Any], fold: int, seed: int) -> list[int]:
    """Validation originals of `fold`: the originals of a seeded draw of whole groups of its training pool."""
    members = _members(split_doc)
    group_of = _group_of(split_doc)
    test_groups = {group_of[int(r)] for r in split_doc["folds"][fold]["test"]}
    pool_groups = sorted(g for g in members if g not in test_groups)
    order = list(pool_groups)
    random.Random(seed + fold).shuffle(order)
    chosen = order[: validation_count(len(pool_groups))]
    return sorted(k for g in chosen for k in members[g] if k <= N_ORIGINALS)


def check_folds(split_doc: Mapping[str, Any], fold_doc: Mapping[str, Any]) -> None:
    """FR-012-06: `split-leak` when a group is in the test and the validation list of a fold, a test file is above 240
    or the five test lists do not partition 1 ... 240."""
    group_of = _group_of(split_doc)
    seen: dict[int, int] = {}
    bad: set[int] = set()
    for f, fold in enumerate(split_doc["folds"]):
        for r in fold["test"]:
            k = int(r)
            if k > N_ORIGINALS:
                bad.add(k)
            seen[k] = seen.get(k, 0) + 1
    bad |= {k for k, n in seen.items() if n != 1}
    bad |= set(range(1, N_ORIGINALS + 1)) - set(seen)
    for entry in fold_doc["folds"]:
        test_groups = {group_of[int(r)] for r in split_doc["folds"][entry["fold"]]["test"] if int(r) in group_of}
        for k in entry["validation_originals"]:
            if group_of.get(k) in test_groups:
                bad.add(int(k))
    if bad:
        raise SplitError("split-leak", "a group is in two roles or the test lists do not partition 1 ... 240", tuple(bad))


def _document(split_doc: Mapping[str, Any], seed: int) -> dict[str, Any]:
    return {
        "kind": "folds",
        "source_id": SOURCE_ID,
        "archive_sha256": ARCHIVE_SHA256,
        "split_id": split_doc["id"],
        "split_membership_sha256": split_doc["membership_sha256"],
        "validation_fraction": VALIDATION_FRACTION,
        "validation_seed": seed,
        "expansion": "dihedral-4",
        "folds": [
            {"fold": f, "validation_originals": _carve(split_doc, f, seed)} for f in range(len(split_doc["folds"]))
        ],
    }


def dump(doc: Mapping[str, Any]) -> bytes:
    """UTF-8, sorted keys, 2-space indent, LF, trailing newline: the same document gives the same bytes (NFR-012-04)."""
    return (json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")


def build_fold_file(split_path: Path, out_path: Path, *, validation_seed: int = DEFAULT_VALIDATION_SEED) -> dict[str, Any]:
    """Load the split file, carve the validation originals, check, write the DC-012-02 document and return it.

    An absent or untrustworthy split file is `split-changed`; a leak is `split-leak`; neither writes a file.
    """
    split_doc = _load(Path(split_path))
    doc = _document(split_doc, int(validation_seed))
    check_folds(split_doc, doc)
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(dump(doc))
    return doc


def read_fold_file(fold_path: Path, split_path: Path) -> dict[str, Any]:
    """The fold file, refused with `split-changed` when its recorded split id or membership digest is not the split's."""
    split_doc = _load(Path(split_path))
    try:
        doc = json.loads(Path(fold_path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SplitError("split-changed", f"the fold file cannot be read: {exc}") from None
    if doc.get("split_membership_sha256") != split_doc["membership_sha256"] or doc.get("split_id") != split_doc["id"]:
        raise SplitError("split-changed", "the fold file was carved from another split file")
    return doc


def fold_files(split_doc: Mapping[str, Any], fold_doc: Mapping[str, Any], fold: int) -> dict[str, list[int]]:
    """Test originals, validation files (k + 240 m) and the other files of the training pool of fold `fold`."""
    test = sorted(int(r) for r in split_doc["folds"][fold]["test"])
    originals = next(e["validation_originals"] for e in fold_doc["folds"] if e["fold"] == fold)
    validation = sorted(k + N_ORIGINALS * m for k in originals for m in range(N_COPIES))
    pool = {int(r) for r in split_doc["folds"][fold]["train_pool"]}
    train = sorted(pool - set(validation))
    return {"test": test, "validation": validation, "train": train}


def sha256_file(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()
