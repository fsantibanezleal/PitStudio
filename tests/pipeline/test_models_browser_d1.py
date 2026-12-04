# ruff: noqa: E501, PT018
"""T-018-060 and T-012-050: the D1 U-Net that runs in the browser is the TRTR fold model chosen by its validation score, shown on the photos
of its own held-out scene group only, with a golden set and a calibration set that never mix with them.

Requirements: FR-018-57 (golden set of at least 200 inputs from held-out data), FR-012-42 (calibration inputs disjoint from every
evaluation input), FR-012-24 and FR-012-26 (x50 and x80 from the Swebrec fit), FR-012-20 (512 x 512 tiles).

Oracles: small hand-built run folders (result.json files with chosen numbers), numpy array identities for the eight dihedral maps (flip and
rot90 written out), and the closed form of the Swebrec curve S(x) = 1 / (1 + (ln(xmax / x) / ln(xmax / x50))^b) evaluated at the returned x80.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pytest
from pitstudio_pipeline.fragmentation import d1_browser as d1

pytestmark = pytest.mark.req("FR-018-57")


def _run(tmp_path: Path, vals: list[float], tests: list[list[int]]) -> Path:
    for k, (v, t) in enumerate(zip(vals, tests, strict=True)):
        d = tmp_path / f"fold{k}"
        d.mkdir()
        (d / "result.json").write_text(json.dumps({"best_val_fg_iou": v, "test_fg_iou_mean": 0.5 + 0.1 * k, "test_fg_iou_per_file": {str(f): 0.9 for f in t}}))
    (tmp_path / "summary.json").write_text(json.dumps({"arm": "TRTR", "folds": [0.5] * len(vals)}))
    return tmp_path


def test_the_fold_is_chosen_by_validation_score_never_by_the_test_score(tmp_path: Path) -> None:
    run = _run(tmp_path, [0.88, 0.92, 0.90], [[1, 2], [3, 4], [5, 6]])
    # test means rise with the fold number (0.5, 0.6, 0.7): choosing by test would give fold 2
    assert d1.choose_fold(run) == 1


def test_held_out_files_are_the_sorted_test_originals_of_the_fold(tmp_path: Path) -> None:
    run = _run(tmp_path, [0.9, 0.8], [[31, 4, 12], [7, 8]])
    assert d1.held_out_files(run, 0) == [4, 12, 31]
    with pytest.raises(ValueError, match="fold"):
        d1.held_out_files(run, 5)


def test_dihedral_maps_are_the_eight_symmetries_of_the_square() -> None:
    tile = np.arange(4 * 4 * 3, dtype=np.uint8).reshape(4, 4, 3)
    maps = [d1.dihedral(tile, k) for k in range(8)]
    assert np.array_equal(maps[0], tile)
    assert np.array_equal(maps[1], np.rot90(tile, 1)) and np.array_equal(maps[2], np.rot90(tile, 2))
    assert np.array_equal(maps[4], tile[:, ::-1]) and np.array_equal(maps[5], np.rot90(tile[:, ::-1], 1))
    assert len({m.tobytes() for m in maps}) == 8
    with pytest.raises(ValueError):
        d1.dihedral(tile, 8)


def test_golden_inputs_come_from_the_held_out_files_in_a_fixed_order_and_number() -> None:
    images = np.random.default_rng(1).integers(0, 256, size=(60, 8, 8, 3), dtype=np.uint8)
    files = list(range(10, 55))  # 45 held-out originals, 8 maps each: 360 available
    a = d1.golden_inputs(images, files, n=200)
    b = d1.golden_inputs(images, files, n=200)
    assert len(a) == 200 and all(np.array_equal(x, y) for x, y in zip(a, b, strict=True))
    assert np.array_equal(a[0], images[9])  # map 0 of the first file
    held = {images[f - 1].tobytes() for f in files}
    assert all(x.tobytes() in held or any(d1.dihedral(images[f - 1], k).tobytes() == x.tobytes() for f in files for k in range(1, 8)) for x in a[:50])
    assert len({x.tobytes() for x in a}) == 200  # no input repeats


def test_golden_inputs_refuse_a_set_that_cannot_reach_200() -> None:
    images = np.zeros((40, 8, 8, 3), dtype=np.uint8)
    with pytest.raises(ValueError, match="200"):
        d1.golden_inputs(images, list(range(1, 21)), n=200)  # 20 files x 8 = 160


def test_calibration_files_are_seeded_and_disjoint_from_the_held_out_files() -> None:
    held = list(range(1, 49))
    a = d1.calibration_files(960, held, n=200, seed=5)
    assert a == d1.calibration_files(960, held, n=200, seed=5) and len(set(a)) == 200
    assert not set(a) & set(held) and a != d1.calibration_files(960, held, n=200, seed=6)
    assert all(1 <= f <= 960 for f in a)
    with pytest.raises(ValueError, match="calibration"):
        d1.calibration_files(100, list(range(1, 51)), n=200, seed=1)


def test_x80_is_the_inverse_of_the_fitted_swebrec_curve() -> None:
    class Fit:
        status, x50, b, x_max, rmse = "ok", 80.0, 3.0, 260.0, 0.02

    x80 = d1.x80_of(Fit())
    assert x80 is not None
    s = 1.0 / (1.0 + (math.log(Fit.x_max / x80) / math.log(Fit.x_max / Fit.x50)) ** Fit.b)
    assert s == pytest.approx(0.8, abs=1e-9)
    assert x80 > Fit.x50


def test_x80_of_a_failed_fit_is_none() -> None:
    class Fit:
        status, x50, b, x_max, rmse = "no-fit", None, None, None, None

    assert d1.x80_of(Fit()) is None
