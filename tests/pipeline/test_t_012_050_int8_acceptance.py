"""T-012-050 - FR-012-43, SC-012-05, NFR-012-01: the int8 acceptance, its size and its lane.

Oracles (independent of the code under test): the pre-registered limits of SC-012-05 (|delta IoU| <= 1 percentage point on
the real test originals, |delta MRE| <= 1 percentage point on the synthetic views, mean mask IoU against fp32 >= 0.99) and
hand cases of the spec (a delta IoU of 1.2 pp is rejected; a mask IoU of 0.985 is rejected).

Expected public API (module `pitstudio_pipeline.fragmentation.export_int8`):

    accept_int8(*, fp32_iou, int8_iou, fp32_mre, int8_mre, mask_iou, size_bytes) -> dict
        {"id": "SC-012-05", "status": "pass" | "rejected", "delta_iou_pp", "delta_mre_pp", "mask_iou", "size_bytes",
         "reasons": [...], "lane": "live" | "precomputed"}
        ValueError naming the argument for a non-finite value, an IoU or mask IoU outside [0, 1], or a negative MRE or size.
        An accepted model goes to the live lane when it also fits NFR-012-01 (<= 25 x 10^6 bytes); a rejected one (or one
        over the budget) hands precomputed outputs to the D1 page (FR-000-02) and the reasons say why.
    not_run_acceptance(reason) -> dict                    {"id": "SC-012-05", "status": "not run", "reasons": [reason],
                                                          "lane": "precomputed"}
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "pipeline" / "src"))

from pitstudio_pipeline.fragmentation import export_int8  # noqa: E402

OK = {"fp32_iou": 0.80, "int8_iou": 0.795, "fp32_mre": 0.12, "int8_mre": 0.125, "mask_iou": 0.995, "size_bytes": 12_000_000}


@pytest.mark.req("FR-012-43")
def test_a_close_int8_model_is_accepted_for_the_live_lane() -> None:
    out = export_int8.accept_int8(**OK)
    assert out["id"] == "SC-012-05" and out["status"] == "pass" and out["lane"] == "live" and out["reasons"] == []
    assert out["delta_iou_pp"] == pytest.approx(-0.5, abs=1e-9) and out["delta_mre_pp"] == pytest.approx(0.5, abs=1e-9)
    assert out["mask_iou"] == 0.995 and out["size_bytes"] == 12_000_000


@pytest.mark.req("FR-012-43")
def test_a_delta_iou_of_1_2_points_is_rejected() -> None:
    out = export_int8.accept_int8(**{**OK, "int8_iou": 0.788})  # 0.80 -> 0.788: -1.2 pp
    assert out["status"] == "rejected" and out["lane"] == "precomputed"
    assert any("IoU" in r and "1.2" in r for r in out["reasons"])


@pytest.mark.req("FR-012-43")
def test_a_mask_iou_of_0_985_is_rejected() -> None:
    out = export_int8.accept_int8(**{**OK, "mask_iou": 0.985})
    assert out["status"] == "rejected" and any("mask" in r for r in out["reasons"]) and out["lane"] == "precomputed"


@pytest.mark.req("FR-012-43")
def test_the_limits_are_inclusive() -> None:
    assert export_int8.accept_int8(**{**OK, "int8_iou": 0.79})["status"] == "pass"  # -1.0 pp exactly
    assert export_int8.accept_int8(**{**OK, "int8_mre": 0.13})["status"] == "pass"  # +1.0 pp exactly
    assert export_int8.accept_int8(**{**OK, "mask_iou": 0.99})["status"] == "pass"
    assert export_int8.accept_int8(**{**OK, "int8_iou": 0.81})["status"] == "pass"  # an improvement within 1 pp is fine
    assert export_int8.accept_int8(**{**OK, "int8_iou": 0.8101})["status"] == "rejected"  # |delta| above 1 pp either way


@pytest.mark.req("FR-012-43")
def test_a_synthetic_mre_shift_above_one_point_is_rejected_on_its_own() -> None:
    out = export_int8.accept_int8(**{**OK, "int8_mre": 0.1311})
    assert out["status"] == "rejected" and any("MRE" in r for r in out["reasons"])


@pytest.mark.req("NFR-012-01")
def test_an_accepted_model_over_the_size_budget_does_not_go_live() -> None:
    out = export_int8.accept_int8(**{**OK, "size_bytes": 25_000_001})
    assert out["status"] == "pass" and out["lane"] == "precomputed" and any("size" in r for r in out["reasons"])
    assert export_int8.accept_int8(**{**OK, "size_bytes": 25_000_000})["lane"] == "live"


@pytest.mark.req("SC-012-05")
def test_not_run_is_stated_not_passed() -> None:
    out = export_int8.not_run_acceptance("no TSTR checkpoint")
    assert out == {"id": "SC-012-05", "status": "not run", "reasons": ["no TSTR checkpoint"], "lane": "precomputed"}


@pytest.mark.req("FR-012-43")
@pytest.mark.parametrize(
    ("field", "value"),
    [("fp32_iou", float("nan")), ("int8_iou", 1.2), ("fp32_iou", -0.1), ("mask_iou", 1.5), ("fp32_mre", -0.1),
     ("int8_mre", float("inf")), ("size_bytes", -1)],
)
def test_hostile_numbers_name_the_argument(field: str, value: float) -> None:
    with pytest.raises(ValueError, match=field):
        export_int8.accept_int8(**{**OK, field: value})
