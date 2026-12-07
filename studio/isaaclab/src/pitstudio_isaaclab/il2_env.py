# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: E501
"""Pit-Excavator-Dig-FEE: the IL-2 excavator dig task of Isaac Lab on the Newton MuJoCo-Warp backend (FR-014-06, FR-014-15 to FR-014-20).

A 110 t-class excavator (procedural USD of ``usdgen``) with a fixed base and four servo joints (swing, boom, stick, bucket) digs a bench face
at 10 Hz. The soil is the FEE wedge of FR-014-17 (``cores.solve_fee``, parity-tested against the NumPy reference by job 52): while the bucket
tip is below the terrain profile and moves into the soil, its force acts on the bucket body at the tip, so the joint servos must counter it and
the effort limits make stalls happen; the fill model of FR-014-18 (``cores.fill_step``) fills the bucket and lowers the profile. The terrain is
a one-dimensional profile of the distance from the swing axis, the same convention as the planar twin of FR-014-41. The joint angles the policy
sees follow the twin (accumulated counter-clockwise in the x-z plane, up positive): the three arm hinges of the USD are negated.

Evaluation mode keeps one table row per environment and records, for the first episode of each, the traces of fill, lift height, cutting flag
and joint torques that ``pitstudio_pipeline.evaluate.il.dig_episode_metrics`` turns into the episode table.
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

from pitstudio_isaaclab import cores, runtime
from pitstudio_isaaclab.joints import resolve_joint_ids

runtime.ensure_repo_src()

JOINTS = ("swing", "boom", "stick", "bucket")
SIGN = (1.0, -1.0, -1.0, -1.0)  # USD hinge angle = SIGN * twin angle
NH = 151
DX = 0.1
G = 9.81
LIFT_OFF_M = 0.5
START_Q_DEG = (0.0, 20.0, -70.0, -40.0)  # swing, boom, stick, bucket of the twin; the tip starts clear of the face toe
STALL_FRACTION = 0.99
RAKE_MIN, RAKE_MAX = math.radians(5.0), math.radians(90.0)
TRACE_STEPS = 300


@dataclass
class Il2Context:
    params: dict[str, Any]
    machine: dict[str, Any]
    table: Any  # pitstudio.robots.scenario.Il2SeedTable
    mode: str = "train"
    extras: dict[str, Any] = field(default_factory=dict)


CONTEXT: Il2Context | None = None


@configclass
class ExcavatorDigEnvCfg(DirectRLEnvCfg):
    decimation = 10
    episode_length_s = 30.0
    action_space = 4
    observation_space = 46
    state_space = 0
    sim: SimulationCfg = SimulationCfg(
        dt=0.01, render_interval=10,
        physics=NewtonCfg(solver_cfg=MJWarpSolverCfg(njmax=60, nconmax=20, cone="pyramidal", impratio=1, integrator="implicitfast"), num_substeps=1, debug_mode=False, use_cuda_graph=True),
    )  # fmt: skip
    robot_cfg: ArticulationCfg = ArticulationCfg(prim_path="{ENV_REGEX_NS}/Robot", spawn=sim_utils.UsdFileCfg(usd_path="unset.usda"), actuators={})
    scene: InteractiveSceneCfg = InteractiveSceneCfg(num_envs=64, env_spacing=0.0, replicate_physics=True, clone_in_fabric=False)


def make_cfg(ctx: Il2Context, usd_path: Path, *, num_envs: int, device: str, graph: bool = True, seed: int = 0) -> ExcavatorDigEnvCfg:
    cfg = ExcavatorDigEnvCfg()
    cfg.scene.num_envs = num_envs
    cfg.sim.device = device
    cfg.seed = seed
    cfg.sim.physics = NewtonCfg(
        solver_cfg=MJWarpSolverCfg(njmax=60, nconmax=20, cone="pyramidal", impratio=1, integrator="implicitfast"), num_substeps=1, debug_mode=False,
        use_cuda_graph=graph and device != "cpu",
    )  # fmt: skip
    j = ctx.machine["joints"]
    tau = {n: float(j[n]["torque_max_n_m"]) for n in JOINTS}
    vmax = {n: math.radians(float(j[n]["velocity_max_deg_per_s"])) for n in JOINTS}
    cfg.robot_cfg = ArticulationCfg(
        prim_path="{ENV_REGEX_NS}/Robot",
        spawn=sim_utils.UsdFileCfg(usd_path=str(usd_path)),
        init_state=ArticulationCfg.InitialStateCfg(pos=(0.0, 0.0, 0.0), joint_pos={n: math.radians(START_Q_DEG[i]) * SIGN[i] for i, n in enumerate(JOINTS)}),
        actuators={
            n: ImplicitActuatorCfg(joint_names_expr=[n], effort_limit=tau[n], stiffness=tau[n] / 0.2, damping=tau[n] / vmax[n]) for n in JOINTS
        },
    )  # fmt: skip
    return cfg


class ExcavatorDigEnv(DirectRLEnv):
    cfg: ExcavatorDigEnvCfg

    def __init__(self, cfg: ExcavatorDigEnvCfg, render_mode: str | None = None, **kwargs: Any) -> None:
        assert CONTEXT is not None, "set pitstudio_isaaclab.il2_env.CONTEXT before creating the environment"
        self.ctx = CONTEXT
        self._ready = False
        self._reset_ids = None
        self.state = {}
        super().__init__(cfg, render_mode, **kwargs)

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
        self.f32 = f32
        m = ctx.machine
        j, links = m["joints"], m["links"]
        names = ("boom", "stick", "bucket")
        self.pivot = (float(m["boom_pivot_m"][0]), float(m["boom_pivot_m"][1]))
        self.lengths = torch.tensor([float(links[n]["length_m"]) for n in names], dtype=f32, device=dev)
        self.lower = torch.tensor([math.radians(float(j[n]["lower_deg"])) for n in JOINTS], dtype=f32, device=dev)
        self.upper = torch.tensor([math.radians(float(j[n]["upper_deg"])) for n in JOINTS], dtype=f32, device=dev)
        self.tau_max = torch.tensor([float(j[n]["torque_max_n_m"]) for n in JOINTS], dtype=f32, device=dev)
        self.v_max = torch.tensor([math.radians(float(j[n]["velocity_max_deg_per_s"])) for n in JOINTS], dtype=f32, device=dev)
        self.width = float(m["bucket_width_m"])
        self.v_heaped = float(m["heaped_volume_m3"])
        self.w = ctx.params["reward_weights"]
        self.dt = self.step_dt
        self.eval_mode = ctx.mode == "eval"
        t = ctx.table
        tt = lambda a, dtp=f32: torch.tensor(a, dtype=dtp, device=dev)  # noqa: E731
        self.tb = {k: tt(getattr(t, k)) for k in ("rho", "c", "c_a", "phi", "delta", "q", "heights")}
        self.rows = t.seeds.shape[0]
        b = self.num_envs
        self.row = torch.arange(b, device=dev) % self.rows
        self._next_row = int(torch.randint(0, self.rows, (1,)).item()) if not self.eval_mode else 0
        self.heights = torch.zeros(b, NH, dtype=f32, device=dev)
        self.v_fill = torch.zeros(b, dtype=f32, device=dev)
        self.cut_seen = torch.zeros(b, dtype=torch.bool, device=dev)
        self.lifted = torch.zeros(b, dtype=torch.bool, device=dev)
        self.invalid = torch.zeros(b, dtype=torch.bool, device=dev)
        self.prev_action = torch.zeros(b, 4, dtype=f32, device=dev)
        self.stall_t = torch.zeros(b, 4, dtype=f32, device=dev)
        self.stalled = torch.zeros(b, dtype=torch.bool, device=dev)
        self.prev_fill = torch.zeros(b, dtype=f32, device=dev)
        self.reason = torch.zeros(b, dtype=torch.long, device=dev)
        self.cutting = torch.zeros(b, dtype=torch.bool, device=dev)
        self.state: dict[str, torch.Tensor] = {}
        self._reset_ids: torch.Tensor | None = None
        self.joint_ids = resolve_joint_ids(self.robot.joint_names, JOINTS)  # by name, in the order of JOINTS; a missing name fails here, before any CUDA work
        self.bucket_id, _ = self.robot.find_bodies(["bucket"])
        self.sign = torch.tensor(SIGN, dtype=f32, device=dev)
        steps = TRACE_STEPS
        self.trace = {
            "fill": torch.zeros(b, steps, dtype=f32, device=dev), "lift": torch.zeros(b, steps, dtype=f32, device=dev),
            "cutting": torch.zeros(b, steps, dtype=torch.bool, device=dev), "torque": torch.zeros(b, steps, 4, dtype=f32, device=dev),
        }  # fmt: skip
        self.trace_len = torch.zeros(b, dtype=torch.long, device=dev)
        self.record = {k: torch.zeros_like(v) for k, v in self.trace.items()}
        self.record_len = torch.zeros(b, dtype=torch.long, device=dev)
        self.record_filled = torch.zeros(b, dtype=torch.bool, device=dev)
        self.record_reason = torch.zeros(b, dtype=torch.long, device=dev)
        self.record_stalled = torch.zeros(b, dtype=torch.bool, device=dev)
        self.q_target = torch.zeros(b, 4, dtype=f32, device=dev)
        self.f_world = torch.zeros(b, 3, dtype=f32, device=dev)
        self._ready = True

    # ------------------------------------------------------------------------------------------ kinematics
    def _fk(self, q: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor]:
        """Pivot points (B, 4, 2) as (radius, z) and the accumulated link angles (B, 3) from the twin joint angles q (B, 4)."""
        theta = torch.cumsum(q[:, 1:4], dim=1)
        pts = [torch.stack([torch.full_like(q[:, 0], self.pivot[0]), torch.full_like(q[:, 0], self.pivot[1])], dim=1)]
        for i in range(3):
            prev = pts[-1]
            pts.append(torch.stack([prev[:, 0] + self.lengths[i] * torch.cos(theta[:, i]), prev[:, 1] + self.lengths[i] * torch.sin(theta[:, i])], dim=1))
        return torch.stack(pts, dim=1), theta

    def _jacobian_times(self, pts: torch.Tensor, dq: torch.Tensor) -> torch.Tensor:
        """Tip velocity (B, 2) of joint velocities dq (B, 3) of the planar arm (twin ``_jacobian``)."""
        tip = pts[:, 3]
        jx = -(tip[:, 1:2] - pts[:, :3, 1])  # (B, 3)
        jz = tip[:, 0:1] - pts[:, :3, 0]
        return torch.stack([(jx * dq).sum(1), (jz * dq).sum(1)], dim=1)

    def _surface(self, r: torch.Tensor, heights: torch.Tensor) -> torch.Tensor:
        # cells 0..NH-1 at x = k DX: the radius is held at both ends (the 3 m look-ahead of a tip beyond 12 m reaches the last cell edge, where
        # the old clamp of NH - 1 - 1e-6 rounds to NH - 1 in float32 and i + 1 left the profile); a non-finite radius reads cell 0
        x = torch.nan_to_num(r / DX, nan=0.0, posinf=NH - 1.0, neginf=0.0).clamp(0.0, NH - 1.0)
        i = x.floor().long().clamp(max=NH - 2)
        f = x - i
        h0 = torch.gather(heights, 1, i[:, None])[:, 0]
        h1 = torch.gather(heights, 1, (i + 1)[:, None])[:, 0]
        return h0 + f * (h1 - h0)

    def _read_q(self) -> torch.Tensor:
        return self.robot.data.joint_pos.torch[:, self.joint_ids] * self.sign

    def _read_v(self) -> torch.Tensor:
        return self.robot.data.joint_vel.torch[:, self.joint_ids] * self.sign

    def _read_tau(self) -> torch.Tensor:
        return self.robot.data.applied_torque.torch[:, self.joint_ids] * self.sign

    # ------------------------------------------------------------------------------------------------ actions
    def _pre_physics_step(self, actions: torch.Tensor) -> None:
        self._lazy_init()
        a = actions.to(self.f32)
        self.invalid |= ~torch.isfinite(a).all(dim=1)
        a = torch.nan_to_num(a, nan=0.0, posinf=0.0, neginf=0.0).clamp(-1.0, 1.0)
        self.action = a
        v_cmd = a * self.v_max
        q = self._read_q()
        self.q_target = torch.maximum(torch.minimum(q + v_cmd * self.dt, self.upper), self.lower)
        pts, theta = self._fk(q)
        tip = pts[:, 3]
        v_tip = self._jacobian_times(pts, v_cmd[:, 1:4])
        surface = self._surface(tip[:, 0], self.heights)
        depth = surface - tip[:, 1]
        rake = (-theta[:, 2]).clamp(RAKE_MIN, RAKE_MAX)  # twin: clamp_rake(-sum(q))
        cutting = (depth > 0.0) & (v_tip[:, 0] > 0.0)
        rows = self.row
        sol = cores.solve_fee(
            alpha=rake, delta=self.tb["delta"][rows], phi=self.tb["phi"][rows], rho=self.tb["rho"][rows], c=self.tb["c"][rows],
            c_a=self.tb["c_a"][rows], q=self.tb["q"][rows], d=depth.clamp(min=0.0), w=torch.full_like(depth, self.width),
        )  # fmt: skip
        fx = torch.where(cutting, -sol["draft"], torch.zeros_like(depth))
        fz = torch.where(cutting, -sol["vertical"], torch.zeros_like(depth)) - self.tb["rho"][rows] * G * self.v_fill
        swing = q[:, 0]
        self.f_world = torch.stack([fx * torch.cos(swing), fx * torch.sin(swing), fz], dim=1)
        tip_w = torch.stack([tip[:, 0] * torch.cos(swing), tip[:, 0] * torch.sin(swing), tip[:, 1]], dim=1)
        self.tip_before = tip.clone()
        self.depth_before = depth.clamp(min=0.0)
        self.cutting = cutting
        self.robot.permanent_wrench_composer.set_forces_and_torques_index(
            forces=self.f_world[:, None, :], positions=tip_w[:, None, :], body_ids=self.bucket_id, is_global=True,
        )  # fmt: skip
        self.robot.set_joint_position_target_index(target=self.q_target * self.sign, joint_ids=self.joint_ids)
        self.robot.set_joint_velocity_target_index(target=v_cmd * self.sign, joint_ids=self.joint_ids)

    def _apply_action(self) -> None:
        return

    # -------------------------------------------------------------------------------------------------- state
    def _compute_state(self, ids: torch.Tensor | None) -> dict[str, torch.Tensor]:
        sel = (lambda a: a) if ids is None else (lambda a: a[ids])
        q, v, tau = sel(self._read_q()), sel(self._read_v()), sel(self._read_tau())
        pts, theta = self._fk(q)
        tip = pts[:, 3]
        heights = sel(self.heights)
        surface = self._surface(tip[:, 0], heights)
        ahead = torch.stack([self._surface(tip[:, 0] + DX * (k + 1), heights) for k in range(30)], dim=1)
        fill = sel(self.v_fill) / self.v_heaped
        obs = torch.cat([q, v, tau, tip, theta[:, 2:3].clone(), ahead, fill[:, None]], dim=1)
        lift = tip[:, 1] - surface
        finite = torch.isfinite(obs).all(dim=1)
        return {"obs": obs, "tip": tip, "lift": lift, "tau": tau, "q": q, "fill": fill, "finite": finite, "theta": theta}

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
        return {"policy": self.state["obs"]}

    def _get_dones(self) -> tuple[torch.Tensor, torch.Tensor]:
        self._lazy_init()
        st = self._compute_state(None)
        # fill model and terrain lowering of this step (FR-014-18)
        tip_new = st["tip"]
        ds = torch.hypot(*(tip_new - self.tip_before).unbind(-1))
        v0 = self.v_fill
        v1 = torch.where(self.cutting, torch.minimum(v0 + self.width * self.depth_before * ds, cores.FILL_CAP * self.v_heaped * torch.ones_like(v0)), v0)
        gain = self.width * self.depth_before * ds
        applied = (v1 - v0).clamp(min=0.0)
        area = torch.where((gain > 0.0) & (applied < gain), applied / self.width, self.depth_before * ds)
        area = torch.where(self.cutting, area, torch.zeros_like(area))
        self.heights = self._lower(self.heights, self.tip_before[:, 0], ds, area)
        self.v_fill = v1
        st = self._compute_state(None)
        self.state = st
        fill = st["fill"]
        self.cut_seen |= self.cutting
        lift_ok = self.cut_seen & (st["lift"] >= LIFT_OFF_M)
        completed = lift_ok & ~self.invalid
        stall_now = st["tau"].abs() >= STALL_FRACTION * self.tau_max
        self.stall_t = torch.where(stall_now, self.stall_t + self.dt, torch.zeros_like(self.stall_t))
        self.stalled |= (self.stall_t >= 1.0 - 1e-9).any(dim=1)
        self.stall_now = stall_now.any(dim=1)
        invalid = self.invalid | ~st["finite"]
        t = self.episode_length_buf.to(self.f32) * self.dt
        timeout = t >= 30.0 - 1e-6
        reason = torch.zeros(self.num_envs, dtype=torch.long, device=self.device)
        reason = torch.where(timeout, 2, reason)
        reason = torch.where(completed, 1, reason)
        reason = torch.where(invalid, 3, reason)  # 1 completed, 2 time_limit, 3 invalid_value
        self.reason = reason
        # traces (evaluation mode): the sample of step k is the state after step k
        k = self.trace_len.clamp(max=TRACE_STEPS - 1)
        ar = torch.arange(self.num_envs, device=self.device)
        self.trace["fill"][ar, k] = fill
        self.trace["lift"][ar, k] = st["lift"]
        self.trace["cutting"][ar, k] = self.cutting
        self.trace["torque"][ar, k] = st["tau"]
        self.trace_len += 1
        self.lifted = completed
        terminated = (reason == 1) | (reason == 3)
        return terminated, reason == 2

    def _lower(self, h: torch.Tensor, tip_x: torch.Tensor, ds: torch.Tensor, area: torch.Tensor) -> torch.Tensor:
        """Lower the cells under the strip swept by the tip so that sum(dh) dx equals the removed area (reference ``_lower``)."""
        length = NH * DX
        lo = (tip_x - ds).clamp(min=0.0)
        hi = lo + ds
        over = hi > length
        hi = torch.where(over, torch.full_like(hi, length), hi)
        lo = torch.where(over, (hi - ds).clamp(min=0.0), lo)
        edges = torch.arange(NH + 1, device=h.device, dtype=h.dtype) * DX
        overlap = (torch.minimum(edges[1:][None], hi[:, None]) - torch.maximum(edges[:-1][None], lo[:, None])).clamp(min=0.0)
        total = overlap.sum(dim=1, keepdim=True)
        dh = torch.where(total > 0.0, area[:, None] * overlap / (total.clamp(min=1e-12) * DX), torch.zeros_like(overlap))
        return h - dh

    def _get_rewards(self) -> torch.Tensor:
        w = self.w
        fill = self.state["fill"]
        gain = fill - self.prev_fill
        self.prev_fill = fill.clone()
        completed = self.reason == 1
        near = (self.state["q"] <= self.lower + 0.02) | (self.state["q"] >= self.upper - 0.02)
        r = (
            w["fill_gain"] * gain
            + w["target_fill"] * completed.to(self.f32) * fill.clamp(max=1.0)
            + w["lift_off"] * completed.to(self.f32)
            - w["stall"] * self.stall_now.to(self.f32) * self.dt
            - w["joint_limit"] * near.to(self.f32).sum(dim=1) * self.dt
            - w["action_rate"] * ((self.action - self.prev_action) ** 2).sum(dim=1)
            - w["cycle_time"] * self.dt
        )  # fmt: skip
        self.prev_action = self.action.clone()
        return torch.where(self.reason == 3, r - 1.0, r).to(self.f32)

    # ---------------------------------------------------------------------------------------------------- reset
    def _record(self, ids: torch.Tensor) -> None:
        fresh = ids[~self.record_filled[ids]]
        if fresh.numel():
            for k in self.trace:
                self.record[k][fresh] = self.trace[k][fresh]
            self.record_len[fresh] = self.trace_len[fresh]
            self.record_reason[fresh] = self.reason[fresh]
            self.record_stalled[fresh] = self.stalled[fresh]
            self.record_filled[fresh] = True

    def _reset_idx(self, env_ids: Sequence[int] | None) -> None:
        self._lazy_init()
        ids = torch.arange(self.num_envs, device=self.device) if env_ids is None else torch.as_tensor(env_ids, device=self.device, dtype=torch.long)
        if self.eval_mode and bool((self.trace_len[ids] > 0).any()):
            self._record(ids[self.trace_len[ids] > 0])
        super()._reset_idx(ids)
        n = ids.numel()
        if self.eval_mode:
            self.row[ids] = ids % self.rows
        else:
            self.row[ids] = (self._next_row + torch.arange(n, device=self.device)) % self.rows
            self._next_row = int((self._next_row + n) % self.rows)
        rows = self.row[ids]
        self.heights[ids] = self.tb["heights"][rows]
        for buf in (self.v_fill, self.prev_fill, self.trace_len):
            buf[ids] = 0
        for buf in (self.cut_seen, self.lifted, self.invalid, self.stalled, self.cutting):
            buf[ids] = False
        self.prev_action[ids] = 0.0
        self.stall_t[ids] = 0.0
        self.f_world[ids] = 0.0
        for k in self.trace:
            self.trace[k][ids] = 0
        q0 = torch.tensor([math.radians(x) for x in START_Q_DEG], dtype=self.f32, device=self.device)[None].expand(n, -1)
        self.q_target[ids] = q0
        usd_q = q0 * self.sign
        zeros = torch.zeros(n, self.robot.num_joints, device=self.device, dtype=self.f32)
        pos = zeros.clone()
        pos[:, self.joint_ids] = usd_q
        self.robot.write_joint_position_to_sim_index(position=pos, env_ids=ids)
        self.robot.write_joint_velocity_to_sim_index(velocity=zeros, env_ids=ids)
        pose = torch.zeros(n, 7, device=self.device, dtype=self.f32)
        pose[:, 6] = 1.0
        self.robot.write_root_pose_to_sim_index(root_pose=pose, env_ids=ids)
        self.robot.write_root_velocity_to_sim_index(root_velocity=torch.zeros(n, 6, device=self.device, dtype=self.f32), env_ids=ids)
        self._reset_ids = ids if self._reset_ids is None else torch.unique(torch.cat([self._reset_ids, ids]))
