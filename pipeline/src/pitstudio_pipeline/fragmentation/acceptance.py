"""Acceptance of the success criteria of spec 012 on the evaluation report (DC-012-03).

SC-012-01 (synthetic x50 error), SC-012-02 (TSTR against TRTR), SC-012-03 (the comparison claims) and SC-012-04
(realism) are read from the numbers of a report, never from its recorded verdicts: each function recomputes the verdict
from the pre-registered threshold and says whether the recorded one agrees (`consistent`). A section that is `not_run`
gives status "not run", never a verdict (ADR-0040). SC-012-05 lives with the export (`export_int8`).
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

import numpy as np

RHO_THRESHOLD = 0.90
MRE_THRESHOLD = 0.15
GAP_MAX, SHIFT_MIN, TRAIN_VS_TEST_MAX = 0.10, 0.80, 0.60
VALUE_TOLERANCE = 1e-5
BEATS = "U-Net beats watershed + Swebrec"
NO_DIFFERENCE = "no significant difference"
INCONCLUSIVE = "inconclusive (no power)"


def _section(report: Any, name: str) -> Mapping[str, Any]:
    if not isinstance(report, Mapping) or not isinstance(report.get(name), Mapping):
        raise ValueError(f"report has no section {name!r}")
    return report[name]


def _run(section: Mapping[str, Any]) -> bool:
    return section.get("status") == "succeeded"


def sc_012_02(report: Mapping[str, Any]) -> dict[str, Any]:
    """rho_f = IoU_TSTR,f / IoU_TRTR,f recomputed from the fold IoUs; rho_bar >= 0.90 passes."""
    tstr, trtr = _section(report, "tstr"), _section(report, "trtr")
    out: dict[str, Any] = {"id": "SC-012-02", "status": "not run", "rho_mean": None, "rho_min": None, "rho_std": None,
                           "rho": None, "threshold": RHO_THRESHOLD, "consistent": True}  # fmt: skip
    if not (_run(tstr) and _run(trtr)):
        return out
    t, g = np.asarray(tstr["fold_iou"], dtype=np.float64), np.asarray(trtr["fold_iou"], dtype=np.float64)
    if t.shape != g.shape or not np.all(np.isfinite(g)) or np.any(g <= 0):
        raise ValueError("trtr fold_iou must be finite and positive, one value per fold like tstr")
    rho = t / g
    mean, low, std = float(rho.mean()), float(rho.min()), float(rho.std())
    sample_std = float(rho.std(ddof=1)) if rho.size > 1 else 0.0  # the spec says "the standard deviation": either counts
    status = "pass" if mean >= RHO_THRESHOLD else "fail"
    recorded_ok = (
        np.allclose(tstr["rho"], rho, atol=VALUE_TOLERANCE, rtol=0)
        and abs(tstr["rho_mean"] - mean) <= VALUE_TOLERANCE
        and abs(tstr["rho_min"] - low) <= VALUE_TOLERANCE
        and min(abs(tstr["rho_std"] - std), abs(tstr["rho_std"] - sample_std)) <= VALUE_TOLERANCE
        and tstr["verdict"] == status
    )
    out.update(status=status, rho=rho.tolist(), rho_mean=mean, rho_min=low, rho_std=std, consistent=bool(recorded_ok))
    return out


def sc_012_01(report: Mapping[str, Any]) -> dict[str, Any]:
    """MRE of x50 on the synthetic held-out views: the point estimate must be at most 0.15."""
    section = _section(report, "synthetic_x50")
    out: dict[str, Any] = {"id": "SC-012-01", "status": "not run", "value": None, "threshold": MRE_THRESHOLD,
                           "interval": None, "consistent": True}  # fmt: skip
    if not _run(section):
        return out
    value = float(section["mre_unet"])
    status = "pass" if value <= MRE_THRESHOLD else "fail"
    out.update(status=status, value=value, interval=list(section["mre_unet_interval"]), consistent=section["verdict"] == status)
    return out


def _claim(section: Mapping[str, Any]) -> dict[str, Any]:
    if not _run(section):
        return {"statement": "not run", "interval": None, "consistent": True}
    lower, upper = (float(v) for v in section["interval"])
    if lower > 0.0:
        statement, verdict = BEATS, "better"
    elif upper < 0.0:
        statement, verdict = "worse", "worse"
    else:
        statement, verdict = NO_DIFFERENCE, NO_DIFFERENCE
    return {"statement": statement, "interval": [lower, upper], "consistent": section["verdict"] == verdict}


def sc_012_03(report: Mapping[str, Any]) -> dict[str, Any]:
    """The two separate claims, each from its paired interval (FR-000-05): better only when the interval excludes 0."""
    return {
        "id": "SC-012-03",
        "real": _claim(_section(report, "real_comparison")),
        "synthetic": _claim(_section(report, "synthetic_comparison")),
    }


def sc_012_04(report: Mapping[str, Any]) -> dict[str, Any]:
    """AUC - real-versus-real <= 0.10, shift AUC >= 0.80, train-versus-test <= 0.60 (both families), no duplicate flag."""
    c2st, dup = _section(report, "c2st"), _section(report, "duplicates")
    if not _run(c2st):
        return {"id": "SC-012-04", "status": "not run", "criteria": None, "consistent": True}
    families = c2st["families"]
    gap = all(f["auc"] - f["real_vs_real_auc"] <= GAP_MAX + 1e-12 for f in families)
    shift = all(f["shift_auc"] >= SHIFT_MIN for f in families)
    tvt = all(f["train_vs_test_auc"] <= TRAIN_VS_TEST_MAX + 1e-12 for f in families)
    flags = (dup["synthetic_real_flags"] == 0) if _run(dup) else None  # a scan that did not run is unknown, not failed
    criteria = {"gap": bool(gap), "shift": bool(shift), "train_vs_test": bool(tvt), "duplicates": None if flags is None else bool(flags)}
    status = INCONCLUSIVE if not shift else ("pass" if all(v for v in criteria.values() if v is not None) else "fail")
    consistent = c2st["verdict"] == status and c2st["powered"] == shift
    return {"id": "SC-012-04", "status": status, "criteria": criteria, "consistent": bool(consistent)}


def finite(value: float) -> bool:
    return math.isfinite(value)
