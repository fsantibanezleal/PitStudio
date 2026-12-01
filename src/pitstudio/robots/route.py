# SPDX-License-Identifier: Apache-2.0
"""The IL-1 ramp window: a stretch of the ramp of the A1 pit design in a task frame (FR-014-12, plan 014)."""

from __future__ import annotations

import heapq
import math
from dataclasses import dataclass, field
from typing import Any, Mapping

import numpy as np

__all__ = ["RampRoute", "ramp_window"]


@dataclass(frozen=True)
class RampRoute:
    xyz: np.ndarray  # (N, 3) centre line, task frame, from s = -run_in to s = L + run_out
    s0_index: int  # index of s = 0
    length_m: float  # L, plan arc length of the window
    spacing_m: float
    grade: np.ndarray  # (N - 1,) rise over plan run per segment
    provenance: dict[str, Any] = field(default_factory=dict)


def _positive(name: str, value: float, *, zero_ok: bool = False) -> float:
    v = float(value)
    if not math.isfinite(v) or v < 0.0 or (v == 0.0 and not zero_ok):
        raise ValueError(f"{name} must be a finite number {'>= 0' if zero_ok else '> 0'}, got {value!r}")
    return v


def _path(geo: Mapping[str, Any]) -> tuple[list[str], list[tuple[np.ndarray, str]]]:
    """Edge ids and oriented (polyline, class) pieces of the shortest path from the deepest node to the exit."""
    exit_node = geo.get("exit_node")
    if not exit_node:
        raise ValueError("the road network names no exit node (exit_node)")
    feats = geo["features"]
    nodes = [f for f in feats if f["properties"]["kind"] == "node"]
    edges = [f for f in feats if f["properties"]["kind"] == "edge"]
    adj: dict[str, list[tuple[str, Mapping[str, Any]]]] = {}
    for e in edges:
        a, b = e["properties"]["from"], e["properties"]["to"]
        adj.setdefault(a, []).append((b, e))
        adj.setdefault(b, []).append((a, e))
    start = f"n{min(range(len(nodes)), key=lambda i: nodes[i]['geometry']['coordinates'][2])}"
    dist: dict[str, float] = {start: 0.0}
    prev: dict[str, tuple[str, Mapping[str, Any]]] = {}
    heap = [(0.0, start)]
    while heap:
        d, u = heapq.heappop(heap)
        if d > dist[u]:
            continue
        for v, e in adj.get(u, []):
            nd = d + float(e["properties"]["length_m"])
            if nd < dist.get(v, math.inf):
                dist[v], prev[v] = nd, (u, e)
                heapq.heappush(heap, (nd, v))
    if exit_node not in dist:
        raise ValueError(f"the exit node {exit_node} is not connected to the deepest node {start}")
    steps: list[tuple[str, str, Mapping[str, Any]]] = []
    cur = exit_node
    while cur != start:
        u, e = prev[cur]
        steps.append((u, cur, e))
        cur = u
    steps.reverse()
    ids = [f"{u}-{v}" for u, v, _ in steps]
    pieces = []
    for u, _v, e in steps:
        pts = np.array(e["geometry"]["coordinates"], dtype=np.float64)
        if e["properties"]["from"] != u:
            pts = pts[::-1]
        pieces.append((pts, str(e["properties"]["class"])))
    return ids, pieces


def _along(poly: np.ndarray, s: np.ndarray) -> np.ndarray:
    """Points of the polyline at the plan arc lengths ``s`` (clamped to its ends)."""
    seg = np.diff(poly[:, :2], axis=0)
    length = np.hypot(seg[:, 0], seg[:, 1])
    cum = np.concatenate([[0.0], np.cumsum(length)])
    s = np.clip(s, 0.0, cum[-1])
    i = np.clip(np.searchsorted(cum, s, side="right") - 1, 0, len(seg) - 1)
    f = (s - cum[i]) / length[i]
    return poly[i] + f[:, None] * (poly[i + 1] - poly[i])


def ramp_window(
    geo: Mapping[str, Any], *, length_m: float = 250.0, run_in_m: float = 40.0, run_out_m: float = 20.0, spacing_m: float = 2.5
) -> RampRoute:
    """A window of ``length_m`` metres of the loaded ramp route in the task frame (see the module docstring of the test)."""
    length = _positive("length_m", length_m)
    run_in = _positive("run_in_m", run_in_m, zero_ok=True)
    run_out = _positive("run_out_m", run_out_m, zero_ok=True)
    step = _positive("spacing_m", spacing_m)
    ids, pieces = _path(geo)
    flat = [pts[0] for pts, _ in pieces[:1]]
    poly_parts = []
    ramp_start = None
    along = 0.0
    for pts, cls in pieces:
        part = pts if not poly_parts else pts[1:]
        if cls == "ramp" and ramp_start is None:
            ramp_start = along
        poly_parts.append(part)
        along += float(np.hypot(*np.diff(pts[:, :2], axis=0).T).sum())
    del flat
    if ramp_start is None:
        raise ValueError("the route from the deepest node to the exit holds no ramp edge")
    poly = np.concatenate(poly_parts, axis=0)
    total = along
    if ramp_start + length + run_out > total + 1e-9:
        raise ValueError(f"length_m {length:g} is longer than the ramp part of the route ({total - ramp_start:g} m)")
    n_in, n_win, n_out = round(run_in / step), round(length / step), round(run_out / step)
    s_all = ramp_start + step * np.arange(-n_in, n_win + n_out + 1)
    # the run-in may start before the ramp edge (it is the road below it); never before the route start
    s_all = np.clip(s_all, 0.0, total)
    pts = _along(poly, s_all)
    origin = pts[n_in].copy()
    d0 = pts[n_in + 1, :2] - pts[n_in, :2]
    heading = math.atan2(d0[1], d0[0])
    c, s = math.cos(-heading), math.sin(-heading)
    rot = np.array([[c, -s], [s, c]])
    xyz = np.empty_like(pts)
    xyz[:, :2] = (pts[:, :2] - origin[:2]) @ rot.T
    xyz[:, 2] = pts[:, 2] - origin[2]
    run = np.hypot(*np.diff(xyz[:, :2], axis=0).T)
    grade = np.diff(xyz[:, 2]) / run
    provenance = {
        "edges": ids,
        "window_start_on_path_m": float(ramp_start),
        "frame_origin_site_m": [float(origin[0]), float(origin[1]), float(origin[2])],
        "frame_heading_rad": float(heading),
        "points": int(len(xyz)),
    }
    return RampRoute(xyz=xyz, s0_index=n_in, length_m=float(n_win * step), spacing_m=step, grade=grade, provenance=provenance)
