"""x50 errors and the paired comparisons of D1 (spec 012, FR-012-31, FR-012-32, FR-000-05).

The relative x50 error of an image is |x50_hat - x50_ref| / x50_ref; an image whose Swebrec fit failed (`no-fit`) counts
with error 1.0, so a method cannot gain by failing on hard images. The claim "U-Net beats watershed + Swebrec" is a
paired percentile bootstrap over clusters of d = e_watershed - e_unet: the 95 % interval of the mean of d over clusters
resampled with replacement, "better" only when the interval lies above 0 (FR-000-05).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

import numpy as np

from pitstudio_pipeline.fragmentation.psd import SwebrecFit

NO_FIT_ERROR = 1.0
RESAMPLES = 10000
LEVEL = 0.95


def x50_error(fit: SwebrecFit, x50_ref: float) -> float:
    """Relative error of the fitted x50 against the reference (1.0 for a `no-fit`); ValueError for a bad reference."""
    if isinstance(x50_ref, bool) or not isinstance(x50_ref, int | float | np.floating | np.integer):
        raise ValueError(f"x50_ref must be a number, got {x50_ref!r}")
    if not math.isfinite(x50_ref) or x50_ref <= 0:
        raise ValueError(f"x50_ref must be finite and positive, got {x50_ref!r}")
    if fit.status != "ok" or fit.x50 is None:
        return NO_FIT_ERROR
    return abs(fit.x50 - x50_ref) / x50_ref


def mean_relative_error(errors: Sequence[float]) -> float:
    e = np.asarray(errors, dtype=np.float64)
    if e.ndim != 1 or e.size == 0 or not np.all(np.isfinite(e)):
        raise ValueError("errors must be a non-empty 1-D array of finite values")
    return float(e.mean())


def verdict(lower: float, upper: float) -> str:
    """FR-000-05 for d = e_watershed - e_unet: better only when the interval excludes 0 on the positive side."""
    if lower > 0.0:
        return "better"
    if upper < 0.0:
        return "worse"
    return "no significant difference"


def paired_cluster_bootstrap(
    d: Sequence[float], clusters: Sequence[int], *, resamples: int = RESAMPLES, level: float = LEVEL, seed: int
) -> dict[str, Any]:
    """Percentile interval of the mean of `d` over clusters resampled with replacement (one id per unit)."""
    values = np.asarray(d, dtype=np.float64)
    ids = np.asarray(clusters)
    if values.ndim != 1 or values.size == 0 or not np.all(np.isfinite(values)):
        raise ValueError("d must be a non-empty 1-D array of finite values")
    if ids.shape != values.shape:
        raise ValueError(f"clusters must give one id per unit of d, got {ids.shape} for {values.shape}")
    if isinstance(resamples, bool) or not isinstance(resamples, int | np.integer) or resamples < 1:
        raise ValueError(f"resamples must be an integer >= 1, got {resamples!r}")
    unique, inverse = np.unique(ids, return_inverse=True)
    if unique.size < 2:
        raise ValueError("clusters: at least 2 distinct clusters are needed to resample")
    sums = np.bincount(inverse, weights=values, minlength=unique.size)
    counts = np.bincount(inverse, minlength=unique.size).astype(np.float64)
    rng = np.random.default_rng(int(seed))
    draw = rng.integers(0, unique.size, size=(int(resamples), unique.size))
    means = sums[draw].sum(axis=1) / counts[draw].sum(axis=1)
    lo, hi = np.percentile(means, [100.0 * (1.0 - level) / 2.0, 100.0 * (1.0 + level) / 2.0])
    return {
        "mean_difference": float(values.mean()),
        "interval": [float(lo), float(hi)],
        "verdict": verdict(float(lo), float(hi)),
        "resamples": int(resamples),
        "units": int(values.size),
        "clusters": int(unique.size),
    }


def compare_real(
    e_unet: Sequence[float], e_watershed: Sequence[float], groups: Sequence[int], *, seed: int, resamples: int = RESAMPLES
) -> dict[str, Any]:
    """The real claim: pairing unit = original, 95 % interval of a cluster bootstrap over the source groups."""
    d = np.asarray(e_watershed, dtype=np.float64) - np.asarray(e_unet, dtype=np.float64)
    out = paired_cluster_bootstrap(d, groups, resamples=resamples, seed=seed)
    return {**out, "pairing_unit": "original", "bootstrap_b": out["resamples"]}


def compare_synthetic(
    e_unet: Sequence[float], e_watershed: Sequence[float], piles: Sequence[int], *, seed: int, resamples: int = RESAMPLES
) -> dict[str, Any]:
    """The synthetic claim: pairing unit = pile (the mean over its views), a paired bootstrap over piles."""
    d = np.asarray(e_watershed, dtype=np.float64) - np.asarray(e_unet, dtype=np.float64)
    ids = np.asarray(piles)
    if ids.shape != d.shape:
        raise ValueError(f"piles must give one pile id per view, got {ids.shape} for {d.shape}")
    unique, inverse = np.unique(ids, return_inverse=True)
    per_pile = np.bincount(inverse, weights=d, minlength=unique.size) / np.bincount(inverse, minlength=unique.size)
    out = paired_cluster_bootstrap(per_pile, np.arange(unique.size), resamples=resamples, seed=seed)
    return {**out, "pairing_unit": "pile", "bootstrap_b": out["resamples"]}
