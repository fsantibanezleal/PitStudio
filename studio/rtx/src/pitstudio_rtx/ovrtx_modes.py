# SPDX-License-Identifier: Apache-2.0
"""Pure helpers of the `ovrtx` sensor modes (no renderer import): solid-state window modes, radar resolution rungs.

Two measured limits of ovrtx 0.5.0 on the RTX 5000 Ada Laptop GPU (16 GB), queue job a1-b1-sensors-1-probe of 2026-12-06:
the S1 solid-state lidar (azimuth window -60 to +60 degrees authored as validStart/EndAzimuthDeg) returned 0 valid points
while the rotary unit returned 25318; the S4a radar (100 m, 0.15 m, 0.1 m/s, 1 x 2 degrees) ran out of device memory
(`ERROR_OUT_OF_DEVICE_MEMORY`, then no result for the render product). The radar data cube is derived from the limits and
resolutions (`binsFromSpec`), so its size is the product of four bin counts; the rungs coarsen those resolutions only,
never the range or the field of view. The cube formula is UNVERIFIED against the renderer's own allocation; the fit job
measures it by rendering.
"""
# ruff: noqa: E501

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

import numpy as np

SOLID_STATE_MODES = ("wrapped", "rotary-clip")
# schema defaults of the radar scan: azimuth half-angle 66 deg, elevation half-angle 20 deg, maximum velocity 55 m/s
RADAR_HALF_AZIMUTH_DEG, RADAR_HALF_ELEVATION_DEG, RADAR_MAX_VELOCITY_M_S = 66.0, 20.0, 55.0
# multipliers of (range, velocity, azimuth, elevation) resolution of each rung; rung 0 is the recipe
RADAR_RUNGS = ((1, 1, 1, 1), (1, 2, 1, 1), (2, 2, 1, 1), (2, 4, 2, 2), (4, 4, 2, 2))
_RADAR_FIELDS = (
    "range_resolution_m",
    "velocity_resolution_m_per_s",
    "azimuth_resolution_deg",
    "elevation_resolution_deg",
)


def radar_cube_cells(sensor: Mapping[str, Any]) -> int:
    """Range x velocity x azimuth x elevation bins of the data cube, from the recipe numbers."""
    r = math.ceil(sensor["max_range_m"] / sensor["range_resolution_m"] - 1e-9)
    v = math.ceil(2 * RADAR_MAX_VELOCITY_M_S / sensor["velocity_resolution_m_per_s"] - 1e-9)
    az = math.ceil(2 * RADAR_HALF_AZIMUTH_DEG / sensor["azimuth_resolution_deg"] - 1e-9)
    el = math.ceil(2 * RADAR_HALF_ELEVATION_DEG / sensor["elevation_resolution_deg"] - 1e-9)
    return int(r * v * az * el)


def radar_rung(sensor: Mapping[str, Any], rung: int) -> dict[str, Any]:
    """The radar of the recipe with its four resolutions coarsened by the multipliers of `rung`."""
    out = dict(sensor)
    for name, factor in zip(_RADAR_FIELDS, RADAR_RUNGS[rung], strict=True):
        out[name] = float(sensor[name]) * factor if factor != 1 else sensor[name]
    return out


def azimuth_deg(xyz: np.ndarray, world_from_sensor: np.ndarray) -> np.ndarray:
    """Azimuth (degrees, +X forward, +Y left) of world points in the sensor frame."""
    local = (np.asarray(xyz, dtype=np.float64) - world_from_sensor[:3, 3]) @ world_from_sensor[:3, :3]
    return np.degrees(np.arctan2(local[:, 1], local[:, 0]))


def in_window(azimuth: np.ndarray, lo: float, hi: float) -> np.ndarray:
    """Mask of azimuths inside the window [lo, hi] degrees (the window may not wrap through 180)."""
    return (azimuth >= lo - 1e-9) & (azimuth <= hi + 1e-9)


def covers_window(azimuth: np.ndarray, lo: float, hi: float, *, fraction: float = 0.8, tol_deg: float = 0.5) -> bool:
    """True when every point is inside the window (`tol_deg` absorbs float32) and spans `fraction` of it."""
    if azimuth.size == 0 or not in_window(azimuth, lo - tol_deg, hi + tol_deg).all():
        return False
    return float(azimuth.max() - azimuth.min()) >= fraction * (hi - lo)
