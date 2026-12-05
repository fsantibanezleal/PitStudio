# ruff: noqa: E501
"""T-015-100: the frames of task C are a seeded stratified draw, never the first 2,000 files.

Requirements: FR-015-52.

Spec: specs/015-vlm/spec.md FR-015-52 ("Task C shall draw the frames it captions (FR-015-38) by a seeded draw stratified over the condition and the
location of the frame states, which looks at the frame id, the condition and the location only; the same seed gives the same frames and the draw
is never the first frames in file order").

Oracle: hand counts on a hand-built pool (3 conditions x 2 locations, uneven cell sizes) whose frame ids sort so that the first 12 ids all lie in one
cell, so a "first n" draw is told apart from a stratified one by construction.

Expected API of the implementation (package `pitstudio`, root environment):
- `pitstudio.reason.captions.sample_frames(frames, n, seed) -> list[dict]`: `frames` are frame-state mappings with `frame_id`, `condition`, `location`.
  Returns `min(n, len(frames))` distinct frames ordered by `frame_id`. Cells are the (condition, location) pairs; the draw takes one frame from each
  cell in turn (cells in sorted order, frames within a cell in an order fixed by the seed and the frame id), skipping a cell that is empty, until n
  frames are taken, so cell counts differ by at most 1 while every cell has frames left. `n` below 1, a non-integer `n` or `seed`, a duplicated frame
  id or a frame without the three keys is a ValueError.
"""

from __future__ import annotations

from collections import Counter

import pytest
from pitstudio.reason import captions

CELLS = [
    ("day", "haul_road"),
    ("day", "bench"),
    ("night", "haul_road"),
    ("night", "bench"),
    ("dust", "haul_road"),
    ("rain", "bench"),
]
SIZES = [400, 300, 200, 100, 50, 25]


def _pool() -> list[dict]:
    frames = []
    k = 0
    for (cond, loc), size in zip(CELLS, SIZES, strict=True):
        for _ in range(size):
            frames.append({"frame_id": f"pit-s-{k:05d}", "condition": cond, "location": loc})
            k += 1
    return frames


@pytest.mark.req("FR-015-52")
def test_the_draw_covers_every_cell_and_balances_the_cells_that_have_frames() -> None:
    drawn = captions.sample_frames(_pool(), 120, seed=7)
    assert len(drawn) == 120
    assert len({f["frame_id"] for f in drawn}) == 120
    counts = Counter((f["condition"], f["location"]) for f in drawn)
    assert set(counts) == set(CELLS)
    # 6 cells, 120 frames, every cell holds at least 20: exactly 20 each
    assert set(counts.values()) == {20}


@pytest.mark.req("FR-015-52")
def test_a_small_cell_is_taken_whole_and_the_rest_is_shared_by_the_others() -> None:
    drawn = captions.sample_frames(_pool(), 300, seed=7)
    counts = Counter((f["condition"], f["location"]) for f in drawn)
    assert counts[("rain", "bench")] == 25  # the whole cell
    assert counts[("dust", "haul_road")] == 50  # the whole cell
    # 300 - 75 = 225 frames over the 4 cells of 100 or more: 56 or 57 each
    big = [counts[c] for c in CELLS[:4]]
    assert sum(big) == 225
    assert max(big) - min(big) <= 1


@pytest.mark.req("FR-015-52")
def test_the_draw_is_not_the_first_frames_in_file_order() -> None:
    pool = _pool()
    drawn = captions.sample_frames(pool, 12, seed=1)
    first = {f["frame_id"] for f in pool[:12]}
    assert {f["frame_id"] for f in drawn} != first
    assert len({(f["condition"], f["location"]) for f in drawn}) == 6


@pytest.mark.req("FR-015-52")
def test_the_same_seed_gives_the_same_frames_and_another_seed_other_frames() -> None:
    a = captions.sample_frames(_pool(), 200, seed=3)
    assert a == captions.sample_frames(list(reversed(_pool())), 200, seed=3)  # independent of the input order
    b = captions.sample_frames(_pool(), 200, seed=4)
    assert [f["frame_id"] for f in a] != [f["frame_id"] for f in b]
    assert [f["frame_id"] for f in a] == sorted(f["frame_id"] for f in a)


@pytest.mark.req("FR-015-52")
def test_a_pool_smaller_than_n_is_returned_whole() -> None:
    pool = _pool()[:30]
    assert [f["frame_id"] for f in captions.sample_frames(pool, 2000, seed=1)] == [f["frame_id"] for f in pool]


@pytest.mark.req("FR-015-52")
@pytest.mark.parametrize(
    ("n", "seed"),
    [(0, 1), (-5, 1), (2.5, 1), (True, 1), ("10", 1), (10, 1.5), (10, "1")],
)
def test_a_bad_size_or_seed_is_refused(n: object, seed: object) -> None:
    with pytest.raises(ValueError, match=r"n|seed"):
        captions.sample_frames(_pool(), n, seed)  # type: ignore[arg-type]


@pytest.mark.req("FR-015-52")
def test_a_duplicated_id_or_a_missing_key_is_refused() -> None:
    pool = _pool()
    with pytest.raises(ValueError, match="duplicate"):
        captions.sample_frames([*pool, dict(pool[0])], 10, seed=1)
    with pytest.raises(ValueError, match="location"):
        captions.sample_frames([{"frame_id": "x", "condition": "day"}], 1, seed=1)
