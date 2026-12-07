# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: E501
"""Evaluation rollouts of a trained IL policy and its classical baseline on the 100 evaluation seeds (FR-014-32, FR-014-30, FR-014-31).

``python -m pitstudio_isaaclab.rollout --task T --params P.json --checkpoint model_N.pt --out DIR [--device cuda:0|cpu] [--dry-run]`` runs, in one
simulation, the policy arm (deterministic actions: the mean of the actor, FR-014-32) and then the baseline arm on the same 100 seeds: environment
``i`` plays evaluation seed ``start + i`` in both arms, with the same randomisation sample, light-vehicle scenario (IL-1), soil and face profile
(IL-2) and the same observation noise (a table that is a pure function of the seed). The seeds are disjoint from the training seeds by the task file
(checked in the root environment, FR-014-46). Only the first episode of each environment counts.

IL-1 baseline: pure pursuit + PID with fixed gains (``il1_cores.BaselineGains``, chosen by hand and not tuned on any evaluation seed).
IL-2 baseline: ``ScriptedDig`` with parameters tuned once on the 20 tune seeds and frozen (SHA-256 recorded) before the evaluation seeds run.

Output files in ``--out``: ``arm_policy.npz`` and ``arm_baseline.npz`` (one row per seed), ``goldens.npz`` (observations drawn from the policy rollouts,
at least 200), ``policy_meta.json`` and, for IL-2, ``scripted_dig.json``; with ``--trace`` (IL-1) also ``trace_policy.npz`` and ``trace_baseline.npz``
(pose, alive, seeds, payload and the task frame of every environment at every control step, the input of ``il1_replay``); the last stdout line is one JSON object with the paths and the counts.
"""

from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np

from pitstudio_isaaclab import runtime, tasks

IL1, IL2 = tasks.IL1_TASK, tasks.IL2_TASK
NORMALISER_EPS = 1e-2  # EmpiricalNormalization eps of rsl_rl, the value of the s60_export graph
MAX_STEPS_IL1 = 4200
GOLDEN_STRIDE = 7
SCRIPTED_GRID = {
    "penetration_m": [0.3, 0.6, 0.9], "drag_speed_m_s": [0.25, 0.4], "curl_rate_rad_s": [0.6, 1.0], "lift_height_m": [0.7],
    "approach_angle_deg": [50.0, 80.0],
}  # fmt: skip


class Actor:
    """The actor of a training checkpoint (``model_state_dict`` with ``actor.<i>`` keys) with the observation normaliser in front."""

    def __init__(self, path: Path, device: str) -> None:
        import torch

        state = torch.load(path, weights_only=True, map_location=device)
        sd = state["model_state_dict"]
        self.layers = [(sd[f"actor.{i}.weight"].float(), sd[f"actor.{i}.bias"].float()) for i in (0, 2, 4)]
        self.mean = state["obs_normalizer"]["mean"].float().to(device)
        self.std = state["obs_normalizer"]["var"].float().to(device).sqrt()
        self.iteration = int(state["iteration"])

    def __call__(self, obs: Any) -> Any:
        import torch

        x = (obs - self.mean) / (self.std + NORMALISER_EPS)
        for i, (w, b) in enumerate(self.layers):
            x = torch.nn.functional.linear(x, w, b)
            if i < len(self.layers) - 1:
                x = torch.nn.functional.elu(x)
        return x


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _grab_pose(env: Any, pose: np.ndarray, alive: np.ndarray, k: int) -> None:
    """Frame ``k`` of the pose trace: x, y, z of the chassis centre, yaw and speed in the task frame, and which environments still play their first episode."""
    kin = env._kinematics()
    pose[k, :, 0] = kin["pos"][:, 0].cpu().numpy()
    pose[k, :, 1] = kin["pos"][:, 1].cpu().numpy()
    pose[k, :, 2] = kin["z"].cpu().numpy()
    pose[k, :, 3] = kin["yaw"].cpu().numpy()
    pose[k, :, 4] = kin["speed"].cpu().numpy()
    alive[k] = (~env.record_filled).cpu().numpy()


def _il1_arms(args: argparse.Namespace, params: dict[str, Any], out: Path, device: str) -> dict[str, Any]:
    import torch
    from isaaclab.app import launch_simulation

    from pitstudio_isaaclab import il1_cores, il1_env

    ctx = tasks.il1_context(params, mode="eval", work=out / "work")
    il1_env.CONTEXT = ctx
    n = int(params["evaluation"]["episodes"])
    cfg = il1_env.make_cfg(ctx, Path(ctx.extras["usd"]), num_envs=n, device=device, seed=int(params["seeds"]["eval"]["start"]))
    actor = Actor(args.checkpoint, device)
    gains = il1_cores.BaselineGains(wheelbase=float(ctx.machine["wheelbase_m"]), max_steer_rate=float(np.radians(ctx.machine["max_steer_rate_deg_per_s"])), dt=0.05)
    goldens: list[Any] = []
    result: dict[str, Any] = {}
    trace = bool(getattr(args, "trace", False))
    steps_max = args.max_steps or MAX_STEPS_IL1
    with launch_simulation(cfg, argparse.Namespace(device=device, headless=True)):
        env = il1_env.HaulTruckRampEnv(cfg)
        for arm in ("policy", "baseline"):
            env._lazy_init()
            env.record_filled[:] = False
            env.stats[:] = 0.0  # the reset must not record the episodes of the previous arm
            obs, _ = env.reset()
            if trace:
                pose_buf = np.zeros((steps_max + 1, n, 5), dtype=np.float32)
                alive_buf = np.zeros((steps_max + 1, n), dtype=bool)
                _grab_pose(env, pose_buf, alive_buf, 0)
            integral = torch.zeros(n, device=env.device)
            for step in range(steps_max):
                o = obs["policy"]
                if arm == "policy":
                    with torch.no_grad():
                        act = actor(o)
                    if step % GOLDEN_STRIDE == 0 and sum(g.shape[0] for g in goldens) < 4000:
                        goldens.append(o[~env.record_filled].detach().cpu())
                else:
                    act, integral = il1_cores.pure_pursuit_pid_action(o[:, 5:25].reshape(n, 10, 2), o[:, 0], env.v_lim, env.steer, integral, gains)
                obs, _rew, term, trunc, _ = env.step(act)
                if trace:
                    _grab_pose(env, pose_buf, alive_buf, step + 1)
                integral = torch.where(term | trunc, torch.zeros_like(integral), integral)
                if bool(env.record_filled.all()):
                    break
            rec = env.record.cpu().numpy()
            filled = env.record_filled.cpu().numpy()
            rows = env.record_rows.cpu().numpy()
            seeds = ctx.table.seeds[rows]
            np.savez(out / f"arm_{arm}.npz", record=rec, filled=filled, seeds=seeds, light_vehicles=ctx.table.n_lv[rows], payload=ctx.table.payload[rows], columns=np.array(il1_env.COLS), reasons=np.array(il1_env.REASONS))
            result[arm] = {"episodes": int(filled.sum()), "steps": step + 1}
            if trace:
                route = ctx.extras["route"]
                env_rows = np.arange(n) % ctx.table.seeds.shape[0]  # evaluation mode: environment i plays table row i, finished or not
                np.savez(
                    out / f"trace_{arm}.npz", pose=pose_buf[: step + 2], alive=alive_buf[: step + 2], seeds=ctx.table.seeds[env_rows], payload=ctx.table.payload[env_rows],
                    frame_origin=np.asarray(route["frame_origin_site_m"], dtype=np.float64), frame_heading=np.array(float(route["frame_heading_rad"])),
                    cg_height=np.array(float(ctx.machine["cg_height_m"])), dt=np.array(float(env.step_dt)),
                )  # fmt: skip
    obs_all = torch.cat(goldens, dim=0).numpy().astype(np.float32)
    np.savez(out / "goldens.npz", observations=obs_all)
    result["goldens"] = int(obs_all.shape[0])
    result["extras"] = ctx.extras
    result["gains"] = {k: getattr(gains, k) for k in gains.__dataclass_fields__}
    return result


def _il2_run(env: Any, act_fn: Any, n: int, max_steps: int) -> None:
    import torch

    env._lazy_init()
    env.record_filled[:] = False
    env.trace_len[:] = 0
    obs, _ = env.reset()
    o = obs["policy"]
    for _ in range(max_steps):
        act = act_fn(o)
        obs, _rew, term, trunc, _ = env.step(act)
        o = obs["policy"]
        done = term | trunc
        if bool(done.any()):
            act_fn.reset(torch.nonzero(done)[:, 0].tolist())
        if bool(env.record_filled.all()):
            break


class Scripted:
    def __init__(self, frozen: Any, n: int, device: str) -> None:
        from pitstudio.robots.baselines import ScriptedDig

        self.ctl = [ScriptedDig(frozen) for _ in range(n)]
        self.device = device

    def __call__(self, o: Any) -> Any:
        import torch

        arr = o.detach().cpu().numpy()
        return torch.tensor(np.stack([c.act(arr[i]) for i, c in enumerate(self.ctl)]), dtype=torch.float32, device=self.device)

    def reset(self, ids: list[int]) -> None:
        for i in ids:
            self.ctl[i].reset()


class PolicyAct:
    def __init__(self, actor: Actor) -> None:
        self.actor = actor
        self.goldens: list[Any] = []
        self.k = 0

    def __call__(self, o: Any) -> Any:
        import torch

        with torch.no_grad():
            act = self.actor(o)
        if self.k % 3 == 0 and sum(g.shape[0] for g in self.goldens) < 4000:
            self.goldens.append(o.detach().cpu())
        self.k += 1
        return act

    def reset(self, ids: list[int]) -> None:
        return


def _save_il2(env: Any, path: Path, seeds: np.ndarray, rows_key: str = "record") -> None:
    rows = np.arange(env.num_envs) % env.rows
    np.savez(
        path, fill=env.record["fill"].cpu().numpy(), lift=env.record["lift"].cpu().numpy(), cutting=env.record["cutting"].cpu().numpy(),
        torque=env.record["torque"].cpu().numpy(), length=env.record_len.cpu().numpy(), reason=env.record_reason.cpu().numpy(),
        stalled=env.record_stalled.cpu().numpy(), filled=env.record_filled.cpu().numpy(), seeds=seeds[rows], tau_max=env.tau_max.cpu().numpy(),
    )  # fmt: skip
    del rows_key


def _il2_arms(args: argparse.Namespace, params: dict[str, Any], out: Path, device: str) -> dict[str, Any]:
    import torch
    from isaaclab.app import launch_simulation

    from pitstudio.robots.baselines import freeze_params, tune_scripted_dig
    from pitstudio_isaaclab import il2_env

    n = int(params["evaluation"]["episodes"])
    tune_block = params["seeds"]["tune"]
    result: dict[str, Any] = {}
    # tuning on the 20 tune seeds: one environment per tune seed, each candidate in turn (the baseline is frozen before the evaluation seeds run)
    tune_params = json.loads(json.dumps(params))
    tune_params["seeds"]["eval"] = dict(tune_block)
    ctx_t = tasks.il2_context(tune_params, mode="eval", work=out / "work_tune")
    il2_env.CONTEXT = ctx_t
    cfg_t = il2_env.make_cfg(ctx_t, Path(ctx_t.extras["usd"]), num_envs=int(tune_block["count"]), device=device, seed=int(tune_block["start"]))
    candidates = [dict(zip(SCRIPTED_GRID, vals, strict=True)) for vals in itertools.product(*SCRIPTED_GRID.values())]
    if args.smoke_grid:
        candidates = candidates[: args.smoke_grid]  # CPU smoke only; never used for a published result
    with launch_simulation(cfg_t, argparse.Namespace(device=device, headless=True)):
        env_t = il2_env.ExcavatorDigEnv(cfg_t)
        seed_row = {int(s): i for i, s in enumerate(ctx_t.table.seeds)}
        cache: dict[str, np.ndarray] = {}

        def run_episode(cand: Any, seed: int) -> float:
            key = json.dumps(dict(cand), sort_keys=True)
            if key not in cache:
                _il2_run(env_t, Scripted(freeze_params(cand), env_t.num_envs, device), env_t.num_envs, args.max_steps or il2_env.TRACE_STEPS)
                fill = env_t.record["fill"].cpu().numpy()
                lift = env_t.record["lift"].cpu().numpy()
                cut = env_t.record["cutting"].cpu().numpy()
                length = env_t.record_len.cpu().numpy()
                prod = np.zeros(env_t.num_envs)
                for i in range(env_t.num_envs):
                    k = int(length[i]) - 1
                    first = int(np.argmax(cut[i])) if cut[i].any() else None
                    done = None
                    if first is not None:
                        after = np.flatnonzero(lift[i, first + 1 : k + 1] >= il2_env.LIFT_OFF_M)
                        done = first + 1 + int(after[0]) if after.size else None
                    t_c = (done + 1) * env_t.dt if done is not None else 30.0
                    k_f = float(fill[i, done if done is not None else k])
                    prod[i] = k_f / t_c
                cache[key] = prod
            return float(cache[key][seed_row[seed]])

        tune = tune_scripted_dig(candidates, run_episode, {"train": params["seeds"]["train"], "tune": tune_block, "eval": params["seeds"]["eval"]})
        env_t.close()  # one simulation context per process: the evaluation environment is created after this one is closed
    frozen = tune.frozen
    (out / "scripted_dig.json").write_text(json.dumps({"params": dict(frozen.params), "sha256": frozen.sha256, "mean_score": tune.mean_score, "scores": tune.scores, "candidates": candidates, "tune_seeds": [tune.seeds_used[0], tune.seeds_used[-1]]}, indent=2), encoding="utf-8")
    result["scripted"] = {"params": dict(frozen.params), "sha256": frozen.sha256, "tune_mean_productivity": tune.mean_score}
    ctx = tasks.il2_context(params, mode="eval", work=out / "work")
    il2_env.CONTEXT = ctx
    cfg = il2_env.make_cfg(ctx, Path(ctx.extras["usd"]), num_envs=n, device=device, seed=int(params["seeds"]["eval"]["start"]))
    actor = Actor(args.checkpoint, device)
    with launch_simulation(cfg, argparse.Namespace(device=device, headless=True)):
        env = il2_env.ExcavatorDigEnv(cfg)
        pol = PolicyAct(actor)
        _il2_run(env, pol, n, args.max_steps or il2_env.TRACE_STEPS + 5)
        _save_il2(env, out / "arm_policy.npz", ctx.table.seeds)
        result["policy"] = {"episodes": int(env.record_filled.sum())}
        _il2_run(env, Scripted(frozen, n, device), n, args.max_steps or il2_env.TRACE_STEPS + 5)
        _save_il2(env, out / "arm_baseline.npz", ctx.table.seeds)
        result["baseline"] = {"episodes": int(env.record_filled.sum())}
    obs_all = torch.cat(pol.goldens, dim=0).numpy().astype(np.float32)
    np.savez(out / "goldens.npz", observations=obs_all)
    result["goldens"] = int(obs_all.shape[0])
    return result


def run(args: argparse.Namespace) -> dict[str, Any]:
    import torch

    params = tasks.load_json(args.params)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    device = args.device
    os.environ["PITSTUDIO_TMP"] = str(out / "work")
    os.environ["ISAACSIM_ASSET_ROOT"] = str(runtime.empty_asset_root(out / "work"))
    t0 = time.perf_counter()
    session = runtime.gpu_session() if device != "cpu" else None
    if session is not None:
        session.__enter__()
    try:
        arms = (_il1_arms if args.task == IL1 else _il2_arms)(args, params, out, device)
    finally:
        if session is not None:
            session.__exit__(None, None, None)
    versions = runtime.lock_versions()
    versions["cuda"] = torch.version.cuda or "none"
    meta = {
        "stage": "st60_il_train", "mode": "evaluation", "task": args.task, "checkpoint": args.checkpoint.name, "checkpoint_sha256": _sha256(args.checkpoint),
        "iteration": Actor(args.checkpoint, "cpu").iteration, "versions": versions, "gpu_hours": (time.perf_counter() - t0) / 3600.0, "device": device,
        "deterministic_actions": True, "arms": arms, "kit_modules": runtime.kit_modules(),
    }  # fmt: skip
    (out / "policy_meta.json").write_text(json.dumps(meta, indent=2, default=str), encoding="utf-8")
    return {"exit_code": 0, "out": str(out), "meta": str(out / "policy_meta.json"), "arms": arms}


def dry_run(args: argparse.Namespace) -> dict[str, Any]:
    device = runtime.require_cuda() if args.device != "cpu" else "cpu"
    params = tasks.load_json(args.params)
    needs = {"checkpoint_given": args.checkpoint is not None}
    return {"status": "dry-run-ok", "task": args.task, "device": device, "versions": runtime.lock_versions(), "guard": runtime.check_guard_import(), "episodes": params["evaluation"]["episodes"], **needs}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task", required=True, choices=[IL1, IL2])
    parser.add_argument("--params", type=Path, required=True)
    parser.add_argument("--checkpoint", type=Path, default=None)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--device", default="cuda:0")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--trace", action="store_true", help="IL-1 only: also write trace_<arm>.npz, the pose of every environment at every control step (for the replay)")
    parser.add_argument("--max-steps", type=int, default=None, help="CPU smoke only")
    parser.add_argument("--smoke-grid", type=int, default=None, help="CPU smoke only: use the first N scripted-dig candidates")
    args = parser.parse_args(argv)
    if not args.dry_run and (args.checkpoint is None or not args.checkpoint.is_file()):
        runtime.emit({"exit_code": 2, "error": "--checkpoint must name an existing training checkpoint"})
        return 2
    result = dry_run(args) if args.dry_run else run(args)
    runtime.emit(result)
    return int(result.get("exit_code", 0))


if __name__ == "__main__":
    sys.exit(main())
