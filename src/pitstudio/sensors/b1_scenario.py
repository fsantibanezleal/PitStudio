"""Case B1 sensor scenarios: the encounter geometry of the truck lidar, the proximity radar and the cameras (spec 013).

Everything here is deterministic geometry on the real pit scene, written before any render:

- the road: the longest window of one edge of the A1 pit design road network that stays within 1.5 m of its chord (the
  window is straight, so the encounter is head-on); the ground under it is the scene's own DEM, not the design surface
  (the design layer disagrees with the DEM by tens of metres and the renders hide it, `studio/recipes/render`);
- the encounter: a truck platform approaches a target placed on the road centre line, 150 m down to 10 m in 1 m steps,
  three lateral repeats (0 and +-0.5 m). The target is an oriented box with the size of its class (the footprints are
  `studio/recipes/cases/b1.yaml` footprints, the heights are declared here and are UNVERIFIED), so the ground truth of a
  return is exact: a point is on the target when it lies inside the box, within the range noise;
- the USD layer that adds the box over the scene (and hides the design and the fleet, replaces the scene sun), the pose
  trace the lane reads, the sensor recipes (DC-013-01) and the ground-truth file the post stage reads.

Pure NumPy and the standard library (pyarrow, zarr are imported by the writers that need them).
"""
# ruff: noqa: E501

from __future__ import annotations

import copy
import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

SWEEP = {"start_range_m": 150.0, "end_range_m": 10.0, "step_m": 1.0, "lateral_m": (0.0, -0.5, 0.5)}
LIDAR_MOUNT_M = (4.5, 0.0, 3.2)  # the rotary lidar of the recipe: the range of a frame is measured from it
SOURCES = {
    "footprint": "studio/recipes/cases/b1.yaml traffic.footprint_m (haul-truck, light-vehicle)",
    "height": "declared here: UNVERIFIED (light vehicle 1.9 m, person 1.8 m, boulder 1.0 m, truck 7.0 m)",
}
# size (length, width, height) in metres and the material class of the return the target gives (FR-013-12)
TARGETS: dict[str, dict[str, Any]] = {
    "light-vehicle": {"size_m": (5.275, 1.96, 1.9), "retro": False},
    "person-vest": {
        "size_m": (0.5, 0.5, 1.8),
        "retro": True,
    },  # a retroreflective vest: the class is assigned from the label
    "boulder": {"size_m": (1.2, 1.2, 1.0), "retro": False},  # a box proxy of a boulder
    "oncoming-truck": {"size_m": (13.36, 8.563, 7.0), "retro": False},  # a box proxy of the 220 t truck
}
SUN = {"azimuth_deg": 135.0, "elevation_deg": 55.0, "intensity": 3000.0, "angle_deg": 0.53, "sky_intensity": 600.0}


@dataclass(frozen=True)
class OrientedBox:
    """A box: centre (m), size (length along the heading, width, height) and yaw about +Z (degrees)."""

    centre: tuple[float, float, float]
    size: tuple[float, float, float]
    yaw_deg: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {"centre_m": list(self.centre), "size_m": list(self.size), "yaw_deg": self.yaw_deg}


@dataclass
class Encounter:
    target: str
    retro: bool
    box: OrientedBox
    poses: list[dict[str, Any]]
    ranges_m: list[float]
    heading_deg: float
    start_xy: tuple[float, float]
    notes: dict[str, Any] = field(default_factory=dict)


# ----------------------------------------------------------------------------------------------------------- terrain
def sample_dem(grid: Mapping[str, Any], x: float, y: float) -> float:
    """Bilinear elevation at (x, y) of a north-up grid (`elevation` rows from `y_max_m` down, columns from `x_min_m`)."""
    el = np.asarray(grid["elevation"])
    cs = float(grid["cell_size_m"])
    col = (x - float(grid["x_min_m"])) / cs
    row = (float(grid["y_max_m"]) - y) / cs
    if not (0.0 <= col <= el.shape[1] - 1 and 0.0 <= row <= el.shape[0] - 1) or not (
        math.isfinite(x) and math.isfinite(y)
    ):
        raise ValueError(f"the point ({x}, {y}) is outside the grid")
    c0, r0 = min(int(col), el.shape[1] - 2), min(int(row), el.shape[0] - 2)
    fc, fr = col - c0, row - r0
    z = (
        el[r0, c0] * (1 - fc) * (1 - fr)
        + el[r0, c0 + 1] * fc * (1 - fr)
        + el[r0 + 1, c0] * (1 - fc) * fr
        + el[r0 + 1, c0 + 1] * fc * fr
    )
    return float(z)


def load_grid(zarr_path: str | Path) -> dict[str, Any]:
    """The terrain grid of a scene (`terrain/grid.zarr`): elevation (rows north to south) and its georeference."""
    import zarr

    group = zarr.open(str(zarr_path), mode="r")
    attrs = dict(group.attrs)
    return {
        "elevation": np.asarray(group["elevation"][:], dtype=np.float64),
        "x_min_m": float(attrs["x_min_m"]),
        "y_max_m": float(attrs["y_max_m"]),
        "cell_size_m": float(attrs["cell_size_m"]),
    }


def straight_window(points_xy: Any, *, max_dev_m: float = 1.5) -> tuple[int, int]:
    """Indices (i, j) of the longest window of a polyline whose points all lie within `max_dev_m` of its chord."""
    p = np.asarray(points_xy, dtype=np.float64)[:, :2]
    n = len(p)
    if n < 2:
        raise ValueError("a polyline needs at least two points")
    along = np.r_[0.0, np.cumsum(np.hypot(*np.diff(p, axis=0).T))]
    best, span = (0, 1), -1.0
    for i in range(n - 1):
        for j in range(n - 1, i, -1):
            length = along[j] - along[i]
            if length <= span:
                break
            chord = p[j] - p[i]
            norm = float(np.hypot(*chord))
            if norm == 0.0:
                continue
            u = chord / norm
            dev = np.abs((p[i : j + 1] - p[i]) @ np.array([-u[1], u[0]])).max()
            if dev <= max_dev_m:
                best, span = (i, j), length
                break
    return best


# -------------------------------------------------------------------------------------------------------------- boxes
def _rot(yaw_deg: float) -> np.ndarray:
    a = math.radians(yaw_deg)
    return np.array([[math.cos(a), -math.sin(a)], [math.sin(a), math.cos(a)]])


def points_in_box(points: Any, box: OrientedBox, *, tol_m: float = 0.0) -> np.ndarray:
    """Boolean mask of the points inside the oriented box grown by `tol_m` on every side (the range-noise tolerance)."""
    pts = np.asarray(points, dtype=np.float64).reshape(-1, 3)
    d = pts - np.asarray(box.centre, dtype=np.float64)
    local_xy = d[:, :2] @ _rot(box.yaw_deg)  # world to box frame: rotate by -yaw (row vectors times R)
    half = np.asarray(box.size, dtype=np.float64) / 2.0 + tol_m
    return (np.abs(local_xy[:, 0]) <= half[0]) & (np.abs(local_xy[:, 1]) <= half[1]) & (np.abs(d[:, 2]) <= half[2])


def _yaw_pose(x: float, y: float, z: float, yaw_deg: float) -> list[float]:
    c, s = math.cos(math.radians(yaw_deg)), math.sin(math.radians(yaw_deg))
    return [c, -s, 0.0, x, s, c, 0.0, y, 0.0, 0.0, 1.0, z, 0.0, 0.0, 0.0, 1.0]


# ------------------------------------------------------------------------------------------------------- encounters
def build_encounter(
    road_xyz: Any,
    grid: Mapping[str, Any],
    *,
    target: str,
    start_range_m: float = SWEEP["start_range_m"],
    end_range_m: float = SWEEP["end_range_m"],
    step_m: float = SWEEP["step_m"],
    lateral_m: Sequence[float] = SWEEP["lateral_m"],
    tail_m: float = 5.0,
) -> Encounter:
    """The pose trace of a truck approaching `target` along the straight window of `road_xyz`.

    The window is the longest straight one of the polyline; the target stands `tail_m` before its end on the centre line;
    the truck platform starts so that the rotary lidar (4.5 m ahead of the platform) is `start_range_m` from the target
    centre and ends at `end_range_m`. Heights follow the DEM of `grid` (the platform origin is on the ground).
    """
    if target not in TARGETS:
        raise ValueError(f"unknown target {target!r}; expected one of {', '.join(sorted(TARGETS))}")
    road = np.asarray(road_xyz, dtype=np.float64)
    i, j = straight_window(road[:, :2])
    p0, p1 = road[i, :2], road[j, :2]
    length = float(np.hypot(*(p1 - p0)))
    need = start_range_m + LIDAR_MOUNT_M[0] + tail_m
    if length < need:
        raise ValueError(
            f"the straight window of the road is {length:.1f} m, shorter than the {need:.1f} m the sweep needs"
        )
    u = (p1 - p0) / length
    heading = math.degrees(math.atan2(u[1], u[0]))
    normal = np.array([-u[1], u[0]])
    s_target = length - tail_m
    centre_xy = p0 + u * s_target
    size = TARGETS[target]["size_m"]
    ground = sample_dem(grid, float(centre_xy[0]), float(centre_xy[1]))
    box = OrientedBox((float(centre_xy[0]), float(centre_xy[1]), ground + size[2] / 2.0), size, heading)
    n_steps = round((start_range_m - end_range_m) / step_m) + 1
    poses: list[dict[str, Any]] = []
    ranges: list[float] = []
    frame = 0
    for lateral in lateral_m:
        for k in range(n_steps):
            r = start_range_m - k * step_m
            s_platform = s_target - r - LIDAR_MOUNT_M[0]
            xy = p0 + u * s_platform + normal * lateral
            z = sample_dem(grid, float(xy[0]), float(xy[1]))
            poses.append(
                {"frame": frame, "t_s": frame * 0.09, "world_from_platform": _yaw_pose(xy[0], xy[1], z, heading)}
            )
            sensor = xy + u * LIDAR_MOUNT_M[0]
            ranges.append(float(np.hypot(*(centre_xy - sensor))))
            frame += 1
    return Encounter(
        target=target,
        retro=bool(TARGETS[target]["retro"]),
        box=box,
        poses=poses,
        ranges_m=ranges,
        heading_deg=heading,
        start_xy=(float(p0[0]), float(p0[1])),
        notes={"window_m": length, "road_indices": [int(i), int(j)]},
    )


@dataclass
class CameraScene:
    """Boxes (name to box) and the pose trace of a camera scenario."""

    boxes: dict[str, OrientedBox]
    poses: list[dict[str, Any]]
    notes: dict[str, Any] = field(default_factory=dict)


CRUSHER_TARGETS = (
    ("boulder", 30.0, 0.0, (1.0, 1.0, 1.0)),
    ("light-vehicle", 50.0, 4.0, TARGETS["light-vehicle"]["size_m"]),
    ("oncoming-truck", 80.0, -4.0, TARGETS["oncoming-truck"]["size_m"]),
)
SURVEY_ALTITUDE_M = 100.0
SURVEY_SPACING_M = (
    60.0,
    35.0,
)  # along x and y: a 87 m by 49 m footprint at 100 m with the recipe optics, so a 31 % and 29 % overlap


def _corners(box: OrientedBox) -> np.ndarray:
    half = np.asarray(box.size, dtype=np.float64) / 2.0
    c, s = math.cos(math.radians(box.yaw_deg)), math.sin(math.radians(box.yaw_deg))
    out = []
    for sx in (-1, 1):
        for sy in (-1, 1):
            for sz in (-1, 1):
                lx, ly = sx * half[0], sy * half[1]
                out.append(
                    [box.centre[0] + c * lx - s * ly, box.centre[1] + s * lx + c * ly, box.centre[2] + sz * half[2]]
                )
    return np.asarray(out)


def camera_world_pose(
    platform: Sequence[float], mount_position_m: Sequence[float], mount_rotation_deg: Sequence[float]
) -> np.ndarray:
    """World-from-camera (x right, y down, z forward) of a camera at `mount_*` on a platform pose (16 floats, row-major)."""
    ax, ay, az = (math.radians(v) for v in mount_rotation_deg)
    rx = np.array([[1, 0, 0], [0, math.cos(ax), -math.sin(ax)], [0, math.sin(ax), math.cos(ax)]])
    ry = np.array([[math.cos(ay), 0, math.sin(ay)], [0, 1, 0], [-math.sin(ay), 0, math.cos(ay)]])
    rz = np.array([[math.cos(az), -math.sin(az), 0], [math.sin(az), math.cos(az), 0], [0, 0, 1]])
    mount = np.eye(4)
    mount[:3, :3], mount[:3, 3] = rz @ ry @ rx, mount_position_m
    optical = np.eye(4)
    optical[:3, :3] = np.array(
        [[0.0, 0.0, 1.0], [-1.0, 0.0, 0.0], [0.0, -1.0, 0.0]]
    )  # columns: right, down, forward in the platform frame
    return np.asarray(platform, dtype=np.float64).reshape(4, 4) @ mount @ optical


def _view_margin_px(boxes: Mapping[str, OrientedBox], pose: np.ndarray, cam: Mapping[str, Any]) -> float:
    """Smallest distance (px) of any box corner to the image border (negative: a corner is outside or behind the camera)."""
    f = cam["focal_length_m"] / cam["pixel_pitch_m"]
    cx, cy = cam["principal_point_px"]
    margin = math.inf
    for box in boxes.values():
        cam_pts = (pose[:3, :3].T @ (_corners(box) - pose[:3, 3]).T).T
        if np.any(cam_pts[:, 2] <= 0.0):
            return -math.inf
        u, v = f * cam_pts[:, 0] / cam_pts[:, 2] + cx, f * cam_pts[:, 1] / cam_pts[:, 2] + cy
        margin = min(
            margin,
            float(u.min()),
            float(v.min()),
            float(cam["width_px"] - 1 - u.max()),
            float(cam["height_px"] - 1 - v.max()),
        )
    return margin


def build_crusher(
    crusher_xy: Sequence[float], heading_xy: Sequence[float] | None, grid: Mapping[str, Any]
) -> CameraScene:
    """The fixed crusher camera at `crusher_xy` with a boulder, a light vehicle and a truck ahead.

    `heading_xy` is the view direction; `None` searches the headings in 5 degree steps for the one that keeps every box
    corner inside the image with the widest margin (the terrain around the crusher is not flat), and refuses when none does.
    """
    cam = sensor_recipe("S3", poses="traces/s3.parquet")["sensors"][0]
    headings = (
        [math.radians(a) for a in range(0, 360, 5)]
        if heading_xy is None
        else [math.atan2(float(heading_xy[1]), float(heading_xy[0]))]
    )
    x, y = float(crusher_xy[0]), float(crusher_xy[1])
    best: tuple[float, CameraScene] | None = None
    for angle in headings:
        h = np.array([math.cos(angle), math.sin(angle)])
        yaw = math.degrees(angle)
        boxes: dict[str, OrientedBox] = {}
        for name, dist, lateral, size in CRUSHER_TARGETS:
            xy = np.array([x, y]) + h * dist + np.array([-h[1], h[0]]) * lateral
            z = sample_dem(grid, float(xy[0]), float(xy[1]))
            boxes[name] = OrientedBox((float(xy[0]), float(xy[1]), z + size[2] / 2.0), tuple(size), yaw)
        pose = {"frame": 0, "t_s": 0.0, "world_from_platform": _yaw_pose(x, y, sample_dem(grid, x, y), yaw)}
        margin = _view_margin_px(
            boxes,
            camera_world_pose(pose["world_from_platform"], cam["mount_position_m"], cam["mount_rotation_deg"]),
            cam,
        )
        scene = CameraScene(
            boxes,
            [pose],
            {"distances_m": {n: d for n, d, _, _ in CRUSHER_TARGETS}, "heading_deg": yaw, "view_margin_px": margin},
        )
        if best is None or margin > best[0]:
            best = (margin, scene)
    assert best is not None
    if heading_xy is None and best[0] < 0.0:
        raise ValueError("no heading keeps the three crusher targets inside the camera image")
    return best[1]


def survey_poses(centre_xy: Sequence[float], grid: Mapping[str, Any]) -> list[dict[str, Any]]:
    """A 3 x 3 nadir grid at `SURVEY_ALTITUDE_M` above the ground; the platform sits 0.2 m above the camera (recipe mount)."""
    poses: list[dict[str, Any]] = []
    for iy in (-1, 0, 1):
        for ix in (-1, 0, 1):
            x, y = float(centre_xy[0]) + ix * SURVEY_SPACING_M[0], float(centre_xy[1]) + iy * SURVEY_SPACING_M[1]
            z = sample_dem(grid, x, y) + SURVEY_ALTITUDE_M + 0.2
            poses.append(
                {"frame": len(poses), "t_s": float(len(poses)), "world_from_platform": _yaw_pose(x, y, z, 0.0)}
            )
    return poses


# ------------------------------------------------------------------------------------------------------- USD layer
def _matrix(box: OrientedBox) -> str:
    c, s = math.cos(math.radians(box.yaw_deg)), math.sin(math.radians(box.yaw_deg))
    rows = [(c, s, 0.0, 0.0), (-s, c, 0.0, 0.0), (0.0, 0.0, 1.0, 0.0), (*box.centre, 1.0)]
    return "( " + ", ".join("(" + ", ".join(repr(float(v)) for v in row) + ")" for row in rows) + " )"


def sun_matrix_text(azimuth_deg: float, elevation_deg: float) -> str:
    """USD matrix of a distant light shining away from a sun at the compass bearing and elevation (as the render lane)."""
    a, e = math.radians(azimuth_deg), math.radians(elevation_deg)
    toward = np.array([math.cos(e) * math.sin(a), math.cos(e) * math.cos(a), math.sin(e)])
    x = np.cross(np.array([0.0, 0.0, 1.0]), toward)
    x = x / np.linalg.norm(x)
    y = np.cross(toward, x)
    rows = [(*x, 0.0), (*y, 0.0), (*toward, 0.0), (0.0, 0.0, 0.0, 1.0)]
    return "( " + ", ".join("(" + ", ".join(repr(float(v)) for v in row) + ")" for row in rows) + " )"


def scene_layer_boxes(scene_root: str, boxes: Mapping[str, OrientedBox]) -> str:
    """A USDA layer over the scene: one scaled Cube per box, the design and fleet layers hidden, the recipe sun and sky."""
    lines = [
        "#usda 1.0",
        "(",
        f"    subLayers = [@{scene_root}@]",
        '    upAxis = "Z"',
        "    metersPerUnit = 1",
        ")",
        "",
        'over "World"',
        "{",
        '    over "Design"',
        "    {",
        '        token visibility = "invisible"',
        "    }",
        '    over "Fleet"',
        "    {",
        '        token visibility = "invisible"',
        "    }",
        '    over "Lights"',
        "    {",
        '        over "Sun" (',
        "            active = false",
        "        )",
        "        {",
        "        }",
        "    }",
        "}",
        "",
        'def Scope "B1"',
        "{",
    ]
    for name, box in boxes.items():
        scale = ", ".join(repr(float(v)) for v in box.size)
        lines += [
            f'    def Cube "{name}"',
            "    {",
            "        double size = 1",
            f"        double3 xformOp:scale = ({scale})",
            f"        matrix4d xformOp:transform = {_matrix(OrientedBox(box.centre, (1.0, 1.0, 1.0), box.yaw_deg))}",
            '        uniform token[] xformOpOrder = ["xformOp:transform", "xformOp:scale"]',
            "        color3f[] primvars:displayColor = [(0.55, 0.55, 0.5)]",
            "    }",
        ]
    lines += [
        '    def DistantLight "B1Sun"',
        "    {",
        f"        float inputs:intensity = {SUN['intensity']!r}",
        f"        float inputs:angle = {SUN['angle_deg']!r}",
        f"        matrix4d xformOp:transform = {sun_matrix_text(SUN['azimuth_deg'], SUN['elevation_deg'])}",
        '        uniform token[] xformOpOrder = ["xformOp:transform"]',
        "    }",
        '    def DomeLight "B1Sky"',
        "    {",
        f"        float inputs:intensity = {SUN['sky_intensity']!r}",
        "        color3f inputs:color = (0.55, 0.7, 0.95)",
        "    }",
        "}",
        "",
    ]
    return "\n".join(lines)


def scene_layer(scene_root: str, encounter: Encounter) -> str:
    return scene_layer_boxes(scene_root, {"B1Target": encounter.box})


# ----------------------------------------------------------------------------------------------------------- writers
def write_poses(path: str | Path, encounter_or_poses: Any) -> Path:
    """The lane's pose trace: Parquet with `frame`, `t_s` and `world_from_platform` (16 floats, row-major)."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    poses = encounter_or_poses.poses if isinstance(encounter_or_poses, Encounter) else encounter_or_poses
    table = pa.table(
        {
            "frame": pa.array([int(p["frame"]) for p in poses], type=pa.int64()),
            "t_s": pa.array([float(p["t_s"]) for p in poses], type=pa.float64()),
            "world_from_platform": pa.array(
                [[float(v) for v in p["world_from_platform"]] for p in poses], type=pa.list_(pa.float64())
            ),
        }
    )
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(table, out)
    return out


def write_ground_truth(path: str | Path, encounter: Encounter, *, scene: str) -> Path:
    gt = {
        "schema": "b1-sensors-ground-truth/1",
        "scene": scene,
        "target": encounter.target,
        "material_class": "retro" if encounter.retro else "diffuse",
        "box": encounter.box.to_dict(),
        "heading_deg": encounter.heading_deg,
        "lidar_mount_m": list(LIDAR_MOUNT_M),
        "ranges_m": encounter.ranges_m,
        "sweep": {k: list(v) if isinstance(v, tuple) else v for k, v in SWEEP.items()},
        "notes": encounter.notes,
        "sources": dict(SOURCES),
    }
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(gt, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return out


# --------------------------------------------------------------------------------------------------------- recipes
_LIDARS = [
    {
        "kind": "lidar",
        "id": "rotary-64",
        "scan_type": "rotary",
        "channels": 64,
        "elevation_fan_deg": [-22.5, 22.5],
        "azimuth_fan_deg": [-180, 180],
        "horizontal_resolution_deg": 0.2,
        "min_range_m": 0.5,
        "max_range_m": 200,
        "range_accuracy_m": 0.02,
        "max_returns": 2,
        "frame_rate_hz": 10,
        "mount_position_m": list(LIDAR_MOUNT_M),
        "mount_rotation_deg": [0, 0, 0],
    },
    {
        "kind": "lidar",
        "id": "solid-state-120",
        "scan_type": "solid-state",
        "channels": 128,
        "elevation_fan_deg": [-15, 15],
        "azimuth_fan_deg": [-60, 60],
        "horizontal_resolution_deg": 0.25,
        "min_range_m": 0.3,
        "max_range_m": 150,
        "range_accuracy_m": 0.03,
        "max_returns": 1,
        "frame_rate_hz": 10,
        "mount_position_m": [5.2, 0, 2.1],
        "mount_rotation_deg": [0, 5, 0],
    },
]
_RADAR = {
    "kind": "radar",
    "id": "proximity-77",
    "wavelength_m": 0.0039,
    "motion_bvh": True,
    "range_resolution_m": 0.15,
    "velocity_resolution_m_per_s": 0.1,
    "azimuth_resolution_deg": 1.0,
    "elevation_resolution_deg": 2.0,
    "max_range_m": 100,
    "frame_rate_hz": 20,
    "mount_position_m": [5.5, 0, 1.2],
    "mount_rotation_deg": [0, 0, 0],
}
_S3 = {
    "kind": "camera",
    "id": "crusher-cam",
    "width_px": 1280,
    "height_px": 720,
    "focal_length_m": 0.006,
    "pixel_pitch_m": 3e-06,
    "principal_point_px": [640, 360],
    "render_mode": "realtime-pathtracing",
    "outputs": ["HdrColor", "LdrColor", "DistanceToCameraSD"],
    "mount_position_m": [0, 0, 8],
    "mount_rotation_deg": [0, 10, 0],
}
_S2 = {
    "kind": "camera",
    "id": "survey-cam",
    "width_px": 1920,
    "height_px": 1080,
    "focal_length_m": 0.0088,
    "pixel_pitch_m": 4e-06,
    "principal_point_px": [960, 540],
    "render_mode": "pathtracing",
    "outputs": ["HdrColor", "DistanceToCameraSD"],
    "mount_position_m": [0, 0, -0.2],
    "mount_rotation_deg": [0, 90, 0],
}


def sensor_recipe(scenario: str, *, poses: str) -> dict[str, Any]:
    """The DC-013-01 recipe block of a B1 scenario (S1, S4a, S3, S2) reading the pose trace `poses`."""
    base: dict[str, Any] = {"scenario": scenario, "backend": "ovrtx", "poses": poses}
    if scenario == "S1":
        base["sensors"] = copy.deepcopy(_LIDARS)
        base["dust"] = {
            "transmittance_grid": [1.0, 0.9, 0.74, 0.5, 0.3, 0.1, 0.06, 0.02],
            "beta_spacing_m": 0.25,
            "dust_return_intensity": 0.05,
        }
        base["metrics"] = {"k_min": 3, "range_bin_m": 5, "speeds_km_h": [30, 40, 50], "targets": sorted(TARGETS)}
    elif scenario == "S4a":
        base["sensors"] = [copy.deepcopy(_RADAR)]
    elif scenario == "S3":
        base["sensors"] = [copy.deepcopy(_S3)]
        base["haze"] = {"airlight_rgb": [0.58, 0.46, 0.31], "min_box_area_px": 16}
    elif scenario == "S2":
        base["sensors"] = [copy.deepcopy(_S2)]
        base["exposure"] = {
            "exposure_time_s": 0.002,
            "f_number": 5.6,
            "kappa_e_m2_sr_per_w_s": 2000000,
            "gain_dn_per_e": 0.25,
            "read_noise_e": 3.0,
            "dn_max": 4095,
            "vignetting": True,
        }
    else:
        raise ValueError(f"unknown scenario {scenario!r}")
    return base


RECIPE_FILES = {
    "S1": "b1-s1-lidar.json",
    "S4a": "b1-s4a-radar.json",
    "S3": "b1-s3-crusher-camera.json",
    "S2": "b1-s2-survey-camera.json",
}


def write_recipes(folder: str | Path) -> list[Path]:
    """The committed B1 sensor recipes (`studio/recipes/sensors/`); the pose trace is named by the job that runs them."""
    out = []
    for scenario, name in RECIPE_FILES.items():
        path = Path(folder) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(sensor_recipe(scenario, poses=f"traces/b1-{scenario.lower()}.parquet"), indent=2) + chr(10)
        path.write_text(text, encoding="utf-8", newline=chr(10))
        out.append(path)
    return out
