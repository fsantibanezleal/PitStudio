"""D9: the C2ST interval that repeats the cross-validation inside every bootstrap resample covers the null AUC.

Oracle (independent of the code under test): for two samples of one distribution the analytical AUC is 0.5; a correct 95 %
interval contains it in at least 45 of 50 seeded repeats (plan 012 tolerances: the chance that a correct interval misses 6
times or more in 50 is about 1 %). The same fixtures with the interval of the pooled out-of-fold scores (the first method of
FR-012-33) are measured for contrast: 41 of 50 at n = 500 and 19 of 24 at n = 4,000 per class on 2026-12-01 (test-change
row of T-012-040), which is why the report uses the refit interval.

Sizes: 150 per class, 16 dimensions, 40 resamples per interval, so that 50 repeats stay a few minutes.
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "pipeline" / "src"))

from pitstudio_pipeline.fragmentation import c2st  # noqa: E402

DIM, N = 16, 150


def _null(rep: int):
    rng = np.random.default_rng(5000 + rep)
    return rng.normal(size=(N, DIM)), rng.normal(size=(N, DIM))


@pytest.mark.req("P-012-15")
def test_the_refit_interval_covers_one_half_in_at_least_45_of_50_null_repeats() -> None:
    covered = 0
    for rep in range(50):
        a, b = _null(rep)
        out = c2st.two_sample_test(a, b, np.arange(N), 10_000 + np.arange(N), family="logistic", resamples=40, seed=rep, interval="refit")
        covered += out["interval"][0] <= 0.5 <= out["interval"][1]
    assert covered >= 45, covered


@pytest.mark.req("P-012-15")
def test_the_refit_interval_is_wider_than_the_interval_of_fixed_out_of_fold_scores() -> None:
    wide, narrow = [], []
    for rep in range(10):
        a, b = _null(100 + rep)
        args = (a, b, np.arange(N), 10_000 + np.arange(N))
        r = c2st.two_sample_test(*args, family="logistic", resamples=40, seed=rep, interval="refit")["interval"]
        o = c2st.two_sample_test(*args, family="logistic", resamples=40, seed=rep, interval="oof")["interval"]
        wide.append(r[1] - r[0])
        narrow.append(o[1] - o[0])
    assert np.mean(wide) > 1.15 * np.mean(narrow)


@pytest.mark.req("FR-012-33")
def test_a_shifted_pair_still_has_its_interval_around_the_auc_and_the_method_is_checked() -> None:
    rng = np.random.default_rng(1)
    a, b = rng.normal(size=(N, DIM)), rng.normal(size=(N, DIM)) + np.eye(DIM)[0] * 1.5
    out = c2st.two_sample_test(a, b, np.arange(N), 10_000 + np.arange(N), family="logistic", resamples=30, seed=2, interval="refit")
    assert out["interval"][0] <= out["auc"] <= out["interval"][1] and out["auc"] > 0.7
    with pytest.raises(ValueError, match="interval"):
        c2st.two_sample_test(a, b, np.arange(N), 10_000 + np.arange(N), family="logistic", resamples=5, seed=2, interval="wald")
