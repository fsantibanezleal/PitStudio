"""T-012-023 - FR-012-14, FR-012-15, FR-012-16, FR-012-17, P-012-17: synthetic splits, exact truth, guards.

Oracles (independent of the code under test): hand calculation of the 80 / 10 / 10 split sizes, of Q-1 on a
four-fragment table (sizes 0.1, 0.2, 0.3, 0.4 m; volumes proportional to x^3), of the visible-fragment x50 over the
three fragments with pixels, and hand-built hostile inputs (an unknown instance id, a duplicated fragment id, a manifest
that lists one real archive hash).

Expected public API (module `pitstudio_pipeline.fragmentation.synthetic`):

    SyntheticError(Exception)   .code (`label-truth-mismatch`, `real-data-in-synthetic-arm`, `input-stale`), .record
    split_piles(seeds, *, seed=20261004) -> {"train": [...], "validation": [...], "held_out": [...]}
        seeded 80 / 10 / 10 % by pile seed: held_out and validation get round-half-up(0.1 n) piles (at least 1), the
        rest is train; ascending lists, disjoint, deterministic; ValueError for duplicate or non-integer seeds.
    dataset_size_ok(split, *, views_per_pile, tiles_per_view=4) -> dict
        {"train_tiles", "held_out_piles", "ok"}: ok iff train tiles >= 5000 and held-out piles >= 50 (FR-012-14).
    visible_pixels(instance_ids, fragment_ids) -> dict[int, int]
        pixels per fragment id of a view's instance mask (0 = background); SyntheticError `label-truth-mismatch` for
        an instance id with no row in the table or a duplicated fragment id in the table (FR-012-16).
    pile_truth(sizes_m, visible_px) -> {"x50_m", "x80_m", "visible_x50_m", "occlusion_bias"}   (FR-012-15)
    load_real_hashes(meta_path) -> frozenset[str]        the 1,920 Mendeley member hashes of the extraction meta.json
    guard_training_manifest(sha256s, real_hashes) -> None   `real-data-in-synthetic-arm` (FR-012-17)
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "pipeline" / "src"))

from pitstudio_pipeline.fragmentation import synthetic  # noqa: E402


# ---------------------------------------------------------------- FR-012-14 splits by pile seed


@pytest.mark.req("FR-012-14")
@pytest.mark.parametrize(("n", "val", "held"), [(520, 52, 52), (100, 10, 10), (55, 6, 6), (14, 1, 1), (3, 1, 1)])
def test_split_sizes_are_80_10_10_by_hand(n: int, val: int, held: int) -> None:
    s = synthetic.split_piles(list(range(1000, 1000 + n)))
    assert (len(s["validation"]), len(s["held_out"]), len(s["train"])) == (val, held, n - val - held)


@pytest.mark.req("FR-012-14")
@settings(max_examples=50, deadline=None)
@given(
    seeds=st.lists(st.integers(0, 2**32 - 1), min_size=3, max_size=700, unique=True),
    seed=st.integers(0, 2**32 - 1),
)
def test_split_is_a_seeded_disjoint_partition(seeds: list[int], seed: int) -> None:
    a = synthetic.split_piles(seeds, seed=seed)
    b = synthetic.split_piles(list(reversed(seeds)), seed=seed)
    assert a == b  # the split depends on the seed set, not on the order it is listed
    parts = [set(a["train"]), set(a["validation"]), set(a["held_out"])]
    assert parts[0] | parts[1] | parts[2] == set(seeds) and sum(len(p) for p in parts) == len(seeds)
    assert all(v == sorted(v) for v in a.values())
    assert abs(len(a["validation"]) - 0.1 * len(seeds)) <= 1 and abs(len(a["held_out"]) - 0.1 * len(seeds)) <= 1


@pytest.mark.req("FR-012-14")
def test_split_rejects_duplicates_and_non_integers() -> None:
    with pytest.raises(ValueError, match="seeds"):
        synthetic.split_piles([1, 2, 2, 3])
    with pytest.raises(ValueError, match="seeds"):
        synthetic.split_piles([1, 2.5, 3])
    with pytest.raises(ValueError, match="seeds"):
        synthetic.split_piles([1, 2])  # fewer than 3 piles cannot fill three parts


@pytest.mark.req("FR-012-14")
def test_size_floor_is_5000_training_tiles_and_50_held_out_piles() -> None:
    ok = synthetic.dataset_size_ok(synthetic.split_piles(list(range(520))), views_per_pile=4)
    assert ok == {"train_tiles": 416 * 16, "held_out_piles": 52, "ok": True}  # 416 piles x 4 views x 4 tiles = 6,656
    few = synthetic.dataset_size_ok(synthetic.split_piles(list(range(400))), views_per_pile=3)
    assert few["train_tiles"] == 320 * 12 and few["held_out_piles"] == 40 and few["ok"] is False
    two = synthetic.dataset_size_ok(synthetic.split_piles(list(range(520))), views_per_pile=2)
    assert two["train_tiles"] == 416 * 8 == 3328 and two["ok"] is False  # 3,328 tiles are below the floor of 5,000


# ---------------------------------------------------------------- FR-012-15 exact truth


SIZES = [0.1, 0.2, 0.3, 0.4]


@pytest.mark.req("FR-012-15")
def test_truth_on_the_four_fragment_table() -> None:
    truth = synthetic.pile_truth(SIZES, [0, 5, 7, 9])  # fragment 1 (0.1 m) has no pixel in the view
    full_x50 = 0.3 + (0.5 - 0.36) / 0.64 * 0.1  # hand calculation of Q-1 (volumes 1, 8, 27, 64 over 100)
    full_x80 = 0.3 + (0.8 - 0.36) / 0.64 * 0.1
    visible_x50 = 0.3 + (0.5 - 35 / 99) / (64 / 99) * 0.1  # volumes 8, 27, 64 over 99
    assert truth["x50_m"] == pytest.approx(full_x50, rel=1e-12)
    assert truth["x80_m"] == pytest.approx(full_x80, rel=1e-12)
    assert truth["visible_x50_m"] == pytest.approx(visible_x50, rel=1e-12)
    assert truth["occlusion_bias"] == pytest.approx(visible_x50 / full_x50 - 1.0, rel=1e-12)


@pytest.mark.req("FR-012-15")
def test_truth_without_occlusion_has_zero_bias_and_bad_input_is_rejected() -> None:
    assert synthetic.pile_truth(SIZES, [1, 1, 1, 1])["occlusion_bias"] == pytest.approx(0.0, abs=1e-15)
    with pytest.raises(ValueError, match="visible_px"):
        synthetic.pile_truth(SIZES, [1, 1, 1])  # length differs from the table
    with pytest.raises(ValueError, match="visible_px"):
        synthetic.pile_truth(SIZES, [0, 0, 0, 0])  # no fragment visible: the visible x50 is undefined
    with pytest.raises(ValueError, match="visible_px"):
        synthetic.pile_truth(SIZES, [1, -1, 1, 1])


@pytest.mark.req("P-012-17")
@settings(max_examples=40, deadline=None)
@given(sizes=st.lists(st.floats(0.01, 2.0), min_size=3, max_size=200), extra=st.floats(0.001, 0.0099))
def test_truth_x50_ignores_the_row_order_and_a_smaller_fragment_never_raises_it(sizes, extra) -> None:
    base = synthetic.pile_truth(sizes, [1] * len(sizes))["x50_m"]
    assert synthetic.pile_truth(list(reversed(sizes)), [1] * len(sizes))["x50_m"] == pytest.approx(base, rel=1e-12)
    assert synthetic.pile_truth([*sizes, extra], [1] * (len(sizes) + 1))["x50_m"] <= base * (1 + 1e-12)
    assert math.isfinite(base)


# ---------------------------------------------------------------- FR-012-16 consistency


@pytest.mark.req("FR-012-16")
def test_visible_pixels_counts_each_fragment() -> None:
    ids = np.zeros((4, 4), dtype=np.uint16)
    ids[0, :3] = 7
    ids[1, 0] = 7
    ids[3, 3] = 2
    assert synthetic.visible_pixels(ids, [2, 7, 9]) == {2: 1, 7: 4, 9: 0}


@pytest.mark.req("FR-012-16")
def test_an_instance_without_a_table_row_is_label_truth_mismatch() -> None:
    ids = np.zeros((4, 4), dtype=np.uint16)
    ids[0, 0] = 5
    with pytest.raises(synthetic.SyntheticError, match="label-truth-mismatch") as err:
        synthetic.visible_pixels(ids, [1, 2, 3])
    assert err.value.code == "label-truth-mismatch" and "5" in str(err.value)


@pytest.mark.req("FR-012-16")
def test_a_duplicated_fragment_id_is_label_truth_mismatch() -> None:
    with pytest.raises(synthetic.SyntheticError, match="label-truth-mismatch") as err:
        synthetic.visible_pixels(np.zeros((2, 2), dtype=np.uint16), [1, 2, 2])
    assert "2" in str(err.value)


# ---------------------------------------------------------------- FR-012-17 the real-data guard


@pytest.mark.req("FR-012-17")
def test_manifest_with_a_real_hash_is_refused(tmp_path: Path) -> None:
    meta = {"files": {str(k): {"sha256_image": f"{k:064x}", "sha256_label": f"{k + 1000:064x}"} for k in range(1, 961)}}
    path = tmp_path / "meta.json"
    path.write_text(json.dumps(meta), encoding="utf-8")
    real = synthetic.load_real_hashes(path)
    assert len(real) == 1920
    synthetic.guard_training_manifest([f"{10**6 + k:064x}" for k in range(50)], real)  # clean manifest passes
    for bad in (f"{7:064x}", f"{1500:064x}"):  # an image hash, a label hash
        with pytest.raises(synthetic.SyntheticError, match="real-data-in-synthetic-arm") as err:
            synthetic.guard_training_manifest([f"{10**6:064x}", bad], real)
        assert err.value.code == "real-data-in-synthetic-arm" and bad in str(err.value)
