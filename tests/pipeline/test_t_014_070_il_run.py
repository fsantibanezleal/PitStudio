# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: E501
"""T-014-070: the IL run builder turns rollout outputs into episode tables, verdicts, an ONNX policy and chart series.

Requirements: FR-014-27, FR-014-32, FR-014-33, FR-014-35, FR-014-36, FR-014-39, SC-014-10.

Spec: FR-014-33 and FR-014-35 (per-episode metrics), FR-014-36 (one verdict per metric, no composite), FR-014-39 (a table that fails its checks gives
"incomplete evaluation", no verdict) and FR-014-27 / SC-014-10 (ONNX opset 17, IR 10, parity on >= 200 goldens). The module under test is
`pitstudio_pipeline.evaluate.il_run`; its inputs are the files `pitstudio_isaaclab.rollout` writes (one `arm_<name>.npz` per arm, `goldens.npz`,
`policy_meta.json`) and the training manifest and checkpoint of `pitstudio_isaaclab.train`.

Oracle: synthetic rollouts built here with known per-episode values (so the metrics are hand-checkable: a rollout whose 90 of 100 policy episodes
succeed gives a success rate of 0.9, and a baseline that spends 10 % more traction energy in every paired episode gives a "better" energy verdict), a
random actor in the checkpoint format with the ONNX Runtime outputs compared against the PyTorch forward by the exporter itself, and the chart-series
schema (`chartkit.problems`).

Expected API: `il_run.compute(args)` with `args.task, rollout, train, params, machine, out, models, run_id`; writes `tables/*.parquet` with sidecars,
`results-summary.json`, `charts/*.json`; returns a dict with `summary`, `charts`, `verdicts`, `export`; raises ValueError("incomplete evaluation: ...")
or a ValueError naming the unfinished environments for a rollout that is not complete.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import pytest

torch = pytest.importorskip("torch")
pytest.importorskip("onnxruntime")
pytest.importorskip("pyarrow")

from pitstudio_pipeline import chartkit  # noqa: E402
from pitstudio_pipeline.evaluate import il_run  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
TASKS = ROOT / "studio" / "isaaclab" / "tasks"
MACHINES = ROOT / "studio" / "isaaclab" / "machines"
RUN_ID = "20261201T120000Z-a2-il1-test"
COLS = np.array(["steps", "sum_sq_lat", "max_lat", "min_ttc", "energy_j", "within_vlim", "arc", "reason"])
REASONS = np.array(["none", "success", "collision", "lateral_error", "time_limit", "invalid_value"])


def _checkpoint(path: Path, n_obs: int, n_act: int, iteration: int = 7) -> None:
    g = torch.Generator().manual_seed(1)
    sd = {}
    for i, (o, k) in zip((0, 2, 4), ((256, n_obs), (256, 256), (n_act, 256)), strict=True):
        sd[f"actor.{i}.weight"] = torch.randn(o, k, generator=g) * 0.1
        sd[f"actor.{i}.bias"] = torch.randn(o, generator=g) * 0.01
    path.parent.mkdir(parents=True, exist_ok=True)
    state = {"model_state_dict": sd, "iteration": iteration, "optimiser_steps": 1, "normaliser_count": 1}
    state["obs_normalizer"] = {"mean": torch.randn(n_obs, generator=g), "var": torch.rand(n_obs, generator=g) + 0.5}
    torch.save(state, path)


def _il1_arm(out: Path, name: str, success: int, seed0: int) -> None:
    n = 100
    rec = np.zeros((n, 8), dtype=np.float32)
    rec[:, 0] = 1000
    rec[:, 1] = 1000 * 0.04  # rms 0.2 m
    rec[:, 2] = 0.8
    rec[:, 3] = 6.0
    rec[:, 4] = 2.0e8 * (1.0 if name == "policy" else 1.1)
    rec[:, 5] = 950
    rec[:, 6] = 250.0
    rec[:, 7] = 2  # collision
    rec[:success, 7] = 1  # success
    np.savez(out / f"arm_{name}.npz", record=rec, filled=np.ones(n, dtype=bool), seeds=seed0 + np.arange(n), light_vehicles=np.repeat(np.arange(4), 25), payload=np.full(n, 0.5), columns=COLS, reasons=REASONS)


def _il2_arm(out: Path, name: str, filled_at: int, seed0: int) -> None:
    n, t = 100, 300
    fill = np.zeros((n, t), dtype=np.float32)
    lift = np.full((n, t), -1.0, dtype=np.float32)
    cutting = np.zeros((n, t), dtype=bool)
    cutting[:, 5:40] = True
    fill[:, 40:] = 0.9 if name == "policy" else 0.7
    lift[:, filled_at:] = 0.8
    np.savez(out / f"arm_{name}.npz", fill=fill, lift=lift, cutting=cutting, torque=np.zeros((n, t, 4), dtype=np.float32), length=np.full(n, t), reason=np.ones(n, dtype=int), stalled=np.zeros(n, dtype=bool), filled=np.ones(n, dtype=bool), seeds=seed0 + np.arange(n), tau_max=np.array([1e6, 3e6, 2e6, 1e6]))


def _setup(tmp: Path, task: str) -> argparse.Namespace:
    il1 = task == "Pit-HaulTruck-Ramp"
    params_path = TASKS / ("il1.json" if il1 else "il2.json")
    params = json.loads(params_path.read_text(encoding="utf-8"))
    ro, tr = tmp / "rollout", tmp / "train"
    ro.mkdir()
    (tr / "checkpoints").mkdir(parents=True)
    n_obs, n_act = (63, 2) if il1 else (46, 4)
    _checkpoint(tr / "checkpoints" / "model_7.pt", n_obs, n_act)
    seed0 = int(params["seeds"]["eval"]["start"])
    if il1:
        _il1_arm(ro, "policy", 90, seed0)
        _il1_arm(ro, "baseline", 80, seed0)
    else:
        _il2_arm(ro, "policy", 80, seed0)
        _il2_arm(ro, "baseline", 120, seed0)
        (ro / "scripted_dig.json").write_text(json.dumps({"params": {}, "sha256": hashlib.sha256(b"x").hexdigest()}), encoding="utf-8")
    np.savez(ro / "goldens.npz", observations=np.random.default_rng(0).normal(size=(400, n_obs)).astype(np.float32))
    ck = tr / "checkpoints" / "model_7.pt"
    meta = {"checkpoint": "model_7.pt", "checkpoint_sha256": hashlib.sha256(ck.read_bytes()).hexdigest(), "iteration": 7, "gpu_hours": 0.1, "versions": {"isaaclab": "17.0.2", "newton": "1.5.2", "rsl_rl_lib": "5.4.1"}, "arms": {"gains": {"wheelbase": 5.4}}}
    (ro / "policy_meta.json").write_text(json.dumps(meta), encoding="utf-8")
    (tr / "manifest.json").write_text(json.dumps({"num_envs": 2048, "gpu_hours": 1.0, "state": {"iteration": 7}, "versions": meta["versions"]}), encoding="utf-8")
    machine = MACHINES / ("haul-truck-cat793f-class.json" if il1 else "excavator-110t-class.json")
    return argparse.Namespace(task=task, rollout=ro, train=tr, params=params_path, machine=machine, out=tmp / "out", models=tmp / "models", run_id=RUN_ID)


@pytest.mark.req("FR-014-36")
def test_the_il1_run_writes_tables_charts_summary_and_a_parity_checked_onnx(tmp_path: Path) -> None:
    args = _setup(tmp_path, "Pit-HaulTruck-Ramp")
    result = il_run.compute(args)
    out = Path(args.out)
    assert (out / "results-summary.json").is_file()
    assert (out / "tables" / "il1_policy.parquet").is_file()
    assert (out / "tables" / "il1_baseline.json").is_file()
    summary = json.loads((out / "results-summary.json").read_text(encoding="utf-8"))
    assert summary["methods"] == ["M21"]
    assert summary["extra"]["report"]["policy"]["success_rate"] == pytest.approx(0.90)
    assert summary["extra"]["report"]["baseline"]["success_rate"] == pytest.approx(0.80)
    assert summary["extra"]["export"]["parity"]["ok"] is True
    assert summary["extra"]["export"]["parity"]["count"] >= 200
    assert result["export"]["bytes"] < 1_000_000
    ids = sorted(p.stem for p in (out / "charts").glob("*.json"))
    assert ids == ["a2-il1-acceptance", "a2-il1-energy", "a2-il1-min-ttc", "a2-il1-rms-lateral", "a2-il1-sim-to-sim", "a2-il1-success", "a2-il1-verdicts"]
    for p in (out / "charts").glob("*.json"):
        assert chartkit.problems(json.loads(p.read_text(encoding="utf-8"))) == []
    sim = json.loads((out / "charts" / "a2-il1-sim-to-sim.json").read_text(encoding="utf-8"))
    assert sim["status"] == "not-run"  # the producer was not run: no number is shown
    assert sim["not_run_reason"]["en"]


@pytest.mark.req("FR-014-36")
def test_the_il1_verdicts_are_per_metric_and_the_energy_difference_is_oriented_policy_better_positive(tmp_path: Path) -> None:
    result = il_run.compute(_setup(tmp_path, "Pit-HaulTruck-Ramp"))
    v = result["verdicts"]
    assert set(v) == {"rms_lateral_error", "min_ttc", "energy", "success"}
    assert v["energy"]["verdict"] == "better"  # the baseline spends 10 % more traction energy in every paired episode
    assert v["energy"]["mean_difference"] > 0.0
    assert v["rms_lateral_error"]["verdict"] == "no significant difference"  # identical RMS in both arms


@pytest.mark.req("FR-014-35")
def test_the_il2_run_computes_the_dig_metrics_from_the_traces(tmp_path: Path) -> None:
    args = _setup(tmp_path, "Pit-Excavator-Dig-FEE")
    result = il_run.compute(args)
    summary = json.loads((Path(args.out) / "results-summary.json").read_text(encoding="utf-8"))
    pol, base = summary["extra"]["report"]["policy"], summary["extra"]["report"]["baseline"]
    assert pol["kf_mean"] == pytest.approx(0.9, abs=1e-6)
    assert pol["cycle_time_mean_s"] == pytest.approx(8.1, abs=1e-6)  # lift-off at sample 80 -> (80 + 1) * 0.1 s
    assert base["cycle_time_mean_s"] == pytest.approx(12.1, abs=1e-6)
    assert result["verdicts"]["productivity"]["verdict"] == "better"
    assert summary["extra"]["export"]["parity"]["ok"] is True
    assert "a3-il2-fee-mpm" in result["charts"]


@pytest.mark.req("FR-014-39")
def test_a_rollout_with_unfinished_environments_gives_no_verdict(tmp_path: Path) -> None:
    args = _setup(tmp_path, "Pit-HaulTruck-Ramp")
    path = Path(args.rollout) / "arm_policy.npz"
    d = dict(np.load(path))
    d["filled"][3] = False
    np.savez(path, **d)
    with pytest.raises(ValueError, match="incomplete"):
        il_run.compute(args)
