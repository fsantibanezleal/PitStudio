"""T-012-050 - FR-012-42, NFR-012-01: the TSTR-only int8 QDQ export (contract level).

Oracles (independent of the code under test): the ONNX graph read back with the `onnx` package (opset import, node op
types, the `axis` attribute and the scale length of the DequantizeLinear nodes that feed convolution weights), a tiny
two-convolution network standing in for the U-Net (the quantizer and exporter are the same code path), the size budget
of NFR-012-01 (at most 25 x 10^6 bytes) and hand-built calibration lists.

Expected public API (module `pitstudio_pipeline.fragmentation.export_int8`):

    OPSET = 17; SIZE_BUDGET_BYTES = 25_000_000; CALIBRATION_TILES = 500
    export_fp32(model, path, *, size_px=512) -> Path          ONNX opset 17, input `image` float32 [N, 3, H, W], output `logits`
    choose_calibration(train_ids, evaluation_ids, *, n=500, seed) -> list     n seeded training ids disjoint from every
        evaluation id; ValueError when the training ids and the evaluation ids overlap or fewer than n remain
    quantize_qdq(fp32_path, int8_path, calibration_images) -> Path
        static QDQ int8: per-channel weights (DequantizeLinear with `axis`), per-tensor activations; calibration_images is
        an iterable of float32 [3, H, W] arrays in the model's normalised input space
    inspect_qdq(path) -> {"opset", "quantize_linear", "dequantize_linear", "per_channel_weight_nodes",
                          "per_tensor_activation_nodes", "size_bytes"}
    within_budget(path) -> bool                                size_bytes <= SIZE_BUDGET_BYTES
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest
import torch
from torch import nn

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "pipeline" / "src"))

from pitstudio_pipeline.fragmentation import export_int8  # noqa: E402


class _Tiny(nn.Module):
    def __init__(self) -> None:
        super().__init__()
        self.a = nn.Conv2d(3, 8, 3, padding=1)
        self.b = nn.Conv2d(8, 3, 3, padding=1)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.b(torch.relu(self.a(x)))


def _calibration(n: int = 8, size: int = 32):
    rng = np.random.default_rng(0)
    return [rng.normal(size=(3, size, size)).astype(np.float32) for _ in range(n)]


@pytest.fixture(scope="module")
def models(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    folder = tmp_path_factory.mktemp("export")
    torch.manual_seed(0)
    fp32 = export_int8.export_fp32(_Tiny().eval(), folder / "tiny-fp32.onnx", size_px=32)
    int8 = export_int8.quantize_qdq(fp32, folder / "tiny-int8.onnx", _calibration())
    return fp32, int8


@pytest.mark.req("FR-012-42")
def test_the_fp32_export_is_opset_17_with_named_float32_io(models: tuple[Path, Path]) -> None:
    import onnx

    fp32, _ = models
    m = onnx.load(str(fp32))
    assert export_int8.OPSET == 17
    assert {o.domain: o.version for o in m.opset_import}[""] == 17
    assert [i.name for i in m.graph.input] == ["image"] and [o.name for o in m.graph.output] == ["logits"]
    assert m.graph.input[0].type.tensor_type.elem_type == onnx.TensorProto.FLOAT


@pytest.mark.req("FR-012-42")
def test_the_int8_model_is_static_qdq_with_per_channel_weights(models: tuple[Path, Path]) -> None:
    import onnx

    _, int8 = models
    info = export_int8.inspect_qdq(int8)
    assert info["opset"] == 17
    assert info["quantize_linear"] >= 1 and info["dequantize_linear"] >= 2
    assert info["per_channel_weight_nodes"] == 4  # per convolution one int8 weight and one int32 bias, both per-channel
    assert info["per_tensor_activation_nodes"] >= 1
    m = onnx.load(str(int8))
    ops = {n.op_type for n in m.graph.node}
    assert "QuantizeLinear" in ops and "DequantizeLinear" in ops and "QLinearConv" not in ops  # QDQ, not QOperator
    inits = {i.name: i for i in m.graph.initializer}
    for node in m.graph.node:
        if node.op_type == "DequantizeLinear" and node.input[0] in inits and inits[node.input[0]].data_type in (onnx.TensorProto.INT8, onnx.TensorProto.INT32):
            axis = next((a.i for a in node.attribute if a.name == "axis"), None)
            scale = onnx.numpy_helper.to_array(inits[node.input[1]])
            assert axis == 0 and scale.shape[0] in (8, 3)  # the output channels of the two convolutions


@pytest.mark.req("FR-012-42")
def test_the_int8_model_runs_and_stays_close_to_fp32(models: tuple[Path, Path]) -> None:
    import onnxruntime as ort

    fp32, int8 = models
    x = np.random.default_rng(5).normal(size=(1, 3, 32, 32)).astype(np.float32)
    ref = ort.InferenceSession(str(fp32), providers=["CPUExecutionProvider"]).run(None, {"image": x})[0]
    got = ort.InferenceSession(str(int8), providers=["CPUExecutionProvider"]).run(None, {"image": x})[0]
    assert got.shape == ref.shape and np.isfinite(got).all()
    assert np.abs(got - ref).max() < 0.15 * max(1.0, np.abs(ref).max())


@pytest.mark.req("NFR-012-01")
def test_the_size_budget(models: tuple[Path, Path]) -> None:
    _, int8 = models
    assert export_int8.within_budget(int8) and export_int8.SIZE_BUDGET_BYTES == 25_000_000
    assert export_int8.inspect_qdq(int8)["size_bytes"] == int8.stat().st_size


@pytest.mark.req("FR-012-42")
def test_the_calibration_list_is_500_seeded_ids_disjoint_from_every_evaluation_set() -> None:
    train = [f"t{i:05d}" for i in range(6000)]
    held = [f"h{i:05d}" for i in range(800)]
    a = export_int8.choose_calibration(train, held, n=500, seed=3)
    b = export_int8.choose_calibration(train, held, n=500, seed=3)
    assert len(a) == len(set(a)) == export_int8.CALIBRATION_TILES == 500 and a == b
    assert set(a) <= set(train) and set(a).isdisjoint(held)
    assert a != export_int8.choose_calibration(train, held, n=500, seed=4)
    # a training id that is also an evaluation id is refused (disjointness), as are too few tiles
    with pytest.raises(ValueError, match="evaluation"):
        export_int8.choose_calibration([*train, held[0]], held, n=500, seed=3)
    with pytest.raises(ValueError, match="calibration"):
        export_int8.choose_calibration(train[:100], held, n=500, seed=3)
