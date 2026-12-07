"""Classifier two-sample test (C2ST) on frozen DINOv2 embeddings (spec 012, FR-012-33 to FR-012-37, SC-012-04).

Tiles are embedded with the frozen DINOv2 ViT-B/14 (final-layer class token, 224 x 224 bicubic input, ImageNet
normalisation). Two classifier families (L2 logistic regression on standardised features, a one-hidden-layer MLP of 256
ReLU units) give out-of-fold scores from `StratifiedGroupKFold(5)` (groups = source group or pile seed) and an AUC with a
95 % cluster-bootstrap interval. The realism claim is only readable against two controls: the real-versus-real AUC of
two group-disjoint halves of the originals, and the power check, the AUC of the same test on an injected shift (the dust
corruption of spec 009, severity 3, constant depth 100 m, applied by the caller to the originals); a test whose shift
AUC is below 0.80 for either family is "inconclusive (no power)" (FR-012-34).
"""

from __future__ import annotations

import hashlib
import warnings
from pathlib import Path
from typing import Any

import numpy as np
import torch
import torch.nn.functional as F
from sklearn.exceptions import ConvergenceWarning
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score
from sklearn.model_selection import StratifiedGroupKFold
from sklearn.neural_network import MLPClassifier
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

FAMILIES = ("logistic", "mlp")
SEED = 20261004
MIN_SAMPLES = 100
N_SPLITS = 5
INPUT_PX = 224
IMAGENET_MEAN = (0.485, 0.456, 0.406)
IMAGENET_STD = (0.229, 0.224, 0.225)
SHIFT = {"corruption": "dust", "severity": 3, "depth_m": 100}
POWER_MIN_AUC = 0.80
GAP_MAX, TRAIN_VS_TEST_MAX = 0.10, 0.60
DINOV2_TIMM_NAME = "vit_base_patch14_dinov2.lvd142m"


class C2stError(Exception):
    """`c2st-invalid` (FR-012-37): too few samples, a single class or a non-finite embedding."""

    code = "c2st-invalid"

    def __init__(self, reason: str) -> None:
        super().__init__(f"c2st-invalid: {reason}")


def preprocess_tiles(images: np.ndarray) -> torch.Tensor:
    """uint8 [N, H, W, 3] to float32 [N, 3, 224, 224]: bicubic (antialiased) resampling and ImageNet normalisation."""
    arr = np.asarray(images)
    if arr.dtype != np.uint8 or arr.ndim != 4 or arr.shape[-1] != 3:
        raise ValueError(f"images must be uint8 [N, H, W, 3], got {arr.dtype} {arr.shape}")
    x = torch.from_numpy(np.ascontiguousarray(arr)).permute(0, 3, 1, 2).float() / 255.0
    x = F.interpolate(x, size=(INPUT_PX, INPUT_PX), mode="bicubic", align_corners=False, antialias=True)
    mean = torch.tensor(IMAGENET_MEAN).view(1, 3, 1, 1)
    std = torch.tensor(IMAGENET_STD).view(1, 3, 1, 1)
    return ((x - mean) / std).float()


def weights_sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load_dinov2(device: str = "cpu") -> tuple[torch.nn.Module, str]:
    """The frozen DINOv2 ViT-B/14 of timm (class token at 224 px) and the SHA-256 of its weight file (HF cache)."""
    import timm
    from huggingface_hub import hf_hub_download

    path = hf_hub_download(f"timm/{DINOV2_TIMM_NAME}", "model.safetensors")
    model = timm.create_model(DINOV2_TIMM_NAME, pretrained=True, num_classes=0, img_size=INPUT_PX)
    return model.eval().to(device), weights_sha256(Path(path))


@torch.no_grad()
def embed_tiles(images: np.ndarray, model: torch.nn.Module, *, device: str = "cpu", batch: int = 32) -> np.ndarray:
    """Class-token embeddings [N, D] (float32) of uint8 tiles."""
    out = []
    for start in range(0, len(images), batch):
        x = preprocess_tiles(images[start : start + batch]).to(device)
        out.append(model(x).float().cpu().numpy())
    return np.concatenate(out)


def _classifier(family: str, seed: int):
    if family == "logistic":
        return make_pipeline(StandardScaler(), LogisticRegression(C=1.0, max_iter=2000))
    if family == "mlp":
        return make_pipeline(
            StandardScaler(), MLPClassifier(hidden_layer_sizes=(256,), activation="relu", max_iter=300, random_state=seed)
        )
    raise ValueError(f"family must be one of {FAMILIES}, got {family!r}")


def _prepare(x_a: Any, x_b: Any, groups_a: Any, groups_b: Any) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    a, b = np.asarray(x_a, dtype=np.float64), np.asarray(x_b, dtype=np.float64)
    if a.ndim != 2:
        raise ValueError(f"x_a must be 2-D [samples, features], got {a.shape}")
    if b.ndim != 2 or b.shape[1] != a.shape[1]:
        raise ValueError(f"x_b must be 2-D with {a.shape[1]} features, got {b.shape}")
    ga, gb = np.asarray(groups_a), np.asarray(groups_b)
    if ga.shape != (len(a),) or gb.shape != (len(b),):
        raise ValueError(f"groups must give one id per sample, got {ga.shape} for {len(a)} and {gb.shape} for {len(b)}")
    if len(a) == 0 or len(b) == 0:
        raise C2stError("a single class: one of the two samples is empty")
    if len(a) < MIN_SAMPLES or len(b) < MIN_SAMPLES:
        raise C2stError(f"fewer than {MIN_SAMPLES} samples in a class ({len(a)} and {len(b)})")
    if not (np.isfinite(a).all() and np.isfinite(b).all()):
        raise C2stError("an embedding is not finite")
    x = np.vstack([a, b])
    y = np.concatenate([np.zeros(len(a), dtype=int), np.ones(len(b), dtype=int)])
    # fold structure that depends on neither the class names nor the sample order (P-012-14): the class with the
    # lexicographically smaller mean vector is canonical class 0; its groups are numbered first, in order of group id
    a_first = tuple(a.mean(axis=0)) <= tuple(b.mean(axis=0))
    _, inv_a = np.unique(ga, return_inverse=True)
    _, inv_b = np.unique(gb, return_inverse=True)
    n_a, n_b = int(inv_a.max()) + 1, int(inv_b.max()) + 1
    groups = np.concatenate([inv_a + (0 if a_first else n_b), inv_b + (n_a if a_first else 0)])
    y_fold = np.concatenate([np.full(len(a), 0 if a_first else 1), np.full(len(b), 1 if a_first else 0)])
    return x, y, groups, y_fold


def oof_scores(
    x: np.ndarray, y: np.ndarray, groups: np.ndarray, *, family: str, seed: int, y_fold: np.ndarray | None = None
) -> np.ndarray:
    scores = np.zeros(len(y), dtype=np.float64)
    folds = StratifiedGroupKFold(n_splits=N_SPLITS, shuffle=True, random_state=seed)
    for train, test in folds.split(x, y if y_fold is None else y_fold, groups):
        model = _classifier(family, seed)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", ConvergenceWarning)
            model.fit(x[train], y[train])
        scores[test] = model.predict_proba(x[test])[:, 1]
    return scores


def cluster_bootstrap_interval(
    scores: np.ndarray, y: np.ndarray, groups: np.ndarray, *, resamples: int, seed: int, level: float = 0.95
) -> list[float]:
    """Percentile interval of the pooled out-of-fold AUC over groups resampled with replacement."""
    unique, inverse = np.unique(groups, return_inverse=True)
    rng = np.random.default_rng(seed)
    aucs = []
    for _ in range(resamples):
        counts = np.bincount(rng.integers(0, unique.size, size=unique.size), minlength=unique.size)
        w = counts[inverse]
        if w[y == 0].sum() == 0 or w[y == 1].sum() == 0:
            continue
        aucs.append(roc_auc_score(y, scores, sample_weight=w))
    lo, hi = np.percentile(aucs, [100.0 * (1.0 - level) / 2.0, 100.0 * (1.0 + level) / 2.0])
    return [float(lo), float(hi)]


def refit_bootstrap_interval(
    x: np.ndarray, y: np.ndarray, groups: np.ndarray, y_fold: np.ndarray, *, family: str, resamples: int, seed: int, level: float = 0.95
) -> list[float]:
    """Percentile interval of the AUC when the whole cross-validation is repeated on groups resampled with replacement.

    The pooled out-of-fold AUC has a sampling spread larger than the one a bootstrap of fixed scores sees (the fold models
    share 75 % of their training data, so their errors are correlated: sd 0.0095 against 0.0063 at n = 4,000 per class under
    the null). Refitting the folds inside every resample puts that variability into the interval. A group drawn twice stays
    one group, so it is never split between a training and a test fold.
    """
    unique, inverse = np.unique(groups, return_inverse=True)
    members = [np.flatnonzero(inverse == k) for k in range(unique.size)]
    rng = np.random.default_rng(seed)
    aucs = []
    for _ in range(resamples):
        draw = rng.integers(0, unique.size, size=unique.size)
        idx = np.concatenate([members[k] for k in draw])
        gid = np.concatenate([np.full(len(members[k]), k) for k in draw])
        if len(np.unique(y[idx])) < 2:
            continue
        scores = oof_scores(x[idx], y[idx], gid, family=family, seed=seed, y_fold=y_fold[idx])
        aucs.append(roc_auc_score(y[idx], scores))
    lo, hi = np.percentile(aucs, [100.0 * (1.0 - level) / 2.0, 100.0 * (1.0 + level) / 2.0])
    return [float(lo), float(hi)]


def two_sample_test(
    x_a: Any, x_b: Any, groups_a: Any, groups_b: Any, *, family: str, resamples: int = 1000, seed: int = SEED, interval: str = "oof"
) -> dict[str, Any]:
    """Out-of-fold AUC of a classifier separating sample a (label 0) from sample b (label 1) and its cluster interval.

    `interval="oof"` bootstraps the pooled out-of-fold scores (fast, narrower than the cross-validation variability);
    `interval="refit"` repeats the cross-validation inside every resample (`refit_bootstrap_interval`), the method of the
    D1 report.
    """
    if interval not in ("oof", "refit"):
        raise ValueError(f"interval must be oof or refit, got {interval!r}")
    x, y, groups, y_fold = _prepare(x_a, x_b, groups_a, groups_b)
    scores = oof_scores(x, y, groups, family=family, seed=seed, y_fold=y_fold)
    return {
        "auc": float(roc_auc_score(y, scores)),
        "interval": (
            refit_bootstrap_interval(x, y, groups, y_fold, family=family, resamples=resamples, seed=seed)
            if interval == "refit"
            else cluster_bootstrap_interval(scores, y, groups, resamples=resamples, seed=seed)
        ),
        "n_a": int((y == 0).sum()),
        "n_b": int((y == 1).sum()),
    }


def split_halves(groups: Any, *, seed: int) -> tuple[np.ndarray, np.ndarray]:
    """Two seeded group-disjoint halves (by group count) of the samples: sorted index arrays."""
    g = np.asarray(groups)
    unique = np.unique(g)
    order = np.random.default_rng(seed).permutation(unique.size)
    first = set(unique[order[: unique.size // 2]].tolist())
    in_a = np.array([v in first for v in g.tolist()])
    return np.flatnonzero(in_a), np.flatnonzero(~in_a)


def run_c2st(
    emb_syn: Any,
    groups_syn: Any,
    emb_syn_held: Any,
    groups_syn_held: Any,
    emb_real: Any,
    groups_real: Any,
    emb_real_shifted: Any,
    *,
    resamples: int = 1000,
    seed: int = SEED,
    synthetic_real_flags: int = 0,
    interval: str = "refit",
    mlp_resamples: int = 100,
) -> dict[str, Any]:
    """The `c2st` section of DC-012-03 (without its `embedding` block) from the embeddings of the five tile sets."""
    real, shifted = np.asarray(emb_real), np.asarray(emb_real_shifted)
    if shifted.shape != real.shape:
        raise ValueError(f"emb_real_shifted must have the shape of emb_real, got {shifted.shape} and {real.shape}")
    gr = np.asarray(groups_real)
    half_a, half_b = split_halves(gr, seed=seed)
    families = []
    for family in FAMILIES:
        n_boot = resamples if family == "logistic" else min(resamples, mlp_resamples)  # the MLP refit is 100 times dearer
        main = two_sample_test(emb_syn, emb_real, groups_syn, gr, family=family, resamples=n_boot, seed=seed, interval=interval)
        baseline = two_sample_test(
            real[half_a], real[half_b], gr[half_a], gr[half_b], family=family, resamples=n_boot, seed=seed, interval=interval
        )
        shift = two_sample_test(shifted[half_a], real[half_b], gr[half_a], gr[half_b], family=family, resamples=resamples, seed=seed)
        tvt = two_sample_test(emb_syn, emb_syn_held, groups_syn, groups_syn_held, family=family, resamples=resamples, seed=seed)
        families.append(
            {
                "family": family,
                "auc": main["auc"],
                "auc_interval": main["interval"],
                "real_vs_real_auc": baseline["auc"],
                "real_vs_real_interval": baseline["interval"],
                "auc_minus_real_vs_real": main["auc"] - baseline["auc"],
                "shift_auc": shift["auc"],
                "train_vs_test_auc": tvt["auc"],
            }
        )
    powered = all(f["shift_auc"] >= POWER_MIN_AUC for f in families)
    passed = (
        all(f["auc_minus_real_vs_real"] <= GAP_MAX + 1e-12 and f["train_vs_test_auc"] <= TRAIN_VS_TEST_MAX + 1e-12 for f in families)
        and synthetic_real_flags == 0
    )
    return {
        "status": "succeeded",
        "n_synthetic": len(np.asarray(emb_syn)),
        "n_real": len(real),
        "bootstrap_b": int(resamples),
        "shift": dict(SHIFT),
        "families": families,
        "powered": bool(powered),
        "verdict": "inconclusive (no power)" if not powered else ("pass" if passed else "fail"),
    }
