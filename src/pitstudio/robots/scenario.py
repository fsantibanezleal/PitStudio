# SPDX-License-Identifier: Apache-2.0
"""Per-seed IL-1 scenario table: randomisation sample and light-vehicle paths with their entry times (FR-014-13, FR-014-14)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import math

import numpy as np

from pitstudio.robots.episodes import light_vehicle_scenario
from pitstudio.robots.randomise import sample_il1

__all__ = [
    "FACE_ANGLE_DEG", "FACE_CREST_M", "FACE_TOE_M", "JITTER_S", "MAX_LV", "NOISE_KNOT_M", "PROFILE_DX", "PROFILE_LENGTH",
    "Il1SeedTable", "Il2SeedTable", "face_profile", "il1_seed_table", "il2_seed_table",
]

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


# ----------------------------------------------------------------------------------------------------------- IL-2
FACE_TOE_M = 10.0
FACE_ANGLE_DEG = 55.0
FACE_CREST_M = 3.5
PROFILE_DX = 0.1
PROFILE_LENGTH = 15.0
NOISE_KNOT_M = 1.0
_TAG_FACE = 0x4C46


@dataclass(frozen=True)
class Il2SeedTable:
    seeds: np.ndarray  # (S,) int64
    rho: np.ndarray  # kg/m3
    c: np.ndarray  # Pa
    c_a: np.ndarray  # Pa
    phi: np.ndarray  # rad
    delta: np.ndarray  # rad
    q: np.ndarray  # Pa
    heights: np.ndarray  # (S, 151) float64 on x = 0, 0.1 .. 15 m


def face_profile(x: np.ndarray) -> np.ndarray:
    """The noise-free bench face: floor at 0 up to the toe, a rise at FACE_ANGLE_DEG to FACE_CREST_M, a level top beyond."""
    xa = np.asarray(x, dtype=np.float64)
    return np.clip((xa - FACE_TOE_M) * math.tan(math.radians(FACE_ANGLE_DEG)), 0.0, FACE_CREST_M)


def il2_seed_table(seeds: Sequence[int], randomisation: Mapping[str, Any] | None, *, noise_amplitude_m: float = 0.3) -> Il2SeedTable:
    """Soil sample and initial face profile of each seed; a pure function of its arguments.

    The spec names the A3 bench geometry (FR-014-19) without giving it; the profile is ``face_profile`` plus a piecewise-linear noise
    through uniform draws in +-``noise_amplitude_m`` at knots every NOISE_KNOT_M, from the seed.
    """
    from pitstudio.robots.randomise import sample_soil

    ids = [int(s) for s in seeds]
    if not ids:
        raise ValueError("seeds must hold at least one seed")
    if len(set(ids)) != len(ids):
        raise ValueError("seeds must not repeat a seed")
    amp = float(noise_amplitude_m)
    if not math.isfinite(amp) or amp < 0.0:
        raise ValueError(f"noise_amplitude_m must be a finite number >= 0, got {noise_amplitude_m!r}")
    x = PROFILE_DX * np.arange(int(round(PROFILE_LENGTH / PROFILE_DX)) + 1)
    knots = np.arange(0.0, PROFILE_LENGTH + NOISE_KNOT_M, NOISE_KNOT_M)
    base = face_profile(x)
    soils = [sample_soil(s, 0, randomisation) for s in ids]
    heights = np.empty((len(ids), len(x)))
    for i, seed in enumerate(ids):
        rng = np.random.default_rng(np.random.SeedSequence([seed & 0xFFFFFFFF, _TAG_FACE]))
        heights[i] = base + np.interp(x, knots, rng.uniform(-amp, amp, len(knots)))
    return Il2SeedTable(
        seeds=np.array(ids, dtype=np.int64),
        rho=np.array([a.rho for a in soils]), c=np.array([a.c for a in soils]), c_a=np.array([a.c_a for a in soils]),
        phi=np.array([a.phi for a in soils]), delta=np.array([a.delta for a in soils]), q=np.array([a.q for a in soils]),
        heights=heights,
    )  # fmt: skip
