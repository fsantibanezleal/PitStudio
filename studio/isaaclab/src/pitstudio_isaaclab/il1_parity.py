# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: E501
"""CPU parity of the torch IL-1 cores against the NumPy references (T-014-066, P-014-09, P-014-08, FR-014-11, FR-014-29).

``python -m pitstudio_isaaclab.il1_parity --n 200 --seed 0`` draws random scenes in float64, evaluates the reference
(``pitstudio.robots``) one scene at a time and the torch cores in one batch, and prints one JSON object with the worst absolute
error of each quantity (the last stdout line). It runs on the CPU and takes no GPU lock.
"""

from __future__ import annotations

import argparse
import math
import sys
from typing import Any

import numpy as np

from pitstudio_isaaclab import runtime

ENVELOPE = [
    (2.0, 1268.6e3, 1268.6e3), (4.0, 1268.6e3, 1268.6e3), (6.0, 1007.8e3, 856.6e3), (8.0, 755.8e3, 642.4e3),
    (11.0, 549.7e3, 467.2e3), (15.0, 403.1e3, 342.6e3), (20.0, 302.3e3, 257.0e3),
]  # fmt: skip
TRUCK = (12.0, 7.5)
LV = (5.0, 2.0)


def _route(rng: np.random.Generator, n: int = 120) -> np.ndarray:
    heading = np.cumsum(rng.normal(0.0, 0.02, n))
    steps = 2.5 * np.stack([np.cos(heading), np.sin(heading)], axis=1)
    return np.concatenate([[[0.0, 0.0]], np.cumsum(steps, axis=0)[:-1]])


def run(n: int, seed: int) -> dict[str, Any]:
    import torch

    runtime.ensure_repo_src()
    from pitstudio.robots.baselines import PurePursuitPid
    from pitstudio.robots.obs import LightVehicle, il1_observation
    from pitstudio.robots.reward import speed_limit as ref_speed_limit
    from pitstudio.robots.ttc import Agent
    from pitstudio.robots.ttc import time_to_collision as ref_ttc
    from pitstudio_isaaclab import il1_cores as cores

    rng = np.random.default_rng(seed)
    dt = torch.float64
    route_np = _route(rng)
    z_np = 0.08 * np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(route_np, axis=0).T))])
    route = cores.RouteTensors.build(torch.tensor(route_np, dtype=dt), torch.tensor(z_np, dtype=dt), half_width=15.0)
    walls_np = route.walls.numpy()
    idx = rng.integers(2, len(route_np) - 14, n)
    pos = route_np[idx] + rng.normal(0.0, 2.0, (n, 2))
    yaw = np.arctan2(*(route_np[idx + 1] - route_np[idx])[:, ::-1].T) + rng.normal(0.0, 0.2, n)
    speed = rng.uniform(0.0, 12.0, n)
    yaw_rate = rng.normal(0.0, 0.05, n)
    pitch = rng.normal(0.0, 0.03, n)
    payload = rng.uniform(0.0, 1.0, n)
    n_lv = 3
    lv = np.zeros((n, n_lv, 5))
    lv[..., 0:2] = pos[:, None, :] + rng.uniform(-60.0, 60.0, (n, n_lv, 2))
    lv[..., 2] = rng.uniform(-math.pi, math.pi, (n, n_lv))
    sp_lv = rng.uniform(5.0, 11.0, (n, n_lv))
    lv[..., 3] = sp_lv * np.cos(lv[..., 2])
    lv[..., 4] = sp_lv * np.sin(lv[..., 2])
    active = rng.random((n, n_lv)) < 0.6
    ref_obs = np.zeros((n, 63))
    ref_ttc_raw = np.zeros(n)
    for i in range(n):
        lvs = [LightVehicle(*lv[i, j], LV[0], LV[1]) for j in range(n_lv) if active[i, j]]
        ref_obs[i] = il1_observation(
            x=pos[i, 0], y=pos[i, 1], yaw=yaw[i], speed=speed[i], yaw_rate=yaw_rate[i], pitch=pitch[i],
            payload_fraction=payload[i], route_xy=route_np, truck_size=TRUCK, obstacles=walls_np, light_vehicles=lvs,
        )  # fmt: skip
        if lvs:
            near = min(lvs, key=lambda v: math.hypot(v.x - pos[i, 0], v.y - pos[i, 1]))
            truck = Agent(pos[i, 0], pos[i, 1], yaw[i], speed[i] * math.cos(yaw[i]), speed[i] * math.sin(yaw[i]), *TRUCK)
            ref_ttc_raw[i] = ref_ttc(truck, near)
        else:
            ref_ttc_raw[i] = math.inf

    def t(a: Any) -> Any:
        return torch.tensor(a, dtype=dt)

    got = cores.il1_observation(
        pos=t(pos), yaw=t(yaw), speed=t(speed), yaw_rate=t(yaw_rate), pitch=t(pitch), payload_fraction=t(payload),
        route=route, truck_size=TRUCK, lv=t(lv), lv_active=torch.tensor(active), lv_size=LV,
    )  # fmt: skip
    obs_err = np.abs(got["obs"].numpy() - ref_obs) / (1.0 + np.abs(ref_obs))  # the reference rounds to float32
    out: dict[str, Any] = {
        "obs_max_abs_error": float(obs_err.max()),
        "obs_max_abs_error_by_segment": {
            "scalars": float(obs_err[:, :5].max()), "path": float(obs_err[:, 5:25].max()),
            "rays": float(obs_err[:, 26:58].max()), "lv": float(obs_err[:, 58:].max()),
        },
        "n": n,
    }  # fmt: skip
    m = 600
    a = np.concatenate([rng.uniform(-8.0, 8.0, (m, 2)), rng.uniform(-math.pi, math.pi, (m, 1)), rng.uniform(-12.0, 12.0, (m, 2))], axis=1)
    b = np.concatenate([rng.uniform(-8.0, 8.0, (m, 2)), rng.uniform(-math.pi, math.pi, (m, 1)), rng.uniform(-12.0, 12.0, (m, 2))], axis=1)
    b[:50, :2] += 40.0
    ref = np.array([ref_ttc(Agent(*a[i], *TRUCK), Agent(*b[i], *LV)) for i in range(m)])
    tt = cores.time_to_collision(tuple(t(a[:, k]) for k in range(5)), tuple(t(b[:, k]) for k in range(5)), TRUCK, LV).numpy()
    fin = np.isfinite(ref)
    out["ttc_same_infinity"] = bool(np.array_equal(np.isfinite(tt), fin))
    out["ttc_max_rel_error"] = float(np.max(np.abs(tt[fin] - ref[fin]) / np.maximum(ref[fin], 1e-9))) if fin.any() else 0.0
    out["ttc_max_abs_error_in_the_obs"] = float(np.max(np.abs(np.minimum(got["ttc_raw"].numpy(), 30.0) - np.minimum(ref_ttc_raw, 30.0))))
    grade = rng.uniform(-0.12, 0.12, n)
    rr = rng.uniform(0.02, 0.08, n)
    pay = rng.uniform(0.0, 1.0, n)
    env = t(np.array(ENVELOPE))
    ref_v = np.array([
        ref_speed_limit(grade[i], pay[i], empty_mass_kg=165000.0, rated_payload_kg=227000.0, rolling_resistance=rr[i], envelope=ENVELOPE, site_limit_kmh=40.0)
        for i in range(n)
    ])  # fmt: skip
    got_v = cores.speed_limit(t(grade), t(pay), t(rr), empty_mass_kg=165000.0, rated_payload_kg=227000.0, envelope=env, site_limit_kmh=40.0).numpy()
    out["speed_limit_max_abs_error"] = float(np.max(np.abs(ref_v - got_v)))
    sp = rng.uniform(0.0, 25.0, n)
    out["envelope_force_max_abs_error"] = float(max(
        np.max(np.abs(np.interp(sp, np.array(ENVELOPE)[:, 0], np.array(ENVELOPE)[:, c]) - cores.envelope_force(env, t(sp), c).numpy())) for c in (1, 2)
    ))  # fmt: skip
    g = cores.BaselineGains(wheelbase=5.3)
    ref_ctl = [
        PurePursuitPid(wheelbase=g.wheelbase, l0=g.l0, kv=g.kv, l_min=g.l_min, l_max=g.l_max, kp=g.kp, ki=g.ki, dt=g.dt, max_steer_rate=g.max_steer_rate)
        for _ in range(n)
    ]  # fmt: skip
    integral = torch.zeros(n, dtype=dt)
    worst = 0.0
    path_body = got["path_body"]
    for _ in range(30):
        v_now = rng.uniform(0.0, 12.0, n)
        v_ref = rng.uniform(0.0, 11.0, n)
        steer = rng.uniform(-0.6, 0.6, n)
        act, integral = cores.pure_pursuit_pid_action(path_body, t(v_now), t(v_ref), t(steer), integral, g)
        ref_act = np.array([ref_ctl[i].act(path_body[i].numpy(), v_now[i], v_ref[i], steer[i]) for i in range(n)])
        worst = max(worst, float(np.abs(act.numpy() - ref_act).max()))
    out["baseline_max_abs_error"] = worst
    out["device"] = "cpu"
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--n", type=int, default=200)
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args(argv)
    runtime.emit(run(args.n, args.seed))
    return 0


if __name__ == "__main__":
    sys.exit(main())
