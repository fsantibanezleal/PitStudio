# ruff: noqa: E501, PT018
"""T-018-060 and T-009-070: the browser models of track M1 leave the pipeline as ONNX files whose signature, size and parity are
checked before a file is shipped (D1 U-Net scores, B2 detector).

Requirements: FR-018-57 (golden set of at least 200 inputs, max abs 1e-4 on fp32, top-1 agreement >= 0.995), FR-018-58 (the
detector feed: u8 to float32 table equal to the spec 009 preprocessing), FR-009-35 (post-processor and top-300 inside the graph, no NMS),
FR-012-20 and FR-012-19 (the U-Net and its class order), FR-018-65 (at most 25,000,000 bytes per engine asset).

Oracles: a tiny hand-built ONNX convolution (the expected output is computed with numpy), PyTorch CPU on the same weights for the U-Net
export, the arithmetic of the normalisation `(i / 255 - mean) / std` written out with numpy float32 per channel, and the file size in bytes.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
import pytest
from pitstudio_pipeline.export import browser_models as bm

pytestmark = pytest.mark.req("FR-018-57")


def _tiny_conv_onnx(path: Path, *, channels: int = 3, name_in: str = "image", name_out: str = "scores") -> Path:
    """A one-layer 3 x 3 convolution with fixed weights (float32 [N, C, H, W] in and out)."""
    import onnx
    from onnx import TensorProto, helper, numpy_helper

    rng = np.random.default_rng(7)
    w = rng.normal(size=(channels, channels, 3, 3)).astype(np.float32)
    b = rng.normal(size=(channels,)).astype(np.float32)
    node = helper.make_node("Conv", [name_in, "w", "b"], [name_out], pads=[1, 1, 1, 1])
    graph = helper.make_graph(
        [node],
        "tiny",
        [helper.make_tensor_value_info(name_in, TensorProto.FLOAT, ["N", channels, 16, 16])],
        [helper.make_tensor_value_info(name_out, TensorProto.FLOAT, ["N", channels, 16, 16])],
        initializer=[numpy_helper.from_array(w, "w"), numpy_helper.from_array(b, "b")],
    )
    model = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 17)])
    model.ir_version = 10
    onnx.save(model, str(path))
    return path


def test_normalisation_tables_equal_the_per_channel_arithmetic() -> None:
    tables = bm.normalisation_tables()
    assert tables.shape == (3, 256) and tables.dtype == np.float32
    mean = np.array([0.485, 0.456, 0.406], dtype=np.float32)
    std = np.array([0.229, 0.224, 0.225], dtype=np.float32)
    i = np.arange(256, dtype=np.float32)
    for c in range(3):
        want = ((i / np.float32(255.0)) - mean[c]) / std[c]
        assert np.array_equal(tables[c], want.astype(np.float32))
    assert hashlib.sha256(tables.tobytes()).hexdigest() == bm.normalisation_tables_sha256()


def test_tile_to_input_equals_the_training_normalisation() -> None:
    from pitstudio_pipeline.fragmentation.unet import normalise

    rng = np.random.default_rng(3)
    tile = rng.integers(0, 256, size=(512, 512, 3), dtype=np.uint8)
    got = bm.tile_to_input(tile)
    assert got.shape == (3, 512, 512) and got.dtype == np.float32
    assert np.max(np.abs(got - normalise(tile).numpy())) <= 1e-6


def test_tile_to_input_refuses_a_wrong_tile() -> None:
    with pytest.raises(ValueError, match="512"):
        bm.tile_to_input(np.zeros((256, 256, 3), dtype=np.uint8))
    with pytest.raises(ValueError, match="uint8"):
        bm.tile_to_input(np.zeros((512, 512, 3), dtype=np.float32))


def test_ort_reference_matches_numpy_on_a_tiny_graph(tmp_path: Path) -> None:
    path = _tiny_conv_onnx(tmp_path / "tiny.onnx")
    x = np.random.default_rng(1).normal(size=(2, 3, 16, 16)).astype(np.float32)
    got = bm.ort_run(path, {"image": x})["scores"]
    assert got.shape == (2, 3, 16, 16) and got.dtype == np.float32
    # oracle: the same convolution written with numpy
    import onnx
    from onnx import numpy_helper

    inits = {i.name: numpy_helper.to_array(i) for i in onnx.load(str(path)).graph.initializer}
    padded = np.pad(x, ((0, 0), (0, 0), (1, 1), (1, 1)))
    want = np.zeros_like(x)
    for n in range(2):
        for o in range(3):
            acc = np.full((16, 16), inits["b"][o], dtype=np.float64)
            for c in range(3):
                for dy in range(3):
                    for dx in range(3):
                        acc += inits["w"][o, c, dy, dx] * padded[n, c, dy : dy + 16, dx : dx + 16]
            want[n, o] = acc
    assert np.max(np.abs(got - want)) <= 1e-4


def test_parity_record_passes_within_the_tolerance_and_counts_the_golden_set() -> None:
    ref = np.random.default_rng(5).random((200, 3, 4, 4)).astype(np.float32)
    got = ref + np.float32(5e-5)
    rec = bm.parity_scores(got, ref, max_abs=1e-4, agreement_min=0.995)
    assert rec["verdict"] == "pass" and rec["vectors"] == 200
    assert rec["max_abs"] == pytest.approx(5e-5, rel=0.05)
    assert rec["top1_agreement"] == 1.0


def test_parity_record_fails_above_the_tolerance_or_below_the_agreement() -> None:
    ref = np.random.default_rng(6).random((200, 3, 4, 4)).astype(np.float32)
    assert bm.parity_scores(ref + np.float32(2e-4), ref, max_abs=1e-4, agreement_min=0.995)["verdict"] == "fail"
    swapped = ref.copy()
    swapped[:, [0, 1]] = swapped[:, [1, 0]]  # the arg-max class changes almost everywhere
    assert bm.parity_scores(swapped, ref, max_abs=10.0, agreement_min=0.995)["verdict"] == "fail"


def test_parity_refuses_a_golden_set_below_200_inputs() -> None:
    ref = np.zeros((199, 3, 4, 4), dtype=np.float32)
    with pytest.raises(bm.BrowserModelError, match="200"):
        bm.parity_scores(ref, ref, max_abs=1e-4, agreement_min=0.995)


def test_size_gate_refuses_a_file_over_the_lane_gate(tmp_path: Path) -> None:
    small = tmp_path / "small.onnx"
    small.write_bytes(b"x" * 1000)
    assert bm.check_size(small) == 1000
    big = tmp_path / "big.onnx"
    with big.open("wb") as fh:
        fh.truncate(bm.LANE_GATE_BYTES + 1)
    with pytest.raises(bm.BrowserModelError, match="25000000"):
        bm.check_size(big)


def test_unet_export_matches_pytorch_and_declares_the_scores_signature(tmp_path: Path) -> None:
    import onnx
    import torch
    from pitstudio_pipeline.fragmentation.unet import build_unet, normalise

    torch.manual_seed(0)
    model = build_unet(encoder_weights=None).eval()
    rec = bm.export_unet(model, tmp_path / "unet.onnx")
    assert rec["bytes"] == (tmp_path / "unet.onnx").stat().st_size <= bm.LANE_GATE_BYTES * 3  # an untrained net of the real size
    assert rec["sha256"] == hashlib.sha256((tmp_path / "unet.onnx").read_bytes()).hexdigest()
    graph = onnx.load(str(tmp_path / "unet.onnx")).graph
    assert [i.name for i in graph.input] == ["image"] and [o.name for o in graph.output] == ["scores"]
    tile = np.random.default_rng(9).integers(0, 256, size=(512, 512, 3), dtype=np.uint8)
    x = bm.tile_to_input(tile)[None]
    got = bm.ort_run(tmp_path / "unet.onnx", {"image": x})["scores"]
    with torch.no_grad():
        want = torch.softmax(model(torch.from_numpy(normalise(tile).numpy())[None]), dim=1).numpy()
    assert got.shape == (1, 3, 512, 512)
    assert np.max(np.abs(got - want)) <= 1e-4
    assert np.allclose(got.sum(axis=1), 1.0, atol=1e-5)


def test_fp16_variant_keeps_float32_io_shrinks_the_file_and_stays_close(tmp_path: Path) -> None:
    src = _tiny_conv_onnx(tmp_path / "tiny.onnx", channels=16)  # 2,304 weights: the Cast nodes cost less than the halved weights save
    out = bm.make_fp16(src, tmp_path / "tiny-fp16.onnx")
    assert out.stat().st_size < src.stat().st_size
    x = np.random.default_rng(2).normal(size=(1, 16, 16, 16)).astype(np.float32)
    a = bm.ort_run(src, {"image": x})["scores"]
    b = bm.ort_run(out, {"image": x})["scores"]
    assert b.dtype == np.float32  # the graph keeps its float32 inputs and outputs (spec 016, keep_io_types)
    assert np.max(np.abs(a - b)) <= 5e-2  # the weights are rounded to fp16 (relative 2^-11 per weight)


def test_weight_only_int8_stores_convolution_weights_per_channel_and_keeps_the_outputs_close(tmp_path: Path) -> None:
    import onnx
    from onnx import TensorProto, numpy_helper

    src = _tiny_conv_onnx(tmp_path / "tiny.onnx", channels=16)
    record = bm.quantize_weights_int8(src, tmp_path / "tiny-w8.onnx")
    out = Path(record["path"])
    assert record["bytes"] == out.stat().st_size and record["convolutions"] == 1
    model = onnx.load(str(out))
    inits = {i.name: i for i in model.graph.initializer}
    int8 = [i for i in model.graph.initializer if i.data_type == TensorProto.INT8 and len(i.dims) == 4]  # the zero points are int8 vectors
    assert len(int8) == 1 and tuple(int8[0].dims) == (16, 16, 3, 3)
    dq = [n for n in model.graph.node if n.op_type == "DequantizeLinear"]
    assert len(dq) == 1 and next(a.i for a in dq[0].attribute if a.name == "axis") == 0
    assert "b" in inits and inits["b"].data_type == TensorProto.FLOAT  # the bias stays float32
    assert out.stat().st_size < src.stat().st_size
    # per-channel scales: max |w_c| / 127, so the largest weight of every output channel is exact up to one step
    w = numpy_helper.to_array(next(i for i in onnx.load(str(src)).graph.initializer if i.name == "w"))
    scale = numpy_helper.to_array(next(i for i in model.graph.initializer if i.name.endswith("_s")))
    assert np.allclose(scale, np.abs(w.reshape(16, -1)).max(axis=1) / 127.0, rtol=1e-6)
    x = np.random.default_rng(4).normal(size=(1, 16, 16, 16)).astype(np.float32)
    a = bm.ort_run(src, {"image": x})["scores"]
    b = bm.ort_run(out, {"image": x})["scores"]
    # each weight moves by at most half a step, scale / 2 = max |w_c| / 254: the output error is bounded by the sum of those over the 144 taps
    bound = float(np.max(np.abs(w).reshape(16, -1).max(axis=1)) / 254.0 * np.abs(x).max() * 144)
    assert np.max(np.abs(a - b)) <= bound


def test_weight_only_int8_leaves_a_graph_without_convolutions_untouched(tmp_path: Path) -> None:
    import onnx
    from onnx import TensorProto, helper

    node = helper.make_node("Relu", ["x"], ["y"])
    graph = helper.make_graph(
        [node],
        "relu",
        [helper.make_tensor_value_info("x", TensorProto.FLOAT, [1, 4])],
        [helper.make_tensor_value_info("y", TensorProto.FLOAT, [1, 4])],
    )
    model = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 17)])
    model.ir_version = 10
    onnx.save(model, str(tmp_path / "relu.onnx"))
    with pytest.raises(bm.BrowserModelError, match="no convolution"):
        bm.quantize_weights_int8(tmp_path / "relu.onnx", tmp_path / "out.onnx")


def _report_of(entry: dict) -> dict:
    return {"schema_version": "1.0", "git_sha": "0" * 40, "generated": "2026-12-05T10:00:00Z", "engines": [entry]}


def test_parity_entry_of_the_detector_is_a_valid_report_entry_with_the_measured_errors() -> None:
    from pitstudio_pipeline._contracts import schema_errors

    record = {
        "engine": "detector",
        "vectors": 200,
        "max_error": {"abs_px": 0.12, "top1_agreement": 1.0, "mismatches": 0},
        "tolerance": {"class": "detector-wasm", "max_abs_px": 0.5, "top1_agreement_min": 0.995},
    }
    entry = bm.parity_entry(record, engine_version="1.0.0", browsers=["chromium"])
    assert schema_errors("parity-report.schema.json", _report_of(entry)) == []
    assert entry["verdict"] == "pass" and entry["fixtures"] == {"files": 1, "vectors": 200}
    assert entry["max_error"]["abs_px"] == 0.12 and entry["browsers"] == ["chromium"]


def test_parity_entry_of_the_unet_and_the_verdict_follows_the_measured_error_not_the_record() -> None:
    from pitstudio_pipeline._contracts import schema_errors

    record = {
        "engine": "unet",
        "vectors": 200,
        "max_error": {"abs": 3e-5, "top1_agreement": 0.99999},
        "tolerance": {"class": "ml-wasm-fp32", "max_abs": 1e-4, "top1_agreement_min": 0.995},
        "verdict": "fail",  # a claim in the record is ignored: the numbers decide
    }
    entry = bm.parity_entry(record, engine_version="1.0.0", browsers=["chromium"])
    assert schema_errors("parity-report.schema.json", _report_of(entry)) == [] and entry["verdict"] == "pass"
    worse = {**record, "max_error": {"abs": 2e-4, "top1_agreement": 0.99999}}
    bad = bm.parity_entry(worse, engine_version="1.0.0", browsers=["chromium"])
    assert bad["verdict"] == "fail" and schema_errors("parity-report.schema.json", _report_of(bad)) == []


def test_parity_entry_refuses_fewer_than_200_vectors_for_a_model_and_an_unknown_engine() -> None:
    record = {"engine": "unet", "vectors": 199, "max_error": {"abs": 1e-6, "top1_agreement": 1.0}, "tolerance": {"class": "ml-wasm-fp32", "max_abs": 1e-4, "top1_agreement_min": 0.995}}
    with pytest.raises(bm.BrowserModelError, match="200"):
        bm.parity_entry(record, engine_version="1.0.0", browsers=["chromium"])
    with pytest.raises(bm.BrowserModelError, match="engine"):
        bm.parity_entry({**record, "engine": "gns", "vectors": 200}, engine_version="1.0.0", browsers=["chromium"])


def test_model_manifest_lists_every_file_with_its_size_and_hash_and_refuses_a_big_file_or_a_repeated_id(tmp_path: Path) -> None:
    (tmp_path / "ort").mkdir()
    (tmp_path / "a.onnx").write_bytes(b"abc" * 100)
    (tmp_path / "ort" / "r.wasm").write_bytes(b"w" * 50)
    got = bm.write_model_manifest(tmp_path, [{"id": "a-model", "path": "a.onnx", "engine": "detector"}, {"id": "ort-wasm", "path": "ort/r.wasm", "engine": "runtime"}])
    on_disk = json.loads((tmp_path / "manifest.json").read_text())
    assert on_disk == json.loads(json.dumps(got)) and on_disk["kind"] == "model-assets"
    a = on_disk["artefacts"][0]
    assert a["bytes"] == 300 and a["sha256"] == hashlib.sha256(b"abc" * 100).hexdigest() and a["engine"] == "detector"
    with pytest.raises(bm.BrowserModelError, match="twice"):
        bm.write_model_manifest(tmp_path, [{"id": "x", "path": "a.onnx"}, {"id": "x", "path": "a.onnx"}])
    with (tmp_path / "big.onnx").open("wb") as fh:
        fh.truncate(bm.LANE_GATE_BYTES + 1)
    with pytest.raises(bm.BrowserModelError, match="25000000"):
        bm.write_model_manifest(tmp_path, [{"id": "big", "path": "big.onnx"}])


def test_parity_entry_drops_the_metrics_the_report_schema_does_not_know() -> None:
    from pitstudio_pipeline._contracts import schema_errors

    record = {
        "engine": "detector",
        "vectors": 200,
        "max_error": {"abs_px": 0.0002, "abs_score": 7e-5, "top1_agreement": 1.0, "mismatches": 0},
        "tolerance": {"class": "detector-wasm", "max_abs_px": 0.5, "top1_agreement_min": 0.995},
    }
    entry = bm.parity_entry(record, engine_version="1.0.0", browsers=["chromium"])
    assert "abs_score" not in entry["max_error"]
    assert schema_errors("parity-report.schema.json", _report_of(entry)) == []
