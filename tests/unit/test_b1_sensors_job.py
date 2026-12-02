# ruff: noqa: E501, PT018
"""The B1 sensor render job on a synthetic scene and the fake backend: steps, resume, the envelope guard, the probe, Doppler.

Oracles: hand-built scene files (a straight road, a flat grid), the lane's refusal contract (exit code 2 without an
envelope), the envelope document built with the probe's own writer from known valid-point counts, and a Doppler
check on detections written with a known velocity (-11.11 m/s passes within max(velocity resolution, 0.25 m/s); -5 fails).
No GPU is used: the renderer is the lane's fake backend.

Requirements: FR-013-05, FR-013-06, FR-013-07, FR-013-23, FR-013-32 (no timing in what the job writes), FR-013-43.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "studio" / "rtx" / "src"))
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests" / "_sensor_kit"))
import sensor_kit as kit  # noqa: E402
from pitstudio_rtx import sensors_job as job  # noqa: E402
from pitstudio_rtx.backends import fake  # noqa: E402


def _data_root(tmp_path: Path) -> Path:
    import zarr

    base = tmp_path / "data" / "processed" / "scene" / job.SCENE
    (base / "st45_validate" / "scene").mkdir(parents=True)
    (base / "st45_validate" / "scene" / "root.usda").write_text('#usda 1.0\n(\n    upAxis = "Z"\n)\n', encoding="utf-8")
    (base / "st20_pit_design" / "design").mkdir(parents=True)
    road = [[-250.0 + 4.0 * i, 0.0, -10.0] for i in range(81)]
    feats = [
        {
            "type": "Feature",
            "id": "n0",
            "properties": {"kind": "node", "role": "exit"},
            "geometry": {"type": "Point", "coordinates": [0.0, -200.0, 0.0]},
        },
        {
            "type": "Feature",
            "properties": {"kind": "edge", "from": "n28", "to": "n64", "class": "bench-road"},
            "geometry": {"type": "LineString", "coordinates": road},
        },
        {
            "type": "Feature",
            "properties": {"kind": "edge", "from": "n0", "to": "n1", "class": "ramp"},
            "geometry": {"type": "LineString", "coordinates": [[0.0, -200.0 + 2.0 * i, 0.0] for i in range(40)]},
        },
    ]
    (base / "st20_pit_design" / "design" / "road-network.geojson").write_text(
        json.dumps({"features": feats}), encoding="utf-8"
    )
    grid = base / "st40_compose" / "scene" / "terrain" / "grid.zarr"
    grid.parent.mkdir(parents=True)
    group = zarr.open_group(str(grid), mode="w", zarr_format=3)
    group.attrs.update({"x_min_m": -300.0, "y_max_m": 300.0, "cell_size_m": 1.0})
    group.create_array("elevation", data=np.full((600, 600), 3.0, dtype=np.float32))
    return tmp_path / "data"


def _envelope(tmp_path: Path) -> Path:
    plan_recipe = job.sc.sensor_recipe("S1", poses="traces/x.parquet")
    configs = [
        {k: s[k] for k in ("scan_type", "elevation_fan_deg", "azimuth_fan_deg", "mount_rotation_deg")}
        for s in plan_recipe["sensors"]
    ]
    doc = {
        "schema_version": "1.0",
        "generated": "2026-12-01T00:00:00Z",
        "versions": dict(kit.OVRTX_VERSIONS),
        "probe_scene": {"cube_edge_m": 2, "cube_range_m": 20},
        "configurations": [{**c, "status": "pass", "valid_points": 1000} for c in configs],
    }
    path = tmp_path / "lidar-envelope.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


def test_the_steps_are_the_probe_the_doppler_sweep_four_targets_for_both_sensors_and_the_cameras() -> None:
    names = job.steps()
    assert names[:2] == ["probe", "doppler"]
    assert [n for n in names if n.startswith("s1-")] == [f"s1-{t}" for t in job.TARGET_STEPS]
    assert [n for n in names if n.startswith("s4a-")] == [f"s4a-{t}" for t in job.TARGET_STEPS]
    assert names[-2:] == ["s3", "s2"]
    assert "doppler" not in job.steps(pilot=True)


def test_an_incomplete_scene_is_named(tmp_path: Path) -> None:
    with pytest.raises(job.JobError, match="incomplete"):
        job.Plan(tmp_path)


def test_every_step_builds_a_valid_recipe_poses_and_a_scene_layer(tmp_path: Path) -> None:
    from pitstudio_rtx import lane

    plan = job.Plan(_data_root(tmp_path))
    for step in job.steps():
        if step == "probe":
            continue
        recipe, inputs, gt = plan.step_inputs(step, tmp_path / "work" / step)
        lane.validate_recipe("st53_sensors", recipe, list(inputs))
        assert inputs["scene/scenario.usda"].read_text(encoding="utf-8").startswith("#usda 1.0")
        assert gt["scene"] == job.SCENE
    pilot = job.Plan(_data_root(tmp_path / "p"), pilot=True)
    _, inputs, _ = pilot.step_inputs("s1-boulder", tmp_path / "pw")
    assert (
        len(lane._read_poses(inputs["traces/s1-boulder.parquet"])) == 29
    )  # 150 m to 10 m in 5 m steps, no lateral repeats


def test_a_lidar_step_without_an_envelope_is_refused_and_leaves_nothing(tmp_path: Path) -> None:
    plan = job.Plan(_data_root(tmp_path))
    out = tmp_path / "out"
    be = fake.FakeBackend(versions=kit.OVRTX_VERSIONS)
    outcome = job.run_step("s1-boulder", plan, out, backend=be, envelope=None, work=tmp_path / "w")
    assert outcome.exit_code == 2 and not (out / "s1-boulder").exists() and be.step_calls == 0


def test_a_step_runs_writes_shards_and_the_ground_truth_and_is_skipped_on_the_next_call(tmp_path: Path) -> None:
    plan = job.Plan(_data_root(tmp_path), pilot=True)
    out, env = tmp_path / "out", _envelope(tmp_path)
    be = fake.FakeBackend(versions=kit.OVRTX_VERSIONS, warmup_frames=2)
    first = job.run_step("s1-light-vehicle", plan, out, backend=be, envelope=env, work=tmp_path / "w")
    assert first.status == "succeeded", first.message
    folder = out / "s1-light-vehicle"
    assert (
        (folder / "shard-index.json").exists()
        and (folder / "ground-truth.json").exists()
        and (folder / "scenario.usda").exists()
    )
    index = json.loads((folder / "shard-index.json").read_text(encoding="utf-8"))
    assert (
        index["scenario"] == "S1" and index["backend"] == "fake" and len(index["frames"]) == 2 * 29
    )  # two lidars, 29 poses
    calls = be.step_calls
    again = job.run_step("s1-light-vehicle", plan, out, backend=be, envelope=env, work=tmp_path / "w")
    assert again.status == "succeeded" and be.step_calls == calls  # resumed: nothing rendered
    text = "".join(p.read_text(encoding="utf-8") for p in folder.rglob("*.json"))
    for word in ("wall_s", "gpu_hours", "throughput", "frame_time", "fps"):
        assert word not in text  # FR-013-32: counts only


def test_the_guard_is_ticked_before_every_renderer_step(tmp_path: Path) -> None:
    plan = job.Plan(_data_root(tmp_path), pilot=True)
    ticks = []
    be = fake.FakeBackend(versions=kit.OVRTX_VERSIONS, warmup_frames=3)
    job.run_step(
        "s4a-boulder",
        plan,
        tmp_path / "o",
        backend=be,
        envelope=None,
        work=tmp_path / "w",
        tick=lambda: ticks.append(1),
    )
    assert len(ticks) == be.step_calls == 3 + 29  # the 3 warm-up frames and the 29 poses


def test_the_probe_writes_an_envelope_of_counts_only_and_marks_an_empty_cloud_as_fail(tmp_path: Path) -> None:
    def script(sensor: dict, index: int) -> dict:
        return fake.clean_lidar(n=50, n_valid=0 if sensor["scan_type"] == "solid-state" else 40, seed=index)

    be = fake.FakeBackend(script, versions=kit.OVRTX_VERSIONS, warmup_frames=1)
    doc = job.probe(be, tmp_path / "probe", ROOT / "studio" / "rtx" / "uv.lock")
    status = {c["scan_type"]: (c["status"], c["valid_points"]) for c in doc["configurations"]}
    assert status == {"rotary": ("pass", 40), "solid-state": ("fail", 0)}
    written = json.loads((tmp_path / "probe" / "lidar-envelope.json").read_text(encoding="utf-8"))
    assert kit.schema_errors("lidar-envelope.schema.json", written) == []
    assert written["versions"] == kit.OVRTX_VERSIONS
    assert be.step_calls == 2 * (1 + 1)  # one warm-up frame and one recorded frame per configuration


def _detections(folder: Path, box_centre: tuple[float, float, float], velocities: list[float]) -> None:
    import pyarrow as pa
    import pyarrow.parquet as pq

    n = len(velocities)
    table = pa.table(
        {
            "frame": pa.array([0] * n, pa.uint32()),
            "x_m": pa.array([box_centre[0]] * n, pa.float32()),
            "y_m": pa.array([box_centre[1]] * n, pa.float32()),
            "z_m": pa.array([box_centre[2]] * n, pa.float32()),
            "radial_velocity_m_per_s": pa.array(velocities, pa.float32()),
        }
    )
    (folder / "sensors" / "s4a" / "proximity-77").mkdir(parents=True)
    pq.write_table(table, folder / "sensors" / "s4a" / "proximity-77" / "detections-00000.parquet")
    gt = {"box": {"centre_m": list(box_centre), "size_m": [5.0, 2.0, 2.0], "yaw_deg": 0.0}}
    (folder / "ground-truth.json").write_text(json.dumps(gt), encoding="utf-8")
    (folder / "recipe.json").write_text(
        json.dumps(job.sc.sensor_recipe("S4a", poses="traces/d.parquet")), encoding="utf-8"
    )


def test_the_doppler_check_passes_on_the_expected_velocity_and_fails_otherwise(tmp_path: Path) -> None:
    ok = tmp_path / "ok"
    ok.mkdir()
    _detections(ok, (50.0, 0.0, 1.0), [-11.1, -11.2, -11.0])
    assert job.doppler_check(ok)["status"] == "pass"
    bad = tmp_path / "bad"
    bad.mkdir()
    _detections(bad, (50.0, 0.0, 1.0), [-5.0, -5.2, -4.9])
    result = job.doppler_check(bad)
    assert result["status"] == "fail" and result["median_m_per_s"] == pytest.approx(-5.0, abs=1e-6)
    none = tmp_path / "none"
    none.mkdir()
    _detections(none, (50.0, 0.0, 1.0), [])
    assert job.doppler_check(none)["status"] == "fail"


def test_main_refuses_a_missing_environment_an_unknown_step_and_a_machine_without_cuda(tmp_path: Path) -> None:
    assert job.main(["--out", str(tmp_path)], env={}) == 2
    assert (
        job.main(
            ["--out", str(tmp_path), "--step", "nope"],
            env={"PITSTUDIO_DATA": str(tmp_path), "PITSTUDIO_GPU_LOCK": str(tmp_path / "l")},
        )
        == 2
    )
    assert (
        job.main(["--out", str(tmp_path), "--step", "probe"], env={"PITSTUDIO_DATA": str(tmp_path)}) == 2
    )  # no lock for a real run
    data = _data_root(tmp_path)
    rc = job.main(
        ["--out", str(tmp_path / "o"), "--dry-run", "--step", "s3"],
        env={"PITSTUDIO_DATA": str(data), "CUDA_VISIBLE_DEVICES": "-1"},
    )
    assert rc == 1  # no CUDA device: a broken environment, never a reason to run elsewhere


def test_what_the_job_writes_is_what_the_post_stage_reads(tmp_path: Path) -> None:
    """The contract between the lane output of a step and `pitstudio.sensors.b1_post` (fake backend, so the clouds are noise)."""
    from pitstudio.sensors import b1_post

    plan = job.Plan(_data_root(tmp_path), pilot=True)
    out, env = tmp_path / "out", _envelope(tmp_path)
    be = fake.FakeBackend(versions=kit.OVRTX_VERSIONS)
    for step in ("s1-boulder", "s4a-boulder"):
        assert job.run_step(step, plan, out, backend=be, envelope=env, work=tmp_path / "w").status == "succeeded"
    s1 = b1_post.Run(out / "s1-boulder")
    assert s1.has_sensor("rotary-64") and s1.has_sensor("solid-state-120")
    assert (out / "s1-boulder" / "poses.parquet").is_file()
    levels = b1_post.grid_levels()
    a = b1_post.analyse_target(s1, b1_post.Run(out / "s4a-boulder"), levels)
    assert set(a["sensors"]) == {"rotary-64", "solid-state-120", "proximity-77"}
    assert a["sensors"]["rotary-64"]["pd"]["T1"]["n"] > 0


def test_the_rerun_check_passes_on_an_identical_render_and_fails_on_a_different_one(tmp_path: Path) -> None:
    plan = job.Plan(_data_root(tmp_path), pilot=True)
    out, env = tmp_path / "out", _envelope(tmp_path)
    assert (
        job.run_step(
            "s1-boulder",
            plan,
            out,
            backend=fake.FakeBackend(versions=kit.OVRTX_VERSIONS),
            envelope=env,
            work=tmp_path / "w",
        ).status
        == "succeeded"
    )
    same = job.rerun_step(
        "s1-boulder",
        plan,
        out,
        backend=fake.FakeBackend(versions=kit.OVRTX_VERSIONS),
        envelope=env,
        work=tmp_path / "w2",
    )
    assert same["rerun_check"] == "pass"
    assert {r["sensor"] for r in same["sensors"]} == {"rotary-64", "solid-state-120"}
    assert json.loads((out / "rerun" / "rerun-check.json").read_text(encoding="utf-8"))["rerun_check"] == "pass"

    def shifted(sensor: dict, index: int) -> dict:
        frame = fake.clean_lidar(seed=index)
        frame["x"] = frame["x"] + np.float32(5.0)  # a cloud moved by 5 m is far beyond 3 range accuracies
        return frame

    other = tmp_path / "out2"
    job.run_step(
        "s1-boulder",
        plan,
        other,
        backend=fake.FakeBackend(versions=kit.OVRTX_VERSIONS),
        envelope=env,
        work=tmp_path / "w3",
    )
    bad = job.rerun_step(
        "s1-boulder",
        plan,
        other,
        backend=fake.FakeBackend(shifted, versions=kit.OVRTX_VERSIONS),
        envelope=env,
        work=tmp_path / "w4",
    )
    assert bad["rerun_check"] == "fail"
    assert all(r["failing"]["measure"] == "chamfer" for r in bad["sensors"])
