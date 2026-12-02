# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: E501
"""Training entry point of the IL stages (st60_il_train, FR-014-25, FR-014-26, NFR-014-01, NFR-014-02).

``python -m pitstudio_isaaclab.train --task Pit-HaulTruck-Ramp --params il1.json --out DIR [--max-iterations N] [--checkpoint-every K]
[--resume CHECKPOINT] [--num-envs M] [--device cuda:0|cpu] [--config-sha256 H] [--dry-run]`` trains the task with rsl_rl PPO (actor and critic
MLPs of 256 x 256, normaliser on, gamma 0.99, lambda 0.95, clip 0.2, 24 steps per environment) and prints, as its last stdout line, one
JSON object: exit code, iterations completed, checkpoint names, the counters that resume must continue (iteration, optimiser steps,
normaliser count), the number of environments, the NVML-class device peak VRAM, the GPU hours and the manifest path.

The task parameters are validated in the root environment before this stage starts (``python -m pitstudio.robots.cli check-task``, exit
code 2 on an invalid file, FR-014-46); the Isaac Lab lane runs Python 3.12 and cannot import that module, so the digest of the validated
file arrives as ``--config-sha256`` and is written into every checkpoint sidecar. A resume whose sidecar digest differs exits with code 2.

A checkpoint is two files: ``checkpoints/model_<it>.pt`` (tensors only: the actor state dict under ``model_state_dict`` with the keys
``actor.<i>.weight``, the observation normaliser and the counters, as ``s60_export`` reads it) and ``checkpoints/full/model_<it>.pt`` (the whole
PPO state, for ``--resume``), plus ``model_<it>.json`` (iteration, configuration digest, environments).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

from pitstudio_isaaclab import runtime, tasks

IL1, IL2 = tasks.IL1_TASK, tasks.IL2_TASK
ACTOR_KEYS = (("mlp.0.weight", "actor.0.weight"), ("mlp.0.bias", "actor.0.bias"), ("mlp.2.weight", "actor.2.weight"), ("mlp.2.bias", "actor.2.bias"), ("mlp.4.weight", "actor.4.weight"), ("mlp.4.bias", "actor.4.bias"))


def _fail(code: int, message: str) -> int:
    runtime.emit({"exit_code": code, "error": message, "iterations_completed": 0, "checkpoints": []})
    return code


def runner_cfg(params: dict[str, Any]) -> Any:
    from isaaclab_rl.rsl_rl import RslRlMLPModelCfg, RslRlOnPolicyRunnerCfg, RslRlPpoAlgorithmCfg

    t = params["training"]
    return RslRlOnPolicyRunnerCfg(
        num_steps_per_env=int(t["steps_per_env"]), max_iterations=int(t["iterations"]), save_interval=int(t["checkpoint_every"]), experiment_name=params["task"],
        actor=RslRlMLPModelCfg(hidden_dims=list(t["hidden_units"]), activation="elu", obs_normalization=True, distribution_cfg=RslRlMLPModelCfg.GaussianDistributionCfg(init_std=1.0)),
        critic=RslRlMLPModelCfg(hidden_dims=list(t["hidden_units"]), activation="elu", obs_normalization=True),
        algorithm=RslRlPpoAlgorithmCfg(
            value_loss_coef=1.0, use_clipped_value_loss=True, clip_param=float(t["clip_ratio"]), entropy_coef=0.005, num_learning_epochs=5, num_mini_batches=4,
            learning_rate=1.0e-3, schedule="adaptive", gamma=float(t["gamma"]), lam=float(t["gae_lambda"]), desired_kl=0.01, max_grad_norm=1.0,
        ),
    )  # fmt: skip


class Trainer:
    """rsl_rl PPO driven one iteration at a time (the runner's own loop, with the hooks the stage needs)."""

    def __init__(self, env: Any, params: dict[str, Any], device: str) -> None:
        from rsl_rl.runners import OnPolicyRunner

        from isaaclab_rl.rsl_rl import RslRlVecEnvWrapper, handle_deprecated_rsl_rl_cfg
        import importlib.metadata as metadata

        cfg = handle_deprecated_rsl_rl_cfg(runner_cfg(params), metadata.version("rsl-rl-lib"))
        self.env = RslRlVecEnvWrapper(env, clip_actions=None)
        self.runner = OnPolicyRunner(self.env, cfg.to_dict(), log_dir=None, device=device)
        self.alg = self.runner.alg
        self.steps = int(params["training"]["steps_per_env"])
        self.device = device
        self.obs = self.env.get_observations().to(device)
        self.iteration = 0
        self.last_loss: dict[str, float] = {}

    def train_iteration(self, _it: int) -> None:
        import torch

        self.alg.train_mode()
        with torch.inference_mode():
            for _ in range(self.steps):
                actions = self.alg.act(self.obs)
                obs, rewards, dones, extras = self.env.step(actions.to(self.env.device))
                self.obs = obs.to(self.device)
                self.alg.process_env_step(self.obs, rewards.to(self.device), dones.to(self.device), extras)
            self.alg.compute_returns(self.obs)
        loss = self.alg.update()
        self.last_loss = {k: float(v) for k, v in loss.items()}
        self.iteration += 1

    def counters(self) -> dict[str, int]:
        import torch

        opt = self.alg.optimizer.state_dict()["state"]
        steps = max((int(float(v["step"])) for v in opt.values() if "step" in v), default=0)
        norm = self.alg.get_policy().obs_normalizer
        count = int(norm.count) if hasattr(norm, "count") else 0
        del torch
        return {"iteration": self.iteration, "optimiser_steps": steps, "normaliser_count": count}

    def save(self, path: Path) -> None:
        import torch

        path.parent.mkdir(parents=True, exist_ok=True)
        actor = self.alg.get_policy()
        sd = actor.state_dict()
        norm = actor.obs_normalizer
        export = {"model_state_dict": {new: sd[old].detach().cpu() for old, new in ACTOR_KEYS}, "iteration": self.iteration, **self.counters()}
        export["obs_normalizer"] = {"mean": norm.mean.detach().cpu().reshape(-1), "var": (norm.std.detach().cpu().reshape(-1)) ** 2}
        torch.save(export, path)
        full = self.alg.save()
        full["iter"] = self.iteration
        full["obs_normalizer"] = {k: v.detach().cpu() for k, v in actor.obs_normalizer.state_dict().items()}
        full_dir = path.parent / "full"
        full_dir.mkdir(exist_ok=True)
        torch.save(full, full_dir / path.name)

    def load(self, path: Path) -> None:
        import torch

        state = torch.load(path.parent / "full" / path.name, weights_only=False, map_location=self.device)
        self.alg.load(state, None, True)
        self.iteration = int(state["iter"])
        self.runner.current_learning_iteration = self.iteration


def build_env(task: str, params: dict[str, Any], *, num_envs: int, device: str, work: Path, seed: int) -> tuple[Any, dict[str, Any]]:
    if task == IL1:
        from pitstudio_isaaclab import il1_env

        ctx = tasks.il1_context(params, mode="train", work=work)
        il1_env.CONTEXT = ctx
        cfg = il1_env.make_cfg(ctx, Path(ctx.extras["usd"]), num_envs=num_envs, device=device, seed=seed)
        return il1_env.HaulTruckRampEnv(cfg), ctx.extras
    if task == IL2:
        from pitstudio_isaaclab import il2_env

        ctx = tasks.il2_context(params, mode="train", work=work)
        il2_env.CONTEXT = ctx
        cfg = il2_env.make_cfg(ctx, Path(ctx.extras["usd"]), num_envs=num_envs, device=device, seed=seed)
        return il2_env.ExcavatorDigEnv(cfg), ctx.extras
    raise SystemExit(f"unknown task {task!r}")


def _device_used_mb() -> float:
    import torch

    free, total = torch.cuda.mem_get_info()
    return (total - free) / (1024.0 * 1024.0)


def _checkpoints(out: Path) -> list[tuple[int, Path]]:
    import re

    found = []
    for p in (out / "checkpoints").glob("model_*.pt"):
        m = re.search(r"model_(\d+)\.pt$", p.name)
        if m:
            found.append((int(m.group(1)), p))
    return sorted(found)


def run(args: argparse.Namespace) -> dict[str, Any]:
    import torch
    from isaaclab.app import launch_simulation

    params = tasks.load_json(args.params)
    if params.get("task") != args.task:
        return {"exit_code": 2, "error": f"/task: the file declares {params.get('task')!r}, the command asks for {args.task!r}", "iterations_completed": 0, "checkpoints": []}
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    t_cfg = params["training"]
    total = int(args.max_iterations if args.max_iterations is not None else t_cfg["iterations"])
    every = int(args.checkpoint_every if args.checkpoint_every is not None else t_cfg["checkpoint_every"])
    num_envs = int(args.num_envs if args.num_envs is not None else t_cfg["num_envs"])
    digest = args.config_sha256 or "unvalidated"
    device = args.device
    start = 0
    resume = Path(args.resume) if args.resume else None
    if resume is not None:
        side = resume.with_suffix(".json")
        if not resume.is_file() or not side.is_file():
            return {"exit_code": 2, "error": f"checkpoint {resume.name}: the file or its sidecar is missing", "iterations_completed": 0, "checkpoints": []}
        meta = json.loads(side.read_text(encoding="utf-8"))
        if meta["task_config_sha256"] != digest:
            return {"exit_code": 2, "error": f"task_config_sha256 of checkpoint {resume.name} ({meta['task_config_sha256']}) differs from the current configuration ({digest})", "iterations_completed": 0, "checkpoints": []}
        start = int(meta["iteration"])
    work = out / "work"
    os.environ["PITSTUDIO_TMP"] = str(work)
    os.environ["ISAACSIM_ASSET_ROOT"] = str(runtime.local_asset_root(work))
    versions = runtime.lock_versions()
    versions["cuda"] = torch.version.cuda or "none"
    manifest: dict[str, Any] = {
        "stage": "st60_il_train", "task": args.task, "policy": params["policy"], "versions": versions, "performance": runtime.performance_marker(), "fixture": False,
        "task_config_sha256": digest, "num_envs": num_envs, "oom_fallback": None, "stopped_by_budget": False, "failed": None, "device": device,
        "ppo": {"hidden_units": t_cfg["hidden_units"], "gamma": t_cfg["gamma"], "gae_lambda": t_cfg["gae_lambda"], "clip_ratio": t_cfg["clip_ratio"], "steps_per_env": t_cfg["steps_per_env"]},
        "approximations": [
            "light vehicles are kinematic footprints, not physics bodies; contact is footprint overlap",
            "contact of a non-wheel truck link with the terrain is approximated by a chassis tilt beyond 35 degrees from the road plane",
        ],
    }  # fmt: skip
    written: list[Path] = []
    peak_mb = 0.0
    budget_s = float(params["budget"]["gpu_hours"]) * 3600.0
    t0 = time.perf_counter()
    session = runtime.gpu_session() if device != "cpu" else None
    guard = session.__enter__() if session is not None else None
    try:
        simulation: Any = None
        trainer: Any = None
        done = start

        sim_args = argparse.Namespace(device=device, headless=True)
        # one simulation context per environment set (a halved set after an out-of-memory error needs a fresh one)
        def open_sim(envs: int) -> tuple[Any, Any]:
            if args.task == IL1:
                from pitstudio_isaaclab import il1_env

                tmp_ctx = tasks.il1_context(params, mode="train", work=work)
                il1_env.CONTEXT = tmp_ctx
                cfg = il1_env.make_cfg(tmp_ctx, Path(tmp_ctx.extras["usd"]), num_envs=envs, device=device, seed=int(params["seeds"]["train"]["start"]))
            else:
                from pitstudio_isaaclab import il2_env

                tmp_ctx = tasks.il2_context(params, mode="train", work=work)
                il2_env.CONTEXT = tmp_ctx
                cfg = il2_env.make_cfg(tmp_ctx, Path(tmp_ctx.extras["usd"]), num_envs=envs, device=device, seed=int(params["seeds"]["train"]["start"]))
            ctxm = launch_simulation(cfg, sim_args)
            ctxm.__enter__()
            manifest["extras"] = tmp_ctx.extras
            env = (il1_env.HaulTruckRampEnv(cfg) if args.task == IL1 else il2_env.ExcavatorDigEnv(cfg))
            return ctxm, env

        simulation, env = open_sim(num_envs)
        trainer = Trainer(env, params, device)
        if resume is not None:
            trainer.load(resume)
        done = start
        while done < total:
            try:
                trainer.train_iteration(done + 1)
            except Exception as exc:  # noqa: BLE001
                is_oom = type(exc).__name__ == "OutOfMemoryError" or "out of memory" in str(exc).lower()
                if not is_oom:
                    raise
                half = num_envs // 2
                if manifest["oom_fallback"] is not None or half < 1:
                    manifest["failed"] = "oom"
                    break
                last = _checkpoints(out)
                resumed_from = last[-1][0] if last else 0
                manifest["oom_fallback"] = {"from": num_envs, "to": half, "at_iteration": done + 1, "resumed_from": resumed_from}
                num_envs = half
                manifest["num_envs"] = num_envs
                env.close()
                torch.cuda.empty_cache()
                simulation.__exit__(None, None, None)
                simulation, env = open_sim(num_envs)
                trainer = Trainer(env, params, device)
                if last:
                    trainer.load(last[-1][1])
                done = resumed_from
                continue
            done += 1
            if device != "cpu":
                peak_mb = max(peak_mb, _device_used_mb())
                guard.check()
            if done % every == 0 or done == total:
                path = out / "checkpoints" / f"model_{done}.pt"
                trainer.save(path)
                path.with_suffix(".json").write_text(json.dumps({"iteration": done, "task_config_sha256": digest, "num_envs": num_envs}, sort_keys=True), encoding="utf-8")
                if path not in written:
                    written.append(path)
            if time.perf_counter() - t0 > budget_s:
                manifest["stopped_by_budget"] = True
                break
        state = trainer.counters() if trainer is not None else {"iteration": done, "optimiser_steps": 0, "normaliser_count": 0}
        manifest["state"] = state
        manifest["last_loss"] = trainer.last_loss if trainer is not None else {}
        env.close()
        simulation.__exit__(None, None, None)
    finally:
        if session is not None:
            session.__exit__(None, None, None)
    hours = (time.perf_counter() - t0) / 3600.0
    manifest["gpu_hours"] = hours
    manifest["telemetry"] = {"max_mem_used_mb": peak_mb, "source": "torch.cuda.mem_get_info, device total minus free, polled every iteration"}
    manifest["checkpoints"] = [p.name for p in written]
    manifest["kit_modules"] = runtime.kit_modules()
    mpath = out / "manifest.json"
    mpath.write_text(json.dumps(manifest, indent=2, default=str), encoding="utf-8")
    return {
        "exit_code": 1 if manifest["failed"] else 0, "iterations_completed": int(done), "checkpoints": [p.name for p in written], "state": state, "num_envs": num_envs,
        "peak_vram_gb": peak_mb / 1024.0, "gpu_hours": hours, "manifest": str(mpath), "oom_fallback": manifest["oom_fallback"],
    }  # fmt: skip


def dry_run(args: argparse.Namespace) -> dict[str, Any]:
    """CUDA check, imports, the files of the task and its configuration; no CUDA work and no environment (the job's --dry-run)."""
    device = runtime.require_cuda() if args.device != "cpu" else "cpu"
    params = tasks.load_json(args.params)
    guard = runtime.check_guard_import()
    from isaaclab_rl.rsl_rl import RslRlVecEnvWrapper  # noqa: F401
    from rsl_rl.runners import OnPolicyRunner  # noqa: F401

    cfg = runner_cfg(params)
    files = {"machine": (tasks.MACHINES / ("haul-truck-cat793f-class.json" if args.task == IL1 else "excavator-110t-class.json")).is_file(), "envelope": (tasks.MACHINES / "envelope-cat793f-class.json").is_file()}
    road = tasks.data_root() / tasks.ROAD_NETWORK if args.task == IL1 else None
    return {
        "status": "dry-run-ok", "task": args.task, "device": device, "versions": runtime.lock_versions(), "guard": guard, "files": files,
        "road_network_present": bool(road and road.is_file()) if road else None, "actor_hidden": list(cfg.actor.hidden_dims), "steps_per_env": cfg.num_steps_per_env,
        "kit_modules": runtime.kit_modules(),
    }  # fmt: skip


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task", required=True, choices=[IL1, IL2])
    parser.add_argument("--params", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--max-iterations", type=int, default=None)
    parser.add_argument("--checkpoint-every", type=int, default=None)
    parser.add_argument("--resume", type=Path, default=None)
    parser.add_argument("--num-envs", type=int, default=None)
    parser.add_argument("--device", default="cuda:0")
    parser.add_argument("--config-sha256", default=None)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = dry_run(args) if args.dry_run else run(args)
    except SystemExit as exc:
        return _fail(2 if not isinstance(exc.code, int) else exc.code, str(exc.code))
    runtime.emit(result)
    return int(result.get("exit_code", 0 if result.get("status") == "dry-run-ok" else 1))


if __name__ == "__main__":
    sys.exit(main())
