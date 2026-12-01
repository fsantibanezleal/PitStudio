# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: E501
"""T-014-067: a drivable IL-1 route: the centre line smoothed and the pads extended straight where the path ends.

Requirements: FR-014-12, FR-014-08, plan 014 ("real Bingham ramp geometry").

Spec: the road network of the pit design is a grid path (its vertices step by the cell size), so its heading changes by tens of degrees
between neighbouring vertices; a truck cannot be asked to follow it, and a tilted-box road built on it has seams at every vertex. The
IL-1 route is therefore the centre line smoothed with a Gaussian of `smooth_sigma_m` metres over its arc length (z and plan together).
Where the route starts or ends exactly at a path end (the deepest node, the exit) there is no road for the run-in or run-out pad: with
`extend_pads=True` the pad continues straight along the end tangent at the end grade.

Oracle: a hand-built zigzag network (vertices alternating by +-1 m across a straight 600 m ramp) whose smoothed centre line must be
straight within 0.3 m and whose heading must stay within 3 degrees; the arithmetic of the pad extension on a straight edge.

Expected API: `ramp_window(geo, ..., smooth_sigma_m=0.0, extend_pads=False)`; with the defaults the output is that of T-014-064.
"""

from __future__ import annotations

import math

import numpy as np
import pytest

from pitstudio.robots.route import ramp_window


def _zigzag(ramp_len: float = 600.0, rise: float = 0.08, amp: float = 1.0) -> dict:
    xs = np.arange(0.0, ramp_len + 0.1, 2.0)
    ys = amp * np.where(np.arange(len(xs)) % 2 == 0, 1.0, -1.0)
    zs = rise * xs
    deep = [[0.0, 0.0, -1.0]]
    pts = [[float(x), float(y), float(z)] for x, y, z in zip(xs, ys, zs, strict=True)]
    feats = [
        {"type": "Feature", "properties": {"kind": "node", "role": "exit"}, "geometry": {"type": "Point", "coordinates": pts[-1]}},
        {"type": "Feature", "properties": {"kind": "node", "role": "end"}, "geometry": {"type": "Point", "coordinates": deep[0]}},
        {
            "type": "Feature",
            "properties": {"kind": "edge", "class": "ramp", "from": "n0", "to": "n1", "length_m": float(np.hypot(np.diff(xs), np.diff(ys)).sum())},
            "geometry": {"type": "LineString", "coordinates": [pts[-1], *pts[-2:0:-1], [0.0, 0.0, -1.0]][::1]},
        },
    ]
    return {"type": "FeatureCollection", "features": feats, "exit_node": "n0"}


def _headings(xyz: np.ndarray) -> np.ndarray:
    d = np.diff(xyz[:, :2], axis=0)
    return np.degrees(np.unwrap(np.arctan2(d[:, 1], d[:, 0])))


def test_the_raw_zigzag_has_large_heading_changes_and_the_smoothed_route_does_not() -> None:
    geo = _zigzag()
    raw = ramp_window(geo, length_m=250.0, run_in_m=0.0, run_out_m=0.0)
    smooth = ramp_window(geo, length_m=250.0, run_in_m=0.0, run_out_m=0.0, smooth_sigma_m=10.0)
    assert np.ptp(_headings(raw.xyz)) > 15.0
    assert np.ptp(_headings(smooth.xyz)) < 3.0
    assert np.abs(smooth.xyz[:, 1]).max() < 0.3  # straight along the task x axis within the smoothing residual


def test_the_smoothed_window_keeps_its_length_spacing_and_grade() -> None:
    smooth = ramp_window(_zigzag(), length_m=250.0, run_in_m=0.0, run_out_m=0.0, smooth_sigma_m=10.0)
    steps = np.hypot(*np.diff(smooth.xyz[:, :2], axis=0).T)
    assert np.allclose(steps, 2.5, atol=1e-9)
    assert smooth.length_m == pytest.approx(250.0)
    assert np.allclose(smooth.grade[10:-10], 0.08, atol=0.004)


def test_a_zero_sigma_and_no_extension_equal_the_default() -> None:
    geo = _zigzag()
    a = ramp_window(geo, length_m=200.0)
    b = ramp_window(geo, length_m=200.0, smooth_sigma_m=0.0, extend_pads=False)
    assert np.array_equal(a.xyz, b.xyz)


def test_the_extended_run_in_continues_straight_at_the_end_tangent_and_grade() -> None:
    r = ramp_window(_zigzag(), length_m=250.0, run_in_m=40.0, run_out_m=20.0, smooth_sigma_m=10.0, extend_pads=True)
    s0 = r.s0_index
    assert s0 == 16
    steps = np.hypot(*np.diff(r.xyz[:, :2], axis=0).T)
    assert np.allclose(steps, 2.5, atol=1e-9)
    assert not np.isnan(r.grade).any()
    pad = r.xyz[:s0 + 1]
    assert np.allclose(pad[:, 2], r.xyz[s0, 2] - 0.08 * (r.xyz[s0, 0] - pad[:, 0]), atol=0.05)  # the grade of the first segment
    assert pad[0, 0] == pytest.approx(-40.0, abs=0.5)


def test_without_extension_a_route_that_starts_at_the_path_end_has_no_pad() -> None:
    r = ramp_window(_zigzag(), length_m=250.0, run_in_m=40.0, run_out_m=20.0)
    assert np.allclose(r.xyz[: r.s0_index], 0.0)  # clamped at the start: the zero-length pad the extension replaces


def test_hostile_sigma_is_refused() -> None:
    for bad in (-1.0, float("nan"), float("inf")):
        with pytest.raises(ValueError, match="smooth_sigma_m"):
            ramp_window(_zigzag(), smooth_sigma_m=bad)
