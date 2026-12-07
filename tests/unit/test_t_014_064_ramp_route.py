# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: E501
"""T-014-064: the IL-1 ramp window cut from the road network of the pit design.

Requirements: FR-014-12 (L_route), FR-014-08 (path points), plan 014 ("real Bingham ramp geometry").

Spec: specs/014-robot-learning/plan.md ("Real, not demo: real Bingham ramp geometry") and spec.md FR-014-12 (an episode ends as
success at arc length >= L_route - 2 m). The IL-1 task drives one window of the ramp of the A1 pit design (`road-network.geojson`
of stage st20_pit_design): the loaded, uphill route from the deepest node to the pit exit, a window of `length_m` metres starting
where the first `ramp` edge begins, expressed in a task frame (window start at the origin, first heading along +x, z relative to the
start), resampled at a fixed spacing, with a run-in pad before s = 0 and a run-out pad after s = L so the ramp surface covers the
truck's start and end.

Oracle: a hand-built network of straight edges with known grades, the arithmetic of the arc length, the grade and the heading.

Expected API of the implementation (module `pitstudio.robots.route`):
    RampRoute: frozen dataclass: xyz (N, 3) float64 centre line in the task frame from s = -run_in to s = L + run_out at `spacing_m`
        in plan, s0_index (index of s = 0), length_m (L, plan arc length of the window), spacing_m, grade (N - 1,) rise over run per
        segment, provenance: dict with edge ids, the window start arc length on the path, the frame origin and heading in the source
        frame, the number of points
    ramp_window(geo, *, length_m=250.0, run_in_m=40.0, run_out_m=20.0, spacing_m=2.5) -> RampRoute
        geo is the parsed road-network GeoJSON (Point nodes with properties kind=node, role; LineString edges with kind=edge, class, from,
        to, length_m; coordinates are [east, north, z] in the site frame). ValueError naming the problem for a network without an
        exit node, without a ramp edge, a window longer than the ramp, a disconnected network, or a non-positive length or spacing.
"""

from __future__ import annotations

import math

import numpy as np
import pytest

from pitstudio.robots.route import RampRoute, ramp_window


def _geo(rise_per_m: float = 0.08, heading_deg: float = 30.0, ramp_len: float = 600.0, bench_len: float = 100.0) -> dict:
    h = math.radians(heading_deg)
    d = np.array([math.cos(h), math.sin(h)])
    p0 = np.array([1000.0, -500.0])  # the deepest node
    p1 = p0 + d * bench_len
    p2 = p1 + d * ramp_len
    z0 = -0.5  # the end of the bench is the deepest node, 0.5 m below the foot of the ramp
    z1 = 0.0
    z2 = rise_per_m * ramp_len
    feats = [
        {"type": "Feature", "properties": {"kind": "node", "role": "exit"}, "geometry": {"type": "Point", "coordinates": [*p2, z2]}},
        {"type": "Feature", "properties": {"kind": "node", "role": "junction"}, "geometry": {"type": "Point", "coordinates": [*p1, z1]}},
        {"type": "Feature", "properties": {"kind": "node", "role": "end"}, "geometry": {"type": "Point", "coordinates": [*p0, z0]}},
        {
            "type": "Feature",
            "properties": {"kind": "edge", "class": "ramp", "from": "n0", "to": "n1", "length_m": ramp_len},
            "geometry": {"type": "LineString", "coordinates": [[*p2, z2], [*p1, z1]]},  # stored exit to bottom
        },
        {
            "type": "Feature",
            "properties": {"kind": "edge", "class": "bench", "from": "n1", "to": "n2", "length_m": bench_len},
            "geometry": {"type": "LineString", "coordinates": [[*p1, z1], [*p0, z0]]},
        },
    ]
    return {"type": "FeatureCollection", "features": feats, "exit_node": "n0"}


def test_the_window_starts_at_the_origin_heading_along_x_and_climbs_at_the_edge_grade() -> None:
    r = ramp_window(_geo(), length_m=250.0, run_in_m=40.0, run_out_m=20.0, spacing_m=2.5)
    assert isinstance(r, RampRoute)
    s0 = r.s0_index
    assert np.allclose(r.xyz[s0], [0.0, 0.0, 0.0], atol=1e-9)
    assert np.allclose(r.xyz[s0 + 1, 1], 0.0, atol=1e-9)  # first heading along +x
    assert r.xyz[s0 + 1, 0] == pytest.approx(2.5, abs=1e-9)
    assert r.length_m == pytest.approx(250.0)
    assert np.allclose(r.grade[s0 : s0 + 100], 0.08, atol=1e-9)  # one straight edge: constant grade over the window
    assert np.allclose(r.grade[:s0], 0.005, atol=1e-9)  # the run-in is the foot of the route below the ramp: 0.5 m over 100 m
    assert r.xyz[s0 + 100, 2] == pytest.approx(0.08 * 250.0, abs=1e-9)


def test_the_plan_spacing_is_uniform_and_the_pads_have_the_declared_length() -> None:
    r = ramp_window(_geo(), length_m=200.0, run_in_m=40.0, run_out_m=20.0, spacing_m=2.5)
    steps = np.hypot(*np.diff(r.xyz[:, :2], axis=0).T)
    assert np.allclose(steps, 2.5, atol=1e-9)
    assert r.s0_index == 16  # 40 m / 2.5 m
    assert len(r.xyz) == 16 + 80 + 8 + 1  # run-in + window + run-out + the closing point


def test_the_window_is_a_rigid_motion_of_the_source_polyline() -> None:
    a = ramp_window(_geo(heading_deg=0.0))
    b = ramp_window(_geo(heading_deg=137.0))  # the same network turned by 137 degrees
    assert np.allclose(a.xyz, b.xyz, atol=1e-9)
    assert b.provenance["frame_heading_rad"] == pytest.approx(math.radians(137.0), abs=1e-9)


def test_the_provenance_names_the_edges_and_the_window_start() -> None:
    r = ramp_window(_geo(bench_len=100.0), length_m=250.0)
    assert r.provenance["edges"] == ["n2-n1", "n1-n0"]  # the path from the deepest node to the exit
    assert r.provenance["window_start_on_path_m"] == pytest.approx(100.0)  # the bench comes first, the ramp starts after it
    assert r.provenance["points"] == len(r.xyz)


@pytest.mark.parametrize(
    ("kwargs", "needle"),
    [
        ({"length_m": 0.0}, "length_m"),
        ({"length_m": float("nan")}, "length_m"),
        ({"spacing_m": -1.0}, "spacing_m"),
        ({"run_in_m": -5.0}, "run_in_m"),
        ({"length_m": 5000.0}, "longer than the ramp"),
    ],
)
def test_hostile_arguments_raise_value_error_naming_the_problem(kwargs: dict, needle: str) -> None:
    with pytest.raises(ValueError, match=needle):
        ramp_window(_geo(), **kwargs)


def test_a_network_without_a_ramp_edge_or_an_exit_is_refused() -> None:
    geo = _geo()
    no_ramp = {**geo, "features": [f if f["properties"].get("class") != "ramp" else {**f, "properties": {**f["properties"], "class": "bench"}} for f in geo["features"]]}
    with pytest.raises(ValueError, match="ramp"):
        ramp_window(no_ramp)
    no_exit = {k: v for k, v in geo.items() if k != "exit_node"}
    with pytest.raises(ValueError, match="exit"):
        ramp_window(no_exit)
    cut = {**geo, "features": [f for f in geo["features"] if f["properties"].get("to") != "n1"]}
    with pytest.raises(ValueError, match="connect"):
        ramp_window(cut)
