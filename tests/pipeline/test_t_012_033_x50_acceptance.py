"""T-012-033 - SC-012-01, SC-012-03: synthetic x50 and the comparison claims on the evaluation report (DC-012-03).

Oracles (independent of the code under test): the pre-registered thresholds of the spec (MRE <= 0.15 as a point
estimate; the claim "U-Net beats watershed + Swebrec" only when the paired interval excludes 0 in its favour), the
verdict mapping of FR-000-05 written out here, and the schema-valid example report.

Expected public API (module `pitstudio_pipeline.fragmentation.acceptance`):

    sc_012_01(report) -> {"id": "SC-012-01", "status": "pass" | "fail" | "not run", "value", "threshold": 0.15,
                          "interval", "consistent"}      value = mre_unet; the point estimate decides
    sc_012_03(report) -> {"id": "SC-012-03", "real": claim, "synthetic": claim}
        claim = {"statement": "U-Net beats watershed + Swebrec" | "no significant difference" | "worse" | "not run",
                 "interval", "consistent"}: derived from the interval (lower > 0 better, upper < 0 worse), never from
        the mean alone; `consistent` is False when the recorded verdict differs; real and synthetic stay separate.
"""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import jsonschema
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "pipeline" / "src"))

from pitstudio_pipeline.fragmentation import acceptance  # noqa: E402

EXAMPLES = ROOT / "specs" / "012-fragmentation" / "contracts" / "examples"
SCHEMA = json.loads((ROOT / "contracts" / "fragmentation-eval.schema.json").read_text(encoding="utf-8"))
VALID = json.loads((EXAMPLES / "fragmentation-eval.valid.json").read_text(encoding="utf-8"))
BEATS = "U-Net beats watershed + Swebrec"


def _with(section: str, **fields) -> dict:
    r = copy.deepcopy(VALID)
    r[section].update(fields)
    jsonschema.Draft202012Validator(SCHEMA).validate(r)
    return r


@pytest.mark.req("SC-012-01")
def test_synthetic_mre_threshold_is_the_point_estimate_at_most_0_15() -> None:
    out = acceptance.sc_012_01(VALID)
    assert out == {
        "id": "SC-012-01",
        "status": "pass",
        "value": 0.118,
        "threshold": 0.15,
        "interval": [0.101, 0.137],
        "consistent": True,
    }
    assert acceptance.sc_012_01(_with("synthetic_x50", mre_unet=0.15, verdict="pass"))["status"] == "pass"  # at most
    over = _with("synthetic_x50", mre_unet=0.1501, mre_unet_interval=[0.14, 0.16], verdict="fail")
    assert acceptance.sc_012_01(over)["status"] == "fail"
    # the interval is reported, not decisive: a point estimate under the threshold passes although the upper bound is above
    wide = acceptance.sc_012_01(_with("synthetic_x50", mre_unet=0.14, mre_unet_interval=[0.1, 0.19], verdict="pass"))
    assert wide["status"] == "pass" and wide["interval"] == [0.1, 0.19]


@pytest.mark.req("SC-012-01")
def test_synthetic_mre_not_run_and_inconsistent_verdicts() -> None:
    r = copy.deepcopy(VALID)
    r["synthetic_x50"] = {"status": "not_run", "reason": "fixture"}
    out = acceptance.sc_012_01(r)
    assert out["status"] == "not run" and out["value"] is None and out["consistent"] is True
    bad = _with("synthetic_x50", mre_unet=0.2, mre_unet_interval=[0.18, 0.22], verdict="pass")
    assert acceptance.sc_012_01(bad)["consistent"] is False


@pytest.mark.req("SC-012-03")
@pytest.mark.parametrize(
    ("interval", "recorded", "statement"),
    [
        ([0.012, 0.057], "better", BEATS),
        ([-0.004, 0.095], "no significant difference", "no significant difference"),
        ([-0.09, -0.01], "worse", "worse"),
        ([0.0, 0.05], "no significant difference", "no significant difference"),
        ([-0.05, 0.0], "no significant difference", "no significant difference"),
    ],
)
def test_the_claim_follows_the_interval(interval, recorded, statement) -> None:
    out = acceptance.sc_012_03(_with("real_comparison", interval=interval, verdict=recorded, mean_difference=0.01))
    assert out["id"] == "SC-012-03" and out["real"]["statement"] == statement and out["real"]["consistent"] is True
    assert out["real"]["interval"] == interval


@pytest.mark.req("SC-012-03")
def test_a_positive_mean_with_an_interval_through_zero_never_says_better() -> None:
    r = _with("synthetic_comparison", mean_difference=0.046, interval=[-0.004, 0.095], verdict="better")
    out = acceptance.sc_012_03(r)
    assert out["synthetic"]["statement"] == "no significant difference" and out["synthetic"]["consistent"] is False


@pytest.mark.req("SC-012-03")
def test_real_and_synthetic_claims_stay_separate_and_not_run_is_stated() -> None:
    out = acceptance.sc_012_03(VALID)
    assert out["real"]["statement"] == BEATS and out["synthetic"]["statement"] == "no significant difference"
    r = copy.deepcopy(VALID)
    r["real_comparison"] = {"status": "not_run", "reason": "fixture"}
    out = acceptance.sc_012_03(r)
    assert out["real"] == {"statement": "not run", "interval": None, "consistent": True}
    assert out["synthetic"]["statement"] == "no significant difference"
