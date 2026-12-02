"""TSTR-only int8 export of the D1 U-Net (spec 012, FR-012-42, FR-012-43, NFR-012-01, SC-012-05).

The live-lane model is the TSTR U-Net (its weights saw no Mendeley image): exported to ONNX opset 17 (spec 016), then
statically quantised in QDQ format with per-channel weights and per-tensor activations, calibrated on 500 seeded
synthetic training tiles that are disjoint from every evaluation set. `accept_int8` turns the fp32-versus-int8
measurements into the SC-012-05 verdict and the lane: a model that changes the mean foreground IoU on the real test
originals or the synthetic MRE by more than 1 percentage point, or whose mean mask IoU against fp32 is below 0.99, is
rejected and the page gets precomputed outputs (FR-000-02); a model over 25 x 10^6 bytes does not go live either.
"""

from __future__ import annotations

import math
import random
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

import numpy as np

OPSET = 17
SIZE_BUDGET_BYTES = 25_000_000  # NFR-012-01
CALIBRATION_TILES = 500
DELTA_IOU_MAX_PP = 1.0
DELTA_MRE_MAX_PP = 1.0
MASK_IOU_MIN = 0.99


def export_fp32(model: Any, path: Path, *, size_px: int = 512) -> Path:
    """ONNX opset 17 with input `image` float32 [N, 3, H, W] and output `logits`; the batch axis is dynamic."""
    import torch

    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    dummy = torch.zeros(1, 3, size_px, size_px, dtype=torch.float32)
    kwargs: dict[str, Any] = {
        "input_names": ["image"],
        "output_names": ["logits"],
        "dynamic_axes": {"image": {0: "batch"}, "logits": {0: "batch"}},
        "opset_version": OPSET,
    }
    model = model.eval()
    try:
        torch.onnx.export(model, (dummy,), str(out), dynamo=False, **kwargs)
    except TypeError:  # a torch without the legacy flag
        torch.onnx.export(model, (dummy,), str(out), **kwargs)
    return out


def choose_calibration(train_ids: Sequence[Any], evaluation_ids: Iterable[Any], *, n: int = CALIBRATION_TILES, seed: int) -> list:
    """`n` seeded training ids, none of them an evaluation id (FR-012-42)."""
    evaluation = set(evaluation_ids)
    overlap = [i for i in train_ids if i in evaluation]
    if overlap:
        raise ValueError(f"training ids overlap the evaluation ids ({len(overlap)} shared, first {overlap[0]!r}): calibration must be disjoint from evaluation")
    pool = sorted(set(train_ids), key=str)
    if len(pool) < n:
        raise ValueError(f"calibration needs {n} training tiles, only {len(pool)} available")
    rng = random.Random(seed)
    return sorted(rng.sample(pool, n), key=str)


class _Reader:
    def __init__(self, images: Iterable[np.ndarray], input_name: str) -> None:
        self._iter = iter([np.asarray(i, dtype=np.float32)[None] for i in images])
        self._name = input_name

    def get_next(self) -> dict[str, np.ndarray] | None:
        batch = next(self._iter, None)
        return None if batch is None else {self._name: batch}


def quantize_qdq(fp32_path: Path, int8_path: Path, calibration_images: Iterable[np.ndarray]) -> Path:
    """Static QDQ int8: per-channel int8 weights, per-tensor uint8 activations, MinMax calibration."""
    from onnxruntime.quantization import CalibrationMethod, QuantFormat, QuantType, quantize_static

    out = Path(int8_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    quantize_static(
        str(fp32_path),
        str(out),
        _Reader(calibration_images, "image"),
        quant_format=QuantFormat.QDQ,
        per_channel=True,
        weight_type=QuantType.QInt8,
        activation_type=QuantType.QUInt8,
        calibrate_method=CalibrationMethod.MinMax,
    )
    return out


def inspect_qdq(path: Path) -> dict[str, Any]:
    """Opset and QDQ structure of a quantised model: weight nodes with an `axis`, activation nodes without."""
    import onnx

    model = onnx.load(str(path))
    initializers = {i.name: i for i in model.graph.initializer}
    per_channel = per_tensor = q = dq = 0
    for node in model.graph.node:
        if node.op_type == "QuantizeLinear":
            q += 1
        elif node.op_type == "DequantizeLinear":
            dq += 1
            has_axis = any(a.name == "axis" for a in node.attribute)
            if node.input[0] in initializers:
                per_channel += 1 if has_axis else 0
            else:
                per_tensor += 0 if has_axis else 1
    return {
        "opset": {o.domain: o.version for o in model.opset_import}[""],
        "quantize_linear": q,
        "dequantize_linear": dq,
        "per_channel_weight_nodes": per_channel,
        "per_tensor_activation_nodes": per_tensor,
        "size_bytes": Path(path).stat().st_size,
    }


def within_budget(path: Path) -> bool:
    return Path(path).stat().st_size <= SIZE_BUDGET_BYTES


def _finite(name: str, value: float, lo: float | None = None, hi: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float | np.floating | np.integer) or not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number, got {value!r}")
    if (lo is not None and value < lo) or (hi is not None and value > hi):
        raise ValueError(f"{name} must lie in [{lo}, {hi}], got {value!r}")
    return float(value)


def accept_int8(
    *, fp32_iou: float, int8_iou: float, fp32_mre: float, int8_mre: float, mask_iou: float, size_bytes: int
) -> dict[str, Any]:
    """SC-012-05: |delta IoU| <= 1 pp, |delta MRE| <= 1 pp, mean mask IoU >= 0.99; the lane follows (FR-000-02)."""
    fp32_iou, int8_iou = _finite("fp32_iou", fp32_iou, 0.0, 1.0), _finite("int8_iou", int8_iou, 0.0, 1.0)
    fp32_mre, int8_mre = _finite("fp32_mre", fp32_mre, 0.0), _finite("int8_mre", int8_mre, 0.0)
    mask_iou, size_bytes = _finite("mask_iou", mask_iou, 0.0, 1.0), _finite("size_bytes", size_bytes, 0.0)
    d_iou, d_mre = 100.0 * (int8_iou - fp32_iou), 100.0 * (int8_mre - fp32_mre)
    reasons: list[str] = []
    if abs(d_iou) > DELTA_IOU_MAX_PP + 1e-9:
        reasons.append(f"mean foreground IoU on the real test originals changes by {d_iou:+.2f} pp (limit 1.0)")
    if abs(d_mre) > DELTA_MRE_MAX_PP + 1e-9:
        reasons.append(f"synthetic MRE changes by {d_mre:+.2f} pp (limit 1.0)")
    if mask_iou < MASK_IOU_MIN - 1e-12:
        reasons.append(f"mean mask IoU against fp32 is {mask_iou:.4f} (minimum {MASK_IOU_MIN})")
    status = "rejected" if reasons else "pass"
    if size_bytes > SIZE_BUDGET_BYTES:
        reasons.append(f"size {int(size_bytes)} bytes is over the budget of {SIZE_BUDGET_BYTES}")
    return {
        "id": "SC-012-05",
        "status": status,
        "delta_iou_pp": d_iou,
        "delta_mre_pp": d_mre,
        "mask_iou": mask_iou,
        "size_bytes": int(size_bytes),
        "reasons": reasons,
        "lane": "live" if status == "pass" and size_bytes <= SIZE_BUDGET_BYTES else "precomputed",
    }


def not_run_acceptance(reason: str) -> dict[str, Any]:
    return {"id": "SC-012-05", "status": "not run", "reasons": [reason], "lane": "precomputed"}
