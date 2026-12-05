"""T-012-030 - FR-012-24, FR-012-25, FR-012-26, FR-012-27, P-012-13: image PSD, Swebrec fit, `no-fit`, hostile fit inputs.

Oracles (independent of the code under test): hand calculation of the equivalent-circle sizes and the area-weighted
passing points of areas 4 pi, 16 pi, 36 pi px^2 (sizes 4, 8, 12 px; passing 1/14, 5/14, 1); the pinhole relation
d z / f; the Swebrec closed form 1 / (1 + (ln(x_max / x) / ln(x_max / x50))^b) written out in this file, with the M11
worked example (x50 0.25 m, x_max 1.5 m, b 2 gives P(0.10 m) = 0.304); hand-written hostile arguments.

New public API of `pitstudio_pipeline.fragmentation.psd` (the existing px functions are unchanged):

    metric_instances(instances, depth, focal_px) -> (sizes_m, areas_m2)
        per instance id > 0 of a label image with its depth map (m): d = 2 sqrt(A / pi) px, size = d z / f with z the
        median depth over the instance's pixels, metric area = A (z / f)^2; ValueError naming `instances`, `depth` or
        `focal_px` for a shape mismatch, a non-positive or non-finite depth over an instance, or focal_px <= 0.
    psd_from_sizes(sizes, weights) -> Psd           the weighted passing points of distinct sizes (equal sizes merged)
    fit_weighted(sizes, weights) -> (Psd | None, SwebrecFit)
        the metric-tile analogue of `fit_instances`: `no-fit` for fewer than 3 instances or a non-finite or non-positive
        size or weight.
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "pipeline" / "src"))

from pitstudio_pipeline.fragmentation import psd  # noqa: E402


def _swebrec(x, x50, x_max, b):
    x = np.asarray(x, dtype=np.float64)
    return 1.0 / (1.0 + (np.log(x_max / x) / math.log(x_max / x50)) ** b)


# ---------------------------------------------------------------- FR-012-24 image PSD


@pytest.mark.req("FR-012-24")
def test_equivalent_circle_sizes_and_passing_points_by_hand() -> None:
    p = psd.image_psd([4 * math.pi, 16 * math.pi, 36 * math.pi])
    assert p.sizes.tolist() == pytest.approx([4.0, 8.0, 12.0], rel=1e-14)
    assert p.passing.tolist() == pytest.approx([1 / 14, 5 / 14, 1.0], rel=1e-14)
    assert p.n_instances == 3 and p.total_area_px == pytest.approx(56 * math.pi)


@pytest.mark.req("FR-012-24")
def test_equal_sizes_merge_into_one_point() -> None:
    p = psd.image_psd([4 * math.pi, 4 * math.pi, 16 * math.pi])
    assert p.sizes.tolist() == pytest.approx([4.0, 8.0], rel=1e-14)
    assert p.passing.tolist() == pytest.approx([8 / 24, 1.0], rel=1e-14)


@pytest.mark.req("FR-012-24")
def test_metric_instances_use_the_median_depth_and_the_pinhole_relation() -> None:
    inst = np.zeros((20, 20), dtype=np.int32)
    inst[0:2, 0:2] = 1  # area 4 px
    inst[5:9, 5:9] = 2  # area 16 px
    depth = np.full((20, 20), 3.0, dtype=np.float32)
    depth[5:9, 5:9] = 2.0
    depth[5, 5] = 100.0  # one outlier pixel: the median ignores it
    sizes, areas = psd.metric_instances(inst, depth, 1000.0)
    d1, d2 = 2 * math.sqrt(4 / math.pi), 2 * math.sqrt(16 / math.pi)
    assert sizes.tolist() == pytest.approx([d1 * 3.0 / 1000.0, d2 * 2.0 / 1000.0], rel=1e-6)
    assert areas.tolist() == pytest.approx([4 * (3.0 / 1000.0) ** 2, 16 * (2.0 / 1000.0) ** 2], rel=1e-6)


@pytest.mark.req("FR-012-24")
@pytest.mark.req("P-012-13")
def test_pinhole_scaling_of_the_metric_size() -> None:
    rng = np.random.default_rng(3)
    inst = rng.integers(0, 6, size=(32, 32)).astype(np.int32)
    depth = rng.uniform(1.0, 5.0, size=(32, 32)).astype(np.float64)
    base, _ = psd.metric_instances(inst, depth, 1200.0)
    deeper, _ = psd.metric_instances(inst, depth * 3.0, 1200.0)
    longer, _ = psd.metric_instances(inst, depth, 1200.0 * 3.0)
    assert np.allclose(deeper, base * 3.0, rtol=1e-12) and np.allclose(longer, base / 3.0, rtol=1e-12)


@pytest.mark.req("FR-012-24")
@pytest.mark.parametrize(
    ("inst", "depth", "focal", "name"),
    [
        (np.ones((4, 4), np.int32), np.ones((3, 3)), 1000.0, "depth"),
        (np.ones((4, 4), np.int32), np.zeros((4, 4)), 1000.0, "depth"),
        (np.ones((4, 4), np.int32), np.full((4, 4), np.nan), 1000.0, "depth"),
        (np.ones((4, 4), np.int32), np.ones((4, 4)), 0.0, "focal_px"),
        (np.ones((4, 4), np.int32), np.ones((4, 4)), float("nan"), "focal_px"),
        (np.ones((4,), np.int32), np.ones((4,)), 1000.0, "instances"),
        (-np.ones((4, 4), np.int32), np.ones((4, 4)), 1000.0, "instances"),
    ],
)
def test_metric_instances_hostile_inputs(inst, depth, focal, name) -> None:
    with pytest.raises(ValueError, match=name):
        psd.metric_instances(inst, depth, focal)


@pytest.mark.req("FR-012-24")
def test_the_weighted_passing_points_match_the_pixel_function() -> None:
    areas = np.array([5.0, 11.0, 11.0, 40.0])
    p_px = psd.image_psd(areas)
    p_w = psd.psd_from_sizes(2 * np.sqrt(areas / math.pi), areas)
    assert np.array_equal(p_px.sizes, p_w.sizes) and np.allclose(p_px.passing, p_w.passing, rtol=1e-14)


# ---------------------------------------------------------------- FR-012-25 no-fit


@pytest.mark.req("FR-012-25")
@pytest.mark.parametrize("areas", [[10.0, 20.0], [10.0, 0.0, 30.0], [10.0, float("nan"), 30.0], [10.0, -1.0, 30.0], []])
def test_too_few_or_bad_instances_give_no_fit(areas) -> None:
    _, fit = psd.fit_instances(areas)
    assert fit.status == "no-fit" and fit.x50 is None and fit.b is None


@pytest.mark.req("FR-012-25")
def test_three_equal_sizes_leave_two_points_and_give_no_fit() -> None:
    _, fit = psd.fit_instances([9.0, 9.0, 9.0, 9.0])
    assert fit.status == "no-fit"


@pytest.mark.req("FR-012-25")
def test_a_non_convergent_fit_is_no_fit(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Failed:
        success, x, fun = False, np.array([1.0, 2.0]), np.zeros(2)

    monkeypatch.setattr(psd, "least_squares", lambda *a, **k: _Failed())
    _, fit = psd.fit_instances([4.0, 9.0, 16.0, 25.0])
    assert fit.status == "no-fit" and fit.x50 is None


@pytest.mark.req("FR-012-25")
@pytest.mark.parametrize("sizes_weights", [([1.0, 2.0], [1.0, 1.0]), ([1.0, 2.0, 3.0], [1.0, 0.0, 1.0]), ([1.0, -2.0, 3.0], [1.0, 1.0, 1.0])])
def test_weighted_fit_returns_no_fit_for_bad_input(sizes_weights) -> None:
    _, fit = psd.fit_weighted(*sizes_weights)
    assert fit.status == "no-fit" and fit.x50 is None


# ---------------------------------------------------------------- FR-012-26 the fit


@pytest.mark.req("FR-012-26")
def test_m11_worked_example_and_exact_recovery() -> None:
    assert float(_swebrec(0.10, 0.25, 1.5, 2.0)) == pytest.approx(0.304, abs=5e-4)  # the published M11 value
    from minephys import blasting

    assert float(blasting.swebrec_passing(0.10, 0.25, 1.5, 2.0)) == pytest.approx(float(_swebrec(0.10, 0.25, 1.5, 2.0)), rel=1e-12)
    x = np.geomspace(0.02, 1.5, 24)
    fit = psd.fit_swebrec(x, _swebrec(x, 0.25, 1.5, 2.0))
    assert fit.status == "ok" and fit.x_max == 1.5
    assert fit.x50 == pytest.approx(0.25, rel=1e-6) and fit.b == pytest.approx(2.0, rel=1e-6)
    assert fit.rmse is not None and fit.rmse < 1e-9


@pytest.mark.req("FR-012-26")
def test_the_fit_respects_the_parameter_bounds() -> None:
    x = np.geomspace(0.1, 10.0, 12)
    p = np.linspace(0.02, 1.0, 12)  # a nearly linear curve: the optimum can sit on a bound
    fit = psd.fit_swebrec(x, p)
    assert fit.status == "ok"
    assert 1e-6 * 10.0 <= fit.x50 <= (1 - 1e-6) * 10.0 and 0.05 <= fit.b <= 50.0


@pytest.mark.req("FR-012-26")
def test_fit_instances_recovers_the_curve_of_a_drawn_population() -> None:
    rng = np.random.default_rng(11)
    sizes = np.sort(0.5 * rng.weibull(1.7, 400) + 0.01)
    areas = math.pi * sizes**2 / 4.0
    _, fit = psd.fit_instances(areas)
    assert fit.status == "ok" and fit.x_max == pytest.approx(float(sizes.max()), rel=1e-12)
    assert 0 < fit.x50 < fit.x_max and fit.rmse < 0.05


# ---------------------------------------------------------------- FR-012-27 hostile fit inputs


HOSTILE = {
    "non-positive size": ([0.0, 1.0, 2.0], [0.1, 0.5, 1.0], "sizes"),
    "negative size": ([-1.0, 1.0, 2.0], [0.1, 0.5, 1.0], "sizes"),
    "nan size": ([float("nan"), 1.0, 2.0], [0.1, 0.5, 1.0], "sizes"),
    "inf size": ([1.0, 2.0, float("inf")], [0.1, 0.5, 1.0], "sizes"),
    "not increasing": ([1.0, 1.0, 2.0], [0.1, 0.5, 1.0], "sizes"),
    "decreasing sizes": ([3.0, 2.0, 1.0], [0.1, 0.5, 1.0], "sizes"),
    "passing above 1": ([1.0, 2.0, 3.0], [0.1, 0.5, 1.5], "passing"),
    "passing below 0": ([1.0, 2.0, 3.0], [-0.1, 0.5, 1.0], "passing"),
    "passing decreasing": ([1.0, 2.0, 3.0], [0.5, 0.2, 1.0], "passing"),
    "passing nan": ([1.0, 2.0, 3.0], [0.1, float("nan"), 1.0], "passing"),
    "two points": ([1.0, 2.0], [0.5, 1.0], "sizes"),
    "different lengths": ([1.0, 2.0, 3.0, 4.0], [0.1, 0.5, 1.0], "sizes"),
}


@pytest.mark.req("FR-012-27")
@pytest.mark.parametrize("case", sorted(HOSTILE))
def test_hostile_fit_inputs_raise_value_error_naming_the_argument(case: str) -> None:
    sizes, passing, name = HOSTILE[case]
    with pytest.raises(ValueError, match=name):
        psd.fit_swebrec(sizes, passing)
