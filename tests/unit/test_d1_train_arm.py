"""D1 arm training (spec 012, FR-012-22, NFR-012-03): the arms share every field but the data, a run resumes exactly,
one checkpoint per epoch, model selection on the arm's own validation tiles.

Oracles (independent of the code under test): hand-checkable invariants of the loop on a tiny array set (the CPU run is
deterministic in fp32): the interrupted-and-resumed run equals the uninterrupted one weight for weight, checkpoints and
metrics lines per epoch, the validation IoU of a perfect predictor on its own targets.

Expected public API (module `pitstudio_pipeline.fragmentation.train_arm`):

    arm_config(arm, fold, train_tiles, *, steps, batch, seed) -> dict     the arm's configuration (shared fields of
        `training.build_arm_configs`, learning rate = LEARNING_RATE for every arm)
    epoch_order(seed, epoch, n) -> permutation                              a function of (seed, epoch) only
    train(config, arrays, train_idx, val_idx, out_dir, *, device, max_seconds, pretrained, log) -> dict
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pytest
import torch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "pipeline" / "src"))

from pitstudio_pipeline.fragmentation import labels, loss, train_arm, training  # noqa: E402


def _arrays(n: int = 6, seed: int = 0) -> dict[str, np.ndarray]:
    rng = np.random.default_rng(seed)
    images = rng.integers(0, 255, size=(n, 512, 512, 3), dtype=np.uint8)
    inst = np.zeros((n, 512, 512), dtype=np.int32)
    for i in range(n):
        for k in range(1, 6):
            y, x = rng.integers(20, 420, 2)
            inst[i, y : y + 60, x : x + 60] = k
    targets = np.stack([labels.encode_three_class(t) for t in inst])
    weights = np.stack([loss.weight_map(t).astype(np.float16) for t in inst])
    return {"images": images, "targets": targets, "weights": weights}


def _config(steps: int = 4) -> dict:
    return train_arm.arm_config("tstr", None, 4, steps=steps, batch=2, seed=3)


@pytest.mark.req("FR-012-22")
def test_every_arm_has_the_same_fields_but_the_data() -> None:
    cfgs = [train_arm.arm_config("tstr", None, 100)] + [train_arm.arm_config("trtr", f, 100 + f) for f in range(5)]
    shared = {k for k in cfgs[0] if k not in training.ARM_SPECIFIC_KEYS}
    for c in cfgs[1:]:
        assert {k: c[k] for k in shared} == {k: cfgs[0][k] for k in shared}
    assert cfgs[0]["learning_rate"] == train_arm.LEARNING_RATE == 5e-4 and cfgs[0]["steps"] == 12000 and cfgs[0]["batch_size"] == 16
    assert cfgs[0]["optimizer"] == "AdamW" and cfgs[0]["seed"] == 20261004


@pytest.mark.req("FR-012-22")
def test_the_batches_of_an_epoch_depend_on_seed_and_epoch_only() -> None:
    a, b = train_arm.epoch_order(5, 2, 50), train_arm.epoch_order(5, 2, 50)
    assert np.array_equal(a, b) and sorted(a.tolist()) == list(range(50))
    assert not np.array_equal(a, train_arm.epoch_order(5, 3, 50)) and not np.array_equal(a, train_arm.epoch_order(6, 2, 50))


@pytest.mark.req("NFR-012-03")
def test_one_checkpoint_per_epoch_a_best_one_and_a_resume_that_equals_the_uninterrupted_run(tmp_path: Path) -> None:
    arrays = _arrays()
    cfg = _config(steps=4)  # 4 training tiles, batch 2: two steps per epoch, two epochs
    train_idx, val_idx = [0, 1, 2, 3], [4, 5]
    whole = tmp_path / "whole"
    res = train_arm.train(cfg, arrays, train_idx, val_idx, whole, device="cpu", pretrained=False, log=lambda *_: None)
    assert res["status"] == "complete" and res["step"] == 4
    metrics = [json.loads(line) for line in (whole / "metrics.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [m["step"] for m in metrics] == [2, 4] and (whole / "last.pt").is_file() and (whole / "best.pt").is_file()
    assert (whole / "result.json").is_file() and 0.0 <= res["best_val_iou"] <= 1.0
    # interrupted after the first epoch (max_seconds 0), then resumed
    part = tmp_path / "part"
    first = train_arm.train(cfg, arrays, train_idx, val_idx, part, device="cpu", pretrained=False, max_seconds=0.0, log=lambda *_: None)
    assert first["status"] == "partial" and first["step"] == 2 and not (part / "result.json").exists()
    second = train_arm.train(cfg, arrays, train_idx, val_idx, part, device="cpu", pretrained=False, log=lambda *_: None)
    assert second["status"] == "complete" and second["step"] == 4
    a = torch.load(whole / "last.pt", map_location="cpu", weights_only=False)["model"]
    b = torch.load(part / "last.pt", map_location="cpu", weights_only=False)["model"]
    assert all(torch.allclose(a[k].float(), b[k].float(), atol=1e-5, rtol=1e-4) for k in a)


@pytest.mark.req("FR-012-22")
def test_validation_iou_is_one_for_a_model_that_reproduces_the_targets() -> None:
    arrays = _arrays(n=2)

    class Oracle(torch.nn.Module):
        """A stand-in model whose argmax is the stored target of the tile it is shown (by matching the image)."""

        def __init__(self, targets: np.ndarray, images: np.ndarray) -> None:
            super().__init__()
            self.targets, self.images = torch.from_numpy(targets), torch.from_numpy(images)

        def forward(self, x: torch.Tensor) -> torch.Tensor:
            out = torch.zeros(x.shape[0], 3, 512, 512)
            for b in range(x.shape[0]):
                probe = (x[b] * torch.tensor([0.229, 0.224, 0.225]).view(3, 1, 1) + torch.tensor([0.485, 0.456, 0.406]).view(3, 1, 1)) * 255.0
                match = (self.images.permute(0, 3, 1, 2).float() - probe).abs().flatten(1).sum(1).argmin()
                out[b] = torch.nn.functional.one_hot(self.targets[match].long(), 3).permute(2, 0, 1).float()
            return out

    assert train_arm.validate(Oracle(arrays["targets"], arrays["images"]), arrays, [0, 1], "cpu") == pytest.approx(1.0, abs=1e-6)
