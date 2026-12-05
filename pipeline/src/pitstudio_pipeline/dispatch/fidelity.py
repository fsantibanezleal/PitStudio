# ruff: noqa: E501
"""The environment fidelity gate of learned dispatch (SC-007-04): before training is accepted, the vectorised environment must reproduce the
reference DES under the four classical rules. For `fixed`, `nearest`, `sptf` and `sq` the mean t/h of the environment must be within 3 % of
the mean t/h of the reference DES in fast mode over at least 30 seeds. The environment has no traffic layer, so the same environment
result is also set against the reference DES in traffic mode and that gap is reported, never gated.
"""

from __future__ import annotations

import json
import math
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import torch

from ..haulage.errors import HaulError
from .env import EnvConfig, VectorEnv

BASELINES = ("fixed", "nearest", "sptf", "sq")
MIN_SEEDS = 30
# target-token columns (DC-007-04): queued / 40, inbound / 40, time until free (h), backlog (h), mean service (h), ETA of the deciding truck (h)
_Q, _IN, _FREE, _BACKLOG, _SERVICE, _ETA = 1, 2, 3, 4, 5, 6


class EnvFidelityError(HaulError):
    """The environment is not faithful enough to the reference DES to train on (SC-007-04)."""


def _lex_choice(keys: Sequence[torch.Tensor], valid: torch.Tensor) -> torch.Tensor:
    """Per row the valid target with the smallest key tuple, ties by the lowest slot (the engine's `min` over nodes in ascending order)."""
    cand = valid.clone()
    inf = torch.full_like(keys[0], torch.inf)
    for k in keys:
        masked = torch.where(cand, k, inf)
        cand = cand & (masked == masked.min(dim=1, keepdim=True).values)
    return torch.argmax(cand.to(torch.int8), dim=1)


def baseline_actions(name: str, obs: dict[str, torch.Tensor], deciding_home: torch.Tensor) -> torch.Tensor:
    """The classical rule `name` of FR-007-15 written over the environment's observation. `deciding_home` is the target slot of
    each deciding truck's start loader."""
    t, valid = obs["target"], obs["target_mask"]
    eta, slot = t[..., _ETA].to(torch.float64), torch.arange(t.shape[1], device=t.device).expand_as(valid)
    if name == "nearest":
        return _lex_choice([eta], valid)
    queue = (t[..., _Q] + t[..., _IN]).to(torch.float64) * 40.0
    if name == "sq":
        return _lex_choice([queue, eta], valid)
    if name == "sptf":
        backlog = t[..., _FREE].to(torch.float64) + queue * t[..., _SERVICE].to(torch.float64)
        return _lex_choice([eta + torch.clamp(backlog - eta, min=0.0)], valid)
    if name == "fixed":
        home = valid.gather(1, deciding_home.unsqueeze(1)).squeeze(1)
        lowest = _lex_choice([slot.to(torch.float64)], valid)
        return torch.where(home, deciding_home, lowest)
    raise ValueError(f"unknown classical dispatcher {name!r}")


def run_env_baseline(
    bundle: dict, name: str, seeds: Sequence[int], *, dt_s: float = 10.0, device: str = "cpu"
) -> list[float]:
    """t/h of one environment copy per seed under the classical rule `name`: tonnes dumped by the horizon over the horizon in hours."""
    if not isinstance(name, str) or name not in BASELINES:
        raise ValueError(f"name must be one of {BASELINES}, got {name!r}")
    cfg = EnvConfig.from_bundle(bundle, dt_s=dt_s)
    env = VectorEnv(cfg, batch=len(seeds), seeds=list(seeds), device=device)
    res = env.reset()
    while not bool(res.done.all()):
        home = env.start_slot[res.info["deciding"]]
        res = env.step(baseline_actions(name, res.obs, home))
    return [float(x) / (cfg.horizon_s / 3600.0) for x in res.info["tonnes"].cpu()]


def _default_des_runner(bundle: dict, dispatcher: str, mode: str, seed: int) -> float:
    """t/h of one run of the pinned reference engine through the adapter, with the dispatcher and the mode of the call."""
    from ..haulage.adapter import run_shift

    b = {**bundle, "dispatcher": {"id": dispatcher}, "mode": mode}
    with tempfile.TemporaryDirectory(prefix="pitstudio-fidelity-") as tmp:
        path = Path(tmp) / "bundle.json"
        path.write_text(json.dumps(b), encoding="utf-8")
        res = run_shift(path, seed=seed)
    return float(res.trace["results"]["tonnes_t"]) / (bundle["horizon_s"] / 3600.0)


def _gap(env_th: float, des_th: float) -> float:
    if not math.isfinite(des_th) or des_th <= 0:
        raise ValueError(f"the reference DES throughput must be finite and > 0, got {des_th!r}")
    return abs(env_th - des_th) / des_th


def fidelity_report(
    bundle: dict,
    *,
    seeds: Sequence[int],
    dispatchers: Sequence[str] = BASELINES,
    tolerance: float = 0.03,
    des_runner: Callable[[dict, str, str, int], float] | None = None,
    dt_s: float = 10.0,
) -> dict[str, Any]:
    """The `s30_train` pre-check report; see the module docstring. Arguments are validated before any run."""
    seeds = list(seeds)
    if len(seeds) < MIN_SEEDS:
        raise ValueError(f"at least {MIN_SEEDS} seeds are required, got {len(seeds)}")
    if len(set(seeds)) != len(seeds):
        raise ValueError("seeds must be distinct")
    if (
        isinstance(tolerance, bool)
        or not isinstance(tolerance, (int, float))
        or not math.isfinite(tolerance)
        or not 0.0 < tolerance < 1.0
    ):
        raise ValueError(f"tolerance must be in (0, 1), got {tolerance!r}")
    names = list(dispatchers)
    if not names or len(set(names)) != len(names) or any(not isinstance(n, str) or n not in BASELINES for n in names):
        raise ValueError(f"dispatchers must be a non-empty set without repeats from {BASELINES}")
    run_des = des_runner or _default_des_runner
    fast: dict[str, Any] = {}
    traffic: dict[str, Any] = {}
    for name in names:
        env_mean = sum(run_env_baseline(bundle, name, seeds, dt_s=dt_s)) / len(seeds)
        for mode, out in (("fast", fast), ("traffic", traffic)):
            des_mean = sum(float(run_des(bundle, name, mode, s)) for s in seeds) / len(seeds)
            gap = _gap(env_mean, des_mean)
            out[name] = {"des_mean_th": des_mean, "env_mean_th": env_mean, "rel_gap": gap}
            if mode == "fast":
                out[name]["passed"] = gap <= tolerance
    return {
        "n_seeds": len(seeds),
        "tolerance": float(tolerance),
        "accepted": all(v["passed"] for v in fast.values()),
        "fast": fast,
        "traffic": traffic,
        "fixture": bundle.get("fixture") is True,
    }


def require_fidelity(report: dict) -> None:
    """Raise EnvFidelityError naming every failing dispatcher with its gap unless the report is accepted (called by `s30_train` before training)."""
    if not isinstance(report, dict):
        raise TypeError("a fidelity report is a dict")
    if not isinstance(report.get("accepted"), bool) or not isinstance(report.get("fast"), dict):
        raise ValueError("malformed fidelity report: `accepted` (bool) and `fast` (dict) are required")
    failing = {n: f for n, f in report["fast"].items() if not f.get("passed", False)}
    if report["accepted"] and report["fast"] and not failing:
        return
    tol = report.get("tolerance", 0.03)
    detail = (
        ", ".join(f"{n} (gap {100.0 * float(f.get('rel_gap', math.nan)):.1f} %)" for n, f in failing.items())
        or "no dispatcher was checked"
    )
    raise EnvFidelityError(
        f"the environment is not faithful to the reference DES in fast mode: {detail}; tolerance {100.0 * float(tol):.1f} %"
    )
