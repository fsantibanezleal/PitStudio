"""The rest test of a granular rollout, one function for every reader (FR-011-10, FR-011-05).

A rollout is at rest when the largest displacement speed between its stored grain frames over the last `REST_FRAMES`
frame intervals is under `REST_SLACK` x 0.01 sqrt(g d). The planar generator (the judge that stops a rollout), the
dataset verification and the GNS evaluation (`s50_evaluate`: which reference packings count) all read these functions,
so a packing the generator accepted is a packing the evaluation accepts. The slack covers the float32 rounding of
stored frames: the dataset's rest speeds sit within 5 percent of the threshold by the generator's stop rule.
"""

from __future__ import annotations

import math

import numpy as np

REST_FRAC = 0.01  # FR-011-10: rest when the maximum speed is below 0.01 sqrt(g d)
REST_FRAMES = 3  # the rest condition is read over this many consecutive frame intervals
REST_SLACK = 1.05  # a rest speed up to this factor over the threshold is accepted (float32 frames)
GRAVITY = 9.81


def rest_threshold(d: float, g: float = GRAVITY) -> float:
    """Maximum grain speed of a rollout at rest, m/s: 0.01 sqrt(g d)."""
    return REST_FRAC * math.sqrt(g * d)


def rest_speed(frames: np.ndarray, dt: float, n: int = REST_FRAMES) -> float:
    """The largest displacement speed over the last `n` frame intervals of the stored grain frames [T, N, 2] (m/s);
    infinite when there are fewer than two frames."""
    frames = np.asarray(frames)
    if len(frames) < 2:
        return float("inf")
    tail = frames[-(n + 1) :].astype(np.float64)
    return float((np.linalg.norm(np.diff(tail, axis=0), axis=-1) / dt).max())


def is_at_rest(positions: np.ndarray, *, d: float, dt: float, g: float = GRAVITY, slack: float = REST_SLACK) -> bool:
    """True iff `rest_speed` of the frames is under `slack` x the rest threshold."""
    return bool(rest_speed(positions, dt) < slack * rest_threshold(d, g))
