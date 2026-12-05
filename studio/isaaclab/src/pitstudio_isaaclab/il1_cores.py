# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: E501
"""Vectorised torch versions of the IL-1 cores: observation, TTC, speed limit and the pure pursuit + PID baseline (P-014-09, P-014-08).

They mirror ``pitstudio.robots.obs``, ``ttc``, ``reward`` and ``baselines`` (the NumPy float64 references): the same
arithmetic, one entry per environment. Every function runs in the dtype of its inputs (float32 in the tasks, float64 in the parity
check) and holds no state besides what the caller passes in.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import torch

PATH_SPACING = 5.0
N_PATH = 10
N_RAYS = 32
RAY_MAX = 60.0
TTC_CLIP = 30.0
TTC_PENALTY = 3.0
G = 9.81
_TOUCH = 1e-9
_PERPENDICULAR = 1e-4


@dataclass
class RouteTensors:
    xy: torch.Tensor  # (N, 2)
    z: torch.Tensor  # (N,)
    cum: torch.Tensor  # (N,) plan arc length
    seg: torch.Tensor  # (N-1, 2)
    length: torch.Tensor  # (N-1,)
    grade: torch.Tensor  # (N-1,)
    walls: torch.Tensor  # (W, 2, 2) berm segments of the road edges
    total: float

    @classmethod
    def build(cls, xy: torch.Tensor, z: torch.Tensor, half_width: float, wall_spacing: float = 5.0) -> RouteTensors:
        seg = xy[1:] - xy[:-1]
        length = torch.hypot(seg[:, 0], seg[:, 1])
        cum = torch.cat([torch.zeros(1, dtype=xy.dtype, device=xy.device), torch.cumsum(length, 0)])
        grade = (z[1:] - z[:-1]) / length
        step = max(1, round(wall_spacing / float(length.mean())))
        pick = torch.arange(0, xy.shape[0], step, device=xy.device)
        if int(pick[-1]) != xy.shape[0] - 1:
            pick = torch.cat([pick, torch.tensor([xy.shape[0] - 1], device=xy.device)])
        p = xy[pick]
        tangent = p[1:] - p[:-1]
        tangent = tangent / torch.hypot(tangent[:, 0], tangent[:, 1])[:, None]
        tangent = torch.cat([tangent, tangent[-1:]])
        normal = torch.stack([-tangent[:, 1], tangent[:, 0]], dim=1)
        walls = []
        for sign in (1.0, -1.0):
            edge = p + sign * half_width * normal
            walls.append(torch.stack([edge[:-1], edge[1:]], dim=1))
        return cls(xy, z, cum, seg, length, grade, torch.cat(walls), float(cum[-1]))


def wrap_pi(a: torch.Tensor) -> torch.Tensor:
    """Wrap to (-pi, pi]."""
    w = torch.remainder(a + math.pi, 2.0 * math.pi) - math.pi
    return torch.where(w == -math.pi, torch.full_like(w, math.pi), w)


def project(route: RouteTensors, pos: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor, torch.Tensor]:
    """(arc length of the projection, signed lateral offset with left positive, route heading there) for pos (B, 2)."""
    a = route.xy[:-1]
    rel = pos[:, None, :] - a[None]
    t = ((rel * route.seg[None]).sum(-1) / (route.length * route.length)[None]).clamp(0.0, 1.0)
    proj = a[None] + t[..., None] * route.seg[None]
    d2 = ((pos[:, None, :] - proj) ** 2).sum(-1)
    i = d2.argmin(dim=1)
    ar = torch.arange(pos.shape[0], device=pos.device)
    d = route.seg[i] / route.length[i][:, None]
    off = d[:, 0] * (pos[:, 1] - proj[ar, i, 1]) - d[:, 1] * (pos[:, 0] - proj[ar, i, 0])
    s0 = route.cum[i] + t[ar, i] * route.length[i]
    heading = torch.atan2(route.seg[i, 1], route.seg[i, 0])
    return s0, off, heading


def route_point(route: RouteTensors, s: torch.Tensor) -> torch.Tensor:
    """Points of the route at arc lengths s (any shape), clamped to its ends; shape s.shape + (2,)."""
    s = s.clamp(0.0, route.total)
    i = (torch.searchsorted(route.cum.contiguous(), s.contiguous(), right=True) - 1).clamp(0, route.xy.shape[0] - 2)
    f = (s - route.cum[i]) / route.length[i]
    return route.xy[i] + f[..., None] * route.seg[i]


def rect_corners(x: torch.Tensor, y: torch.Tensor, yaw: torch.Tensor, length: float | torch.Tensor, width: float | torch.Tensor) -> torch.Tensor:
    """Corners (..., 4, 2) of oriented rectangles, counter-clockwise from the front-left."""
    c, s = torch.cos(yaw), torch.sin(yaw)
    hl = 0.5 * torch.as_tensor(length, dtype=x.dtype, device=x.device)
    hw = 0.5 * torch.as_tensor(width, dtype=x.dtype, device=x.device)
    lx = torch.stack([hl, -hl, -hl, hl], dim=-1) * torch.ones_like(x)[..., None]
    ly = torch.stack([hw, hw, -hw, -hw], dim=-1) * torch.ones_like(x)[..., None]
    cx = x[..., None] + c[..., None] * lx - s[..., None] * ly
    cy = y[..., None] + s[..., None] * lx + c[..., None] * ly
    return torch.stack([cx, cy], dim=-1)


def _rect_edges(corners: torch.Tensor) -> torch.Tensor:
    return torch.stack([corners, torch.roll(corners, -1, dims=-2)], dim=-2)  # (..., 4, 2, 2)


def ray_ranges(origin: torch.Tensor, yaw: torch.Tensor, segments: torch.Tensor, valid: torch.Tensor | None = None) -> torch.Tensor:
    """Distance along each of the 32 rays over +-90 deg of the heading to the nearest valid segment, clipped to 60 m.

    origin (B, 2), yaw (B,), segments (B, S, 2, 2) or (S, 2, 2), valid (B, S) bool or None.
    """
    b = origin.shape[0]
    if segments.dim() == 3:
        segments = segments[None].expand(b, -1, -1, -1)
    rel = torch.linspace(-math.pi / 2.0, math.pi / 2.0, N_RAYS, dtype=origin.dtype, device=origin.device)
    ang = yaw[:, None] + rel[None]
    d = torch.stack([torch.cos(ang), torch.sin(ang)], dim=-1)  # (B, R, 2)
    a = segments[:, :, 0, :]
    e = segments[:, :, 1, :] - a
    ao = a - origin[:, None, :]
    den = d[:, :, None, 0] * e[:, None, :, 1] - d[:, :, None, 1] * e[:, None, :, 0]  # (B, R, S)
    safe = torch.where(den.abs() > 1e-12, den, torch.ones_like(den))
    t = (ao[:, None, :, 0] * e[:, None, :, 1] - ao[:, None, :, 1] * e[:, None, :, 0]) / safe
    u = (ao[:, None, :, 0] * d[:, :, None, 1] - ao[:, None, :, 1] * d[:, :, None, 0]) / safe
    hit = (den.abs() > 1e-12) & (t > 1e-9) & (u >= 0.0) & (u <= 1.0)
    if valid is not None:
        hit = hit & valid[:, None, :]
    t = torch.where(hit, t, torch.full_like(t, float("inf")))
    return t.min(dim=2).values.clamp(max=RAY_MAX)


def _sat_overlap(ca: torch.Tensor, cb: torch.Tensor) -> torch.Tensor:
    """True where the rectangles (..., 4, 2) interpenetrate by more than the touch tolerance."""
    separated = torch.zeros(ca.shape[:-2], dtype=torch.bool, device=ca.device)
    for poly in (ca, cb):
        edge = torch.roll(poly, -1, dims=-2) - poly  # (..., 4, 2)
        axis = torch.stack([-edge[..., 1], edge[..., 0]], dim=-1)
        axis = axis / torch.linalg.norm(axis, dim=-1, keepdim=True)
        pa = torch.einsum("...kd,...ad->...ak", ca, axis)  # (..., 4 axes, 4 corners)
        pb = torch.einsum("...kd,...ad->...ak", cb, axis)
        sep = (pa.amax(-1) <= pb.amin(-1) + _TOUCH) | (pb.amax(-1) <= pa.amin(-1) + _TOUCH)
        separated = separated | sep.any(dim=-1)
    return ~separated


def _point_edge(p: torch.Tensor, ea: torch.Tensor, eb: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor]:
    """Distance and closest point of points p (..., 4, 1, 2) to edges (..., 1, 4, 2) endpoints ea, eb."""
    ab = eb - ea
    t = (((p - ea) * ab).sum(-1) / (ab * ab).sum(-1)).clamp(0.0, 1.0)
    q = ea + t[..., None] * ab
    return torch.linalg.norm(p - q, dim=-1), q


def _closest_points(ca: torch.Tensor, cb: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor, torch.Tensor]:
    """(distance, point on a, point on b) of the closest pair of two disjoint rectangles."""
    eb_a, eb_b = cb, torch.roll(cb, -1, dims=-2)
    d1, q1 = _point_edge(ca[..., :, None, :], eb_a[..., None, :, :], eb_b[..., None, :, :])  # corners of a vs edges of b: (..., 4, 4)
    ea_a, ea_b = ca, torch.roll(ca, -1, dims=-2)
    d2, q2 = _point_edge(cb[..., :, None, :], ea_a[..., None, :, :], ea_b[..., None, :, :])  # corners of b vs edges of a
    n = d1.shape[:-2]
    f1, f2 = d1.reshape(*n, 16), d2.reshape(*n, 16)
    best1, i1 = f1.min(-1)
    best2, i2 = f2.min(-1)
    use1 = best1 <= best2
    p1 = torch.gather(ca[..., :, None, :].expand(*n, 4, 4, 2).reshape(*n, 16, 2), -2, i1[..., None, None].expand(*n, 1, 2))[..., 0, :]
    qq1 = torch.gather(q1.reshape(*n, 16, 2), -2, i1[..., None, None].expand(*n, 1, 2))[..., 0, :]
    p2 = torch.gather(cb[..., :, None, :].expand(*n, 4, 4, 2).reshape(*n, 16, 2), -2, i2[..., None, None].expand(*n, 1, 2))[..., 0, :]
    qq2 = torch.gather(q2.reshape(*n, 16, 2), -2, i2[..., None, None].expand(*n, 1, 2))[..., 0, :]
    r = torch.where(use1, best1, best2)
    pa = torch.where(use1[..., None], p1, qq2)
    pb = torch.where(use1[..., None], qq1, p2)
    return r, pa, pb


def time_to_collision(
    a: tuple[torch.Tensor, ...], b: tuple[torch.Tensor, ...], size_a: tuple[float, float], size_b: tuple[float, float]
) -> torch.Tensor:
    """TTC (s) between agents a and b, each (x, y, yaw, vx, vy) of any common batch shape; +inf when not closing, 0 on contact."""
    ax, ay, ayaw, avx, avy = a
    bx, by, byaw, bvx, bvy = b
    ca = rect_corners(ax, ay, ayaw, size_a[0], size_a[1])
    cb = rect_corners(bx, by, byaw, size_b[0], size_b[1])
    overlap = _sat_overlap(ca, cb)
    r, pa, pb = _closest_points(ca, cb)
    touching = r < _TOUCH
    centre = torch.stack([bx - ax, by - ay], dim=-1)
    cnorm = torch.linalg.norm(centre, dim=-1)
    n_touch = centre / torch.where(cnorm > 0, cnorm, torch.ones_like(cnorm))[..., None]
    safe_r = torch.where(touching, torch.ones_like(r), r)
    n_apart = (pb - pa) / safe_r[..., None]
    n = torch.where(touching[..., None], n_touch, n_apart)
    r_eff = torch.where(touching, torch.zeros_like(r), r)
    dvx, dvy = bvx - avx, bvy - avy
    r_dot = dvx * n[..., 0] + dvy * n[..., 1]
    closing = r_dot < -_PERPENDICULAR * torch.hypot(dvx, dvy)
    ttc = torch.where(closing, r_eff / (-r_dot).clamp(min=1e-30), torch.full_like(r, float("inf")))
    ttc = torch.where(touching & (cnorm == 0), torch.zeros_like(ttc), ttc)
    return torch.where(overlap, torch.zeros_like(ttc), ttc)


def footprint_gap(ca: torch.Tensor, cb: torch.Tensor) -> torch.Tensor:
    overlap = _sat_overlap(ca, cb)
    r, _, _ = _closest_points(ca, cb)
    return torch.where(overlap, torch.zeros_like(r), r)


def il1_observation(
    *,
    pos: torch.Tensor,
    yaw: torch.Tensor,
    speed: torch.Tensor,
    yaw_rate: torch.Tensor,
    pitch: torch.Tensor,
    payload_fraction: torch.Tensor,
    route: RouteTensors,
    truck_size: tuple[float, float],
    lv: torch.Tensor,
    lv_active: torch.Tensor,
    lv_size: tuple[float, float] = (5.0, 2.0),
    walls: bool = True,
) -> dict[str, torch.Tensor]:
    """The 63-element observation of FR-014-08 and the quantities the environment reuses (arc length, errors, TTC).

    ``lv`` (B, L, 5) holds x, y, yaw, vx, vy of the light vehicles, ``lv_active`` (B, L) says which exist right now.
    """
    b = pos.shape[0]
    c, s = torch.cos(yaw), torch.sin(yaw)
    s0, e_lat, heading = project(route, pos)
    e_psi = wrap_pi(heading - yaw)
    ks = s0[:, None] + PATH_SPACING * torch.arange(1, N_PATH + 1, dtype=pos.dtype, device=pos.device)[None]
    pts = route_point(route, ks)  # (B, 10, 2)
    rel = pts - pos[:, None, :]
    path_body = torch.stack([c[:, None] * rel[..., 0] + s[:, None] * rel[..., 1], -s[:, None] * rel[..., 0] + c[:, None] * rel[..., 1]], dim=-1)
    n_lv = lv.shape[1]
    corners = rect_corners(lv[..., 0], lv[..., 1], lv[..., 2], lv_size[0], lv_size[1])  # (B, L, 4, 2)
    lv_edges = _rect_edges(corners).reshape(b, n_lv * 4, 2, 2)
    seg_parts = [lv_edges]
    valid_parts = [lv_active[:, :, None].expand(b, n_lv, 4).reshape(b, n_lv * 4)]
    if walls:
        seg_parts.insert(0, route.walls[None].expand(b, -1, -1, -1))
        valid_parts.insert(0, torch.ones(b, route.walls.shape[0], dtype=torch.bool, device=pos.device))
    rays = ray_ranges(pos, yaw, torch.cat(seg_parts, dim=1), torch.cat(valid_parts, dim=1))
    d = torch.hypot(lv[..., 0] - pos[:, None, 0], lv[..., 1] - pos[:, None, 1])
    d = torch.where(lv_active, d, torch.full_like(d, float("inf")))
    near = d.argmin(dim=1)
    ar = torch.arange(b, device=pos.device)
    nl = lv[ar, near]
    any_lv = lv_active.any(dim=1)
    dx, dy = nl[:, 0] - pos[:, 0], nl[:, 1] - pos[:, 1]
    rel_pos = torch.stack([c * dx + s * dy, -s * dx + c * dy], dim=-1)
    dvx, dvy = nl[:, 3] - speed * c, nl[:, 4] - speed * s
    rel_vel = torch.stack([c * dvx + s * dvy, -s * dvx + c * dvy], dim=-1)
    ttc_raw = time_to_collision(
        (pos[:, 0], pos[:, 1], yaw, speed * c, speed * s), (nl[:, 0], nl[:, 1], nl[:, 2], nl[:, 3], nl[:, 4]), truck_size, lv_size
    )
    ttc = ttc_raw.clamp(min=0.0, max=TTC_CLIP)
    zero2 = torch.zeros_like(rel_pos)
    rel_pos = torch.where(any_lv[:, None], rel_pos, zero2)
    rel_vel = torch.where(any_lv[:, None], rel_vel, zero2)
    ttc = torch.where(any_lv, ttc, torch.full_like(ttc, TTC_CLIP))
    obs = torch.cat(
        [speed[:, None], yaw_rate[:, None], pitch[:, None], e_lat[:, None], e_psi[:, None], path_body.reshape(b, 2 * N_PATH),
         payload_fraction[:, None], rays, rel_pos, rel_vel, ttc[:, None]], dim=1,
    )  # fmt: skip
    return {"obs": obs, "s": s0, "e_lat": e_lat, "e_psi": e_psi, "ttc_raw": torch.where(any_lv, ttc_raw, torch.full_like(ttc_raw, float("inf"))), "path_body": path_body}


# ---------------------------------------------------------------------------------------------------------- speed limit
def _covering(speeds: torch.Tensor, forces: torch.Tensor, needed: torch.Tensor) -> torch.Tensor:
    """Largest speed at which the interpolated force is >= needed (0 when even the first sample is below)."""
    shape = needed.shape
    needed = needed.reshape(-1)
    below = forces[None, :] < needed[:, None]  # (B, K)
    first = below.float().argmax(dim=1)
    any_below = below.any(dim=1)
    i1 = first.clamp(min=1)
    f0, f1 = forces[i1 - 1], forces[i1]
    s0, s1 = speeds[i1 - 1], speeds[i1]
    interp = s0 + (s1 - s0) * (f0 - needed) / (f0 - f1)
    out = torch.where(any_below, interp, speeds[-1].expand_as(needed))
    return torch.where(forces[0] < needed, torch.zeros_like(out), out).reshape(shape)


def speed_limit(
    grade: torch.Tensor, payload_fraction: torch.Tensor, rolling_resistance: torch.Tensor, *, empty_mass_kg: float,
    rated_payload_kg: float, envelope: torch.Tensor, site_limit_kmh: float = 40.0,
) -> torch.Tensor:  # fmt: skip
    """v_lim (m/s) of FR-014-11 from the (speed, rimpull, retarder) envelope; envelope is (K, 3) in m/s and N."""
    cap = site_limit_kmh / 3.6
    mass = empty_mass_kg + payload_fraction * rated_payload_kg
    tr = rolling_resistance + grade
    up = _covering(envelope[:, 0], envelope[:, 1], (mass * G * tr).clamp(min=0.0))
    down = _covering(envelope[:, 0], envelope[:, 2], (mass * G * (-tr)).clamp(min=0.0))
    v = torch.where(tr > 0, up, torch.where(tr < 0, down, torch.full_like(up, float("inf"))))
    return v.clamp(max=cap)


def envelope_force(envelope: torch.Tensor, speed: torch.Tensor, column: int) -> torch.Tensor:
    """Linear interpolation of an envelope column over speed, held at the end samples (twin: ``_interp``)."""
    sp = envelope[:, 0]
    v = speed.clamp(min=float(sp[0]), max=float(sp[-1]))
    i = (torch.searchsorted(sp.contiguous(), v.contiguous(), right=False) - 1).clamp(0, sp.shape[0] - 2)
    f = (v - sp[i]) / (sp[i + 1] - sp[i])
    col = envelope[:, column]
    return col[i] + f * (col[i + 1] - col[i])


# ------------------------------------------------------------------------------------------------- pure pursuit + PID
def pure_pursuit_goal(path: torch.Tensor, lookahead: torch.Tensor) -> torch.Tensor:
    """First point of the polyline (vehicle frame, (B, K, 2)) at distance ``lookahead`` (B,) from the origin, else the path end."""
    dist = torch.linalg.norm(path, dim=-1)  # (B, K)
    first_far = dist[:, 0] >= lookahead
    a, bpt = path[:, :-1], path[:, 1:]
    cond = dist[:, 1:] >= lookahead[:, None]  # (B, K-1)
    any_seg = cond.any(dim=1)
    i = cond.float().argmax(dim=1)
    ar = torch.arange(path.shape[0], device=path.device)
    pa, pb = a[ar, i], bpt[ar, i]
    d = pb - pa
    qa = (d * d).sum(-1)
    qb = 2.0 * (pa * d).sum(-1)
    qc = (pa * pa).sum(-1) - lookahead * lookahead
    disc = (qb * qb - 4.0 * qa * qc).clamp(min=0.0)
    t = ((-qb + torch.sqrt(disc)) / (2.0 * qa)).clamp(0.0, 1.0)
    on_seg = pa + t[:, None] * d
    goal = torch.where(any_seg[:, None], on_seg, path[:, -1])
    return torch.where(first_far[:, None], path[:, 0], goal)


@dataclass(frozen=True)
class BaselineGains:
    wheelbase: float
    l0: float = 6.0
    kv: float = 1.0
    l_min: float = 6.0
    l_max: float = 30.0
    kp: float = 0.25
    ki: float = 0.02
    dt: float = 0.05
    max_steer_rate: float = math.radians(20.0)


def pure_pursuit_pid_action(
    path_body: torch.Tensor, speed: torch.Tensor, v_target: torch.Tensor, steer_angle: torch.Tensor, integral: torch.Tensor, g: BaselineGains
) -> tuple[torch.Tensor, torch.Tensor]:
    """Action (B, 2) of the IL-1 baseline and the new PID integral (FR-014-29): pure-pursuit steering, PID speed, same limits."""
    la = (g.l0 + g.kv * speed).clamp(g.l_min, g.l_max)
    goal = pure_pursuit_goal(path_body, la)
    kappa = 2.0 * goal[:, 1] / (la * la)
    delta_cmd = torch.atan(g.wheelbase * kappa)
    steer_action = (delta_cmd - steer_angle) / (g.dt * g.max_steer_rate)
    e = v_target - speed
    previous = integral
    integral = integral + e * g.dt
    raw = g.kp * e + g.ki * integral
    wind = ((raw > 1.0) & (e > 0.0)) | ((raw < -1.0) & (e < 0.0))
    integral = torch.where(wind, previous, integral)
    drive = raw.clamp(-1.0, 1.0)
    return torch.stack([steer_action, drive], dim=1).clamp(-1.0, 1.0), integral
