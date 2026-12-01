"""T-012-030 - P-012-01 to P-012-05: metamorphic relations and exact recovery of the image PSD and the Swebrec fit.

Oracles: the invariants themselves (dihedral symmetry, unit change, permutation, replication) and the closed form of
the Swebrec passing function written out in this file for the recovery property. Example count:
`property_tests.ci_examples_per_test` of specs/000-foundation/thresholds.yaml (capped at 60).
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

import numpy as np
import pytest
import yaml
from hypothesis import given, settings
from hypothesis import strategies as st

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "pipeline" / "src"))

from pitstudio_pipeline.fragmentation import psd  # noqa: E402

EXAMPLES = min(
    60,
    yaml.safe_load((ROOT / "specs" / "000-foundation" / "thresholds.yaml").read_text(encoding="utf-8"))[
        "property_tests"
    ]["ci_examples_per_test"],
)


def _label_image(rng: np.random.Generator, n: int, size: int) -> np.ndarray:
    """A random label image with up to n instances: random rectangles painted in order, ids 1 ... n."""
    img = np.zeros((size, size), dtype=np.int32)
    for k in range(1, n + 1):
        h, w = rng.integers(2, max(3, size // 3), 2)
        y, x = rng.integers(0, size - h), rng.integers(0, size - w)
        img[y : y + h, x : x + w] = k
    return img


def _dihedral(img: np.ndarray, k: int, flip: bool) -> np.ndarray:
    return np.rot90(img[:, ::-1] if flip else img, k)


@pytest.mark.req("P-012-01")
@settings(max_examples=EXAMPLES, deadline=None)
@given(seed=st.integers(0, 10**6), n=st.integers(3, 60), size=st.integers(48, 160), k=st.integers(0, 3), flip=st.booleans())
def test_dihedral_maps_leave_psd_and_fit_unchanged(seed, n, size, k, flip) -> None:
    img = _label_image(np.random.default_rng(seed), n, size)
    a, fa = psd.fit_instances(psd.instance_areas(img))
    b, fb = psd.fit_instances(psd.instance_areas(_dihedral(img, k, flip)))
    assert np.array_equal(a.sizes, b.sizes) and np.array_equal(a.passing, b.passing)
    assert (fa.status, fa.x50, fa.b, fa.x_max) == (fb.status, fb.x50, fb.b, fb.x_max)


@pytest.mark.req("P-012-03")
@settings(max_examples=EXAMPLES, deadline=None)
@given(seed=st.integers(0, 10**6), n=st.integers(3, 60))
def test_relabelling_and_permuting_leave_the_fit_unchanged(seed, n) -> None:
    rng = np.random.default_rng(seed)
    img = _label_image(rng, n, 96)
    perm = np.concatenate([[0], rng.permutation(np.arange(1, n + 1))])
    a, fa = psd.fit_instances(psd.instance_areas(img))
    b, fb = psd.fit_instances(psd.instance_areas(perm[img]))
    assert np.array_equal(a.sizes, b.sizes) and np.array_equal(a.passing, b.passing)
    assert (fa.x50, fa.b, fa.x_max) == (fb.x50, fb.b, fb.x_max)
    areas = psd.instance_areas(img)
    c, fc = psd.fit_instances(rng.permutation(areas))
    assert np.array_equal(a.passing, c.passing) and (fa.x50, fa.b) == (fc.x50, fc.b)


@pytest.mark.req("P-012-04")
@settings(max_examples=EXAMPLES, deadline=None)
@given(seed=st.integers(0, 10**6), n=st.integers(3, 200))
def test_replicating_the_instance_set_leaves_points_and_fit_unchanged(seed, n) -> None:
    areas = np.random.default_rng(seed).uniform(4.0, 4000.0, n)
    a, fa = psd.fit_instances(areas)
    b, fb = psd.fit_instances(np.concatenate([areas, areas]))
    assert np.array_equal(a.sizes, b.sizes) and np.array_equal(a.passing, b.passing)
    assert (fa.status, fa.x50, fa.b, fa.x_max) == (fb.status, fb.x50, fb.b, fb.x_max)


@pytest.mark.req("P-012-02")
@settings(max_examples=EXAMPLES, deadline=None)
@given(seed=st.integers(0, 10**6), n=st.integers(3, 300), k=st.floats(1e-3, 1e3))
def test_a_unit_change_scales_x50_and_x_max_and_keeps_b(seed, n, k) -> None:
    areas = np.random.default_rng(seed).uniform(4.0, 4000.0, n)
    _, base = psd.fit_instances(areas)
    _, scaled = psd.fit_instances(areas * k**2)
    assert base.status == scaled.status
    if base.status == "ok":
        assert scaled.x_max == pytest.approx(base.x_max * k, rel=1e-6)
        assert scaled.x50 == pytest.approx(base.x50 * k, rel=1e-6)
        assert scaled.b == pytest.approx(base.b, rel=1e-6)


@pytest.mark.req("P-012-05")
@settings(max_examples=EXAMPLES, deadline=None)
@given(x50_ratio=st.floats(0.05, 0.9), b=st.floats(0.5, 10.0), x_max=st.floats(0.1, 50.0), n=st.integers(10, 40),
       lo=st.floats(0.01, 0.2))
def test_exact_passing_values_recover_x50_and_b(x50_ratio, b, x_max, n, lo) -> None:
    x50 = x50_ratio * x_max
    sizes = np.geomspace(lo * x50, x_max, n)
    p = 1.0 / (1.0 + (np.log(x_max / sizes) / math.log(x_max / x50)) ** b)
    p[-1] = 1.0
    fit = psd.fit_swebrec(sizes, p)
    assert fit.status == "ok"
    assert fit.x50 == pytest.approx(x50, rel=1e-6) and fit.b == pytest.approx(b, rel=1e-6)
