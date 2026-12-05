"""T-012-040 - FR-012-33, FR-012-34, FR-012-35, FR-012-37, P-012-14: the classifier two-sample test on embeddings.

Oracles (independent of the code under test): Gaussian fixtures N(0, I) and N(mu, I) in 16 dimensions whose AUC is
analytical, Phi(||mu|| / sqrt 2); the ImageNet constants and a constant image for the preprocessing (hand calculation);
hand-written hostile inputs (99 samples, one class, a NaN embedding).

Expected public API (module `pitstudio_pipeline.fragmentation.c2st`):

    FAMILIES = ("logistic", "mlp")
    C2stError(Exception)  .code == "c2st-invalid"; str(err) contains the code and the reason
    preprocess_tiles(images) -> float32 tensor [N, 3, 224, 224]
        uint8 [N, H, W, 3] to float, bicubic 224 x 224 (antialiased), ImageNet mean and standard deviation.
    two_sample_test(x_a, x_b, groups_a, groups_b, *, family, resamples=1000, seed=20261004) -> dict
        out-of-fold scores from StratifiedGroupKFold(5) (L2 logistic regression on standardised features, or a
        one-hidden-layer MLP of 256 ReLU units), {"auc", "interval", "n_a", "n_b"}; the interval is the 95 % percentile
        interval of a cluster (group) bootstrap of the pooled out-of-fold AUC. Raises C2stError for fewer than 100
        samples in a class, a single class (an empty side), or a non-finite embedding.
    split_halves(groups, *, seed) -> (idx_a, idx_b)         two seeded group-disjoint halves of the samples
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

import numpy as np
import pytest
import torch
from scipy.stats import norm

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "pipeline" / "src"))

from pitstudio_pipeline.fragmentation import c2st  # noqa: E402

DIM = 16


def _gauss(n: int, mu_norm: float, seed: int) -> tuple[np.ndarray, np.ndarray]:
    rng = np.random.default_rng(seed)
    mu = np.zeros(DIM)
    mu[0] = mu_norm
    return rng.normal(size=(n, DIM)), rng.normal(size=(n, DIM)) + mu


def _groups(n: int, per: int, offset: int = 0) -> np.ndarray:
    return offset + np.arange(n) // per


# ---------------------------------------------------------------- FR-012-33 the AUC against the analytical value


@pytest.mark.req("FR-012-33")
@pytest.mark.parametrize("mu_norm", [0.25, 0.5, 1.0, 2.0])
def test_logistic_auc_matches_the_gaussian_analytical_value(mu_norm: float) -> None:
    a, b = _gauss(2000, mu_norm, seed=1)
    out = c2st.two_sample_test(a, b, _groups_for(a), _groups_for(b, 10_000), family="logistic", resamples=100, seed=3)
    assert out["auc"] == pytest.approx(norm.cdf(mu_norm / math.sqrt(2.0)), abs=0.03)
    assert out["interval"][0] <= out["auc"] <= out["interval"][1]
    assert out["n_a"] == out["n_b"] == 2000


def _groups_for(x: np.ndarray, offset: int = 0) -> np.ndarray:
    return _groups(len(x), 4, offset)


@pytest.mark.req("FR-012-33")
def test_mlp_family_separates_a_mean_shift_of_two() -> None:
    a, b = _gauss(600, 2.0, seed=2)
    out = c2st.two_sample_test(a, b, _groups_for(a), _groups_for(b, 10_000), family="mlp", resamples=50, seed=3)
    assert out["auc"] >= 0.80  # analytical 0.921; the injected-shift power check needs 0.80 (FR-012-34)


@pytest.mark.req("FR-012-33")
def test_two_samples_of_one_distribution_give_an_auc_near_one_half() -> None:
    a, b = _gauss(1500, 0.0, seed=4)
    out = c2st.two_sample_test(a, b, _groups_for(a), _groups_for(b, 10_000), family="logistic", resamples=200, seed=5)
    assert abs(out["auc"] - 0.5) < 0.04 and out["interval"][0] < 0.5 < out["interval"][1] + 0.05


@pytest.mark.req("FR-012-33")
def test_unknown_family_is_rejected() -> None:
    a, b = _gauss(200, 1.0, seed=6)
    with pytest.raises(ValueError, match="family"):
        c2st.two_sample_test(a, b, _groups_for(a), _groups_for(b, 10_000), family="svm", resamples=10, seed=1)


# ---------------------------------------------------------------- P-012-14 metamorphic relations of the logistic family


@pytest.mark.req("P-012-14")
def test_label_swap_scaling_and_sample_order_leave_the_logistic_auc_unchanged() -> None:
    a, b = _gauss(300, 1.0, seed=7)
    ga, gb = _groups_for(a), _groups_for(b, 10_000)
    base = c2st.two_sample_test(a, b, ga, gb, family="logistic", resamples=20, seed=1)["auc"]
    swapped = c2st.two_sample_test(b, a, gb, ga, family="logistic", resamples=20, seed=1)["auc"]
    scaled = c2st.two_sample_test(a * 7.5, b * 7.5, ga, gb, family="logistic", resamples=20, seed=1)["auc"]
    rng = np.random.default_rng(9)
    pa, pb = rng.permutation(len(a)), rng.permutation(len(b))
    permuted = c2st.two_sample_test(a[pa], b[pb], ga[pa], gb[pb], family="logistic", resamples=20, seed=1)["auc"]
    assert swapped == pytest.approx(base, abs=1e-6)
    assert scaled == pytest.approx(base, abs=1e-6)
    assert permuted == pytest.approx(base, abs=1e-6)


# ---------------------------------------------------------------- FR-012-33 groups and halves


@pytest.mark.req("FR-012-33")
def test_the_halves_are_group_disjoint_seeded_and_cover_everything() -> None:
    groups = np.repeat(np.arange(72), [4, 3, 3] * 24)[:240]
    a, b = c2st.split_halves(groups, seed=11)
    assert set(groups[a]).isdisjoint(set(groups[b]))
    assert sorted(np.concatenate([a, b]).tolist()) == list(range(240))
    assert abs(len(set(groups[a])) - len(set(groups[b]))) <= 1
    a2, b2 = c2st.split_halves(groups, seed=11)
    assert np.array_equal(a, a2) and np.array_equal(b, b2)
    a3, _ = c2st.split_halves(groups, seed=12)
    assert not np.array_equal(a, a3)


# ---------------------------------------------------------------- FR-012-37 hostile inputs


@pytest.mark.req("FR-012-37")
def test_fewer_than_100_samples_in_a_class_is_c2st_invalid() -> None:
    a, b = _gauss(200, 1.0, seed=8)
    with pytest.raises(c2st.C2stError, match="c2st-invalid") as err:
        c2st.two_sample_test(a[:99], b, _groups_for(a)[:99], _groups_for(b, 10_000), family="logistic", resamples=10, seed=1)
    assert err.value.code == "c2st-invalid" and "99" in str(err.value)
    c2st.two_sample_test(a[:100], b, _groups_for(a)[:100], _groups_for(b, 10_000), family="logistic", resamples=10, seed=1)


@pytest.mark.req("FR-012-37")
def test_a_single_class_is_c2st_invalid() -> None:
    a, _ = _gauss(200, 1.0, seed=9)
    with pytest.raises(c2st.C2stError, match="c2st-invalid"):
        c2st.two_sample_test(a, a[:0], _groups_for(a), np.zeros(0, dtype=int), family="logistic", resamples=10, seed=1)


@pytest.mark.req("FR-012-37")
@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -float("inf")])
def test_a_non_finite_embedding_is_c2st_invalid(bad: float) -> None:
    a, b = _gauss(200, 1.0, seed=10)
    b[17, 3] = bad
    with pytest.raises(c2st.C2stError, match="c2st-invalid"):
        c2st.two_sample_test(a, b, _groups_for(a), _groups_for(b, 10_000), family="logistic", resamples=10, seed=1)


@pytest.mark.req("FR-012-37")
def test_mismatched_groups_or_dimensions_are_rejected() -> None:
    a, b = _gauss(200, 1.0, seed=11)
    with pytest.raises(ValueError, match="groups"):
        c2st.two_sample_test(a, b, _groups_for(a)[:150], _groups_for(b, 10_000), family="logistic", resamples=10, seed=1)
    with pytest.raises(ValueError, match="x_b"):
        c2st.two_sample_test(a, b[:, :8], _groups_for(a), _groups_for(b, 10_000), family="logistic", resamples=10, seed=1)


# ---------------------------------------------------------------- FR-012-33 the embedding preprocessing


@pytest.mark.req("FR-012-33")
def test_preprocessing_is_bicubic_224_with_imagenet_normalisation() -> None:
    img = np.full((2, 512, 512, 3), 128, dtype=np.uint8)
    x = c2st.preprocess_tiles(img)
    assert x.dtype == torch.float32 and tuple(x.shape) == (2, 3, 224, 224)
    mean, std = (0.485, 0.456, 0.406), (0.229, 0.224, 0.225)
    for c in range(3):
        assert x[:, c].mean().item() == pytest.approx((128 / 255 - mean[c]) / std[c], abs=1e-4)
        assert x[:, c].std().item() < 1e-4  # a constant image stays constant under bicubic resampling
    with pytest.raises(ValueError, match="images"):
        c2st.preprocess_tiles(np.zeros((2, 512, 512, 3), dtype=np.float32))
    with pytest.raises(ValueError, match="images"):
        c2st.preprocess_tiles(np.zeros((512, 512, 3), dtype=np.uint8))
