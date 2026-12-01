"""T-012-031 - FR-012-28, FR-012-23: the classical watershed baseline, its per-fold tuning and its input guard.

Oracles (independent of the code under test): the scikit-image calls of FR-012-28 written out in this file on the same
fixture (grey conversion, Gaussian smoothing, Otsu plus an offset, Euclidean distance transform, `peak_local_max`,
marker watershed, area filter), two separated discs (two instances by hand), and a brute-force search over the 36
parameter sets for the tuning.

Expected public API (module `pitstudio_pipeline.fragmentation.classical`):

    SIGMAS = (0.5, 1.0, 2.0); MIN_DISTANCES = (3, 5, 7, 9); OFFSETS = (-0.05, 0.0, 0.05)
    GRID = ((sigma_g, min_distance, offset), ...)       36 sets in the order sigma, min_distance, offset (nested loops)
    watershed_instances(image, *, sigma_g, min_distance, offset) -> ndarray[H, W] int32
        0 = background, ids 1 ... n in order of first appearance; instances of area < 4 px are dropped (set to 0).
        ValueError (FR-012-23) naming `image` unless it is an H x W x 3 uint8 array with H, W >= 16.
    choose_parameters(images, truths, *, grid=GRID) -> (dict, list[float])
        the set of the highest mean foreground IoU over the images (first set of the grid on a tie) as
        {"sigma_g_px", "min_distance_px", "offset"} and the 36 mean IoUs in grid order; `truths` are label images.
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest
from scipy import ndimage as ndi
from skimage import color, filters, measure, segmentation
from skimage.feature import peak_local_max

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "pipeline" / "src"))

from pitstudio_pipeline.fragmentation import classical  # noqa: E402


def _reference(image: np.ndarray, sigma_g: float, min_distance: int, offset: float) -> np.ndarray:
    """FR-012-28 written out with direct scikit-image calls (bright objects on a dark background)."""
    grey = color.rgb2gray(image)
    smooth = filters.gaussian(grey, sigma=sigma_g)
    foreground = smooth > filters.threshold_otsu(smooth) + offset
    distance = ndi.distance_transform_edt(foreground)
    peaks = peak_local_max(distance, min_distance=min_distance, labels=measure.label(foreground), exclude_border=False)
    markers = np.zeros(foreground.shape, dtype=np.int32)
    markers[tuple(peaks.T)] = np.arange(1, len(peaks) + 1)
    labels = segmentation.watershed(-distance, markers, mask=foreground)
    counts = np.bincount(labels.ravel())
    labels[np.isin(labels, np.flatnonzero(counts < 4))] = 0
    return labels


def _discs(n_discs: int = 2, size: int = 64, radius: int = 9, seed: int = 0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    img = np.full((size, size, 3), 20, dtype=np.uint8)
    yy, xx = np.mgrid[:size, :size]
    centres = [(size // 4 + 30 * (k // 2), size // 4 + 32 * (k % 2)) for k in range(n_discs)]
    for cy, cx in centres:
        img[(yy - cy) ** 2 + (xx - cx) ** 2 <= radius**2] = 200 + rng.integers(0, 20)
    return img


@pytest.mark.req("FR-012-28")
def test_the_grid_is_the_36_sets_of_the_spec() -> None:
    assert len(classical.GRID) == 36 and classical.GRID[0] == (0.5, 3, -0.05) and classical.GRID[-1] == (2.0, 9, 0.05)
    assert set(classical.GRID) == {(s, m, o) for s in (0.5, 1.0, 2.0) for m in (3, 5, 7, 9) for o in (-0.05, 0.0, 0.05)}


@pytest.mark.req("FR-012-28")
def test_two_separated_discs_are_two_instances() -> None:
    out = classical.watershed_instances(_discs(), sigma_g=1.0, min_distance=5, offset=0.0)
    assert out.dtype == np.int32 and out.shape == (64, 64)
    assert sorted(np.unique(out).tolist()) == [0, 1, 2]
    assert (out > 0).sum() == pytest.approx(2 * np.pi * 81, rel=0.08)


@pytest.mark.req("FR-012-28")
@pytest.mark.parametrize("params", [(0.5, 3, -0.05), (1.0, 5, 0.0), (2.0, 9, 0.05), (1.0, 7, 0.05)])
def test_matches_the_direct_scikit_image_calls(params) -> None:
    img = _discs(4, size=96, radius=10, seed=3)
    got = classical.watershed_instances(img, sigma_g=params[0], min_distance=params[1], offset=params[2])
    ref = _reference(img, *params)
    assert np.array_equal(got > 0, ref > 0)  # the same foreground
    assert len(np.unique(got)) == len(np.unique(ref))  # the same number of instances (ids may be renumbered)
    # the same partition of the foreground: relabelling one by the other is a bijection
    pairs = set(zip(got[got > 0].tolist(), ref[ref > 0].tolist(), strict=True))
    assert len(pairs) == len({a for a, _ in pairs}) == len({b for _, b in pairs})


@pytest.mark.req("FR-012-28")
def test_small_instances_are_dropped_and_ids_are_consecutive() -> None:
    img = _discs()
    img[2:4, 2:4] = 230  # a 2 x 2 bright speck: area below 4 px after smoothing, or a tiny instance
    out = classical.watershed_instances(img, sigma_g=0.5, min_distance=3, offset=0.0)
    areas = np.bincount(out.ravel())[1:]
    assert (areas[areas > 0] >= 4).all()
    ids = np.unique(out[out > 0])
    assert ids.tolist() == list(range(1, len(ids) + 1))


@pytest.mark.req("FR-012-28")
def test_tuning_picks_the_best_mean_foreground_iou_by_brute_force() -> None:
    images = [_discs(2, seed=s) for s in range(3)]
    yy, xx = np.mgrid[:64, :64]
    truths = []
    for _ in images:
        t = np.zeros((64, 64), dtype=np.int32)
        for k, (cy, cx) in enumerate([(16, 16), (16, 48)], start=1):
            t[(yy - cy) ** 2 + (xx - cx) ** 2 <= 81] = k
        truths.append(t)
    best, scores = classical.choose_parameters(images, truths)
    brute = []
    for s, m, o in classical.GRID:
        ious = []
        for img, t in zip(images, truths, strict=True):
            fg = _reference(img, s, m, o) > 0
            ious.append((fg & (t > 0)).sum() / max(1, (fg | (t > 0)).sum()))
        brute.append(float(np.mean(ious)))
    assert scores == pytest.approx(brute, abs=1e-12) and len(scores) == 36
    first = int(np.argmax(brute))  # first best in grid order
    assert (best["sigma_g_px"], best["min_distance_px"], best["offset"]) == classical.GRID[first]


@pytest.mark.req("FR-012-28")
def test_tuning_breaks_ties_by_grid_order() -> None:
    blank = [np.full((32, 32, 3), 10, dtype=np.uint8)] * 2
    best, scores = classical.choose_parameters(blank, [np.zeros((32, 32), np.int32)] * 2)
    assert len(set(scores)) == 1 and (best["sigma_g_px"], best["min_distance_px"], best["offset"]) == classical.GRID[0]


@pytest.mark.req("FR-012-23")
@pytest.mark.parametrize(
    "bad",
    [
        np.zeros((32, 32, 3), np.float32),  # not uint8
        np.zeros((32, 32), np.uint8),  # not three channels
        np.zeros((32, 32, 4), np.uint8),
        np.zeros((15, 32, 3), np.uint8),  # H below 16
        np.zeros((32, 8, 3), np.uint8),  # W below 16
        np.zeros((2, 32, 32, 3), np.uint8),
        [[1, 2, 3]],
        None,
    ],
)
def test_bad_images_raise_value_error_and_return_no_mask(bad) -> None:
    with pytest.raises(ValueError, match="image"):
        classical.watershed_instances(bad, sigma_g=1.0, min_distance=5, offset=0.0)


@pytest.mark.req("FR-012-23")
def test_a_16_by_16_image_is_accepted_and_off_grid_parameters_are_rejected() -> None:
    classical.watershed_instances(np.zeros((16, 16, 3), np.uint8), sigma_g=1.0, min_distance=5, offset=0.0)
    for kwargs in ({"sigma_g": 0.0}, {"sigma_g": float("nan")}, {"min_distance": 0}, {"offset": float("inf")}):
        args = {"sigma_g": 1.0, "min_distance": 5, "offset": 0.0, **kwargs}
        with pytest.raises(ValueError, match=next(iter(kwargs))):
            classical.watershed_instances(np.zeros((32, 32, 3), np.uint8), **args)
