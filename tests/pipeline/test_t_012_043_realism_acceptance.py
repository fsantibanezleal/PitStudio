"""T-012-043 - SC-012-04: realism of the synthetic fragment images on the evaluation report (DC-012-03).

Oracles (independent of the code under test): the four pre-registered criteria of SC-012-04 (AUC minus the
real-versus-real AUC at most 0.10 for both families, injected-shift AUC at least 0.80 for both, train-versus-test AUC at
most 0.60 for both, no synthetic-to-real duplicate flag), the rule "inconclusive (no power)" of FR-012-34, and the
schema-valid example report.

Expected public API (module `pitstudio_pipeline.fragmentation.acceptance`):

    sc_012_04(report) -> {"id": "SC-012-04", "status": "pass" | "fail" | "inconclusive (no power)" | "not run",
                          "criteria": {"gap": bool, "shift": bool, "train_vs_test": bool, "duplicates": bool} | None,
                          "consistent": bool}
        the criteria are recomputed from the family rows (gap = auc - real_vs_real_auc); an unpowered test (a shift AUC
        below 0.80 for either family) is "inconclusive (no power)" whatever the other numbers say; `consistent` is
        False when the recorded verdict or `powered` flag differs from the recomputed one.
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


def _report(*, gap=(0.07, 0.08), shift=(0.91, 0.93), tvt=(0.53, 0.54), flags=0, powered=None, verdict=None) -> dict:
    r = copy.deepcopy(VALID)
    for fam, g, s, t in zip(r["c2st"]["families"], gap, shift, tvt, strict=True):
        fam.update(auc=round(fam["real_vs_real_auc"] + g, 6), auc_minus_real_vs_real=g, shift_auc=s, train_vs_test_auc=t)
        fam["auc_interval"] = [max(0.0, fam["auc"] - 0.02), min(1.0, fam["auc"] + 0.02)]
    r["duplicates"]["synthetic_real_flags"] = flags
    ok = min(shift) >= 0.80
    r["c2st"]["powered"] = ok if powered is None else powered
    if verdict is None:
        passed = ok and max(gap) <= 0.10 and max(tvt) <= 0.60 and flags == 0
        verdict = "inconclusive (no power)" if not ok else ("pass" if passed else "fail")
    r["c2st"]["verdict"] = verdict
    jsonschema.Draft202012Validator(SCHEMA).validate(r)
    return r


@pytest.mark.req("SC-012-04")
def test_the_valid_example_passes_all_four_criteria() -> None:
    out = acceptance.sc_012_04(VALID)
    assert out["id"] == "SC-012-04" and out["status"] == "pass" and out["consistent"] is True
    assert out["criteria"] == {"gap": True, "shift": True, "train_vs_test": True, "duplicates": True}


@pytest.mark.req("SC-012-04")
@pytest.mark.parametrize(
    ("kwargs", "failing"),
    [
        ({"gap": (0.07, 0.11)}, "gap"),
        ({"gap": (0.101, 0.05)}, "gap"),
        ({"tvt": (0.53, 0.61)}, "train_vs_test"),
        ({"flags": 1}, "duplicates"),
    ],
)
def test_each_criterion_alone_fails_the_check(kwargs, failing) -> None:
    out = acceptance.sc_012_04(_report(**kwargs))
    assert out["status"] == "fail" and out["criteria"][failing] is False
    assert sum(1 for v in out["criteria"].values() if not v) == 1 and out["consistent"] is True


@pytest.mark.req("SC-012-04")
def test_thresholds_are_inclusive_where_the_spec_says_at_most_or_at_least() -> None:
    assert acceptance.sc_012_04(_report(gap=(0.10, 0.10), tvt=(0.60, 0.60), shift=(0.80, 0.80)))["status"] == "pass"
    assert acceptance.sc_012_04(_report(shift=(0.79, 0.95)))["status"] == "inconclusive (no power)"


@pytest.mark.req("SC-012-04")
def test_an_unpowered_test_is_inconclusive_whatever_the_other_numbers_say() -> None:
    out = acceptance.sc_012_04(_report(shift=(0.95, 0.60), gap=(0.0, 0.0), tvt=(0.5, 0.5)))
    assert out["status"] == "inconclusive (no power)" and out["criteria"]["shift"] is False and out["consistent"] is True
    wrong = _report(shift=(0.95, 0.60), verdict="inconclusive (no power)", powered=True)
    assert acceptance.sc_012_04(wrong)["consistent"] is False  # the report calls a 0.60 shift AUC powered


@pytest.mark.req("SC-012-04")
def test_recorded_verdict_that_contradicts_the_numbers_is_inconsistent() -> None:
    r = _report(gap=(0.2, 0.2))  # a clear fail
    r["c2st"]["verdict"] = "pass"
    assert acceptance.sc_012_04(r)["status"] == "fail" and acceptance.sc_012_04(r)["consistent"] is False


@pytest.mark.req("SC-012-04")
def test_not_run_c2st_gives_not_run() -> None:
    r = copy.deepcopy(VALID)
    r["c2st"] = {"status": "not_run", "reason": "fixture"}
    out = acceptance.sc_012_04(r)
    assert out["status"] == "not run" and out["criteria"] is None and out["consistent"] is True
