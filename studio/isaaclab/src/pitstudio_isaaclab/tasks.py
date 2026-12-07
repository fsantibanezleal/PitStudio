# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: E501
"""Context builders shared by the IL entry points: task, machine, envelope and route files in, a ready task context out."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import numpy as np

from pitstudio_isaaclab import runtime

runtime.ensure_repo_src()

PROJECT = runtime.PROJECT
MACHINES = PROJECT / "machines"
TASKS = PROJECT / "tasks"
ROAD_NETWORK = "processed/scene/a1-bingham-v3/st20_pit_design/design/road-network.geojson"
EVAL_NOISE_STEPS = 4096
IL1_TASK = "Pit-HaulTruck-Ramp"
IL2_TASK = "Pit-Excavator-Dig-FEE"


def data_root() -> Path:
    root = os.environ.get("PITSTUDIO_DATA")
    if not root:
        raise SystemExit("PITSTUDIO_DATA is not set: the data root folder is required (the road network of the pit design)")
    return Path(root)


def load_json(path: Path | str) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def il1_context(
    params: dict[str, Any], *, mode: str, work: Path, machine_path: Path | None = None, envelope_path: Path | None = None,
    road_network: Path | None = None, length_m: float = 250.0,
) -> Any:  # fmt: skip
    """The IL-1 task context and the USD file of the truck on its ramp; ``mode`` is "train" or "eval"."""
    from pitstudio.robots.episodes import eval_light_vehicle_counts
    from pitstudio.robots.route import ramp_window
    from pitstudio.robots.scenario import il1_seed_table
    from pitstudio_isaaclab import il1_env, usdgen

    machine = load_json(machine_path or MACHINES / "haul-truck-cat793f-class.json")
    env_doc = load_json(envelope_path or MACHINES / "envelope-cat793f-class.json")
    envelope = np.array(env_doc["rows"], dtype=np.float64)
    geo = load_json(road_network or data_root() / ROAD_NETWORK)
    route = ramp_window(geo, length_m=length_m, smooth_sigma_m=10.0, extend_pads=True)
    window = route.xyz[route.s0_index : route.s0_index + int(round(route.length_m / route.spacing_m)) + 1, :2]
    seeds_block = params["seeds"]["eval" if mode == "eval" else "train"]
    seeds = list(range(int(seeds_block["start"]), int(seeds_block["start"]) + int(seeds_block["count"])))
    counts = eval_light_vehicle_counts(int(seeds_block["start"]), int(seeds_block["count"])) if mode == "eval" else None
    table = il1_seed_table(seeds, window, params["randomisation"], lv_counts=counts)
    noise = None
    if mode == "eval":
        noise = np.empty((len(seeds), EVAL_NOISE_STEPS, il1_env.NOISE_COLS), dtype=np.float32)
        for i, seed in enumerate(seeds):
            rng = np.random.default_rng(np.random.SeedSequence([seed & 0xFFFFFFFF, 0x4E53]))
            noise[i] = rng.standard_normal((EVAL_NOISE_STEPS, il1_env.NOISE_COLS))
    ctx = il1_env.Il1Context(
        params=params, machine=machine, envelope=envelope, route_xyz=route.xyz, s0_index=route.s0_index, length_m=route.length_m,
        table=table, mode=mode, noise=noise, extras={"route": route.provenance, "envelope_source": env_doc["source"], "machine_id": machine["id"]},
    )  # fmt: skip
    work.mkdir(parents=True, exist_ok=True)
    usd = usdgen.write_truck_ramp_usd(machine, route.xyz[::2], work / "truck_ramp.usda")
    ctx.extras["usd"] = str(usd)
    return ctx


def il2_context(params: dict[str, Any], *, mode: str, work: Path, machine_path: Path | None = None) -> Any:
    """The IL-2 task context and the USD file of the excavator; ``mode`` is "train" or "eval"."""
    from pitstudio.robots.scenario import il2_seed_table
    from pitstudio_isaaclab import il2_env, usdgen

    machine = load_json(machine_path or MACHINES / "excavator-110t-class.json")
    block = params["seeds"]["eval" if mode == "eval" else "train"]
    seeds = list(range(int(block["start"]), int(block["start"]) + int(block["count"])))
    table = il2_seed_table(seeds, params["randomisation"])
    ctx = il2_env.Il2Context(params=params, machine=machine, table=table, mode=mode, extras={"machine_id": machine["id"]})
    work.mkdir(parents=True, exist_ok=True)
    ctx.extras["usd"] = str(usdgen.write_excavator_usd(machine, work / "excavator.usda"))
    return ctx
