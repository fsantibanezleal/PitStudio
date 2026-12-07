# ruff: noqa: E501
"""Time-delta-aware generalised advantage estimation (FR-007-25).

delta_k = r_k + gamma^dt_k V(s_{k+1}) - V(s_k) and A_k = delta_k + (gamma lambda)^dt_k A_{k+1}, cut at an episode end:
A_k = sum over l >= 0 of (prod over j < l of (gamma lambda)^dt_{k+j}) delta_{k+l}, with dt in ticks. The powers and the recursion run in
float64, so that float32 inputs reach the tolerance of P-007-14.
"""

from __future__ import annotations

import math

import torch


def _check_unit(name: str, v: float) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not 0.0 < v <= 1.0:
        raise ValueError(f"{name} must be a number in (0, 1], got {v!r}")
    return float(v)


def compute_gae(
    rewards: torch.Tensor,
    values: torch.Tensor,
    dt: torch.Tensor,
    gamma: float,
    lam: float,
    dones: torch.Tensor | None = None,
) -> tuple[torch.Tensor, torch.Tensor]:
    """Advantages and returns (advantages + values) with the dtype of `rewards`.

    rewards and dt are [..., T], values [..., T + 1], dones [..., T] bool or None (the last value bootstraps)."""
    gamma, lam = _check_unit("gamma", gamma), _check_unit("lam", lam)
    if (
        rewards.ndim == 0
        or values.shape[:-1] != rewards.shape[:-1]
        or values.shape[-1] != rewards.shape[-1] + 1
        or dt.shape != rewards.shape
    ):
        raise ValueError(
            f"shapes differ: rewards {tuple(rewards.shape)}, values {tuple(values.shape)}, dt {tuple(dt.shape)}"
        )
    if dones is not None and dones.shape != rewards.shape:
        raise ValueError(f"dones {tuple(dones.shape)} must match rewards {tuple(rewards.shape)}")
    if not (torch.isfinite(rewards).all() and torch.isfinite(values).all() and torch.isfinite(dt).all()):
        raise ValueError("rewards, values and dt must be finite")
    if not bool((dt > 0).all()):
        raise ValueError("every dt must be > 0")
    r, v, d = rewards.double(), values.double(), dt.double()
    gamma, lam = (
        float(torch.tensor(x, dtype=rewards.dtype)) for x in (gamma, lam)
    )  # the precision of the rewards, as a float32 caller sees them
    steps = r.shape[-1]
    live = torch.ones_like(r) if dones is None else (~dones.bool()).to(r.dtype)
    disc = torch.pow(torch.tensor(gamma, dtype=torch.float64, device=r.device), d)
    trace = torch.pow(torch.tensor(gamma * lam, dtype=torch.float64, device=r.device), d)
    delta = r + disc * v[..., 1:] * live - v[..., :-1]
    adv = torch.zeros_like(r)
    last = torch.zeros_like(r[..., 0])
    for k in range(steps - 1, -1, -1):
        last = delta[..., k] + trace[..., k] * live[..., k] * last
        adv[..., k] = last
    return adv.to(rewards.dtype), (adv + v[..., :-1]).to(rewards.dtype)
