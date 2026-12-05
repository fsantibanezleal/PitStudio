"""Training of one D1 arm (spec 012, FR-012-22, NFR-012-03): the TSTR model or one TRTR fold, resumable.

Every arm trains the same `Unet` (`unet.build_unet`: smp `Unet`, timm encoder resnet18.a1_in1k) with the same AdamW,
linear-warm-up-cosine schedule, step count, batch size, dihedral and colour-jitter augmentation and seed (the shared fields
of `training.build_arm_configs`); only the data differ. The batches of epoch e are a function of (seed, e) alone, so a run
killed anywhere resumes at its last checkpoint and goes on exactly where the uninterrupted run would be. One checkpoint
(`last.pt`) is written per epoch (NFR-012-03) and `best.pt` follows the foreground IoU on the arm's own validation data
(model selection never sees another arm's data and never a test original, FR-012-22).

Arrays: `images` uint8 [N, 512, 512, 3], `targets` uint8 [N, 512, 512] (the three-class encoding), `weights` float16
[N, 512, 512] (the U-Net weight map); `train_idx` and `val_idx` index them.
"""

from __future__ import annotations

import json
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np
import torch

from pitstudio_pipeline.fragmentation import loss as lossmod
from pitstudio_pipeline.fragmentation import training, unet

LEARNING_RATE = 5e-4  # the recipe of the published TRTR run (result.json: lr 0.0005, 12,000 steps, batch 16)
STEPS = 12000
BATCH = 16
SEED = 20261004
EXIT_SEGMENT_OVER = 75


def arm_config(arm: str, fold: int | None, train_tiles: int, *, steps: int = STEPS, batch: int = BATCH, seed: int = SEED) -> dict[str, Any]:
    """The configuration of the arm `tstr` or `trtr-<fold>`: the shared fields are those of `training.build_arm_configs`."""
    key = "tstr" if arm == "tstr" else f"trtr-{fold}"
    tiles = {"tstr": train_tiles, **{f"trtr-{f}": train_tiles for f in range(training.N_FOLDS)}}
    configs = {c["arm"] if c["arm"] == "tstr" else f"trtr-{c['fold']}": c for c in training.build_arm_configs(steps=steps, seed=seed, batch_size=batch, train_tiles=tiles)}
    config = dict(configs[key])
    config["learning_rate"] = LEARNING_RATE
    return config


def epoch_order(seed: int, epoch: int, n: int) -> np.ndarray:
    return np.random.default_rng([int(seed), int(epoch)]).permutation(n)


def _batch(arrays: Mapping[str, np.ndarray], idx: np.ndarray, device: str) -> tuple[torch.Tensor, torch.Tensor, torch.Tensor]:
    order = np.argsort(idx)  # memmap reads are faster in file order; the batch order is restored below
    sel = idx[order]
    x = torch.from_numpy(np.ascontiguousarray(arrays["images"][sel])).to(device)
    y = torch.from_numpy(np.ascontiguousarray(arrays["targets"][sel])).to(device)
    w = torch.from_numpy(np.ascontiguousarray(arrays["weights"][sel])).to(device)
    inverse = torch.from_numpy(np.argsort(order)).to(device)
    return x[inverse], y[inverse], w[inverse]


def _prepare_x(x_uint8: torch.Tensor) -> torch.Tensor:
    """uint8 [N, H, W, 3] to float [0, 1] [N, 3, H, W] (the augmentation works in this space)."""
    return x_uint8.permute(0, 3, 1, 2).float() / 255.0


def _normalise(x01: torch.Tensor) -> torch.Tensor:
    mean = torch.tensor(unet.IMAGENET_MEAN, device=x01.device).view(1, 3, 1, 1)
    std = torch.tensor(unet.IMAGENET_STD, device=x01.device).view(1, 3, 1, 1)
    return (x01 - mean) / std


@torch.no_grad()
def validate(model: torch.nn.Module, arrays: Mapping[str, np.ndarray], idx: Sequence[int], device: str, batch: int = 8) -> float:
    """Mean foreground IoU (predicted class != 0 against target != 0) over the validation tiles."""
    model.eval()
    ious = []
    for start in range(0, len(idx), batch):
        sel = np.asarray(idx[start : start + batch])
        x, y, _ = _batch(arrays, sel, device)
        with torch.autocast(device_type=torch.device(device).type, dtype=torch.bfloat16, enabled=device != "cpu"):
            logits = model(_normalise(_prepare_x(x)))
        pred = logits.argmax(dim=1) > 0
        truth = y > 0
        inter = (pred & truth).flatten(1).sum(1).float()
        union = (pred | truth).flatten(1).sum(1).float()
        ious.extend(torch.where(union > 0, inter / union.clamp(min=1), torch.ones_like(inter)).cpu().tolist())
    model.train()
    return float(np.mean(ious))


def train(
    config: Mapping[str, Any],
    arrays: Mapping[str, np.ndarray],
    train_idx: Sequence[int],
    val_idx: Sequence[int],
    out_dir: Path,
    *,
    device: str = "cuda",
    max_seconds: float | None = None,
    pretrained: bool = True,
    log: Any = print,
) -> dict[str, Any]:
    """Train (or resume) an arm into `out_dir`; returns {"status": "complete" | "partial", "step", "best_val_iou"}."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    steps, batch, seed = int(config["steps"]), int(config["batch_size"]), int(config["seed"])
    train_idx = np.asarray(train_idx)
    steps_per_epoch = max(1, len(train_idx) // batch)
    torch.manual_seed(seed)
    model = unet.build_unet("imagenet" if pretrained else None).to(device)
    optimiser = torch.optim.AdamW(model.parameters(), lr=float(config["learning_rate"]), weight_decay=float(config["weight_decay"]))
    state: dict[str, Any] = {"step": 0, "best": -1.0}
    last = out / "last.pt"
    if last.is_file():
        ckpt = torch.load(last, map_location=device, weights_only=False)
        model.load_state_dict(ckpt["model"])
        optimiser.load_state_dict(ckpt["optimiser"])
        state = {"step": int(ckpt["step"]), "best": float(ckpt["best"])}
        log(f"[train] resumed {out.name} at step {state['step']}")
    (out / "config.json").write_text(json.dumps(dict(config), indent=1, sort_keys=True, default=str) + "\n", encoding="utf-8")
    generator = torch.Generator().manual_seed(seed)
    started = time.monotonic()
    model.train()
    step = state["step"]
    status = "complete"
    while step < steps:
        epoch, within = divmod(step, steps_per_epoch)
        order = epoch_order(seed, epoch, len(train_idx))
        generator.manual_seed(seed * 1_000_003 + step)  # the augmentation draw is a function of the step, not of history
        sel = train_idx[order[within * batch : (within + 1) * batch]]
        x, y, w = _batch(arrays, sel, device)
        x01, y, w = training.augment_batch(_prepare_x(x), y.long(), w, generator)
        for group in optimiser.param_groups:
            group["lr"] = float(config["learning_rate"]) * training.lr_factor(step, steps)
        with torch.autocast(device_type=torch.device(device).type, dtype=torch.bfloat16, enabled=device != "cpu"):
            logits = model(_normalise(x01))
        loss = lossmod.unet_loss(logits, y, w)
        optimiser.zero_grad(set_to_none=True)
        loss.backward()
        optimiser.step()
        step += 1
        end_of_epoch = step % steps_per_epoch == 0 or step == steps
        if end_of_epoch:
            val = validate(model, arrays, val_idx, device)
            improved = val > state["best"]
            if improved:
                state["best"] = val
                torch.save({"model": model.state_dict(), "step": step, "val_fg_iou": val}, out / "best.pt")
            torch.save({"model": model.state_dict(), "optimiser": optimiser.state_dict(), "step": step, "best": state["best"]}, last)
            with (out / "metrics.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps({"epoch": epoch, "step": step, "loss": float(loss.detach()), "val_fg_iou": val, "best": state["best"]}) + "\n")
            log(f"[train] {out.name} step {step}/{steps} loss {float(loss.detach()):.4f} val fg IoU {val:.4f} (best {state['best']:.4f})")
            if max_seconds is not None and time.monotonic() - started > max_seconds and step < steps:
                status = "partial"
                break
    result = {"status": status, "step": step, "steps": steps, "best_val_iou": state["best"], "n_train": int(len(train_idx)), "n_val": int(len(val_idx))}
    if status == "complete":
        (out / "result.json").write_text(json.dumps({**result, "arm": config["arm"], "fold": config["fold"], "seed": seed}, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return result
