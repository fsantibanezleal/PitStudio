"""T-012-032 - FR-012-31, FR-012-32, P-012-18: x50 errors and the two paired comparisons.

Oracles (independent of the code under test): hand calculation of the relative error (x50 hat 11 px, x50 10 px gives
0.10), of the mean of three view errors, of the penalty 1.0 of a `no-fit` image; analytical properties of the paired
cluster bootstrap (identical per-cluster differences give the interval [d, d]; antisymmetry; order invariance; the
identity); the verdict mapping of FR-000-05 written out here (lower > 0 better, upper < 0 worse, else no significant
difference).

Expected public API (module `pitstudio_pipeline.fragmentation.compare`):

    x50_error(fit, x50_ref) -> float                relative error |x50_hat - x50_ref| / x50_ref; 1.0 for a `no-fit`;
                                                    ValueError naming x50_ref for a non-finite or non-positive reference
    mean_relative_error(errors) -> float            the mean over views (MRE)
    verdict(lower, upper) -> str                    "better" | "worse" | "no significant difference"
    paired_cluster_bootstrap(d, clusters, *, resamples=10000, seed) -> {"mean_difference", "interval", "verdict",
                                                    "resamples", "units", "clusters"}
        d = e_watershed - e_unet per unit; clusters = one id per unit; the percentile 95 % interval of the mean of d
        over clusters resampled with replacement; ValueError for non-finite d, unequal lengths, fewer than 2 clusters,
        resamples < 1.
    compare_real(e_unet, e_watershed, groups, *, seed) -> dict      units = originals, clusters = source groups
    compare_synthetic(e_unet, e_watershed, piles, *, seed) -> dict
        per-view errors with the pile id of each view: the pairing unit is the pile (mean over its views) and every
        pile is its own cluster.
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "pipeline" / "src"))

from pitstudio_pipeline.fragmentation import compare, psd  # noqa: E402

OK = psd.SwebrecFit("ok", 11.0, 2.0, 40.0, 0.01)
NO_FIT = psd.SwebrecFit("no-fit", None, None, None, None)


# ---------------------------------------------------------------- FR-012-31


@pytest.mark.req("FR-012-31")
def test_relative_error_by_hand_and_the_no_fit_penalty() -> None:
    assert compare.x50_error(OK, 10.0) == pytest.approx(0.10, rel=1e-12)
    assert compare.x50_error(psd.SwebrecFit("ok", 9.0, 2.0, 40.0, 0.0), 10.0) == pytest.approx(0.10, rel=1e-12)
    assert compare.x50_error(NO_FIT, 10.0) == 1.0  # a method does not gain by failing
    assert compare.mean_relative_error([0.1, 0.2, 0.3]) == pytest.approx(0.2, rel=1e-12)


@pytest.mark.req("FR-012-31")
@pytest.mark.parametrize("ref", [0.0, -1.0, float("nan"), float("inf")])
def test_a_bad_reference_x50_is_rejected(ref: float) -> None:
    with pytest.raises(ValueError, match="x50_ref"):
        compare.x50_error(OK, ref)


@pytest.mark.req("FR-012-31")
def test_mre_rejects_empty_and_non_finite_errors() -> None:
    with pytest.raises(ValueError, match="errors"):
        compare.mean_relative_error([])
    with pytest.raises(ValueError, match="errors"):
        compare.mean_relative_error([0.1, float("nan")])


# ---------------------------------------------------------------- FR-012-32 verdicts and the bootstrap


@pytest.mark.req("FR-012-32")
@pytest.mark.parametrize(
    ("lower", "upper", "expected"),
    [(0.001, 0.05, "better"), (-0.05, -0.001, "worse"), (-0.01, 0.05, "no significant difference"), (0.0, 0.05, "no significant difference"),
     (-0.05, 0.0, "no significant difference"), (0.0, 0.0, "no significant difference")],
)
def test_verdict_mapping(lower: float, upper: float, expected: str) -> None:
    assert compare.verdict(lower, upper) == expected


@pytest.mark.req("FR-012-32")
def test_identical_differences_give_a_degenerate_interval() -> None:
    d = np.full(20, 0.03)
    out = compare.paired_cluster_bootstrap(d, np.repeat(np.arange(5), 4), resamples=500, seed=1)
    assert out["interval"] == [pytest.approx(0.03, abs=1e-12), pytest.approx(0.03, abs=1e-12)]
    assert out["mean_difference"] == pytest.approx(0.03) and out["verdict"] == "better"
    assert out["units"] == 20 and out["clusters"] == 5 and out["resamples"] == 500


@pytest.mark.req("FR-012-32")
def test_identical_errors_give_zero_interval_and_no_significant_difference() -> None:
    out = compare.paired_cluster_bootstrap(np.zeros(30), np.repeat(np.arange(10), 3), resamples=300, seed=2)
    assert out["interval"] == [0.0, 0.0] and out["verdict"] == "no significant difference"


@pytest.mark.req("FR-012-32")
def test_the_default_is_10000_resamples_and_a_seed_makes_it_reproducible() -> None:
    d = np.random.default_rng(0).normal(0.02, 0.05, 60)
    c = np.repeat(np.arange(12), 5)
    a = compare.paired_cluster_bootstrap(d, c, seed=5)
    b = compare.paired_cluster_bootstrap(d, c, seed=5)
    other = compare.paired_cluster_bootstrap(d, c, seed=6)
    assert a["resamples"] == 10000 and a == b and a["interval"] != other["interval"]
    assert a["interval"][0] < a["mean_difference"] < a["interval"][1]


@pytest.mark.req("FR-012-32")
def test_the_interval_is_the_percentile_interval_of_a_hand_checkable_resample() -> None:
    # two clusters with differences 0 and 1: a resample of two clusters has mean 0, 0.5 or 1 (probabilities 1/4, 1/2, 1/4)
    d, c = np.array([0.0, 0.0, 1.0, 1.0]), np.array([0, 0, 1, 1])
    out = compare.paired_cluster_bootstrap(d, c, resamples=20000, seed=3)
    assert out["interval"][0] == pytest.approx(0.0, abs=1e-12) and out["interval"][1] == pytest.approx(1.0, abs=1e-12)
    assert out["mean_difference"] == 0.5 and out["verdict"] == "no significant difference"


@pytest.mark.req("FR-012-32")
@pytest.mark.parametrize(
    ("d", "c", "kwargs", "name"),
    [
        ([0.1, float("nan"), 0.2], [0, 1, 2], {}, "d"),
        ([0.1, 0.2], [0, 1, 2], {}, "clusters"),
        ([0.1, 0.2, 0.3], [0, 0, 0], {}, "clusters"),
        ([0.1, 0.2, 0.3], [0, 1, 2], {"resamples": 0}, "resamples"),
        ([], [], {}, "d"),
    ],
)
def test_bootstrap_rejects_bad_input(d, c, kwargs, name) -> None:
    with pytest.raises(ValueError, match=name):
        compare.paired_cluster_bootstrap(d, c, seed=1, **kwargs)


@pytest.mark.req("FR-012-32")
def test_compare_real_uses_originals_as_units_and_groups_as_clusters() -> None:
    rng = np.random.default_rng(4)
    groups = np.repeat(np.arange(72), [4, 3, 3] * 24)[:240]
    e_u, e_w = rng.uniform(0.05, 0.2, 240), rng.uniform(0.1, 0.3, 240)
    out = compare.compare_real(e_u, e_w, groups, seed=7)
    ref = compare.paired_cluster_bootstrap(e_w - e_u, groups, seed=7)
    assert out["interval"] == ref["interval"] and out["pairing_unit"] == "original"
    assert out["units"] == 240 and out["clusters"] == 72 and out["bootstrap_b"] == 10000


@pytest.mark.req("FR-012-32")
def test_compare_synthetic_pairs_by_pile_with_the_mean_over_its_views() -> None:
    piles = np.repeat(np.arange(50, 100), 4)  # 50 piles, 4 views each
    rng = np.random.default_rng(5)
    e_u, e_w = rng.uniform(0.05, 0.2, 200), rng.uniform(0.1, 0.3, 200)
    out = compare.compare_synthetic(e_u, e_w, piles, seed=8)
    per_pile = (e_w - e_u).reshape(50, 4).mean(axis=1)
    assert out["units"] == 50 and out["pairing_unit"] == "pile" and out["mean_difference"] == pytest.approx(per_pile.mean(), rel=1e-12)
    assert out["interval"] == compare.paired_cluster_bootstrap(per_pile, np.arange(50), seed=8)["interval"]


# ---------------------------------------------------------------- P-012-18 metamorphic relations


@pytest.mark.req("P-012-18")
@settings(max_examples=40, deadline=None)
@given(
    seed=st.integers(0, 10**6),
    n_clusters=st.integers(10, 72),
    per=st.integers(2, 3),
    shift=st.floats(-0.1, 0.1),
)
def test_antisymmetry_order_invariance_and_identity(seed, n_clusters, per, shift) -> None:
    rng = np.random.default_rng(seed)
    n = n_clusters * per
    c = np.repeat(np.arange(n_clusters), per)
    e_u, e_w = rng.uniform(0.05, 0.3, n), rng.uniform(0.05, 0.3, n) + shift
    fwd = compare.paired_cluster_bootstrap(e_w - e_u, c, resamples=400, seed=9)
    rev = compare.paired_cluster_bootstrap(e_u - e_w, c, resamples=400, seed=9)  # the methods swapped
    assert rev["interval"][0] == pytest.approx(-fwd["interval"][1], abs=1e-12)
    assert rev["interval"][1] == pytest.approx(-fwd["interval"][0], abs=1e-12)
    swap = {"better": "worse", "worse": "better", "no significant difference": "no significant difference"}
    assert rev["verdict"] == swap[fwd["verdict"]]
    perm = rng.permutation(n)  # relist the units (and so the clusters) in any order
    shuffled = compare.paired_cluster_bootstrap((e_w - e_u)[perm], c[perm], resamples=400, seed=9)
    assert shuffled["interval"] == pytest.approx(fwd["interval"], abs=1e-12)
    ident = compare.paired_cluster_bootstrap(e_u - e_u, c, resamples=100, seed=9)
    assert ident["interval"] == [0.0, 0.0] and ident["verdict"] == "no significant difference"
