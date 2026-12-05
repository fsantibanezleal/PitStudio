"""GNS v4 (FR-011-08, FR-011-10, SC-011-04): one rest test for the generator, the verification and the evaluation, and
an export parity criterion that scales with the output.

Rest (FR-011-10, FR-011-05: one function for the reference and the surrogate side): a rollout is at rest when the
largest displacement speed between its stored frames over the last three frame intervals is under 1.05 x 0.01 sqrt(g d).
The generator, `planar verify` and `evaluate.at_rest` read the same function, `pitstudio.granular.rest`. Oracles by
hand, with d = 0.01 m, g = 9.81 m/s^2: the threshold is 0.01 sqrt(0.0981) = 0.0031321 m/s, with the slack 0.0032887 m/s;
at dt = 0.01 s that is a displacement of 3.1321e-5 m and 3.2887e-5 m per frame.

Parity (SC-011-04): the float32 engines are about 1e-4 from the exact result at an output of 246 m/s^2 (one unit in the
last place there is 1.5e-5), so the pass criterion is the per-output rtol 1e-3 + atol 1e-5, never an absolute cap.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

import numpy as np
import pytest
from pitstudio_pipeline.surrogates.gns import evaluate, export, parity
from test_t_011_016_gns_parity import ENVELOPE, NORM, make_model
from test_t_011_016_gns_parity import D as PD

from pitstudio.granular import rest

D, DT = 0.01, 0.01


def frames_with_tail(*last_steps: float, n_before: int = 6) -> np.ndarray:
    """Frames [T, 1, 2] of one grain: at rest, then moving by `last_steps` metres per frame in the final intervals."""
    x = [0.5] * (n_before + 1)
    for step in last_steps:
        x.append(x[-1] + step)
    return np.array([[[v, 0.2]] for v in x], dtype=np.float64)


@pytest.mark.req("FR-011-10")
def test_011_the_rest_threshold_is_the_hand_value_and_the_slack_is_five_percent() -> None:
    assert rest.rest_threshold(D) == pytest.approx(0.0031320920, rel=1e-6)
    assert rest.REST_SLACK == 1.05
    assert rest.REST_FRAMES == 3


@pytest.mark.req("FR-011-10")
def test_011_a_rest_speed_just_over_the_threshold_but_inside_the_slack_is_at_rest() -> None:
    # 3.146e-5 m per frame = 0.003146 m/s: the reading of g091 seed 91000 that failed the single-interval rule
    frames = frames_with_tail(3.146e-5)
    assert rest.rest_speed(frames, DT) == pytest.approx(0.003146, rel=1e-6)
    assert rest.is_at_rest(frames, d=D, dt=DT) is True
    assert rest.is_at_rest(frames_with_tail(3.35e-5), d=D, dt=DT) is False  # 0.00335 > 0.0032887


@pytest.mark.req("FR-011-10")
def test_011_the_rest_test_reads_the_last_three_intervals_and_no_more() -> None:
    fast = 5e-5  # 0.005 m/s, above the slack limit
    assert rest.is_at_rest(frames_with_tail(fast, 0.0, 0.0), d=D, dt=DT) is False  # third interval from the end
    assert rest.is_at_rest(frames_with_tail(0.0, fast, 0.0), d=D, dt=DT) is False
    assert rest.is_at_rest(frames_with_tail(0.0, 0.0, fast), d=D, dt=DT) is False
    assert (
        rest.is_at_rest(frames_with_tail(fast, 0.0, 0.0, 0.0), d=D, dt=DT) is True
    )  # the fourth is outside the window


@pytest.mark.req("FR-011-10")
def test_011_fewer_than_two_frames_are_not_at_rest() -> None:
    assert rest.rest_speed(frames_with_tail(n_before=0)[:1], DT) == float("inf")
    assert rest.is_at_rest(frames_with_tail(n_before=0)[:1], d=D, dt=DT) is False


@pytest.mark.req("FR-011-05")
def test_011_the_evaluation_reads_the_shared_rest_function_and_not_a_copy() -> None:
    frames = frames_with_tail(3.146e-5)
    assert evaluate.at_rest(frames, d=D, dt=DT) is True  # the old single-interval rule said False (0.003146 > 0.003132)
    assert evaluate.at_rest(frames_with_tail(1e-4), d=D, dt=DT) is False
    assert evaluate.at_rest is rest.is_at_rest


@pytest.mark.req("SC-011-04")
def test_011_the_parity_criterion_scales_with_the_output() -> None:
    tol = {"rtol": 1e-3, "atol": 1e-5, "max_abs": 1e-4}
    want = np.array([246.0, 10.0, -3.0])
    got = want + np.array([1.4e-4, 2.0e-5, 5e-6])  # 1.4e-4 at 246 is 9 float32 ulp: inside rtol 1e-3
    assert parity.within_tolerance(got, want, tol) is True
    assert (
        parity.within_tolerance(np.array([0.01 + 1.4e-4]), np.array([0.01]), tol) is False
    )  # same error at a small output
    assert parity.within_tolerance(np.array([np.nan]), np.array([1.0]), tol) is False
    assert parity.within_tolerance(np.array([np.inf]), np.array([1.0]), tol) is False


@pytest.mark.req("SC-011-04")
def test_011_the_parity_report_applies_no_absolute_cap(monkeypatch) -> None:

    real = parity.model_threshold

    def tight(name: str):
        return {**real(name), "max_abs": 1e-12} if name == "onnx_cpu_fp32" else real(name)

    monkeypatch.setattr(parity, "model_threshold", tight)
    model = make_model()

    with tempfile.TemporaryDirectory() as tmp:
        res = export.export_gns(
            model,
            Path(tmp) / "models",
            model_id="gns-par",
            particle_diameter_m=PD,
            envelope=ENVELOPE,
            normalisation=NORM,
        )
        report = parity.check_parity(model, res.paths["fp32"], n_golden=200, seed=0)
    assert report.tolerances["max_abs"] == 1e-12  # still reported
    assert report.max_abs > 1e-12
    assert report.passed is True  # the element-wise rtol/atol rule decides
