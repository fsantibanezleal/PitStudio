# ruff: noqa: E501
"""The training stage of learned dispatch (`s30_train`; FR-007-26, FR-007-27, FR-007-28, NFR-007-05): PPO with time-delta GAE over the
vectorised environment for M4 (shared MLP) and M5 (dense attention).

A run is `iterations` PPO iterations in blocks of `block_iters`. After every block it writes `checkpoints/block_<k>.pt` (model, optimiser,
metrics, batch, fallbacks) and rewrites `train-manifest.json`; `resume=True` continues from the last checkpoint and the final state is
bitwise the uninterrupted state, because every random number of an iteration comes from a generator seeded by (seed, iteration) and the
environment copies are seeded from the training pool by (iteration, copy), so nothing but the checkpoint carries over.
A CUDA out-of-memory error halves the batch (at most `oom_fallbacks` times, each recorded); one more stops the stage with the log tail.
"""

from __future__ import annotations

import contextlib
import copy
import hashlib
import json
import math
import sys
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import torch

from ..haulage.errors import (
    InvalidEnvConfig,  # noqa: F401  (re-exported for callers that catch the environment's errors)
)
from . import env as env_module
from .gae import compute_gae
from .policies import AttentionPolicy, MlpPolicy
from .seeds import check_seed_leak
from .seeds import test_seeds as preregistered_seeds

try:  # the stage helper lives in the runner's folder; the stage environments reach it through their path
    import pitstudio_stagekit as _stagekit
except ImportError:
    sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "src" / "pitstudio" / "runner" / "stagekit"))
    import pitstudio_stagekit as _stagekit  # type: ignore[no-redef]

ARCHS = ("m4", "m5")
LOG_TAIL = 20


class OutOfMemoryError(RuntimeError):
    """CUDA out of memory with no fallback left (FR-007-27). The stage helper maps this class name to the error class `oom`."""

    def __init__(self, message: str, log_tail: list[str]) -> None:
        super().__init__(message)
        self.log_tail = list(log_tail)


@dataclass
class TrainConfig:
    arch: str
    bundle: dict
    iterations: int
    block_iters: int
    batch: int
    seed_pool: Sequence[int]
    decisions_per_iter: int = 32
    epochs: int = 1
    lr: float = 3e-4
    gamma: float = 0.99
    lam: float = 0.95
    clip: float = 0.2
    seed: int = 0
    val_seed_pool: Sequence[int] = ()
    test_seeds: Sequence[int] | None = None
    dt_s: float = 10.0
    device: str = "cpu"
    oom_fallbacks: int = 2
    ent_coef: float = 0.01
    vf_coef: float = 0.5
    minibatch: int = 4096
    max_grad_norm: float = 0.5
    policy_kwargs: dict = field(default_factory=dict)
    extra_bundles: Sequence[
        dict
    ] = ()  # further scenarios (e.g. other fleet sizes); iteration k trains on bundle k mod (1 + len(extra_bundles))


@dataclass
class TrainResult:
    model_state: dict[str, torch.Tensor]
    metrics: list[dict]
    manifest: dict
    blocks_done: int


class RealBackend:
    """The real device: the `gpu0.compute` lock is held by the runner (checked by `require_lock`), nothing is probed per iteration."""

    def __init__(self, device: str) -> None:
        self.device = device

    def lock(self) -> contextlib.AbstractContextManager:
        return contextlib.nullcontext()

    def check(self, iteration: int, batch: int) -> None:
        return None


def _is_int(x: Any) -> bool:
    return isinstance(x, int) and not isinstance(x, bool)


def _validate(cfg: TrainConfig) -> None:
    if cfg.arch not in ARCHS:
        raise ValueError(f"arch must be one of {ARCHS}, got {cfg.arch!r}")
    for name in ("iterations", "block_iters", "batch", "decisions_per_iter", "epochs", "minibatch"):
        v = getattr(cfg, name)
        if not _is_int(v) or v < 1:
            raise ValueError(f"{name} must be an integer >= 1, got {v!r}")
    if cfg.iterations % cfg.block_iters:
        raise ValueError(f"block_iters {cfg.block_iters} must divide iterations {cfg.iterations}")
    if not _is_int(cfg.oom_fallbacks) or cfg.oom_fallbacks < 0 or not _is_int(cfg.seed) or not 0 <= cfg.seed < 2**63:
        raise ValueError("oom_fallbacks must be an integer >= 0 and seed an integer in [0, 2^63)")
    for name in ("lr", "clip", "ent_coef", "vf_coef", "max_grad_norm"):
        v = getattr(cfg, name)
        if (
            isinstance(v, bool)
            or not isinstance(v, (int, float))
            or not math.isfinite(v)
            or v < 0
            or (name in ("lr", "clip") and v == 0)
        ):
            raise ValueError(f"{name} must be a finite number >= 0 (> 0 for lr and clip), got {v!r}")
    for name in ("gamma", "lam"):
        v = getattr(cfg, name)
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not 0.0 < v <= 1.0:
            raise ValueError(f"{name} must be in (0, 1], got {v!r}")
    if len(cfg.seed_pool) < 1 or not all(_is_int(s) and 0 <= s < 2**63 for s in (*cfg.seed_pool, *cfg.val_seed_pool)):
        raise ValueError("seed_pool needs at least one integer seed in [0, 2^63)")


def _derive(seed: int, iteration: int, purpose: str) -> int:
    return (
        int.from_bytes(hashlib.sha256(f"pitstudio/a1/train/{seed}/{iteration}/{purpose}".encode()).digest()[:8], "big")
        >> 1
    )


def _make_policy(cfg: TrainConfig) -> torch.nn.Module:
    cls = MlpPolicy if cfg.arch == "m4" else AttentionPolicy
    return cls(seed=cfg.seed, **cfg.policy_kwargs)


def _cpu_state(module: torch.nn.Module) -> dict[str, torch.Tensor]:
    return {k: v.detach().cpu().clone() for k, v in module.state_dict().items()}


def _hash(cfg: TrainConfig) -> str:
    keys = (
        "arch",
        "iterations",
        "block_iters",
        "batch",
        "decisions_per_iter",
        "epochs",
        "lr",
        "gamma",
        "lam",
        "clip",
        "seed",
        "dt_s",
        "ent_coef",
        "vf_coef",
        "minibatch",
    )
    blob = json.dumps(
        {k: getattr(cfg, k) for k in keys} | {"pool": list(cfg.seed_pool), "policy": cfg.policy_kwargs}, sort_keys=True
    )
    return hashlib.sha256(blob.encode()).hexdigest()


def _rollout(policy, env_cfg, cfg: TrainConfig, batch: int, iteration: int, dev: torch.device, beat=None):
    pool = list(cfg.seed_pool)
    seeds = [pool[(iteration * batch + b) % len(pool)] for b in range(batch)]
    env = env_module.VectorEnv(env_cfg, batch=batch, seeds=seeds, device=str(dev))
    gen = torch.Generator(device=dev)
    gen.manual_seed(_derive(cfg.seed, iteration, "actions"))
    res = env.reset()
    keys = ("truck", "target", "truck_mask", "target_mask")
    obs_log: dict[str, list] = {k: [] for k in keys}
    act, logp, val, rew, valid, done_after, t_dec, t_next = [], [], [], [], [], [], [], []
    H = env_cfg.horizon_s
    with torch.no_grad():
        for step_no in range(cfg.decisions_per_iter):
            if beat is not None and step_no % 16 == 0:
                beat()
            live = ~res.done
            if not bool(live.any()):
                break
            logits, value = policy(*(res.obs[k] for k in keys))
            logp_all = torch.log_softmax(logits, dim=-1)
            p = torch.where(res.obs["target_mask"], logp_all.exp(), torch.zeros_like(logp_all))
            p[~live, 0] = 1.0  # a finished copy has no valid target: any action is ignored
            a = torch.multinomial(p, 1, generator=gen).squeeze(1)
            for k in keys:
                obs_log[k].append(res.obs[k])
            act.append(a)
            logp.append(torch.where(live, logp_all.gather(1, a.unsqueeze(1)).squeeze(1), torch.zeros_like(value)))
            val.append(value)
            valid.append(live)
            t_dec.append(res.info["time_s"].clone())
            res = env.step(a)
            rew.append(res.reward)
            done_after.append(res.done & live)
            t_next.append(torch.where(res.done, torch.full_like(res.info["time_s"], H), res.info["time_s"]))
        bootstrap = torch.zeros_like(val[-1]) if val else torch.zeros(batch, device=dev)
        if val:
            live = ~res.done
            _, v_last = policy(*(res.obs[k] for k in keys))
            bootstrap = torch.where(live, v_last, torch.zeros_like(v_last))
    if not act:
        return None
    stack = lambda xs: torch.stack(xs, dim=1)  # noqa: E731  [B, T, ...]
    out = {k: stack(obs_log[k]) for k in keys}
    out.update(
        action=stack(act), logp=stack(logp), value=stack(val), reward=stack(rew), valid=stack(valid), done=stack(done_after), bootstrap=bootstrap,
        t=stack(t_dec), t_next=stack(t_next), tonnes=env.tonnes.clone(),
    )  # fmt: skip
    return out


def _update(policy, opt, roll, cfg: TrainConfig, iteration: int, dev: torch.device) -> dict[str, float]:
    valid = roll["valid"]
    ticks = ((roll["t_next"] - roll["t"]) / cfg.dt_s).clamp_min(1e-6)
    rewards = torch.where(valid, roll["reward"], torch.zeros_like(roll["reward"]))
    values = torch.cat([roll["value"], roll["bootstrap"].unsqueeze(1)], dim=1)
    dt = torch.where(valid, ticks, torch.ones_like(ticks)).to(rewards.dtype)
    adv, ret = compute_gae(rewards, values, dt, cfg.gamma, cfg.lam, dones=roll["done"] | ~valid)
    idx = valid.flatten().nonzero().squeeze(1)
    n = int(idx.numel())
    flat = {k: roll[k].flatten(0, 1)[idx] for k in ("truck", "target", "truck_mask", "target_mask", "action", "logp")}
    a_flat, r_flat = adv.flatten()[idx], ret.flatten()[idx]
    a_flat = (a_flat - a_flat.mean()) / a_flat.std().clamp_min(1e-8) if n > 1 else a_flat
    gen = torch.Generator(device=dev)
    gen.manual_seed(_derive(cfg.seed, iteration, "shuffle"))
    stats = {"loss": 0.0, "policy_loss": 0.0, "value_loss": 0.0, "entropy": 0.0}
    steps = 0
    for _ in range(cfg.epochs):
        order = torch.randperm(n, generator=gen, device=dev)
        for start in range(0, n, cfg.minibatch):
            mb = order[start : start + cfg.minibatch]
            logits, value = policy(
                flat["truck"][mb], flat["target"][mb], flat["truck_mask"][mb], flat["target_mask"][mb]
            )
            logp_all = torch.log_softmax(logits, dim=-1)
            new_logp = logp_all.gather(1, flat["action"][mb].unsqueeze(1)).squeeze(1)
            ratio = torch.exp(new_logp - flat["logp"][mb])
            a = a_flat[mb]
            pol = -torch.minimum(ratio * a, ratio.clamp(1 - cfg.clip, 1 + cfg.clip) * a).mean()
            vloss = 0.5 * ((value - r_flat[mb]) ** 2).mean()
            probs = logp_all.exp()
            entropy = -(probs * logp_all).sum(dim=-1).mean()
            loss = pol + cfg.vf_coef * vloss - cfg.ent_coef * entropy
            opt.zero_grad(set_to_none=True)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(policy.parameters(), cfg.max_grad_norm)
            opt.step()
            for k, v in (("loss", loss), ("policy_loss", pol), ("value_loss", vloss), ("entropy", entropy)):
                stats[k] += float(v.detach())
            steps += 1
    stats = {k: v / max(steps, 1) for k, v in stats.items()}
    stats["decisions"] = float(n)
    stats["tonnes_mean"] = float(roll["tonnes"].mean())
    return stats


def _write_manifest(out_dir: Path, manifest: dict) -> None:
    (out_dir / "train-manifest.json").write_text(json.dumps(manifest, indent=1) + "\n", encoding="utf-8", newline="\n")


def train(
    cfg: TrainConfig, *, out_dir: Path, backend: Any = None, resume: bool = False, max_blocks: int | None = None
) -> TrainResult:
    """Run (or resume) the training stage; see the module docstring."""
    _validate(cfg)
    if max_blocks is not None and (not _is_int(max_blocks) or max_blocks < 1):
        raise ValueError(f"max_blocks must be an integer >= 1 or None, got {max_blocks!r}")
    device = backend.device if backend is not None else cfg.device
    if device == "cuda" or str(device).startswith("cuda"):
        _stagekit.require_lock("compute", 0)  # before anything touches CUDA
    tests = list(cfg.test_seeds) if cfg.test_seeds is not None else preregistered_seeds(30)
    check_seed_leak(cfg.seed_pool, cfg.val_seed_pool, tests)
    if backend is None:
        if str(device).startswith("cuda") and not torch.cuda.is_available():
            raise RuntimeError("device cuda requested but no CUDA device is available")
        backend = RealBackend(device)
    out_dir = Path(out_dir)
    env_cfgs = [env_module.EnvConfig.from_bundle(b, dt_s=cfg.dt_s) for b in (cfg.bundle, *cfg.extra_bundles)]
    ckpt_dir = out_dir / "checkpoints"
    dev = torch.device(device)
    fixture = cfg.bundle.get("fixture") is True
    cfg_hash = _hash(cfg)

    policy = _make_policy(cfg).to(dev)
    opt = torch.optim.Adam(policy.parameters(), lr=cfg.lr, eps=1e-5)
    done_iters, batch, metrics, fallbacks, checkpoints = 0, cfg.batch, [], [], []
    last = None
    if resume and ckpt_dir.is_dir():
        found = sorted(ckpt_dir.glob("block_*.pt"), key=lambda p: int(p.stem.split("_")[1]))
        last = found[-1] if found else None
    if last is not None:
        ck = torch.load(last, map_location=dev, weights_only=False)
        if ck["config_hash"] != cfg_hash:
            raise ValueError(f"{last.name} was written by another configuration; refusing to resume")
        policy.load_state_dict(ck["model"])
        opt.load_state_dict(ck["optimizer"])
        done_iters, batch, metrics, fallbacks = ck["iteration"], ck["batch"], list(ck["metrics"]), list(ck["fallbacks"])
        checkpoints = [
            f"checkpoints/{p.name}"
            for p in sorted(ckpt_dir.glob("block_*.pt"), key=lambda p: int(p.stem.split("_")[1]))
        ]
    log: list[str] = [f"start arch={cfg.arch} device={device} iterations={cfg.iterations} resume_from={done_iters}"]

    def manifest() -> dict:
        return {
            "arch": cfg.arch, "iterations": cfg.iterations, "block_iters": cfg.block_iters, "batch_initial": cfg.batch, "batch_final": batch,
            "fallbacks": fallbacks, "checkpoints": checkpoints, "fixture": fixture, "device": str(device), "seed": cfg.seed,
            "iterations_done": done_iters, "config_hash": cfg_hash,
        }  # fmt: skip

    blocks_this_call = 0
    out_dir.mkdir(parents=True, exist_ok=True)
    with backend.lock():
        while done_iters < cfg.iterations:
            if max_blocks is not None and blocks_this_call >= max_blocks:
                break
            for _ in range(cfg.block_iters):
                it = done_iters + 1
                snapshot = (copy.deepcopy(policy.state_dict()), copy.deepcopy(opt.state_dict()))
                while True:
                    try:
                        backend.check(it, batch)
                        roll = _rollout(
                            policy,
                            env_cfgs[(it - 1) % len(env_cfgs)],
                            cfg,
                            batch,
                            it,
                            dev,
                            getattr(backend, "heartbeat", None),
                        )
                        stats = (
                            _update(policy, opt, roll, cfg, it, dev)
                            if roll is not None
                            else {
                                "loss": 0.0,
                                "policy_loss": 0.0,
                                "value_loss": 0.0,
                                "entropy": 0.0,
                                "decisions": 0.0,
                                "tonnes_mean": 0.0,
                            }
                        )
                        break
                    except torch.OutOfMemoryError:
                        policy.load_state_dict(snapshot[0])
                        opt.load_state_dict(snapshot[1])
                        if len(fallbacks) >= cfg.oom_fallbacks or batch <= 1:
                            log.append(f"iteration {it} batch {batch}: CUDA out of memory, no fallback left")
                            _write_manifest(out_dir, manifest())
                            raise OutOfMemoryError(
                                f"CUDA out of memory at iteration {it} with batch {batch} after {len(fallbacks)} fallback(s); log tail: "
                                + " | ".join(log[-5:]),
                                log[-LOG_TAIL:],
                            ) from None
                        fallbacks.append(
                            {"iteration": it, "from_batch": batch, "to_batch": batch // 2, "reason": "oom"}
                        )
                        log.append(f"iteration {it}: CUDA out of memory, batch {batch} -> {batch // 2}")
                        batch //= 2
                metrics.append({"iteration": it, "batch": batch, **stats})
                done_iters = it
                log.append(
                    f"iteration {it} batch {batch} loss {stats['loss']:.6f} tonnes_mean {stats['tonnes_mean']:.1f}"
                )
            block = done_iters // cfg.block_iters
            name = f"block_{block}.pt"
            ckpt_dir.mkdir(parents=True, exist_ok=True)
            torch.save(
                {"model": _cpu_state(policy) if str(dev) == "cpu" else copy.deepcopy(policy.state_dict()), "optimizer": opt.state_dict(), "iteration": done_iters, "batch": batch,
                 "fallbacks": fallbacks, "metrics": metrics, "fixture": fixture, "config_hash": cfg_hash, "config": {k: v for k, v in asdict(cfg).items() if k not in ("bundle", "extra_bundles")}, "arch": cfg.arch},
                ckpt_dir / name,
            )  # fmt: skip
            checkpoints.append(f"checkpoints/{name}")
            blocks_this_call += 1
            _write_manifest(out_dir, manifest())
    if not (out_dir / "train-manifest.json").exists() or (last is not None and blocks_this_call == 0):
        _write_manifest(out_dir, manifest())
    return TrainResult(_cpu_state(policy), metrics, manifest(), done_iters // cfg.block_iters)
