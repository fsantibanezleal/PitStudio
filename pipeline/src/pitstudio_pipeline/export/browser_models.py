"""ONNX files of the two models that run in the browser (track M1): the D1 U-Net and the B2 D-FINE-N detector.

The browser engines feed these graphs with the shipped frame and compare the answer with ONNX Runtime CPU on the same file
(FR-018-57, FR-018-58). This module is the Python side of that contract:

* `export_unet` writes the U-Net as `image` float32 [N, 3, 512, 512] (ImageNet-normalised, FR-012-20) to `scores` float32
  [N, 3, 512, 512] (the softmax over background, interior and boundary), so that the browser needs only the u8 lookup tables
  of `normalisation_tables` and the decoder of FR-012-19;
* `make_fp16` and `quantize_unet` are the reduced-precision variants of spec 016 (a file over the lane gate of
  FR-018-65 only goes live in a variant that fits, with its parity recorded);
* `ort_run` is the reference (ONNX Runtime CPU) and `parity_scores` the verdict against a second runtime;
* `write_golden_bundle` stores a golden set as flat little-endian files with their SHA-256, the format that the browser
  parity runner reads (a golden set of the real models is never committed: it holds the held-out inputs).

Nothing here trains; no Mendeley image is written by this module.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np

LANE_GATE_BYTES = 25_000_000  # FR-018-65: the largest engine-specific asset of a live engine
GOLDEN_MIN = 200  # FR-018-57
UNET_TILE = 512
UNET_OPSET = 17  # spec 016 and FR-012-42
IMAGENET_MEAN = (0.485, 0.456, 0.406)
IMAGENET_STD = (0.229, 0.224, 0.225)


class BrowserModelError(Exception):
    """A model file or a parity run that cannot ship; the message says why."""


def normalisation_tables() -> np.ndarray:
    """float32 [3, 256]: entry [c, i] is (i / 255 - mean_c) / std_c in float32, the training normalisation of a u8 value."""
    i = np.arange(256, dtype=np.float32)
    unit = i / np.float32(255.0)
    mean = np.array(IMAGENET_MEAN, dtype=np.float32)
    std = np.array(IMAGENET_STD, dtype=np.float32)
    return np.stack([((unit - mean[c]) / std[c]).astype(np.float32) for c in range(3)])


def normalisation_tables_sha256() -> str:
    return hashlib.sha256(normalisation_tables().tobytes()).hexdigest()


def tile_to_input(tile: np.ndarray) -> np.ndarray:
    """(512, 512, 3) uint8 RGB to the float32 [3, 512, 512] graph input through the lookup tables."""
    tile = np.asarray(tile)
    if tile.dtype != np.uint8:
        raise ValueError(f"the tile must be uint8, got {tile.dtype}")
    if tile.shape != (UNET_TILE, UNET_TILE, 3):
        raise ValueError(f"the tile must be {UNET_TILE} x {UNET_TILE} x 3, got {tile.shape}")
    tables = normalisation_tables()
    return np.stack([tables[c][tile[:, :, c]] for c in range(3)])


def check_size(path: Path) -> int:
    """Bytes of the file, or `BrowserModelError` when it is over the lane gate."""
    size = Path(path).stat().st_size
    if size > LANE_GATE_BYTES:
        raise BrowserModelError(f"{Path(path).name} is {size} bytes, over the lane gate of {LANE_GATE_BYTES} bytes")
    return size


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def ort_run(path: Path, inputs: Mapping[str, np.ndarray]) -> dict[str, np.ndarray]:
    """ONNX Runtime CPU outputs of the graph at `path` (the reference of FR-018-57 and FR-018-58)."""
    import onnxruntime as ort

    session = ort.InferenceSession(str(path), providers=["CPUExecutionProvider"])
    names = [o.name for o in session.get_outputs()]
    return dict(zip(names, session.run(names, dict(inputs)), strict=True))


def parity_scores(
    got: np.ndarray, ref: np.ndarray, *, max_abs: float, agreement_min: float
) -> dict[str, Any]:
    """Verdict of `got` against `ref` ([N, C, ...] class scores): largest absolute difference and arg-max agreement."""
    got, ref = np.asarray(got, dtype=np.float32), np.asarray(ref, dtype=np.float32)
    if got.shape != ref.shape or got.ndim < 2:
        raise BrowserModelError(f"shapes differ: {got.shape} against {ref.shape}")
    if got.shape[0] < GOLDEN_MIN:
        raise BrowserModelError(f"a golden set holds at least {GOLDEN_MIN} inputs, got {got.shape[0]}")
    if not (np.isfinite(got).all() and np.isfinite(ref).all()):
        raise BrowserModelError("a score is not finite")
    worst = float(np.max(np.abs(got - ref)))
    agreement = float(np.mean(got.argmax(axis=1) == ref.argmax(axis=1)))
    ok = worst <= max_abs and agreement >= agreement_min
    return {
        "vectors": int(got.shape[0]),
        "max_abs": worst,
        "top1_agreement": agreement,
        "tolerance": {"max_abs": max_abs, "top1_agreement_min": agreement_min},
        "verdict": "pass" if ok else "fail",
    }


def _file_record(path: Path, **extra: Any) -> dict[str, Any]:
    return {"path": str(path), "sha256": sha256_of(path), "bytes": Path(path).stat().st_size, **extra}


def export_unet(model: Any, path: Path) -> dict[str, Any]:
    """The fp32 U-Net graph `image` [N, 3, 512, 512] to `scores` [N, 3, 512, 512] (softmax inside), opset 17, dynamic batch."""
    import torch
    from torch import nn

    class Scores(nn.Module):
        def __init__(self, net: nn.Module) -> None:
            super().__init__()
            self.net = net

        def forward(self, image: torch.Tensor) -> torch.Tensor:
            return torch.softmax(self.net(image), dim=1)

    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    wrapped = Scores(model.eval()).eval()
    dummy = torch.zeros(1, 3, UNET_TILE, UNET_TILE, dtype=torch.float32)
    with torch.no_grad():
        torch.onnx.export(
            wrapped,
            (dummy,),
            str(out),
            input_names=["image"],
            output_names=["scores"],
            dynamic_axes={"image": {0: "batch"}, "scores": {0: "batch"}},
            opset_version=UNET_OPSET,
            dynamo=False,
        )
    import onnx

    onnx.checker.check_model(onnx.load(str(out)))
    return _file_record(out, opset=UNET_OPSET, input="image", output="scores")


def make_fp16(src: Path, dst: Path) -> Path:
    """The spec 016 fp16 variant (float32 inputs and outputs kept, sensitive operator types in fp32)."""
    import onnx

    from pitstudio_pipeline.export.precision import make_variant

    opset = next(int(o.version) for o in onnx.load(str(src)).opset_import if o.domain in ("", "ai.onnx"))
    return make_variant(Path(src), Path(dst), "fp16", config={"opset": opset, "gemm_heavy": False})


def quantize_unet(fp32_path: Path, int8_path: Path, calibration_tiles: Sequence[np.ndarray]) -> dict[str, Any]:
    """Static QDQ int8 of the U-Net from float32 [3, 512, 512] calibration inputs (the spec 012 export, FR-012-42)."""
    from pitstudio_pipeline.fragmentation.export_int8 import inspect_qdq, quantize_qdq

    quantize_qdq(Path(fp32_path), Path(int8_path), calibration_tiles)
    return _file_record(int8_path, qdq=inspect_qdq(int8_path), calibration_inputs=len(calibration_tiles))


def export_detector(checkpoint: Path, path: Path) -> dict[str, Any]:
    """The D-FINE graph of a checkpoint (FR-009-35: post-processor and top-300 inside, no NMS), checked and size-gated."""
    import onnx

    from pitstudio_pipeline.perception.export_hooks import export_dfine_onnx, inspect_dfine

    out = export_dfine_onnx(Path(checkpoint), Path(path))
    inspect_dfine(onnx.load(str(out)))
    return _file_record(out, size_gate=check_size(out))


def write_golden_bundle(folder: Path, name: str, arrays: Mapping[str, np.ndarray], meta: Mapping[str, Any]) -> dict[str, Any]:
    """Flat little-endian files `<name>.<array>.bin` with a manifest (shape, dtype, SHA-256 of each); returns the manifest."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    files: dict[str, Any] = {}
    for key, array in arrays.items():
        a = np.ascontiguousarray(array)
        if a.dtype.byteorder == ">":
            a = a.astype(a.dtype.newbyteorder("<"))
        fname = f"{name}.{key}.bin"
        (folder / fname).write_bytes(a.tobytes())
        files[key] = {"file": fname, "dtype": a.dtype.name, "shape": list(a.shape), "sha256": hashlib.sha256(a.tobytes()).hexdigest()}
    manifest = {"name": name, "files": files, **dict(meta)}
    (folder / f"{name}.json").write_text(json.dumps(manifest, indent=1, sort_keys=True), encoding="utf-8")
    return manifest
