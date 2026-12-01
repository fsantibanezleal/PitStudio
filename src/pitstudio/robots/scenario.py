# SPDX-License-Identifier: Apache-2.0
"""Per-seed IL-1 scenario table: randomisation sample and light-vehicle paths with their entry times (FR-014-13, FR-014-14)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from pitstudio.robots.episodes import light_vehicle_scenario
from pitstudio.robots.randomise import sample_il1

__all__ = ["JITTER_S", "MAX_LV", "Il1SeedTable", "il1_seed_table"]

MAX_LV = 3
JITTER_S = 3.0
_TAG_COUNT = 0x4C43
_TAG_START = 0x4C53


@dataclass(frozen=True)
class Il1SeedTable:
    seeds: np.ndarray  # (S,) int64
    payload: np.ndarray  # (S,) fraction of rated payload
    rolling_resistance: np.ndarray  # (S,) fraction
    friction: np.ndarray  # (S,)
    wet: np.ndarray  # (S,) bool
    delay_steps: np.ndarray  # (S,) int64
    n_lv: np.ndarray  # (S,) int64
    lv_waypoints: np.ndarray  # (S, 3, K, 2) float64, padded with the last waypoint
    lv_n_waypoints: np.ndarray  # (S, 3) int64
    lv_speed: np.ndarray  # (S, 3) m/s
    lv_start_s: np.ndarray  # (S, 3) seconds after the episode start


def _count_of(seed: int) -> int:
    rng = np.random.default_rng(np.random.SeedSequence([int(seed) & 0xFFFFFFFF, _TAG_COUNT]))
    return int(rng.integers(0, MAX_LV + 1))


def _middle(waypoints: np.ndarray) -> tuple[np.ndarray, float]:
    seg = np.hypot(*np.diff(waypoints, axis=0).T)
    cum = np.concatenate([[0.0], np.cumsum(seg)])
    total = float(cum[-1])
    k = min(int(np.searchsorted(cum, 0.5 * total, side="right")) - 1, len(seg) - 1)
    frac = (0.5 * total - cum[k]) / seg[k]
    return waypoints[k] + frac * (waypoints[k + 1] - waypoints[k]), total


def _arc_of(route: np.ndarray, point: np.ndarray) -> float:
    seg = np.diff(route, axis=0)
    length = np.hypot(seg[:, 0], seg[:, 1])
    cum = np.concatenate([[0.0], np.cumsum(length)])
    rel = point - route[:-1]
    t = np.clip(np.einsum("ij,ij->i", rel, seg) / (length * length), 0.0, 1.0)
    proj = route[:-1] + t[:, None] * seg
    i = int(np.argmin(np.hypot(*(point - proj).T)))
    return float(cum[i] + t[i] * length[i])


def il1_seed_table(
    seeds: Sequence[int],
    route_xy: np.ndarray,
    randomisation: Mapping[str, Any] | None,
    *,
    lv_counts: Sequence[int] | None = None,
    nominal_speed: float = 6.0,
) -> Il1SeedTable:
    """One row per seed; a pure function of its arguments.

    The spec fixes the light-vehicle paths and speeds (FR-014-14) but not their timing. A light vehicle appears so that it reaches the
    middle of its path (the conflict with the route) when a truck at ``nominal_speed`` is at the conflict arc length, plus a uniform
    jitter of +-JITTER_S seconds, and never before the episode starts.
    """
    ids = [int(s) for s in seeds]
    if not ids:
        raise ValueError("seeds must hold at least one seed")
    if len(set(ids)) != len(ids):
        raise ValueError("seeds must not repeat a seed")
    if lv_counts is not None:
        counts = [int(c) for c in lv_counts]
        if len(counts) != len(ids):
            raise ValueError(f"lv_counts has {len(counts)} entries for {len(ids)} seeds")
    else:
        counts = [_count_of(s) for s in ids]
    if any(not 0 <= c <= MAX_LV for c in counts):
        raise ValueError(f"every light-vehicle count must be in 0..{MAX_LV}, got {sorted(set(counts))}")
    route = np.asarray(route_xy, dtype=np.float64)
    n = len(ids)
    scenarios = [light_vehicle_scenario(s, c, route) for s, c in zip(ids, counts, strict=True)]
    k_max = max([len(p.waypoints) for sc in scenarios for p in sc] + [2])
    wp = np.zeros((n, MAX_LV, k_max, 2))
    n_wp = np.zeros((n, MAX_LV), dtype=np.int64)
    speed = np.zeros((n, MAX_LV))
    start = np.zeros((n, MAX_LV))
    for i, (seed, sc) in enumerate(zip(ids, scenarios, strict=True)):
        rng = np.random.default_rng(np.random.SeedSequence([seed & 0xFFFFFFFF, _TAG_START]))
        for j, path in enumerate(sc):
            pts = np.asarray(path.waypoints, dtype=np.float64)
            wp[i, j, : len(pts)] = pts
            wp[i, j, len(pts) :] = pts[-1]
            n_wp[i, j] = len(pts)
            speed[i, j] = path.speed_kmh / 3.6
            mid, length = _middle(pts)
            t_mid = 0.5 * length / speed[i, j]
            jitter = float(rng.uniform(-JITTER_S, JITTER_S))
            start[i, j] = max(0.0, _arc_of(route, mid) / nominal_speed - t_mid + jitter)
    samples = [sample_il1(s, 0, randomisation) for s in ids]
    return Il1SeedTable(
        seeds=np.array(ids, dtype=np.int64),
        payload=np.array([x.payload_fraction for x in samples]),
        rolling_resistance=np.array([x.rolling_resistance for x in samples]),
        friction=np.array([x.friction for x in samples]),
        wet=np.array([x.wet for x in samples], dtype=bool),
        delay_steps=np.array([x.actuator_delay_steps for x in samples], dtype=np.int64),
        n_lv=np.array(counts, dtype=np.int64),
        lv_waypoints=wp,
        lv_n_waypoints=n_wp,
        lv_speed=speed,
        lv_start_s=start,
    )
