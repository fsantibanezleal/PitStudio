# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: E501
"""Pit-HaulTruck-Ramp: the IL-1 haul-truck task of Isaac Lab on the Newton MuJoCo-Warp backend (FR-014-05, FR-014-08 to FR-014-14).

A six-wheel rigid truck (procedural USD of ``usdgen``, dimensions from the machine parameter file) drives one window of the ramp of the
A1 pit design (static tilted boxes) at 20 Hz. Observation, reward, terminations, randomisation and the light vehicles follow the spec; the
observation and the speed limit are the vectorised cores of ``il1_cores`` (parity-tested against the NumPy references). The light vehicles
are kinematic: they are not bodies of the physics world, a collision is an overlap of oriented footprints, and the contact of a non-wheel
link with the terrain is approximated by a tilt of the chassis beyond 35 degrees (documented in the stage manifest).

Evaluation mode keeps one table row per environment (the evaluation seeds), draws its observation noise from a table that is a pure
function of the seed (paired arms see the same noise), and records the first episode of every environment.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import torch

import isaaclab.sim as sim_utils
from isaaclab import cloner
from isaaclab.actuators import ImplicitActuatorCfg
from isaaclab.assets import Articulation, ArticulationCfg
from isaaclab.envs import DirectRLEnv, DirectRLEnvCfg
from isaaclab.scene import InteractiveSceneCfg
from isaaclab.sim import SimulationCfg
from isaaclab.utils import configclass
from isaaclab_newton.physics import MJWarpSolverCfg, NewtonCfg

from pitstudio_isaaclab import il1_cores as cores
from pitstudio_isaaclab import runtime

runtime.ensure_repo_src()

REASONS = ("none", "success", "collision", "lateral_error", "time_limit", "invalid_value")
COLS = ("steps", "sum_sq_lat", "max_lat", "min_ttc", "energy_j", "within_vlim", "arc", "reason")
TILT_LIMIT = math.radians(35.0)
LATERAL_LIMIT = 5.0
SUCCESS_MARGIN = 2.0
TRUCK_SIZE_MARGIN = 0.0
LV_SIZE = (5.0, 2.0)
WHEEL_NAMES = ("wheel_front_left", "wheel_front_right", "wheel_rear_left_inner", "wheel_rear_left_outer", "wheel_rear_right_inner", "wheel_rear_right_outer")
NOISE_COLS = cores.N_RAYS + 2
NOISE_STEPS = 4096


@dataclass
class Il1Context:
    params: dict[str, Any]
    machine: dict[str, Any]
    envelope: np.ndarray  # (K, 3) m/s, N, N
    route_xyz: np.ndarray  # (N, 3) task frame including the pads
    s0_index: int
    length_m: float
    table: Any  # pitstudio.robots.scenario.Il1SeedTable
    mode: str = "train"  # "train" | "eval"
    noise: np.ndarray | None = None  # (S, steps, 34) float32 (eval mode)
    extras: dict[str, Any] = field(default_factory=dict)


CONTEXT: Il1Context | None = None


def _cfg_physics(njmax: int, nconmax: int, graph: bool) -> NewtonCfg:
    return NewtonCfg(
        solver_cfg=MJWarpSolverCfg(njmax=njmax, nconmax=nconmax, cone="pyramidal", impratio=1, integrator="implicitfast"),
        num_substeps=1, debug_mode=False, use_cuda_graph=graph,
    )  # fmt: skip


@configclass
class HaulTruckRampEnvCfg(DirectRLEnvCfg):
    decimation = 10
    episode_length_s = 120.0
    action_space = 2
    observation_space = 63
    state_space = 0
    sim: SimulationCfg = SimulationCfg(dt=0.005, render_interval=10, physics=_cfg_physics(400, 160, True))
    robot_cfg: ArticulationCfg = ArticulationCfg(prim_path="{ENV_REGEX_NS}/Robot", spawn=sim_utils.UsdFileCfg(usd_path="unset.usda"), actuators={})
    scene: InteractiveSceneCfg = InteractiveSceneCfg(num_envs=64, env_spacing=0.0, replicate_physics=True, clone_in_fabric=False)


def make_cfg(ctx: Il1Context, usd_path: Path, *, num_envs: int, device: str, graph: bool = True, seed: int = 0) -> HaulTruckRampEnvCfg:
    cfg = HaulTruckRampEnvCfg()
    m = ctx.machine
    cfg.scene.num_envs = num_envs
    cfg.sim.device = device
    cfg.seed = seed
    cfg.sim.physics = _cfg_physics(400, 160, graph and device != "cpu")
    cfg.episode_length_s = 200.0  # an upper bound only: the time limit of FR-014-12 is T_max per episode
    cfg.robot_cfg = ArticulationCfg(
        prim_path="{ENV_REGEX_NS}/Robot",
        spawn=sim_utils.UsdFileCfg(usd_path=str(usd_path)),
        init_state=ArticulationCfg.InitialStateCfg(pos=(0.0, 0.0, 0.0)),
        actuators={
            "wheels": ImplicitActuatorCfg(joint_names_expr=[".*_spin"], effort_limit=1e12, stiffness=0.0, damping=0.0),
            "steer": ImplicitActuatorCfg(joint_names_expr=["steer"], effort_limit=1e12, stiffness=5.0e7, damping=5.0e6),
        },
    )
    del m
    return cfg


class HaulTruckRampEnv(DirectRLEnv):
    cfg: HaulTruckRampEnvCfg

    def __init__(self, cfg: HaulTruckRampEnvCfg, render_mode: str | None = None, **kwargs: Any) -> None:
        assert CONTEXT is not None, "set pitstudio_isaaclab.il1_env.CONTEXT before creating the environment"
        self.ctx = CONTEXT
        self._ready = False
        self._reset_ids = None
        self.state = {}
        super().__init__(cfg, render_mode, **kwargs)

    # ------------------------------------------------------------------------------------------------ scene
    def _setup_scene(self) -> None:
        self.robot = Articulation(self.cfg.robot_cfg)
        src, dest = "/World/envs/env_0", "/World/envs/env_{}"
        pos = cloner.grid_transforms(self.scene.num_envs, self.scene.cfg.env_spacing, device=self.device)[0]
        plan = cloner.clone_plan_from_env_0(src, dest, self.scene.num_envs, self.device, pos, global_paths=())
        cloner.replicate(plan, stage=self.scene.stage)
        self.scene.articulations["robot"] = self.robot

    def _lazy_init(self) -> None:
        if self._ready:
            return
        ctx, dev = self.ctx, self.device
        f32 = torch.float32
        m = ctx.machine
        self.f32 = f32
        xyz = torch.tensor(ctx.route_xyz, dtype=f32, device=dev)
        half_width = 0.5 * 30.0
        s0 = ctx.s0_index
        # the route used for arc length, errors and path points starts at s = 0 (the run-in pad is only road surface)
        n_win = int(round(ctx.length_m / float(np.hypot(*(ctx.route_xyz[s0 + 1, :2] - ctx.route_xyz[s0, :2]))))) + 1
        self.route = cores.RouteTensors.build(xyz[s0 : s0 + n_win, :2], xyz[s0 : s0 + n_win, 2], half_width)
        self.L = self.route.total
        self.envelope = torch.tensor(ctx.envelope, dtype=f32, device=dev)
        self.empty = float(m["empty_mass_kg"])
        self.rated = float(m["rated_payload_kg"])
        self.wheel_m = float(m["wheel_mass_kg"])
        self.r = float(m["wheel_radius_m"])
        self.cg_h = float(m["cg_height_m"])
        self.truck_size = (float(m["chassis_length_m"]), float(m["chassis_width_m"]))
        self.max_steer = math.radians(float(m["max_steer_deg"]))
        self.max_steer_rate = math.radians(float(m["max_steer_rate_deg_per_s"]))
        self.w = ctx.params["reward_weights"]
        self.gamma = float(ctx.params["training"]["gamma"])
        self.site_limit = float(ctx.params["site_speed_limit_km_h"])
        self.ctrl_dt = self.step_dt
        t = ctx.table
        tt = lambda a, dt=f32: torch.tensor(a, dtype=dt, device=dev)  # noqa: E731
        self.tb = {
            "payload": tt(t.payload), "rr": tt(t.rolling_resistance), "friction": tt(t.friction), "delay": tt(t.delay_steps, torch.long),
            "n_lv": tt(t.n_lv, torch.long), "wp": tt(t.lv_waypoints), "n_wp": tt(t.lv_n_waypoints, torch.long), "speed": tt(t.lv_speed), "start": tt(t.lv_start_s),
        }  # fmt: skip
        seg = self.tb["wp"][:, :, 1:] - self.tb["wp"][:, :, :-1]
        seg_len = torch.hypot(seg[..., 0], seg[..., 1])
        self.tb["cum"] = torch.cat([torch.zeros_like(seg_len[..., :1]), torch.cumsum(seg_len, dim=-1)], dim=-1)  # (S, 3, K)
        self.tb["path_len"] = self.tb["cum"][..., -1]
        self.tb["seg_len"] = seg_len
        self.rows = t.seeds.shape[0]
        self.noise = torch.tensor(ctx.noise, dtype=f32, device=dev) if ctx.noise is not None else None
        self.eval_mode = ctx.mode == "eval"
        b = self.num_envs
        self.row = torch.arange(b, device=dev, dtype=torch.long) % self.rows
        self._next_row = int(torch.randint(0, self.rows, (1,)).item()) if not self.eval_mode else 0
        self.steer = torch.zeros(b, dtype=f32, device=dev)
        self.delay_buf = torch.zeros(b, 4, 2, dtype=f32, device=dev)
        self.f_long = torch.zeros(b, dtype=f32, device=dev)
        self.u_force = torch.zeros(b, dtype=f32, device=dev)
        self.invalid_action = torch.zeros(b, dtype=torch.bool, device=dev)
        self.t_max = torch.full((b,), 100.0, dtype=f32, device=dev)
        self.prev_accel = torch.zeros(b, dtype=f32, device=dev)
        self.prev_speed = torch.zeros(b, dtype=f32, device=dev)
        self.prev_s = torch.zeros(b, dtype=f32, device=dev)
        self.stats = torch.zeros(b, len(COLS), dtype=f32, device=dev)
        self.stats[:, COLS.index("min_ttc")] = float("inf")
        self.record = torch.zeros(b, len(COLS), dtype=f32, device=dev)
        self.record_filled = torch.zeros(b, dtype=torch.bool, device=dev)
        self.record_rows = torch.zeros(b, dtype=torch.long, device=dev)
        self.state: dict[str, torch.Tensor] = {}
        self._reset_ids: torch.Tensor | None = None
        self.obs_clean = torch.zeros(b, 63, dtype=f32, device=dev)
        self.obs_noisy = torch.zeros(b, 63, dtype=f32, device=dev)
        self.v_lim = torch.zeros(b, dtype=f32, device=dev)
        self.ep_step = torch.zeros(b, dtype=torch.long, device=dev)
        self.joint_steer, _ = self.robot.find_joints(["steer"])
        self.joint_wheels, _ = self.robot.find_joints([".*_spin"])
        self.joint_rear, _ = self.robot.find_joints(["wheel_rear.*_spin"])
        self.rear_in_wheels = [self.joint_wheels.index(j) if isinstance(self.joint_wheels, list) else int(j) for j in self.joint_rear]
        self.body_chassis, _ = self.robot.find_bodies(["chassis"])
        self._wheel_shapes = self._find_wheel_shapes()
        self.grade_tab = self.route.grade
        self._ready = True

    def _find_wheel_shapes(self) -> torch.Tensor | None:
        try:
            import warp as wp
            from isaaclab_newton.physics import NewtonManager

            model = NewtonManager.get_model() if hasattr(NewtonManager, "get_model") else NewtonManager._model
            labels = list(model.shape_label)
            idx = torch.full((self.num_envs, len(WHEEL_NAMES)), -1, dtype=torch.long)
            for k, lab in enumerate(labels):
                for w, name in enumerate(WHEEL_NAMES):
                    if f"/Robot/{name}/" in lab:
                        env = int(lab.split("/env_")[1].split("/")[0])
                        if env < self.num_envs:
                            idx[env, w] = k
            if (idx < 0).any():
                return None
            self._mu_view = wp.to_torch(model.shape_material_mu)
            self._model = model
            return idx.to(self.device)
        except Exception:  # the friction randomisation then falls back to a scale on the traction command
            return None

    # --------------------------------------------------------------------------------------------- actions
    def _pre_physics_step(self, actions: torch.Tensor) -> None:
        self._lazy_init()
        a = actions.to(self.f32)
        self.invalid_action |= ~torch.isfinite(a).all(dim=1)
        a = torch.nan_to_num(a, nan=0.0, posinf=0.0, neginf=0.0).clamp(-1.0, 1.0)
        self.delay_buf = torch.roll(self.delay_buf, 1, dims=1)
        self.delay_buf[:, 0] = a
        ar = torch.arange(self.num_envs, device=self.device)
        a_eff = self.delay_buf[ar, self.tb["delay"][self.row].clamp(0, 3)]
        self.steer = (self.steer + a_eff[:, 0] * self.max_steer_rate * self.ctrl_dt).clamp(-self.max_steer, self.max_steer)
        u = a_eff[:, 1]
        v = self.state["speed_true"] if "speed_true" in self.state else torch.zeros_like(u)
        vpos = v.clamp(min=0.0)
        f_up = cores.envelope_force(self.envelope, vpos, 1)
        f_down = cores.envelope_force(self.envelope, vpos, 2)
        f_long = torch.where(u > 0, u * f_up, u * f_down * (v / 0.5).clamp(0.0, 1.0))
        self.f_long = f_long
        self.robot.set_joint_position_target_index(target=self.steer[:, None], joint_ids=self.joint_steer)

    def _apply_action(self) -> None:
        mass = self.empty + self.tb["payload"][self.row] * self.rated
        pitch = self.state.get("pitch_true")
        cos_t = torch.cos(pitch) if pitch is not None else torch.ones_like(mass)
        w = self.robot.data.joint_vel.torch[:, self.joint_wheels]
        crr = self.tb["rr"][self.row]
        rr_torque = -(crr * mass * 9.81 * cos_t / 6.0 * self.r)[:, None] * torch.tanh(w / 0.5)
        drive = torch.zeros_like(rr_torque)
        drive[:, self.rear_in_wheels] = (self.f_long * self.r / 4.0)[:, None]
        self.robot.set_joint_effort_target_index(target=rr_torque + drive, joint_ids=self.joint_wheels)

    # --------------------------------------------------------------------------------------------- state
    def _kinematics(self) -> dict[str, torch.Tensor]:
        d = self.robot.data
        q = d.root_quat_w.torch  # (B, 4) xyzw
        pos = d.root_pos_w.torch
        vw = d.root_lin_vel_w.torch
        ww = d.root_ang_vel_w.torch
        x, y, z, w = q[:, 0], q[:, 1], q[:, 2], q[:, 3]
        yaw = torch.atan2(2.0 * (w * z + x * y), 1.0 - 2.0 * (y * y + z * z))
        pitch = torch.asin((2.0 * (w * y - z * x)).clamp(-1.0, 1.0))
        roll = torch.atan2(2.0 * (w * x + y * z), 1.0 - 2.0 * (x * x + y * y))
        c, s = torch.cos(yaw), torch.sin(yaw)
        speed = vw[:, 0] * c + vw[:, 1] * s
        return {"pos": pos[:, :2], "z": pos[:, 2], "yaw": yaw, "pitch": pitch, "roll": roll, "speed": speed, "yaw_rate": ww[:, 2], "vw": vw}

    def _lv_state(self, t: torch.Tensor, rows: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor]:
        """(n, 3, 5) x, y, yaw, vx, vy of the light vehicles and the (n, 3) mask of those present now."""
        tb = self.tb
        wp, cum = tb["wp"][rows], tb["cum"][rows]  # (n, 3, K, 2), (n, 3, K)
        speed, start, plen = tb["speed"][rows], tb["start"][rows], tb["path_len"][rows]
        present = (torch.arange(3, device=t.device)[None] < tb["n_lv"][rows][:, None]) & (t[:, None] >= start) & ((t[:, None] - start) * speed <= plen)
        dist = ((t[:, None] - start) * speed).clamp(min=0.0)
        k = cum.shape[-1]
        idx = ((cum[..., 1:] <= dist[..., None]).sum(-1)).clamp(0, k - 2)  # (n, 3)
        gi = idx[..., None, None].expand(-1, -1, 1, 2)
        a = torch.gather(wp, 2, gi)[:, :, 0]
        b = torch.gather(wp, 2, (idx + 1)[..., None, None].expand(-1, -1, 1, 2))[:, :, 0]
        c0 = torch.gather(cum, 2, idx[..., None])[..., 0]
        seg = torch.hypot(*(b - a).unbind(-1)).clamp(min=1e-9)
        f = ((dist - c0) / seg).clamp(0.0, 1.0)
        p = a + f[..., None] * (b - a)
        d = (b - a) / seg[..., None]
        yaw = torch.atan2(d[..., 1], d[..., 0])
        out = torch.stack([p[..., 0], p[..., 1], yaw, speed * d[..., 0], speed * d[..., 1]], dim=-1)
        return out, present

    def _compute_state(self, ids: torch.Tensor | None) -> dict[str, torch.Tensor]:
        kin = self._kinematics()
        sel = (lambda a: a) if ids is None else (lambda a: a[ids])
        rows = sel(self.row)
        t = sel(self.episode_length_buf).to(self.f32) * self.ctrl_dt
        pos, yaw = sel(kin["pos"]), sel(kin["yaw"])
        speed_true, yaw_rate, pitch = sel(kin["speed"]), sel(kin["yaw_rate"]), sel(kin["pitch"])
        payload = self.tb["payload"][rows]
        n = pos.shape[0]
        if self.noise is not None:
            step = sel(self.episode_length_buf).clamp(max=self.noise.shape[1] - 1)
            nz = self.noise[rows, step]
        else:
            nz = torch.randn(n, NOISE_COLS, device=self.device, dtype=self.f32)
        yaw_obs = yaw + nz[:, cores.N_RAYS + 1] * math.radians(0.5)
        speed_obs = speed_true + nz[:, cores.N_RAYS] * 0.1
        lv, present = self._lv_state(t, rows)
        o = cores.il1_observation(
            pos=pos, yaw=yaw_obs, speed=speed_obs, yaw_rate=yaw_rate, pitch=pitch, payload_fraction=payload, route=self.route,
            truck_size=self.truck_size, lv=lv, lv_active=present, lv_size=LV_SIZE,
        )  # fmt: skip
        clean = o["obs"]
        rays = clean[:, 26 : 26 + cores.N_RAYS]
        noisy = clean.clone()
        noisy[:, 26 : 26 + cores.N_RAYS] = (rays + nz[:, : cores.N_RAYS] * (0.02 + 0.01 * rays)).clamp(min=0.0)
        # the truck footprint at the true pose against the light vehicles present now: contact
        corners_t = cores.rect_corners(pos[:, 0], pos[:, 1], yaw, self.truck_size[0], self.truck_size[1])[:, None].expand(n, 3, 4, 2)
        corners_l = cores.rect_corners(lv[..., 0], lv[..., 1], lv[..., 2], LV_SIZE[0], LV_SIZE[1])
        gap = cores.footprint_gap(corners_t, corners_l)
        collided = ((gap <= 0.0) & present).any(dim=1)
        s_true, e_true, _ = cores.project(self.route, pos)
        grade_here = self.route.grade[torch.searchsorted(self.route.cum[1:].contiguous(), s_true.clamp(max=self.L - 1e-3).contiguous())]
        v_lim = cores.speed_limit(
            grade_here, payload, self.tb["rr"][rows], empty_mass_kg=self.empty, rated_payload_kg=self.rated, envelope=self.envelope, site_limit_kmh=self.site_limit,
        )  # fmt: skip
        road_pitch = -torch.atan(grade_here)
        tilt = torch.maximum(sel(kin["roll"]).abs(), (pitch - road_pitch).abs())
        finite = torch.isfinite(clean).all(dim=1) & torch.isfinite(sel(kin["z"]))
        return {
            "obs": noisy, "clean": clean, "s": s_true, "e_lat": e_true, "e_psi": o["e_psi"], "ttc": o["ttc_raw"], "collided": collided,
            "speed_true": speed_true, "pitch_true": pitch, "v_lim": v_lim, "tilt": tilt, "finite": finite, "z": sel(kin["z"]), "pos": pos,
        }  # fmt: skip

    # ---------------------------------------------------------------------------------------- step outputs
    def _get_observations(self) -> dict[str, torch.Tensor]:
        self._lazy_init()
        reset = self._reset_ids
        if not self.state:
            self.state = self._compute_state(None)
        elif reset is not None:
            part = self._compute_state(reset)
            for k, v in part.items():
                self.state[k][reset] = v
        self._reset_ids = None
        self.obs_noisy = self.state["obs"]
        self.v_lim = self.state["v_lim"]
        return {"policy": self.obs_noisy}

    def _get_dones(self) -> tuple[torch.Tensor, torch.Tensor]:
        self._lazy_init()
        self.state = self._compute_state(None)
        st = self.state
        t = self.episode_length_buf.to(self.f32) * self.ctrl_dt
        invalid = self.invalid_action | ~st["finite"]
        collided = st["collided"] | (st["tilt"] > TILT_LIMIT)
        success = (st["s"] >= self.L - SUCCESS_MARGIN) & ~collided & ~invalid
        lateral = st["e_lat"].abs() > LATERAL_LIMIT
        timeout = t >= self.t_max
        reason = torch.zeros(self.num_envs, dtype=torch.long, device=self.device)
        reason = torch.where(timeout, 4, reason)
        reason = torch.where(lateral, 3, reason)
        reason = torch.where(success, 1, reason)
        reason = torch.where(collided, 2, reason)
        reason = torch.where(invalid, 5, reason)
        self.reason = reason
        # statistics of this step
        s = self.stats
        s[:, 0] += 1
        s[:, 1] += st["e_lat"] ** 2
        s[:, 2] = torch.maximum(s[:, 2], st["e_lat"].abs())
        s[:, 3] = torch.minimum(s[:, 3], st["ttc"])
        power = (self.f_long.clamp(min=0.0) * st["speed_true"].clamp(min=0.0))
        self.power = power
        s[:, 4] += power * self.ctrl_dt
        s[:, 5] += (st["speed_true"] <= st["v_lim"] + 1e-6).to(self.f32)
        s[:, 6] = st["s"]
        terminated = (reason != 0) & (reason != 4)
        time_out = reason == 4
        self._pending_reason = reason
        return terminated, time_out

    def _get_rewards(self) -> torch.Tensor:
        st, w = self.state, self.w
        phi_next, phi = st["s"], self.prev_s
        speed = st["speed_true"]
        accel = (speed - self.prev_speed) / self.ctrl_dt
        jerk = (accel - self.prev_accel) / self.ctrl_dt
        mass_t = (self.empty + self.tb["payload"][self.row] * self.rated)
        power_mw = self.power * 1e-6
        r = (
            w["progress"] * (self.gamma * phi_next - phi)
            - w["lateral_error"] * st["e_lat"].abs()
            - w["heading_error"] * st["e_psi"].abs()
            - w["overspeed"] * (speed - st["v_lim"]).clamp(min=0.0)
            - w["jerk"] * jerk.abs()
            - w["collision"] * (self.reason == 2).to(self.f32)
            - w["ttc"] * (st["ttc"] < cores.TTC_PENALTY).to(self.f32)
            - w["energy"] * power_mw * self.ctrl_dt
        )  # fmt: skip
        del mass_t
        r = torch.where(self.reason == 5, r - w["collision"], r)
        self.prev_s = phi_next.clone()
        self.prev_speed = speed.clone()
        self.prev_accel = accel.clone()
        return r.to(self.f32)

    # ----------------------------------------------------------------------------------------------- reset
    def _next_rows(self, n: int) -> torch.Tensor:
        rows = (self._next_row + torch.arange(n, device=self.device)) % self.rows
        self._next_row = int((self._next_row + n) % self.rows)
        return rows

    def _write_friction(self, ids: torch.Tensor, mu: torch.Tensor) -> None:
        if self._wheel_shapes is None:
            return
        from newton import ModelFlags
        from isaaclab_newton.physics import NewtonManager

        shapes = self._wheel_shapes[ids]
        self._mu_view[shapes.reshape(-1)] = mu[:, None].expand(-1, shapes.shape[1]).reshape(-1)
        NewtonManager.add_model_change(ModelFlags.SHAPE_PROPERTIES)

    def _record(self, ids: torch.Tensor) -> None:
        fresh = ids[~self.record_filled[ids]]
        if fresh.numel():
            rec = self.stats[fresh].clone()
            rec[:, 7] = self._pending_reason[fresh].to(self.f32)
            self.record[fresh] = rec
            self.record_rows[fresh] = self.row[fresh]
            self.record_filled[fresh] = True

    def _reset_idx(self, env_ids: Sequence[int] | None) -> None:
        self._lazy_init()
        if env_ids is None:
            env_ids = torch.arange(self.num_envs, device=self.device)
        ids = torch.as_tensor(env_ids, device=self.device, dtype=torch.long)
        if hasattr(self, "_pending_reason") and self.eval_mode:
            started = self.stats[ids, 0] > 0
            if started.any():
                self._record(ids[started])
        super()._reset_idx(ids)
        n = ids.numel()
        if self.eval_mode:
            self.row[ids] = ids % self.rows
        else:
            self.row[ids] = self._next_rows(n)
        rows = self.row[ids]
        tb = self.tb
        pay = tb["payload"][rows]
        self.invalid_action[ids] = False
        self.steer[ids] = 0.0
        self.delay_buf[ids] = 0.0
        self.f_long[ids] = 0.0
        self.prev_accel[ids] = 0.0
        self.prev_speed[ids] = 0.0
        self.prev_s[ids] = 0.0
        self.stats[ids] = 0.0
        self.stats[ids, 3] = float("inf")
        # time limit T_max = 2 L / mean v_lim over the route (FR-014-12)
        g = self.route.grade[None, :]
        v_lim_route = cores.speed_limit(
            g.expand(n, -1), pay[:, None].expand(-1, g.shape[1]), tb["rr"][rows][:, None].expand(-1, g.shape[1]),
            empty_mass_kg=self.empty, rated_payload_kg=self.rated, envelope=self.envelope, site_limit_kmh=self.site_limit,
        )  # fmt: skip
        self.t_max[ids] = 2.0 * self.L / v_lim_route.mean(dim=1).clamp(min=0.5)
        # payload mass and friction of this episode
        mass = (self.empty - 6.0 * self.wheel_m + pay * self.rated)[:, None]
        import os as _os
        if not _os.environ.get('DBG_NOMASS'):
            self.robot.set_masses_index(masses=mass, body_ids=self.body_chassis, env_ids=ids)
        if not _os.environ.get('DBG_NOFRIC'):
            self._write_friction(ids, tb["friction"][rows])
        # pose on the road at s = 0, aligned with its grade
        z0 = float(self.route.z[0])
        grade0 = float(self.route.grade[0])
        pitch0 = -math.atan(grade0)
        pose = torch.zeros(n, 7, device=self.device, dtype=self.f32)
        pose[:, 0] = 0.0
        pose[:, 1] = 0.0
        pose[:, 2] = z0 + self.cg_h + 0.15
        pose[:, 3] = 0.0
        pose[:, 4] = math.sin(pitch0 / 2.0)
        pose[:, 5] = 0.0
        pose[:, 6] = math.cos(pitch0 / 2.0)
        self.robot.write_root_pose_to_sim_index(root_pose=pose, env_ids=ids)
        self.robot.write_root_velocity_to_sim_index(root_velocity=torch.zeros(n, 6, device=self.device, dtype=self.f32), env_ids=ids)
        zeros = torch.zeros(n, self.robot.num_joints, device=self.device, dtype=self.f32)
        self.robot.write_joint_position_to_sim_index(position=zeros, env_ids=ids)
        self.robot.write_joint_velocity_to_sim_index(velocity=zeros, env_ids=ids)
        self._reset_ids = ids if self._reset_ids is None else torch.unique(torch.cat([self._reset_ids, ids]))
