"""T-012-018 - SC-012-02: TSTR against TRTR on the evaluation report (DC-012-03).

Oracles (independent of the code under test): the pre-registered threshold rho_bar >= 0.90 of SC-012-02, the ratios
IoU_TSTR,f / IoU_TRTR,f recomputed by hand from the fold IoUs of the schema-valid example report, and the schema.

Expected public API (module `pitstudio_pipeline.fragmentation.acceptance`):

    sc_012_02(report) -> {"id": "SC-012-02", "status": "pass" | "fail" | "not run", "rho_mean", "rho_min", "rho_std",
                          "rho": [5 values], "threshold": 0.9, "consistent": bool}
        rho_f is recomputed from `tstr.fold_iou` / `trtr.fold_iou` (population standard deviation); status `not run`
        when TSTR or TRTR is not_run; `consistent` is False when the recorded rho, mean, minimum, standard deviation
        or verdict differ from the recomputed ones (1e-5 for the values).
"""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import jsonschema
import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "pipeline" / "src"))

from pitstudio_pipeline.fragmentation import acceptance  # noqa: E402

EXAMPLES = ROOT / "specs" / "012-fragmentation" / "contracts" / "examples"
SCHEMA = json.loads((ROOT / "contracts" / "fragmentation-eval.schema.json").read_text(encoding="utf-8"))
VALID = json.loads((EXAMPLES / "fragmentation-eval.valid.json").read_text(encoding="utf-8"))


def _report(tstr_iou: list[float], trtr_iou: list[float] | None = None) -> dict:
    r = copy.deepcopy(VALID)
    if trtr_iou is not None:
        r["trtr"]["fold_iou"] = trtr_iou
    t, g = np.array(tstr_iou), np.array(r["trtr"]["fold_iou"])
    rho = t / g
    r["tstr"].update(
        fold_iou=tstr_iou,
        rho=[round(float(x), 6) for x in rho],
        rho_mean=round(float(rho.mean()), 6),
        rho_min=round(float(rho.min()), 6),
        rho_std=round(float(rho.std()), 6),
        verdict="pass" if rho.mean() >= 0.9 else "fail",
    )
    jsonschema.Draft202012Validator(SCHEMA).validate(r)
    return r


@pytest.mark.req("SC-012-02")
def test_the_valid_example_passes_with_the_hand_computed_ratios() -> None:
    out = acceptance.sc_012_02(VALID)
    hand = [0.792 / 0.861, 0.801 / 0.874, 0.779 / 0.853, 0.808 / 0.869, 0.784 / 0.858]
    assert out["id"] == "SC-012-02" and out["status"] == "pass" and out["threshold"] == 0.9
    assert out["rho"] == pytest.approx(hand, abs=1e-12)
    assert out["rho_mean"] == pytest.approx(sum(hand) / 5, abs=1e-12)
    assert out["rho_min"] == pytest.approx(min(hand), abs=1e-12)
    assert out["rho_std"] == pytest.approx(float(np.std(hand)), abs=1e-12) and out["consistent"] is True


@pytest.mark.req("SC-012-02")
def test_the_threshold_is_at_least_0_90_on_the_mean_of_the_ratios() -> None:
    trtr = [0.9] * 5
    assert acceptance.sc_012_02(_report([0.81] * 5, trtr))["status"] == "pass"  # exactly 0.90: "at least" passes
    assert acceptance.sc_012_02(_report([0.8099] * 5, trtr))["status"] == "fail"
    # the mean decides, not the minimum: one weak fold with a high mean still passes
    weak = acceptance.sc_012_02(_report([0.7, 0.9, 0.9, 0.9, 0.9], trtr))
    assert weak["status"] == "pass" and weak["rho_min"] == pytest.approx(0.7 / 0.9)


@pytest.mark.req("SC-012-02")
def test_not_run_sections_give_not_run_not_a_verdict() -> None:
    for section in ("tstr", "trtr"):
        r = copy.deepcopy(VALID)
        r[section] = {"status": "not_run", "reason": "fixture"}
        out = acceptance.sc_012_02(r)
        assert out["status"] == "not run" and out["rho_mean"] is None and out["consistent"] is True


@pytest.mark.req("SC-012-02")
def test_a_report_that_records_the_wrong_verdict_or_ratio_is_not_consistent() -> None:
    r = _report([0.8] * 5, [0.9] * 5)  # rho_bar 0.889: fail
    assert acceptance.sc_012_02(r)["status"] == "fail" and acceptance.sc_012_02(r)["consistent"] is True
    wrong = copy.deepcopy(r)
    wrong["tstr"]["verdict"] = "pass"
    assert acceptance.sc_012_02(wrong)["consistent"] is False
    wrong = copy.deepcopy(r)
    wrong["tstr"]["rho_mean"] = 0.95
    assert acceptance.sc_012_02(wrong)["consistent"] is False and acceptance.sc_012_02(wrong)["status"] == "fail"


@pytest.mark.req("SC-012-02")
def test_hostile_reports_are_rejected() -> None:
    zero = copy.deepcopy(VALID)
    zero["trtr"]["fold_iou"][2] = 0.0
    with pytest.raises(ValueError, match="trtr"):
        acceptance.sc_012_02(zero)
    with pytest.raises(ValueError, match="report"):
        acceptance.sc_012_02({"tstr": {}})
