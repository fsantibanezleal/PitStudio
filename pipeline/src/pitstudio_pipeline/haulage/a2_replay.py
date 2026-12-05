# ruff: noqa: E501
"""The A2 replay (FR-007-49): the A1 truck replay of one recorded shift with the energy each drivetrain has drawn along the route travelled.

The positions are those of `replay_shard` (the engine's own cycle log interpolated at uniform speed along the shortest route over the
segment polylines). Two extra channels are accumulated along the same polylines with the segment energy law of A2 (`pitstudio.haulage.energy.route_energy`,
FR-007-34): the wheel force m g (rolling resistance + grade) times the length of each polyline segment, divided by the drivetrain efficiency, for the
mass of the leg (empty plus payload from a load end to the next dump end, empty otherwise). `energy_diesel_kwh` is the tank energy of a diesel truck,
`energy_bev_kwh` the net battery energy of a battery-electric truck (regeneration counted negative); both from the first frame of the window.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from pathlib import Path

import numpy as np

from pitstudio.haulage.energy import route_energy

from .replay_shard import PathExtra


def energy_path(truck: Mapping[str, float], rr_pct: float, constants: Mapping[str, float] | None = None) -> PathExtra:
    """The energy channels of a truck on a road at the rolling resistance `rr_pct`; `constants` override the knowledge rows (FR-007-34)."""
    if not (truck["empty_mass_t"] > 0 and truck["payload_t"] > 0 and math.isfinite(rr_pct) and rr_pct >= 0):
        raise ValueError("the truck masses must be above 0 t and the rolling resistance 0 or more")
    consts = dict(constants or {})
    trucks = {
        dt: {"empty_mass_t": truck["empty_mass_t"], "payload_t": truck["payload_t"], "drivetrain": dt}
        for dt in ("diesel", "bev")
    }
    cache: dict[tuple[bytes, bool], np.ndarray] = {}

    def cumulative(line: np.ndarray, loaded: bool) -> np.ndarray:
        key = (np.asarray(line, dtype=float).tobytes(), bool(loaded))
        if key in cache:
            return cache[key]
        pts = np.asarray(line, dtype=float)
        d = np.diff(pts, axis=0)
        horiz = np.hypot(d[:, 0], d[:, 1])
        length = np.linalg.norm(d, axis=1)
        out = np.zeros((len(pts), 2))
        leg = "loaded" if loaded else "empty"
        for i in range(len(d)):
            if length[i] <= 0.0:
                out[i + 1] = out[i]
                continue
            grade = 100.0 * d[i, 2] / horiz[i] if horiz[i] > 0 else 0.0
            seg = [{"length_m": float(length[i]), "grade_pct": float(grade), "rr_pct": float(rr_pct), "trolley": False}]
            for c, dt in enumerate(("diesel", "bev")):
                out[i + 1, c] = out[i, c] + route_energy(seg, trucks[dt], leg=leg, constants=consts)["source_kwh"]
        cache[key] = out
        return out

    return PathExtra(channels=[("energy_diesel_kwh", "1"), ("energy_bev_kwh", "1")], cumulative=cumulative)


def main(argv: list[str] | None = None) -> int:
    """`python -m pitstudio_pipeline.haulage.a2_replay`: the A2 replay of the A1 shift of the A2 recipe (FR-007-49)."""
    import argparse
    import shutil

    import yaml

    from . import a1_run
    from .adapter import load_pin, run_shift
    from .replay_shard import build_replay, write_replay

    ap = argparse.ArgumentParser(description=main.__doc__)
    ap.add_argument(
        "--recipe", type=Path, required=True, help="the A2 recipe (its first stage holds the truck and `replay` params)"
    )
    ap.add_argument("--data-root", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--work", type=Path, required=True, help="scratch folder for the bundle (removed afterwards)")
    a = ap.parse_args(argv)
    params = yaml.safe_load(a.recipe.read_text(encoding="utf-8"))["stages"][0]["params"]
    rp = params["replay"]
    geo = json.loads((a.data_root / params["inputs"]["road_network"]).read_text(encoding="utf-8"))
    scenario = dict(rp["scenario"])
    limits = scenario["speed_limit_kmh"]
    scenario["speed_limit_kmh"] = {**limits, **{k.replace("_", "-"): v for k, v in limits.items()}}
    bundle = a1_run.design_bundle(geo, scenario, int(rp["fleet"]), rp["dispatcher"])
    a.work.mkdir(parents=True, exist_ok=True)
    try:
        path = a.work / "a2-replay-bundle.json"
        path.write_text(json.dumps(bundle), encoding="utf-8")
        result = run_shift(path, seed=int(rp["seed"]))
    finally:
        shutil.rmtree(a.work, ignore_errors=True)
    pin = load_pin(None)
    extra = energy_path(params["scenario"]["truck"], float(params["scenario"]["rr_pct"]), constants=params.get("constants"))
    replay = build_replay(
        bundle,
        result.cyclelog,
        t0_s=float(rp["start_s"]),
        window_s=float(rp["window_s"]),
        fps=float(rp["fps"]),
        seed=int(rp["seed"]),
        solver={"name": pin["package"], "version": pin["version"]},
        extra=extra,
    )
    for rel in write_replay(replay, a.out):
        print(rel)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
