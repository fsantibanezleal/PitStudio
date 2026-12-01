# ruff: noqa: E501
"""The learned dispatch policies of spec 007: M4 (a parameter-shared pair-scoring MLP with mean-pooled fleet features) and M5 (dense
masked attention over the truck and target tokens with a pointer head). Both take the token layout of DC-007-04: truck features
[B, Tn, 12], target features [B, Tm, 9], masks [B, Tn] and [B, Tm], and return one logit per target slot plus a state value.

The deciding truck is the token whose feature 10 is 1. Masked targets get the finite logit -1e9 and exactly zero probability (FR-007-24).
Attention uses only MatMul, Softmax, LayerNorm and elementwise operations, so the graph exports at a fixed opset without custom operators.
Fixed input scales (buffers, not parameters) bring the hour-valued features to order one.
"""

from __future__ import annotations

import math

import torch
from torch import nn

NEG = -1e9
TRUCK_DIM, TARGET_DIM = 12, 9
DECIDING, VALID = 10, 11
# the hour-valued features are small numbers (a few tenths): fixed scales bring them to order one before the first layer
_TRUCK_SCALE = (1, 1, 1, 1, 1, 1, 1, 1, 10, 10, 1, 1)
_TARGET_SCALE = (1, 4, 4, 10, 3, 10, 10, 1, 1)


def _validating() -> bool:
    """False while tracing or exporting: a data-dependent check cannot be part of a graph."""
    return not (torch.jit.is_tracing() or torch.compiler.is_compiling() or torch.compiler.is_exporting())


def _check(truck: torch.Tensor, target: torch.Tensor, truck_mask: torch.Tensor, target_mask: torch.Tensor) -> None:
    if truck.ndim != 3 or truck.shape[-1] != TRUCK_DIM or target.ndim != 3 or target.shape[-1] != TARGET_DIM:
        raise ValueError(
            f"expected truck [B, Tn, {TRUCK_DIM}] and target [B, Tm, {TARGET_DIM}], got {tuple(truck.shape)} and {tuple(target.shape)}"
        )
    if truck_mask.shape != truck.shape[:2] or target_mask.shape != target.shape[:2]:
        raise ValueError("a mask does not match its tokens")
    if _validating() and not bool(truck_mask.any(dim=1).all()):
        raise ValueError("every row needs at least one valid truck")


def _masked_mean(x: torch.Tensor, mask: torch.Tensor) -> torch.Tensor:
    m = mask.to(x.dtype).unsqueeze(-1)
    return (x * m).sum(dim=1) / m.sum(dim=1).clamp_min(1.0)


def _decider(x: torch.Tensor, truck: torch.Tensor, truck_mask: torch.Tensor) -> torch.Tensor:
    """The (feature-10 flagged) deciding truck's row of `x` [B, Tn, D]; permutation-invariant over the other trucks."""
    w = truck[..., DECIDING] * truck_mask.to(truck.dtype)
    w = w / w.sum(dim=1, keepdim=True).clamp_min(1e-9)
    return (x * w.unsqueeze(-1)).sum(dim=1)


class _Base(nn.Module):
    """Shared plumbing: input scaling, masked logits, probabilities."""

    def __init__(self) -> None:
        super().__init__()
        self.register_buffer("truck_scale", torch.tensor(_TRUCK_SCALE, dtype=torch.float32), persistent=False)
        self.register_buffer("target_scale", torch.tensor(_TARGET_SCALE, dtype=torch.float32), persistent=False)

    def _masked_logits(self, scores: torch.Tensor, target_mask: torch.Tensor) -> torch.Tensor:
        return torch.where(target_mask, scores, torch.full_like(scores, NEG))

    def probs(
        self, truck: torch.Tensor, target: torch.Tensor, truck_mask: torch.Tensor, target_mask: torch.Tensor
    ) -> torch.Tensor:
        """Softmax over the unmasked targets; masked entries are exactly 0.0; an all-masked row is all zeros."""
        logits, _ = self(truck, target, truck_mask, target_mask)
        z = torch.where(target_mask, logits, torch.full_like(logits, -torch.inf))
        top = z.max(dim=1, keepdim=True).values
        e = torch.where(
            target_mask,
            torch.exp(logits - torch.where(torch.isfinite(top), top, torch.zeros_like(top))),
            torch.zeros_like(logits),
        )
        return e / e.sum(dim=1, keepdim=True).clamp_min(1e-30)


class MlpPolicy(_Base):
    """M4: score(deciding truck, target j, mean fleet) with one MLP shared over the targets, plus a value head."""

    def __init__(self, *, hidden: int = 64, seed: int = 0) -> None:
        super().__init__()
        with torch.random.fork_rng(devices=[]):
            torch.manual_seed(seed)
            n_in = TRUCK_DIM + TARGET_DIM + TRUCK_DIM
            self.score = nn.Sequential(
                nn.Linear(n_in, hidden), nn.ReLU(), nn.Linear(hidden, hidden), nn.ReLU(), nn.Linear(hidden, 1)
            )
            self.value = nn.Sequential(nn.Linear(2 * TRUCK_DIM + TARGET_DIM, hidden), nn.ReLU(), nn.Linear(hidden, 1))

    def forward(self, truck, target, truck_mask, target_mask):
        _check(truck, target, truck_mask, target_mask)
        t, g = truck * self.truck_scale, target * self.target_scale
        dec = _decider(t, truck, truck_mask)
        fleet = _masked_mean(t, truck_mask)
        n_tg = g.shape[1]
        pair = torch.cat([dec.unsqueeze(1).expand(-1, n_tg, -1), g, fleet.unsqueeze(1).expand(-1, n_tg, -1)], dim=-1)
        scores = self.score(pair).squeeze(-1)
        value = self.value(torch.cat([dec, fleet, _masked_mean(g, target_mask)], dim=-1)).squeeze(-1)
        return self._masked_logits(scores, target_mask), value


class _Attention(nn.Module):
    """Dense multi-head attention written with MatMul and Softmax only; keys are masked by a boolean [B, Lk]."""

    def __init__(self, d_model: int, heads: int) -> None:
        super().__init__()
        if d_model % heads:
            raise ValueError("d_model must be a multiple of heads")
        self.h, self.dh = heads, d_model // heads
        self.q, self.k, self.v, self.o = (nn.Linear(d_model, d_model) for _ in range(4))

    def _split(self, x: torch.Tensor) -> torch.Tensor:
        return x.reshape(x.shape[0], x.shape[1], self.h, self.dh).transpose(1, 2)

    def forward(self, xq: torch.Tensor, xkv: torch.Tensor, mask_kv: torch.Tensor) -> torch.Tensor:
        q, k, v = self._split(self.q(xq)), self._split(self.k(xkv)), self._split(self.v(xkv))
        scores = torch.matmul(q, k.transpose(-1, -2)) / math.sqrt(self.dh)
        scores = torch.where(mask_kv[:, None, None, :], scores, torch.full_like(scores, NEG))
        out = torch.matmul(torch.softmax(scores, dim=-1), v).transpose(1, 2)
        return self.o(out.reshape(xq.shape[0], xq.shape[1], self.h * self.dh))


def _ffn(d: int) -> nn.Sequential:
    return nn.Sequential(nn.Linear(d, 2 * d), nn.ReLU(), nn.Linear(2 * d, d))


class _Layer(nn.Module):
    def __init__(self, d: int, heads: int) -> None:
        super().__init__()
        self.ln_t1, self.ln_t2 = nn.LayerNorm(d), nn.LayerNorm(d)
        self.ln_g1, self.ln_g2, self.ln_g3 = nn.LayerNorm(d), nn.LayerNorm(d), nn.LayerNorm(d)
        self.trucks_self, self.targets_self, self.targets_trucks = (
            _Attention(d, heads),
            _Attention(d, heads),
            _Attention(d, heads),
        )
        self.ffn_t, self.ffn_g = _ffn(d), _ffn(d)

    def forward(self, t, g, truck_mask, target_mask):
        n = self.ln_t1(t)
        t = t + self.trucks_self(n, n, truck_mask)
        t = t + self.ffn_t(self.ln_t2(t))
        n = self.ln_g1(g)
        g = g + self.targets_self(n, n, target_mask)
        g = g + self.targets_trucks(self.ln_g2(g), t, truck_mask)
        g = g + self.ffn_g(self.ln_g3(g))
        return t, g


class AttentionPolicy(_Base):
    """M5: trucks attend to trucks, targets attend to targets and to the trucks, a pointer head scores each target for the deciding truck."""

    def __init__(self, *, d_model: int = 32, heads: int = 2, layers: int = 2, seed: int = 0) -> None:
        super().__init__()
        with torch.random.fork_rng(devices=[]):
            torch.manual_seed(seed)
            self.truck_in, self.target_in = nn.Linear(TRUCK_DIM, d_model), nn.Linear(TARGET_DIM, d_model)
            self.layers = nn.ModuleList(_Layer(d_model, heads) for _ in range(layers))
            self.ln_t, self.ln_g = nn.LayerNorm(d_model), nn.LayerNorm(d_model)
            self.ptr_q, self.ptr_k, self.direct = (
                nn.Linear(d_model, d_model),
                nn.Linear(d_model, d_model),
                nn.Linear(d_model, 1),
            )
            self.value = nn.Sequential(nn.Linear(3 * d_model, d_model), nn.ReLU(), nn.Linear(d_model, 1))
        self.d_model = d_model

    def forward(self, truck, target, truck_mask, target_mask):
        _check(truck, target, truck_mask, target_mask)
        t, g = self.truck_in(truck * self.truck_scale), self.target_in(target * self.target_scale)
        for layer in self.layers:
            t, g = layer(t, g, truck_mask, target_mask)
        t, g = self.ln_t(t), self.ln_g(g)
        dec = _decider(t, truck, truck_mask)
        scores = (self.ptr_k(g) * self.ptr_q(dec).unsqueeze(1)).sum(-1) / math.sqrt(self.d_model) + self.direct(
            g
        ).squeeze(-1)
        value = self.value(torch.cat([dec, _masked_mean(t, truck_mask), _masked_mean(g, target_mask)], dim=-1)).squeeze(
            -1
        )
        return self._masked_logits(scores, target_mask), value


def parameter_count(policy: nn.Module) -> int:
    """Number of trainable and fixed float32 parameters."""
    return sum(p.numel() for p in policy.parameters())
