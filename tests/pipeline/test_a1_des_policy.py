# ruff: noqa: E501, PT018
"""A learned policy as the dispatcher of the reference DES (A1 evaluation, FR-007-31, FR-007-44) and the counter-based draws of the environment.

Oracles: the exported policy fixtures of spec 007 (`tests/fixtures/haulage/policy/{ppo,attention}`), the adapter's own classical runs for the
loads-per-seed comparison, a Python big-integer SplitMix64 for the environment's tensor implementation, the trace schema for the header.
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest
import torch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "support"))
import p007_busy as busy
import p007_kit as kit
from pitstudio_pipeline.dispatch import env as env_module
from pitstudio_pipeline.haulage.adapter import run_shift
from pitstudio_pipeline.haulage.errors import InvalidScenario, PolicyPinMismatch

FIX = kit.ROOT / "tests" / "fixtures" / "haulage" / "policy"
M64 = (1 << 64) - 1


def splitmix64(z: int) -> int:
    z &= M64
    z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & M64
    z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & M64
    return z ^ (z >> 31)


def signed(x: int) -> int:
    return x - (1 << 64) if x >> 63 else x


@pytest.mark.req("FR-007-23")
def test_the_tensor_splitmix64_equals_the_big_integer_reference():
    xs = [0, 1, 2**63 - 1, 12345678901234567, 0x9E3779B97F4A7C15 & M64, M64 >> 1]
    got = env_module.splitmix64(torch.tensor([signed(x) for x in xs], dtype=torch.int64))
    assert [int(v) & M64 for v in got] == [splitmix64(x) for x in xs]


def policy_bundle(tmp_path: Path, policy: str, fleet: int = 6) -> tuple[Path, tuple[Path, Path]]:
    d = tmp_path / policy
    d.mkdir()
    for name in ("policy.onnx", "policy-io.json"):
        shutil.copyfile(FIX / policy / name, d / name)
    io = json.loads((d / "policy-io.json").read_text(encoding="utf-8"))
    b = busy.busy_bundle("sptf", "traffic", n_trucks=fleet, horizon=3600.0, profile="engine")
    b["dispatcher"] = {
        "id": policy,
        "policy": {
            "artefact_id": io["policy"]["artefact_id"],
            "onnx_sha256": io["policy"]["onnx"]["sha256"],
            "layout_version": 1,
        },
    }
    return kit.write_bundle(tmp_path, b, f"{policy}.json"), (d / "policy.onnx", d / "policy-io.json")


@pytest.mark.req("FR-007-31")
@pytest.mark.parametrize("policy", ["ppo", "attention"])
def test_a_policy_dispatcher_runs_a_traffic_shift_deterministically_and_validates_its_header(tmp_path, policy):
    bundle, files = policy_bundle(tmp_path, policy)
    a = run_shift(bundle, seed=11, policy_files=files)
    b = run_shift(bundle, seed=11, policy_files=files)
    assert a.cyclelog == b.cyclelog and a.trace["results"] == b.trace["results"]
    assert a.trace["header"]["dispatcher"] == policy and a.trace["header"]["policy"]["layout_version"] == 1
    assert a.trace["results"]["cycles"] > 5 and a.kpis["fleet"]["production_tph"] > 0
    assert not list(kit.schema_validator("des-trace").iter_errors(a.trace)), (
        "the trace header must carry the policy reference"
    )
    assert {r["node"] for r in a.cyclelog if r["event"] == "load"} <= {1, 2}  # only declared loaders are ever chosen


@pytest.mark.req("FR-007-44")
def test_a_policy_run_without_files_or_with_another_pin_is_refused(tmp_path):
    bundle, files = policy_bundle(tmp_path, "ppo")
    with pytest.raises(InvalidScenario):
        run_shift(bundle, seed=1)
    doc = json.loads(bundle.read_text(encoding="utf-8"))
    doc["dispatcher"]["policy"]["onnx_sha256"] = "0" * 64
    other = kit.write_bundle(tmp_path, doc, "tampered.json")
    with pytest.raises(PolicyPinMismatch):
        run_shift(other, seed=1, policy_files=files)


@pytest.mark.req("FR-007-33")
def test_the_adapter_restores_the_engine_after_a_policy_run(tmp_path):
    from minehaulsim.des import sim

    before = (sim._Sim._depart_loaded, sim._Sim._dumped, sim._Sim._go_load, sim._Sim._arrive_dump)
    bundle, files = policy_bundle(tmp_path, "attention", fleet=3)
    run_shift(bundle, seed=2, policy_files=files)
    assert (sim._Sim._depart_loaded, sim._Sim._dumped, sim._Sim._go_load, sim._Sim._arrive_dump) == before
