# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: E501
"""CPU checks of the IL-2 task against the loader and excavator asset it is built on (T-014-071, FR-014-15, FR-014-16, FR-014-10).

``python -m pitstudio_isaaclab.il2_checks --envs 8 --steps 20`` builds ``Pit-Excavator-Dig-FEE`` on the CPU from the procedural
excavator USD, reads the joint names of the loaded asset and the joint ids the task uses, evaluates the terrain-surface lookup on tip
radii at and beyond the grid ends and on non-finite values, and plays a few steps with random actions. It prints, as the last stdout
line, one JSON object. The first GPU run of the task failed with a device-side assert in a gather ("scatter gather kernel index out of
bounds") at the first read of the state; this module is the CPU reproduction of the indexing paths involved (it takes no GPU lock).
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

from pitstudio_isaaclab import runtime, tasks

RADII = (0.0, 0.05, 7.3, 14.9, 14.99, 15.0, 15.01, 20.0, 1.0e6, -3.0, float("inf"), float("-inf"), float("nan"))


def surface_probe(il2_env: Any) -> dict[str, Any]:
    """The terrain-surface lookup of the task on an affine profile (height = 2 x + 1) at the awkward radii."""
    import torch

    heights = (2.0 * torch.arange(il2_env.NH, dtype=torch.float32) * il2_env.DX + 1.0)[None, :].repeat(len(RADII), 1)
    r = torch.tensor(RADII, dtype=torch.float32)
    out: dict[str, Any] = {"radii": [str(x) for x in RADII], "error": None, "values": None, "affine_max_error": None}
    try:
        values = il2_env.ExcavatorDigEnv._surface(None, r, heights)
    except Exception as exc:  # the CPU form of the device-side assert
        out["error"] = f"{type(exc).__name__}: {str(exc)[:160]}"
        return out
    out["values"] = [float(v) for v in values]
    inside = [k for k, x in enumerate(RADII) if 0.0 <= x <= il2_env.DX * (il2_env.NH - 1)]
    out["affine_max_error"] = max(abs(float(values[k]) - (2.0 * RADII[k] + 1.0)) for k in inside)
    return out


def run(envs: int, steps: int) -> dict[str, Any]:
    import argparse as ap
    import torch
    from isaaclab.app import launch_simulation

    from pitstudio_isaaclab import il2_env

    work = Path(os.environ.get("PITSTUDIO_TMP") or tempfile.gettempdir()) / "il2-checks"
    os.environ["PITSTUDIO_TMP"] = str(work)
    os.environ["ISAACSIM_ASSET_ROOT"] = str(runtime.empty_asset_root(work))
    params = tasks.load_json(Path(__file__).resolve().parents[2] / "tasks" / "il2.json")
    ctx = tasks.il2_context(params, mode="train", work=work / "usd")
    il2_env.CONTEXT = ctx
    cfg = il2_env.make_cfg(ctx, Path(ctx.extras["usd"]), num_envs=envs, device="cpu", seed=0)
    result: dict[str, Any] = {"surface": surface_probe(il2_env), "joints_wanted": list(il2_env.JOINTS)}
    with launch_simulation(cfg, ap.Namespace(device="cpu", headless=True)):
        env = il2_env.ExcavatorDigEnv(cfg)
        env._lazy_init()
        names = list(env.robot.joint_names)
        ids = [int(i) for i in env.joint_ids]
        result.update({"asset_joint_names": names, "joint_ids": ids, "names_by_ids": [names[i] for i in ids]})
        env.reset()
        finite, error = True, None
        for _ in range(steps):
            try:
                obs, _r, _te, _tr, _ = env.step(torch.empty(envs, 4).uniform_(-1.0, 1.0))
            except Exception as exc:
                error = f"{type(exc).__name__}: {str(exc)[:200]}"
                break
            finite &= bool(torch.isfinite(obs["policy"]).all())
        result["smoke"] = {"steps": steps, "envs": envs, "obs_finite": finite, "error": error, "obs_dim": int(env.state["obs"].shape[1])}
        env.close()
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--envs", type=int, default=8)
    parser.add_argument("--steps", type=int, default=20)
    args = parser.parse_args(argv)
    runtime.emit(run(args.envs, args.steps))
    return 0


if __name__ == "__main__":
    sys.exit(main())
