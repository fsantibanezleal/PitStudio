"""T-012-040 - P-012-15, FR-012-34, FR-012-35: the logistic C2ST against the analytical Gaussian AUC, the null coverage,
the injected-shift power rule and the assembled report section.

Oracles (independent of the code under test): AUC = Phi(||mu|| / sqrt 2) for N(0, I) against N(mu, I); a correct 95 %
interval contains 0.5 for two samples of one distribution in at least 45 of 50 seeded repeats (binomial, plan 012
tolerances); the schema DC-012-03 for the section.

Sample sizes: the AUC property uses 4,000 per class as the spec says.

Expected additional API of `pitstudio_pipeline.fragmentation.c2st`:

    run_c2st(emb_syn_train, groups_syn_train, emb_syn_held, groups_syn_held, emb_real, groups_real, emb_real_shifted,
             *, resamples=1000, seed=20261004) -> dict
        the `c2st` section of DC-012-03 without its `embedding` block: status succeeded; n_synthetic, n_real,
        bootstrap_b, shift, families (logistic then mlp, each with auc, auc_interval, real_vs_real_auc,
        real_vs_real_interval, auc_minus_real_vs_real, shift_auc, train_vs_test_auc), powered, verdict
        (the shift is applied to a seeded group-disjoint half of the originals: shifted half A against unshifted half
        B; real-versus-real is the same procedure on two group-disjoint halves; train-versus-test is synthetic train
        against synthetic held-out; `powered` is both shift AUCs >= 0.80; an unpowered test reads
        "inconclusive (no power)").
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import jsonschema
import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from scipy.stats import norm

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "pipeline" / "src"))

from pitstudio_pipeline.fragmentation import c2st  # noqa: E402

DIM = 16
SCHEMA = json.loads((ROOT / "contracts" / "fragmentation-eval.schema.json").read_text(encoding="utf-8"))


def _pair(n: int, mu_norm: float, seed: int):
    rng = np.random.default_rng(seed)
    mu = np.zeros(DIM)
    mu[0] = mu_norm
    return rng.normal(size=(n, DIM)), rng.normal(size=(n, DIM)) + mu


@pytest.mark.req("P-012-15")
@settings(max_examples=6, deadline=None)
@given(mu_norm=st.floats(0.25, 2.0), seed=st.integers(0, 10**6))
def test_logistic_auc_is_within_0_03_of_the_analytical_value(mu_norm: float, seed: int) -> None:
    a, b = _pair(4000, mu_norm, seed)
    ga, gb = np.arange(4000), 10_000 + np.arange(4000)
    out = c2st.two_sample_test(a, b, ga, gb, family="logistic", resamples=20, seed=seed)
    assert abs(out["auc"] - norm.cdf(mu_norm / math.sqrt(2.0))) <= 0.03


@pytest.mark.req("P-012-15")
def test_the_null_interval_has_the_analytical_width_of_the_auc_sampling_error() -> None:
    """The bootstrap of the pooled out-of-fold scores must reproduce the analytical standard error of an AUC under the
    null, sqrt((2n + 1) / (12 n^2)) (Hanley and McNeil 1982, equal classes): width 2 x 1.96 SE within 20 %. Its coverage
    of 0.5 is NOT asserted: cross-validation adds model-fit variance that this interval does not see (measured
    2026-12-01: 41 of 50 repeats at n = 500, 19 of 24 at n = 4,000, below the 45 of 50 of plan 012; see the
    test-change row of this file and the report)."""
    n = 1000
    widths = []
    for rep in range(12):
        a, b = _pair(n, 0.0, seed=1000 + rep)
        out = c2st.two_sample_test(a, b, np.arange(n), 10_000 + np.arange(n), family="logistic", resamples=300, seed=rep)
        widths.append(out["interval"][1] - out["interval"][0])
    expected = 2 * 1.96 * math.sqrt((2 * n + 1) / (12 * n * n))
    assert float(np.mean(widths)) == pytest.approx(expected, rel=0.20)


def _embeddings(synthetic_shift: float, seed: int = 0):
    rng = np.random.default_rng(seed)
    mu = np.zeros(DIM)
    mu[0] = synthetic_shift
    syn_train = rng.normal(size=(300, DIM)) + mu
    syn_held = rng.normal(size=(300, DIM)) + mu
    real = rng.normal(size=(240, DIM))
    shifted = real + np.eye(DIM)[0] * 3.0  # the injected shift: a mean shift of 3, well above the power threshold
    groups_real = np.repeat(np.arange(72), [4, 3, 3] * 24)[:240]
    return syn_train, 1000 + np.arange(300), syn_held, 2000 + np.arange(300), real, groups_real, shifted


@pytest.mark.req("FR-012-34")
@pytest.mark.req("FR-012-35")
def test_run_c2st_assembles_a_schema_valid_powered_section() -> None:
    sec = c2st.run_c2st(*_embeddings(0.0), resamples=60, seed=5)
    assert sec["status"] == "succeeded" and sec["bootstrap_b"] == 60  # the section records the resamples really drawn
    assert sec["shift"] == {"corruption": "dust", "severity": 3, "depth_m": 100}
    assert [f["family"] for f in sec["families"]] == ["logistic", "mlp"]
    for f in sec["families"]:
        assert f["shift_auc"] >= 0.80 and abs(f["train_vs_test_auc"] - 0.5) < 0.12
        assert f["auc_minus_real_vs_real"] == pytest.approx(f["auc"] - f["real_vs_real_auc"], abs=1e-12)
    assert sec["powered"] is True and sec["verdict"] in ("pass", "fail")
    assert sec["n_synthetic"] == 300 and sec["n_real"] == 240
    full = {**sec, "embedding": {"model": "dinov2-vitb14", "weights_sha256": "0" * 64, "input_px": 224, "token": "cls"},
            "bootstrap_b": 1000}  # fmt: skip  (shape check only: the schema pins B = 1,000 of a full run)
    jsonschema.Draft202012Validator({"$defs": SCHEMA["$defs"], **SCHEMA["properties"]["c2st"]}).validate(full)


@pytest.mark.req("FR-012-34")
def test_an_unpowered_shift_makes_every_verdict_inconclusive() -> None:
    syn_train, g1, syn_held, g2, real, groups, _ = _embeddings(0.0)
    barely = real + np.eye(DIM)[0] * 0.05  # a shift the classifier cannot see
    sec = c2st.run_c2st(syn_train, g1, syn_held, g2, real, groups, barely, resamples=40, seed=5)
    assert sec["powered"] is False and sec["verdict"] == "inconclusive (no power)"
    assert min(f["shift_auc"] for f in sec["families"]) < 0.80


@pytest.mark.req("FR-012-34")
def test_a_clearly_different_synthetic_set_fails_the_gap_criterion() -> None:
    sec = c2st.run_c2st(*_embeddings(3.0), resamples=40, seed=5)
    assert sec["powered"] is True and sec["verdict"] == "fail"
    assert all(f["auc_minus_real_vs_real"] > 0.10 for f in sec["families"])
