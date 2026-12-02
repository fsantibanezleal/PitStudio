# ruff: noqa: E501, PT018
"""Case B1 sensor scenario: the encounter geometry of the truck lidar, radar and cameras over the pit scene.

Oracles are hand calculations and closed forms, none of them the code under test: a straight window found on a polyline
with a known corner (a 100 m leg then a 100 m leg at a right angle: the longest window within 1.5 m of its chord is one
leg), a bilinear DEM read on a linear ramp (exact), the range from the sensor origin to the target centre at the
first and the last frame (150 m and 10 m by construction), the oriented-box membership of points on and off the faces
(hand-placed), the USD layer text (a Cube scaled to the target size, the design and fleet layers hidden), and the
recipes against the sensor-recipe contract (the lane's own validator).

Requirements: FR-013-04, FR-013-19, FR-013-36 (ground truth), FR-013-43 (the scenario never claims a render).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "studio" / "rtx" / "src"))
from pitstudio_rtx import lane  # noqa: E402

from pitstudio.sensors import b1_scenario as sc  # noqa: E402


def _ramp_grid() -> dict:
    """A 20 x 30 grid of 1 m cells, north-up, x from -10, y_max 20: z = 2 x + 3 y (linear, so bilinear is exact)."""
    rows, cols = 20, 30
    xs = -10.0 + np.arange(cols)
    ys = 20.0 - np.arange(rows)
    z = 2.0 * xs[None, :] + 3.0 * ys[:, None]
    return {"elevation": z.astype(np.float64), "x_min_m": -10.0, "y_max_m": 20.0, "cell_size_m": 1.0}


def test_dem_is_read_bilinearly_and_exactly_on_a_linear_ramp() -> None:
    grid = _ramp_grid()
    for x, y in ((-3.25, 7.5), (0.0, 5.0), (12.9, 10.1)):
        assert sc.sample_dem(grid, x, y) == pytest.approx(2 * x + 3 * y, abs=1e-9)


def test_dem_outside_the_grid_is_refused() -> None:
    with pytest.raises(ValueError, match="outside the grid"):
        sc.sample_dem(_ramp_grid(), 100.0, 0.0)


def test_the_straight_window_of_an_l_shaped_road_is_one_leg() -> None:
    leg1 = np.column_stack([np.arange(0.0, 100.0, 5.0), np.zeros(20)])
    leg2 = np.column_stack([np.full(21, 100.0), np.arange(0.0, 105.0, 5.0)])
    pts = np.vstack([leg1, leg2])
    i, j = sc.straight_window(pts, max_dev_m=1.5)
    length = float(np.hypot(*(pts[j] - pts[i])))
    assert length == pytest.approx(100.0, abs=5.0)  # one leg (the corner point belongs to both)
    assert sc.straight_window(pts[:2], max_dev_m=1.5) == (0, 1)


def test_oriented_box_membership_by_hand() -> None:
    box = sc.OrientedBox(
        centre=(10.0, 20.0, 1.0), size=(4.0, 2.0, 2.0), yaw_deg=90.0
    )  # long side along +y after the turn
    inside = np.array([[10.0, 20.0, 1.0], [10.0, 21.9, 1.9], [10.9, 20.0, 0.1]])
    outside = np.array([[12.1, 20.0, 1.0], [10.0, 22.2, 1.0], [10.0, 20.0, 2.3], [10.0, 20.0, -0.4]])
    assert sc.points_in_box(inside, box).all()
    assert not sc.points_in_box(outside, box).any()
    on_face = np.array([[10.0, 20.0, 2.1]])  # 0.1 m above the roof
    assert not sc.points_in_box(on_face, box).any()
    assert sc.points_in_box(on_face, box, tol_m=0.15).all()  # range noise tolerance


def _encounter() -> sc.Encounter:
    # a straight road along +x through the origin, flat ground at z = 3
    road = np.column_stack([np.arange(0.0, 320.0, 4.0), np.zeros(80), np.full(80, -10.0)])
    grid = {"elevation": np.full((40, 400), 3.0), "x_min_m": -20.0, "y_max_m": 20.0, "cell_size_m": 1.0}
    return sc.build_encounter(
        road,
        grid,
        target="light-vehicle",
        start_range_m=150.0,
        end_range_m=10.0,
        step_m=1.0,
        lateral_m=(0.0, -0.5, 0.5),
    )


def test_the_frame_count_and_the_ranges_follow_the_sweep() -> None:
    enc = _encounter()
    assert len(enc.poses) == 3 * 141  # 150 m down to 10 m in 1 m steps, three lateral offsets
    first, last = enc.ranges_m[0], enc.ranges_m[140]
    assert first == pytest.approx(150.0, abs=1e-9) and last == pytest.approx(10.0, abs=1e-9)
    assert enc.ranges_m[141] == pytest.approx(np.hypot(150.0, 0.5), abs=1e-6)  # the second repeat is 0.5 m to the side
    # the range of a frame is the horizontal distance from the rotary lidar origin (mount 4.5 m ahead of the platform) to the target centre
    p0 = np.asarray(enc.poses[70]["world_from_platform"]).reshape(4, 4)
    sensor = p0 @ np.array([4.5, 0.0, 3.2, 1.0])
    assert np.hypot(*(np.asarray(enc.box.centre[:2]) - sensor[:2])) == pytest.approx(enc.ranges_m[70], abs=1e-6)


def test_platform_height_follows_the_dem_and_the_heading_follows_the_road() -> None:
    enc = _encounter()
    for pose in enc.poses[:5]:
        m = np.asarray(pose["world_from_platform"]).reshape(4, 4)
        assert m[2, 3] == pytest.approx(3.0, abs=1e-9)
        np.testing.assert_allclose(m[:3, 0], [1.0, 0.0, 0.0], atol=1e-9)  # forward is +x
        np.testing.assert_allclose(m[:3, 2], [0.0, 0.0, 1.0], atol=1e-9)


def test_the_target_sits_on_the_ground_with_its_declared_size() -> None:
    enc = _encounter()
    assert enc.box.size == (5.275, 1.96, 1.9)  # b1.yaml footprint (length, width) and the declared height
    assert enc.box.centre[2] == pytest.approx(3.0 + 1.9 / 2.0, abs=1e-9)
    assert enc.retro is False
    person = sc.build_encounter(
        np.column_stack([np.arange(0.0, 320.0, 4.0), np.zeros(80), np.full(80, -10.0)]),
        {"elevation": np.full((40, 400), 3.0), "x_min_m": -20.0, "y_max_m": 20.0, "cell_size_m": 1.0},
        target="person-vest",
    )
    assert person.retro is True and person.box.size[2] == pytest.approx(1.8)


def test_an_unknown_target_or_a_road_shorter_than_the_sweep_is_refused() -> None:
    road = np.column_stack([np.arange(0.0, 100.0, 4.0), np.zeros(25), np.zeros(25)])
    grid = {"elevation": np.zeros((40, 400)), "x_min_m": -20.0, "y_max_m": 20.0, "cell_size_m": 1.0}
    with pytest.raises(ValueError, match="unknown target"):
        sc.build_encounter(road, grid, target="dragon")
    with pytest.raises(ValueError, match="shorter than"):
        sc.build_encounter(road, grid, target="boulder")


def test_the_scene_layer_adds_one_scaled_cube_and_hides_the_design_and_the_fleet() -> None:
    enc = _encounter()
    text = sc.scene_layer("C:/data/scene/root.usda", enc)
    assert "subLayers = [@C:/data/scene/root.usda@]" in text
    assert text.count('def Cube "B1Target"') == 1
    assert 'over "Design"' in text and 'over "Fleet"' in text and text.count('token visibility = "invisible"') == 2
    assert "double3 xformOp:scale = (5.275, 1.96, 1.9)" in text
    assert 'over "Sun"' in text and "active = false" in text  # the scene's own light is replaced by the recipe light
    assert 'def DistantLight "B1Sun"' in text and 'def DomeLight "B1Sky"' in text


def test_the_pose_trace_is_a_parquet_with_the_lane_columns(tmp_path: Path) -> None:
    import pyarrow.parquet as pq

    enc = _encounter()
    out = sc.write_poses(tmp_path / "poses.parquet", enc)
    table = pq.read_table(out)
    assert table.column_names[:3] == ["frame", "t_s", "world_from_platform"]
    assert table.num_rows == len(enc.poses)
    assert len(table.column("world_from_platform")[0].as_py()) == 16
    poses = lane._read_poses(out)  # the lane's own reader accepts it
    assert len(poses) == table.num_rows


@pytest.mark.parametrize("scenario", ["S1", "S4a", "S3", "S2"])
def test_every_recipe_template_passes_the_lane_validation(scenario: str) -> None:
    recipe = sc.sensor_recipe(scenario, poses=f"traces/b1-{scenario.lower()}.parquet")
    lane.validate_recipe("st53_sensors", recipe, [recipe["poses"], "scene/scenario.usda"])
    assert recipe["backend"] == "ovrtx"
    if scenario == "S1":
        assert {s["scan_type"] for s in recipe["sensors"]} == {"rotary", "solid-state"}
        assert recipe["dust"]["transmittance_grid"] == [1.0, 0.9, 0.74, 0.5, 0.3, 0.1, 0.06, 0.02]
    if scenario == "S4a":
        assert recipe["sensors"][0]["motion_bvh"] is True
    if scenario in ("S2", "S3"):
        assert all(s["kind"] == "camera" for s in recipe["sensors"])


def test_ground_truth_is_written_with_the_box_the_ranges_and_the_class(tmp_path: Path) -> None:
    enc = _encounter()
    path = sc.write_ground_truth(tmp_path / "gt.json", enc, scene="a1-bingham-v3")
    gt = json.loads(path.read_text(encoding="utf-8"))
    assert gt["target"] == "light-vehicle" and gt["material_class"] == "diffuse"
    assert gt["box"]["size_m"] == [5.275, 1.96, 1.9] and gt["scene"] == "a1-bingham-v3"
    assert len(gt["ranges_m"]) == len(enc.poses) and gt["sources"]["footprint"].startswith(
        "studio/recipes/cases/b1.yaml"
    )


def _flat_grid(z: float = 5.0) -> dict:
    return {"elevation": np.full((400, 400), z), "x_min_m": -200.0, "y_max_m": 200.0, "cell_size_m": 1.0}


def test_the_crusher_scene_has_three_targets_in_front_of_the_camera_and_inside_the_image() -> None:
    scene = sc.build_crusher((0.0, 0.0), (0.0, -1.0), _flat_grid())
    assert set(scene.boxes) == {"boulder", "light-vehicle", "oncoming-truck"}
    cam = np.asarray(scene.poses[0]["world_from_platform"]).reshape(4, 4)
    assert len(scene.poses) == 1 and cam[2, 3] == pytest.approx(5.0, abs=1e-9)
    fwd = cam[:3, 0]
    np.testing.assert_allclose(fwd, [0.0, -1.0, 0.0], atol=1e-9)
    for name, dist in (("boulder", 30.0), ("light-vehicle", 50.0), ("oncoming-truck", 80.0)):
        c = np.asarray(scene.boxes[name].centre[:2]) - cam[:2, 3]
        assert float(c @ fwd[:2]) == pytest.approx(dist, abs=1e-9)  # the distance along the view axis
    # every corner of every box projects inside the image (an independent pinhole projection with the lane's own camera pose)
    recipe = sc.sensor_recipe("S3", poses="traces/x.parquet")["sensors"][0]
    from pitstudio.sensors import camera as camera_model

    pose = np.asarray(lane._world_from_camera(scene.poses[0]["world_from_platform"], recipe)).reshape(4, 4)
    k = camera_model.intrinsics(
        recipe["focal_length_m"],
        recipe["pixel_pitch_m"],
        recipe["width_px"],
        recipe["height_px"],
        recipe["principal_point_px"],
    )
    for name, box in scene.boxes.items():
        px, _ = camera_model.project(k, pose, sc._corners(box))
        assert px[:, 0].min() > 0 and px[:, 0].max() < recipe["width_px"], name
        assert px[:, 1].min() > 0 and px[:, 1].max() < recipe["height_px"], name
    assert scene.notes["view_margin_px"] > 0


def test_the_crusher_heading_is_searched_when_none_is_given_and_refused_when_no_heading_fits() -> None:
    scene = sc.build_crusher(
        (0.0, 0.0), None, _flat_grid()
    )  # flat ground: every heading fits, the search keeps the first widest one
    assert scene.notes["view_margin_px"] > 0
    assert scene.notes["heading_deg"] % 5.0 == 0.0
    wall = _flat_grid()
    yy, xx = np.mgrid[0:400, 0:400]
    wall["elevation"] = 5.0 + 60.0 * (
        np.hypot(xx - 200, yy - 200) > 12
    )  # a 60 m high ring around the crusher: no box is in view
    with pytest.raises(ValueError, match="no heading keeps"):
        sc.build_crusher((0.0, 0.0), None, wall)


def test_the_survey_is_a_nadir_grid_at_one_hundred_metres_with_the_worked_example_gsd() -> None:
    poses = sc.survey_poses((0.0, 0.0), _flat_grid(5.0))
    assert len(poses) == 9 and [p["frame"] for p in poses] == list(range(9))
    z = {round(p["world_from_platform"][11], 6) for p in poses}
    assert z == {105.2}  # 100 m above the ground plus the 0.2 m mount offset of the recipe
    cam = sc.sensor_recipe("S2", poses="traces/s.parquet")["sensors"][0]
    mount = lane.mount_matrix(cam)
    optical_axis = (np.asarray(poses[0]["world_from_platform"]).reshape(4, 4) @ mount)[:3, 0]
    np.testing.assert_allclose(optical_axis, [0.0, 0.0, -1.0], atol=1e-9)  # the camera looks straight down
    gsd = cam["pixel_pitch_m"] * 100.0 / cam["focal_length_m"]
    assert gsd == pytest.approx(0.0454545, abs=1e-6)  # spec 013 worked example: 4.5 cm
    xs = sorted({round(p["world_from_platform"][3], 3) for p in poses})
    assert xs == [-60.0, 0.0, 60.0]


def test_the_committed_recipes_are_the_generated_ones_and_valid(tmp_path: Path) -> None:
    folder = ROOT / "studio" / "recipes" / "sensors"
    written = sc.write_recipes(tmp_path)
    assert [p.name for p in written] == list(sc.RECIPE_FILES.values())
    for path in written:
        committed = folder / path.name
        assert committed.is_file(), f"{committed} is not committed: run sc.write_recipes"
        assert json.loads(committed.read_text(encoding="utf-8")) == json.loads(path.read_text(encoding="utf-8"))
        recipe = json.loads(committed.read_text(encoding="utf-8"))
        lane.validate_recipe("st53_sensors", recipe, [recipe["poses"]])
