"""Classical baseline of D1: grey conversion, Otsu, distance transform and marker watershed (spec 012, FR-012-28).

The pipeline of FR-012-28 on a uint8 RGB image: grey conversion, Gaussian smoothing (sigma_g), Otsu threshold plus an
offset (on the smoothed grey in [0, 1]; the foreground is the bright side, muck-pile fragments are lighter than the
gaps and shadows between them), Euclidean distance transform, `peak_local_max` with `min_distance` as markers and a
marker watershed on the negative distance inside the foreground; instances below 4 px are dropped. The three
parameters are chosen per fold by the highest mean foreground IoU on the fold's training originals
(`choose_parameters`; the first set of the grid wins a tie). The instances then feed the same image PSD and Swebrec fit
as the U-Net (FR-012-24).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from itertools import product
from typing import Any

import numpy as np
from scipy import ndimage as ndi
from skimage import color, filters, measure, segmentation
from skimage.feature import peak_local_max

SIGMAS = (0.5, 1.0, 2.0)
MIN_DISTANCES = (3, 5, 7, 9)
OFFSETS = (-0.05, 0.0, 0.05)
GRID = tuple(product(SIGMAS, MIN_DISTANCES, OFFSETS))
MIN_AREA_PX = 4
MIN_SIDE_PX = 16


def _check_image(image: Any) -> np.ndarray:
    if not isinstance(image, np.ndarray) or image.dtype != np.uint8 or image.ndim != 3 or image.shape[2] != 3:
        raise ValueError("image must be an H x W x 3 uint8 array")
    if image.shape[0] < MIN_SIDE_PX or image.shape[1] < MIN_SIDE_PX:
        raise ValueError(f"image must be at least {MIN_SIDE_PX} x {MIN_SIDE_PX} px, got {image.shape[:2]}")
    return image


def _positive(name: str, value: Any, *, integer: bool = False) -> None:
    ok = isinstance(value, int | np.integer) if integer else isinstance(value, int | float | np.floating | np.integer)
    if isinstance(value, bool) or not ok or not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be a finite positive {'integer' if integer else 'number'}, got {value!r}")


def watershed_instances(image: np.ndarray, *, sigma_g: float, min_distance: int, offset: float) -> np.ndarray:
    """Instance labels (int32, 0 = background, ids 1 ... n) of an H x W x 3 uint8 image."""
    image = _check_image(image)
    _positive("sigma_g", sigma_g)
    _positive("min_distance", min_distance, integer=True)
    if isinstance(offset, bool) or not isinstance(offset, int | float | np.floating) or not math.isfinite(offset):
        raise ValueError(f"offset must be a finite number, got {offset!r}")
    smooth = filters.gaussian(color.rgb2gray(image), sigma=sigma_g)
    if float(smooth.max() - smooth.min()) < 1e-12:  # a flat image has no threshold: no foreground
        return np.zeros(smooth.shape, dtype=np.int32)
    foreground = smooth > filters.threshold_otsu(smooth) + offset
    distance = ndi.distance_transform_edt(foreground)
    peaks = peak_local_max(distance, min_distance=min_distance, labels=measure.label(foreground), exclude_border=False)
    markers = np.zeros(foreground.shape, dtype=np.int32)
    if len(peaks):
        markers[tuple(peaks.T)] = np.arange(1, len(peaks) + 1, dtype=np.int32)
    labels = segmentation.watershed(-distance, markers, mask=foreground).astype(np.int32)
    counts = np.bincount(labels.ravel())
    drop = counts < MIN_AREA_PX
    drop[0] = False
    labels[drop[labels]] = 0
    present = np.unique(labels[labels > 0])
    remap = np.zeros(int(labels.max()) + 1, dtype=np.int32)
    remap[present] = np.arange(1, len(present) + 1, dtype=np.int32)
    return remap[labels]


def foreground_iou(pred: np.ndarray, truth: np.ndarray) -> float:
    union = int(np.count_nonzero(pred | truth))
    return 1.0 if union == 0 else int(np.count_nonzero(pred & truth)) / union


def choose_parameters(
    images: Sequence[np.ndarray], truths: Sequence[np.ndarray], *, grid: Sequence[tuple[float, int, float]] = GRID
) -> tuple[dict[str, float], list[float]]:
    """The grid point of the highest mean foreground IoU over `images` (first on a tie) and every mean IoU in grid order."""
    if len(images) != len(truths) or len(images) == 0:
        raise ValueError("images and truths must be non-empty sequences of one length")
    scores: list[float] = []
    for sigma_g, min_distance, offset in grid:
        ious = [
            foreground_iou(watershed_instances(img, sigma_g=sigma_g, min_distance=min_distance, offset=offset) > 0, t > 0)
            for img, t in zip(images, truths, strict=True)
        ]
        scores.append(float(np.mean(ious)))
    sigma_g, min_distance, offset = grid[int(np.argmax(scores))]
    return {"sigma_g_px": sigma_g, "min_distance_px": min_distance, "offset": offset}, scores
