# ruff: noqa: E501
"""Synthetic B1 sensor runs in the folder layout of the sensor lane: known geometry, known returns, no renderer.

A test helper (no test functions). The geometry is the scenario's own (`pitstudio.sensors.b1_scenario`) on a flat ground;
the returns are hand-placed: a grid of points on the front face of the target box and ground points that keep out of the
box footprint, so the expected keep fractions of the dust rule can be computed by hand.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from pitstudio.sensors import b1_scenario as sc

GRID = {"elevation": np.zeros((400, 600)), "x_min_m": -20.0, "y_max_m": 200.0, "cell_size_m": 1.0}
ROAD = np.column_stack([np.arange(0.0, 400.0, 4.0), np.zeros(100), np.zeros(100)])
COLUMNS = ("frame", "beam", "echo", "x_m", "y_m", "z_m", "range_m", "intensity", "flags", "material_class", "object_id")


def encounter(target: str = "light-vehicle", step_m: float = 5.0) -> sc.Encounter:
    return sc.build_encounter(ROAD, GRID, target=target, step_m=step_m, lateral_m=(0.0,))


def _face(box: sc.OrientedBox, n_y: int = 30, n_z: int = 20) -> np.ndarray:
    length, width, height = box.size
    y = np.linspace(-width / 2 + 0.01, width / 2 - 0.01, n_y)
    z = np.linspace(-height / 2 + 0.1, height / 2 - 0.05, n_z)
    yy, zz = np.meshgrid(y, z)
    local = np.column_stack([np.full(yy.size, -length / 2.0), yy.ravel(), zz.ravel()])
    c, s = np.cos(np.radians(box.yaw_deg)), np.sin(np.radians(box.yaw_deg))
    world = np.column_stack([c * local[:, 0] - s * local[:, 1], s * local[:, 0] + c * local[:, 1], local[:, 2]])
    return world + np.asarray(box.centre)


def write_s1(
    folder: Path,
    enc: sc.Encounter,
    *,
    sensor_id: str = "rotary-64",
    seed: int = 0,
    ground: int = 1500,
    face: tuple[int, int] = (30, 20),
) -> Path:
    import pyarrow as pa
    import pyarrow.parquet as pq

    folder.mkdir(parents=True, exist_ok=True)
    recipe = sc.sensor_recipe("S1", poses="traces/b1.parquet")
    sensor = next(s for s in recipe["sensors"] if s["id"] == sensor_id)
    rng = np.random.default_rng(seed)
    rows: dict[str, list] = {k: [] for k in COLUMNS}
    frames = []
    face_pts = _face(enc.box, *face)
    cx, cy = enc.box.centre[:2]
    for pose in enc.poses:
        m = np.asarray(pose["world_from_platform"]).reshape(4, 4)
        origin = m[:3, :3] @ np.asarray(sensor["mount_position_m"]) + m[:3, 3]
        gx = rng.uniform(origin[0] + 6.0, origin[0] + 190.0, ground * 3)
        gy = rng.uniform(-30.0, 30.0, ground * 3)
        keep = ~((np.abs(gx - cx) < 4.0) & (np.abs(gy - cy) < 3.0))
        ground_pts = np.column_stack([gx[keep][:ground], gy[keep][:ground], np.zeros(min(ground, int(keep.sum())))])
        pts = np.vstack([face_pts, ground_pts])
        n = len(pts)
        rng_m = np.linalg.norm(pts - origin, axis=1)
        for key, val in (
            ("frame", np.full(n, pose["frame"])),
            ("beam", np.arange(n)),
            ("echo", np.zeros(n)),
            ("x_m", pts[:, 0]),
            ("y_m", pts[:, 1]),
            ("z_m", pts[:, 2]),
            ("range_m", rng_m),
            ("intensity", np.full(n, 0.5)),
            ("flags", np.full(n, 0x40)),
            ("material_class", np.full(n, "diffuse")),
            ("object_id", np.zeros(n)),
        ):
            rows[key].append(val)
        frames.append(
            {"sensor": sensor_id, "frame": pose["frame"], "beams_emitted": 115200, "valid_points": n, "file": "x"}
        )
    types = {
        "frame": pa.uint32(),
        "beam": pa.uint32(),
        "echo": pa.uint8(),
        "flags": pa.uint8(),
        "object_id": pa.uint32(),
        "material_class": pa.string(),
    }
    table = pa.table({k: pa.array(np.concatenate(v), type=types.get(k, pa.float32())) for k, v in rows.items()})
    target = folder / "sensors" / "s1" / sensor_id
    target.mkdir(parents=True, exist_ok=True)
    pq.write_table(table, target / "returns-00000.parquet")
    _common(folder, enc, recipe)
    old = (
        json.loads((folder / "shard-index.json").read_text(encoding="utf-8"))
        if (folder / "shard-index.json").exists()
        else {"frames": []}
    )
    (folder / "shard-index.json").write_text(
        json.dumps(
            {
                "run_id": "20261201T000000Z-b1-sensors-synthetic",
                "scenario": "S1",
                "backend": "ovrtx",
                "frames": old["frames"] + frames,
                "files": [],
            }
        ),
        encoding="utf-8",
    )
    return folder


def write_s4a(folder: Path, enc: sc.Encounter, *, max_range_m: float = 100.0) -> Path:
    import pyarrow as pa
    import pyarrow.parquet as pq

    folder.mkdir(parents=True, exist_ok=True)
    recipe = sc.sensor_recipe("S4a", poses="traces/b1.parquet")
    sensor = recipe["sensors"][0]
    face_pts = _face(enc.box, 3, 2)
    rows: dict[str, list] = {
        k: [] for k in ("frame", "x_m", "y_m", "z_m", "rcs_dbsm", "radial_velocity_m_per_s", "object_id")
    }
    for pose in enc.poses:
        m = np.asarray(pose["world_from_platform"]).reshape(4, 4)
        origin = m[:3, :3] @ np.asarray(sensor["mount_position_m"]) + m[:3, 3]
        if float(np.hypot(*(np.asarray(enc.box.centre[:2]) - origin[:2]))) > max_range_m:
            continue
        n = len(face_pts)
        for key, val in (
            ("frame", np.full(n, pose["frame"])),
            ("x_m", face_pts[:, 0]),
            ("y_m", face_pts[:, 1]),
            ("z_m", face_pts[:, 2]),
            ("rcs_dbsm", np.full(n, 5.0)),
            ("radial_velocity_m_per_s", np.full(n, -11.1)),
            ("object_id", np.zeros(n)),
        ):
            rows[key].append(val)
    types = {"frame": pa.uint32(), "object_id": pa.uint32()}
    table = pa.table({k: pa.array(np.concatenate(v), type=types.get(k, pa.float32())) for k, v in rows.items()})
    target = folder / "sensors" / "s4a" / sensor["id"]
    target.mkdir(parents=True, exist_ok=True)
    pq.write_table(table, target / "detections-00000.parquet")
    _common(folder, enc, recipe)
    (folder / "shard-index.json").write_text(
        json.dumps(
            {
                "run_id": "20261201T000000Z-b1-sensors-synthetic",
                "scenario": "S4a",
                "backend": "ovrtx",
                "frames": [],
                "files": [],
            }
        ),
        encoding="utf-8",
    )
    return folder


def _common(folder: Path, enc: sc.Encounter, recipe: dict) -> None:
    sc.write_ground_truth(folder / "ground-truth.json", enc, scene="a1-bingham-v3")
    sc.write_poses(folder / "poses.parquet", enc)
    (folder / "recipe.json").write_text(json.dumps(recipe), encoding="utf-8")
