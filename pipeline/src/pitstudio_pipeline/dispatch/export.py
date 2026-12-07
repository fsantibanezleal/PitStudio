# ruff: noqa: E501
"""Export of a trained dispatch policy to ONNX and its use as a dispatcher (`s60_export`; FR-007-31, FR-007-33, FR-007-44, SC-007-03, NFR-007-03).

`export_policy` writes `policy.onnx` (fixed inputs `truck_features` [1, 40, 12], `target_features` [1, 16, 9], `truck_mask` [1, 40],
`target_mask` [1, 16]; output `logits` [1, 16]; IR version 10; opset 17 to 19) and `policy-io.json` (the layout of DC-007-04 with the SHA-256
of the file). `parity_report` compares ONNX Runtime CPU with PyTorch on golden states. `PolicyDispatcher` verifies the pin and the layout,
validates every input and returns the masked argmax of the logits, ties going to the lowest target index.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np
import torch

from ..haulage.errors import InvalidPolicyInput, NoServiceableLoader, PolicyPinMismatch
from .policies import AttentionPolicy, MlpPolicy

IR_VERSION = 10
MAX_BYTES = 2_000_000
SHAPES = {"truck_features": (1, 40, 12), "target_features": (1, 16, 9), "truck_mask": (1, 40), "target_mask": (1, 16)}
ARTEFACT_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,95}")
SHA = re.compile(r"[0-9a-f]{64}")
RTOL, ATOL, MAX_ABS = 1e-3, 1e-5, 1e-4
_LAYOUT = json.loads((Path(__file__).with_name("policy_io_layout.json")).read_text(encoding="utf-8"))


class _Wrapper(torch.nn.Module):
    """The graph of the export: the four inputs of DC-007-04 to the logits."""

    def __init__(self, policy: torch.nn.Module) -> None:
        super().__init__()
        self.policy = policy

    def forward(self, truck_features, target_features, truck_mask, target_mask):
        logits, _ = self.policy(truck_features, target_features, truck_mask, target_mask)
        return logits


def _identity(policy: Any) -> tuple[str, str]:
    if isinstance(policy, MlpPolicy):
        return "ppo", "shared-mlp"
    if isinstance(policy, AttentionPolicy):
        return "attention", "dense-attention"
    raise TypeError(f"only MlpPolicy and AttentionPolicy can be exported, got {type(policy).__name__}")


def export_policy(policy: torch.nn.Module, *, out_dir: Path, artefact_id: str, opset: int = 17) -> dict[str, Any]:
    """Write policy.onnx and policy-io.json into `out_dir` and return the manifest document."""
    pid, arch = _identity(policy)
    if isinstance(opset, bool) or not isinstance(opset, int) or not 17 <= opset <= 19:
        raise ValueError(f"opset must be an integer from 17 to 19, got {opset!r}")
    if not isinstance(artefact_id, str) or not ARTEFACT_ID.fullmatch(artefact_id):
        raise ValueError(f"artefact_id must match {ARTEFACT_ID.pattern}, got {artefact_id!r}")
    import onnx

    was_training = policy.training
    policy.eval()
    args = (
        torch.zeros(1, 40, 12),
        torch.zeros(1, 16, 9),
        torch.ones(1, 40, dtype=torch.bool),
        torch.ones(1, 16, dtype=torch.bool),
    )
    args[0][0, 0, 10] = 1.0
    try:
        with tempfile.TemporaryDirectory(prefix="pitstudio-export-") as tmp:
            path = Path(tmp) / "policy.onnx"
            torch.onnx.export(
                _Wrapper(policy),
                args,
                str(path),
                input_names=list(SHAPES),
                output_names=["logits"],
                opset_version=opset,
                dynamo=False,
            )
            model = onnx.load(str(path))
            model.ir_version = IR_VERSION
            onnx.checker.check_model(model)
            raw = model.SerializeToString()
            if len(raw) >= MAX_BYTES:
                raise ValueError(
                    f"the exported policy is {len(raw)} bytes; each policy must stay below {MAX_BYTES} (NFR-007-03)"
                )
            out = Path(out_dir)
            out.mkdir(parents=True, exist_ok=True)
            doc = {
                "schema_version": _LAYOUT["schema_version"],
                "layout_version": 1,
                "policy": {
                    "id": pid,
                    "architecture": arch,
                    "artefact_id": artefact_id,
                    "onnx": {
                        "path": "policy.onnx",
                        "sha256": hashlib.sha256(raw).hexdigest(),
                        "bytes": len(raw),
                        "opset": opset,
                        "ir_version": IR_VERSION,
                    },
                },
                **{k: v for k, v in _LAYOUT.items() if k not in ("schema_version", "layout_version")},
            }
            (out / "policy.onnx").write_bytes(raw)
            (out / "policy-io.json").write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8", newline="\n")
    finally:
        policy.train(was_training)
    return doc


def masked_argmax(logits: Any, mask: Any) -> int:
    """The lowest index among the maximal logits of the true entries of `mask` (FR-007-31)."""
    lg, m = np.asarray(logits), np.asarray(mask, dtype=bool)
    idx = np.flatnonzero(m)
    if idx.size == 0:
        raise NoServiceableLoader("every target is masked")
    vals = lg[idx].astype(np.float64)
    if not np.all(np.isfinite(vals)):
        raise InvalidPolicyInput("a logit of a serviceable target is not finite")
    return int(idx[int(np.argmax(vals))])


def _check_state(truck: Any, target: Any, truck_mask: Any, target_mask: Any) -> None:
    """DC-007-04 input validation (FR-007-44): numpy arrays of the exact dtypes and shapes, every feature finite, padded slots included."""
    spec = (
        ("truck_features", truck, np.float32),
        ("target_features", target, np.float32),
        ("truck_mask", truck_mask, np.bool_),
        ("target_mask", target_mask, np.bool_),
    )
    for name, arr, dtype in spec:
        if not isinstance(arr, np.ndarray):
            raise InvalidPolicyInput(f"{name} must be a numpy array, got {type(arr).__name__}")
        if arr.dtype != dtype:
            raise InvalidPolicyInput(f"{name} must be {np.dtype(dtype).name}, got {arr.dtype}")
        if arr.shape != SHAPES[name]:
            raise InvalidPolicyInput(f"{name} must have shape {list(SHAPES[name])}, got {list(arr.shape)}")
        if dtype is np.float32 and not np.all(np.isfinite(arr)):
            raise InvalidPolicyInput(f"{name} holds a non-finite feature")


def _session(path: Path):
    import onnxruntime as ort

    return ort.InferenceSession(str(path), providers=["CPUExecutionProvider"])


def _run(
    sess: Any, truck: np.ndarray, target: np.ndarray, truck_mask: np.ndarray, target_mask: np.ndarray
) -> np.ndarray:
    return sess.run(
        ["logits"],
        {"truck_features": truck, "target_features": target, "truck_mask": truck_mask, "target_mask": target_mask},
    )[0][0]


def parity_report(policy: torch.nn.Module, export_dir: Path, states: Sequence[dict]) -> dict[str, Any]:
    """ONNX Runtime CPU against PyTorch on golden states (SC-007-03): at least 200, rtol 1e-3, atol 1e-5, max abs 1e-4, 100 % masked-argmax agreement."""
    if len(states) < 200:
        raise ValueError(f"at least 200 golden states are required, got {len(states)}")
    for st in states:
        _check_state(st["truck"], st["target"], st["truck_mask"], st["target_mask"])
    sess = _session(Path(export_dir) / "policy.onnx")
    was_training = policy.training
    policy.eval()
    max_abs = max_rel = 0.0
    agree = 0
    within = True
    try:
        with torch.no_grad():
            for st in states:
                ref, _ = policy(*(torch.from_numpy(st[k]) for k in ("truck", "target", "truck_mask", "target_mask")))
                ref = ref.numpy()[0]
                got = _run(sess, st["truck"], st["target"], st["truck_mask"], st["target_mask"])
                m = st["target_mask"][0]
                diff = np.abs(got[m].astype(np.float64) - ref[m].astype(np.float64))
                max_abs = max(max_abs, float(diff.max()))
                max_rel = max(max_rel, float((diff / np.maximum(np.abs(ref[m]), 1e-12)).max()))
                within &= bool(np.all(diff <= ATOL + RTOL * np.abs(ref[m])))
                agree += int(masked_argmax(got, m) == masked_argmax(ref, m))
    finally:
        policy.train(was_training)
    passed = within and max_abs <= MAX_ABS and agree == len(states)
    return {
        "n_states": len(states),
        "max_abs_diff": max_abs,
        "max_rel_diff": max_rel,
        "argmax_agreement": agree / len(states),
        "rtol": RTOL,
        "atol": ATOL,
        "max_abs_limit": MAX_ABS,
        "passed": bool(passed),
        "status": "accepted" if passed else "rejected",
    }


class PolicyDispatcher:
    """An exported policy as a dispatcher: pin and layout checked on construction, every call validated, the masked argmax returned."""

    def __init__(self, onnx_path: Path, io_path: Path) -> None:
        raw = Path(onnx_path).read_bytes()
        try:
            doc = json.loads(Path(io_path).read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise InvalidPolicyInput(f"{io_path} is not valid JSON: {exc}") from exc
        if not isinstance(doc, dict):
            raise InvalidPolicyInput("the policy manifest must be a JSON object")
        if type(doc.get("layout_version")) is not int or doc["layout_version"] != 1:
            raise InvalidPolicyInput(
                f"unsupported layout version {doc.get('layout_version')!r}; this dispatcher reads layout 1"
            )
        try:
            pinned = doc["policy"]["onnx"]["sha256"]
        except (KeyError, TypeError) as exc:
            raise InvalidPolicyInput("the manifest has no policy.onnx.sha256") from exc
        if not isinstance(pinned, str) or not SHA.fullmatch(pinned):
            raise InvalidPolicyInput(f"the manifest digest is not a SHA-256: {pinned!r}")
        digest = hashlib.sha256(raw).hexdigest()
        if digest != pinned:
            raise PolicyPinMismatch(f"{onnx_path} has SHA-256 {digest}, the manifest pins {pinned}")
        self.sha256 = digest
        self.fixture = doc.get("fixture") is True
        self.policy_id = doc["policy"].get("id")
        import onnxruntime as ort

        self._sess = ort.InferenceSession(raw, providers=["CPUExecutionProvider"])

    def decide(self, truck: Any, target: Any, truck_mask: Any, target_mask: Any) -> int:
        """The target slot chosen for the deciding truck; raises InvalidPolicyInput or NoServiceableLoader."""
        _check_state(truck, target, truck_mask, target_mask)
        logits = _run(self._sess, truck, target, truck_mask, target_mask)
        return masked_argmax(logits, target_mask[0])


def copy_policy_files(src_dir: Path, dst_dir: Path) -> None:
    """Copy policy.onnx and policy-io.json (used to publish an exported policy next to its run)."""
    dst_dir.mkdir(parents=True, exist_ok=True)
    for name in ("policy.onnx", "policy-io.json"):
        shutil.copyfile(Path(src_dir) / name, Path(dst_dir) / name)
