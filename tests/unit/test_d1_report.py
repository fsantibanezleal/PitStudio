"""D1 report assembly (spec 012, DC-012-03, ADR-0040): every section comes from the stage that measured it, an absent
stage is "not run" with its reason, the document is valid against the contract and the criteria are recomputed from it.

Oracles (independent of the code under test): hand-built stage documents with known numbers (fold IoUs 0.80 and 0.88 give
rho 0.909..., a pile-bootstrap interval that excludes 0), the DC-012-03 schema, the verdict mapping of FR-000-05.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "pipeline" / "src"))
sys.path.insert(0, str(ROOT / "src"))

from pitstudio_pipeline.fragmentation import acceptance, d1_eval, d1_report  # noqa: E402


@pytest.fixture()
def run_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    data = tmp_path / "data"
    real = data / "processed" / "mendeley-unet-targets"
    real.mkdir(parents=True)
    meta = {"files": {str(k): {"instances": 1, "sha256_image": f"{k:064x}", "sha256_label": f"{k + 1000:064x}"} for k in range(1, 961)}}
    (real / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    monkeypatch.setenv("PITSTUDIO_DATA", str(data))
    monkeypatch.setenv("PITSTUDIO_MODELS", str(tmp_path / "models"))
    run = tmp_path / "run"
    d1_eval.stage_folds(run)
    return run


def _write(run: Path, name: str, doc: dict) -> None:
    (run / name).write_text(json.dumps(doc), encoding="utf-8")


def _real_rows(split_doc: dict, f: int, err: float, iou: float) -> list[dict]:
    return [{"file": int(r), "iou": iou, "error": err, "no_fit": False} for r in split_doc["folds"][f]["test"]]


@pytest.mark.req("ADR-0040")
def test_an_empty_run_folder_gives_a_valid_report_of_not_run_sections(run_dir: Path) -> None:
    doc, _ = d1_report.assemble(run_dir, None, "20261202T000000Z-d1-fragmentation")
    assert doc["archive_status"] == "verified" and doc["isaac_sim"] == "not-passing" and "label" in doc
    for k in ("trtr", "tstr", "watershed", "synthetic_x50", "real_comparison", "synthetic_comparison", "c2st", "duplicates"):
        assert doc[k]["status"] == "not_run" and doc[k]["reason"]
    crit = d1_report.summary(doc, {})["criteria"]
    assert {c["status"] for k, c in crit.items() if k != "SC-012-03"} == {"not run"}
    assert crit["SC-012-03"]["real"]["statement"] == "not run"


@pytest.mark.req("ADR-0040")
def test_a_dry_profile_baseline_is_never_reported_as_a_result(run_dir: Path) -> None:
    _write(run_dir, "baseline-real.json", {"profile": "dry", "folds": [], "split_membership_sha256": "x"})
    doc, _ = d1_report.assemble(run_dir, None, "20261202T000000Z-d1-fragmentation")
    assert doc["watershed"]["status"] == "not_run"


@pytest.mark.req("SC-012-02")
def test_full_stage_documents_give_succeeded_sections_and_recomputed_criteria(run_dir: Path) -> None:
    split_doc = json.loads((run_dir / "split.json").read_text(encoding="utf-8"))
    params = {"sigma_g_px": 1.0, "min_distance_px": 5, "offset": 0.0}
    base = {"profile": "full", "split_membership_sha256": "x", "folds": []}
    unet = {"profile": "full", "split_membership_sha256": "x", "folds": []}
    for f in range(5):
        base["folds"].append({"fold": f, "parameters": params, "fold_iou": 0.7, "test": [{**r, "error": 0.30} for r in _real_rows(split_doc, f, 0.3, 0.7)]})
        unet["folds"].append({"fold": f, "tstr": {"fold_iou": 0.80, "test": _real_rows(split_doc, f, 0.10, 0.80)},
                              "trtr": {"fold_iou": 0.88, "test": _real_rows(split_doc, f, 0.12, 0.88)}})  # fmt: skip
    _write(run_dir, "baseline-real.json", base)
    _write(run_dir, "unet-real.json", unet)
    doc, raw = d1_report.assemble(run_dir, None, "20261202T000000Z-d1-fragmentation")
    assert doc["watershed"]["status"] == "succeeded" and doc["trtr"]["fold_iou"] == [0.88] * 5
    # Isaac Sim is not passing here, so the availability rule forces every section that involves TSTR to "not run",
    # whatever a stage wrote (FR-012-39)
    assert doc["isaac_sim"] == "not-passing" and doc["tstr"]["status"] == "not_run" and doc["real_comparison"]["status"] == "not_run"
    # with a verified Isaac Sim dataset the same stage documents give the measured sections
    syn = run_dir.parent / "syn"
    syn.mkdir()
    (syn / "dataset-report.json").write_text(json.dumps({"renderer": "isaac-sim", "records_verified": True}), encoding="utf-8")
    doc, raw = d1_report.assemble(run_dir, syn, "20261202T000000Z-d1-fragmentation")
    assert doc["isaac_sim"] == "passing" and "label" not in doc
    assert doc["tstr"]["rho_mean"] == pytest.approx(0.8 / 0.88) and doc["tstr"]["verdict"] == "pass"
    assert doc["tstr"]["rho_std"] == pytest.approx(0.0, abs=1e-12) and doc["real_comparison"]["verdict"] == "better"
    crit = d1_report.summary(doc, raw)["criteria"]
    assert crit["SC-012-02"]["status"] == "pass" and crit["SC-012-02"]["consistent"] is True
    assert crit["SC-012-03"]["real"]["statement"] == "U-Net beats watershed + Swebrec" and crit["SC-012-03"]["real"]["consistent"] is True
    # a renderer that is not Isaac Sim (the CPU reference of the dry run) never makes the capability passing
    (syn / "dataset-report.json").write_text(json.dumps({"renderer": "reference", "records_verified": True}), encoding="utf-8")
    assert d1_report.isaac_status(syn) == "not-passing"


@pytest.mark.req("SC-012-03")
def test_the_real_comparison_follows_the_paired_interval(run_dir: Path) -> None:
    split_doc = json.loads((run_dir / "split.json").read_text(encoding="utf-8"))
    group_of = d1_eval._group_of_original(split_doc)
    base = {"folds": [{"fold": f, "test": [{**r, "error": 0.30} for r in _real_rows(split_doc, f, 0.3, 0.7)]} for f in range(5)]}
    unet = {"folds": [{"fold": f, "tstr": {"fold_iou": 0.8, "test": _real_rows(split_doc, f, 0.10, 0.8)}} for f in range(5)]}
    out = d1_eval.real_comparison(unet, base, group_of, resamples=500)
    assert out["units"] == 240 and out["clusters"] == 72 and out["verdict"] == "better"
    assert out["mean_difference"] == pytest.approx(0.20) and out["interval"][0] > 0
    unet["folds"][0]["tstr"] = None
    assert d1_eval.real_comparison(unet, base, group_of, resamples=10) is None  # a missing arm is no comparison, not a zero
    assert acceptance.sc_012_03({"real_comparison": {"status": "not_run"}, "synthetic_comparison": {"status": "not_run"}})["real"]["statement"] == "not run"


@pytest.mark.req("FR-012-32")
def test_synthetic_summary_pairs_by_pile(run_dir: Path) -> None:
    rows = [{"pile": 100 + p, "view": v, "e_unet": 0.10 + 0.01 * (p % 3), "e_watershed": 0.25, "no_fit_unet": False, "no_fit_watershed": v == 0, "occlusion_bias": -0.05, "reference_x50_m": 0.05}
            for p in range(55) for v in range(4)]  # fmt: skip
    s = d1_eval.synthetic_summary({"views": rows}, resamples=300)
    assert s["held_out_piles"] == 55 and s["views"] == 220 and s["mre_unet"] == pytest.approx(np.mean([r["e_unet"] for r in rows]))
    assert s["mre_unet_interval"][0] <= s["mre_unet"] <= s["mre_unet_interval"][1] and s["comparison"]["verdict"] == "better"
    assert s["comparison"]["no_fit"] == {"unet": 0, "watershed": 55} and s["occlusion_bias_mean"] == pytest.approx(-0.05)
