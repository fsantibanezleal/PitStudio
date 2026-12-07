# ruff: noqa: E501
"""The A1 truck replay of one shift under the LP or a trained policy (FR-007-48; D7): the same window, fleet and seed as the classical
replay of `haulage.replay_shard`, run again with the dispatcher `lp`, `ppo` or `attention` and exported as 16-bit pose shards.

`python -m pitstudio_pipeline.dispatch.a1_policy_replay --recipe studio/recipes/cases/a1.yaml --data-root DIR --out DIR --work DIR
--dispatcher attention --policy-dir <train folder>/policy`. A position is the recorded cycle log interpolated along the road segments.
"""

from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

import yaml

from ..haulage import a1_run
from ..haulage.adapter import load_pin, run_shift
from ..haulage.replay_shard import build_replay, write_replay


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--recipe", type=Path, required=True)
    ap.add_argument("--data-root", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--work", type=Path, required=True)
    ap.add_argument("--dispatcher", required=True, choices=("lp", "ppo", "attention"))
    ap.add_argument("--policy-dir", type=Path)
    ap.add_argument("--fleet", type=int, default=16)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--start-s", type=float, default=3600.0)
    ap.add_argument("--window-s", type=float, default=1800.0)
    ap.add_argument("--fps", type=float, default=2.0)
    a = ap.parse_args(argv)
    params = yaml.safe_load(a.recipe.read_text(encoding="utf-8"))["stages"][0]["params"]
    geo = json.loads((a.data_root / params["inputs"]["road_network"]).read_text(encoding="utf-8"))
    scenario = dict(params["scenario"])
    limits = scenario["speed_limit_kmh"]
    scenario["speed_limit_kmh"] = {**limits, **{k.replace("_", "-"): v for k, v in limits.items()}}
    bundle = a1_run.design_bundle(geo, scenario, a.fleet, a.dispatcher)
    files = None
    if a.dispatcher == "lp":
        bundle["dispatcher"] = {"id": "lp", "lp": {"blend_floors": []}}
    else:
        io = json.loads((a.policy_dir / "policy-io.json").read_text(encoding="utf-8"))
        bundle["dispatcher"] = {
            "id": a.dispatcher,
            "policy": {
                "artefact_id": io["policy"]["artefact_id"],
                "onnx_sha256": io["policy"]["onnx"]["sha256"],
                "layout_version": 1,
            },
        }
        files = (a.policy_dir / "policy.onnx", a.policy_dir / "policy-io.json")
    a.work.mkdir(parents=True, exist_ok=True)
    try:
        path = a.work / f"{a.dispatcher}-{a.fleet}.json"
        path.write_text(json.dumps(bundle), encoding="utf-8")
        result = run_shift(path, seed=a.seed, policy_files=files)
    finally:
        shutil.rmtree(a.work, ignore_errors=True)
    pin = load_pin(None)
    replay = build_replay(
        bundle,
        result.cyclelog,
        t0_s=a.start_s,
        window_s=a.window_s,
        fps=a.fps,
        seed=a.seed,
        solver={"name": pin["package"], "version": pin["version"]},
    )
    for rel in write_replay(replay, a.out):
        print(rel)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
