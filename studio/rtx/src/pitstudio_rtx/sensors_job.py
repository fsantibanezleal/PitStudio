# SPDX-License-Identifier: Apache-2.0
"""The B1 sensor render job: `python -m pitstudio_rtx.sensors_job --step <step> --out <folder> [--dry-run]` (spec 013).

One step is one lane run (`st53_sensors`) on the pit scene of the data root, or the lidar probe:

- `probe`: renders every lidar configuration of the B1 S1 recipe once on a probe scene (a ground plane and a 2 m cube at
  20 m), writes `lidar-envelope.json` (DC-013-02, counts only) and stops when a configuration fails (FR-013-05, FR-013-06);
- `s1-<target>`: the two S1 lidars approaching one target (150 m to 10 m); `s4a-<target>`: the S4a radar over the same poses;
- `doppler`: the S4a validation sweep (80 m to 20 m at 11.11 m/s, FR-013-23) and its measured median radial velocity;
- `s3`: the fixed crusher camera; `s2`: the drone survey grid.

A step whose `shard-index.json` exists is skipped, so a job killed in a step resumes at the next unfinished one. The renderer
is stepped under the GPU lock `gpu0.compute` with the shared guard ticked before every frame. No timing, throughput or
memory figure is written (FR-013-32). Exit codes: 0 done, 1 error, 2 bad environment or arguments, 3 the guard stopped
the job (rerun the same job to resume).
"""
# ruff: noqa: E501

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

from pitstudio import sensors  # noqa: F401  (the repository src folder must be on PYTHONPATH)
from pitstudio.sensors import b1_scenario as sc
from pitstudio_rtx import lane
from pitstudio_rtx.backend import SensorBackend, create_backend
from pitstudio_rtx.render.gpu import GpuError, assert_cuda_visible, gpu_session, load_guard_module

SCENE = "a1-bingham-v3"
EDGE = (
    "n28",
    "n64",
)  # the bench-road edge whose straight window is the encounter road (a 300 m window, DEM -338 to -336 m)
TARGET_STEPS = tuple(sc.TARGETS)
PROBE_SCENE = """#usda 1.0
(
    upAxis = "Z"
    metersPerUnit = 1
)

def Xform "World"
{
    def Mesh "Ground"
    {
        int[] faceVertexCounts = [4]
        int[] faceVertexIndices = [0, 1, 2, 3]
        point3f[] points = [(-300, -300, 0), (300, -300, 0), (300, 300, 0), (-300, 300, 0)]
    }
    def Cube "ProbeCube"
    {
        double size = 1
        double3 xformOp:scale = (2, 2, 2)
        double3 xformOp:translate = (24.5, 0, 1)
        uniform token[] xformOpOrder = ["xformOp:translate", "xformOp:scale"]
    }
}
"""


class JobError(RuntimeError):
    """A prerequisite is missing or a step failed; the message says which."""


def steps(pilot: bool = False) -> list[str]:
    names = ["probe", "doppler"] if not pilot else ["probe"]
    names += [f"s1-{t}" for t in TARGET_STEPS] + [f"s4a-{t}" for t in TARGET_STEPS] + ["s3", "s2"]
    return names


def _scene_paths(data_root: str | Path) -> dict[str, Path]:
    base = Path(data_root) / "processed" / "scene" / SCENE
    paths = {
        "root": base / "st45_validate" / "scene" / "root.usda",
        "roads": base / "st20_pit_design" / "design" / "road-network.geojson",
        "grid": base / "st40_compose" / "scene" / "terrain" / "grid.zarr",
    }
    missing = [f"{k}: {p}" for k, p in paths.items() if not p.exists()]
    if missing:
        raise JobError("the scene " + SCENE + " is incomplete in the data root (" + "; ".join(missing) + ")")
    return paths


def road_polyline(geojson: Mapping[str, Any], edge: Sequence[str] = EDGE) -> np.ndarray:
    for feature in geojson["features"]:
        p = feature["properties"]
        if p.get("kind") == "edge" and (p.get("from"), p.get("to")) == tuple(edge):
            return np.asarray(feature["geometry"]["coordinates"], dtype=np.float64)
    raise JobError(f"the road network has no edge {edge[0]} to {edge[1]}")


def node_xy(geojson: Mapping[str, Any], node: str) -> np.ndarray:
    for feature in geojson["features"]:
        if feature.get("id") == node:
            return np.asarray(feature["geometry"]["coordinates"][:2], dtype=np.float64)
    raise JobError(f"the road network has no node {node}")


class Plan:
    """What every step needs, read once from the scene of the data root (nothing is rendered here)."""

    def __init__(self, data_root: str | Path, *, pilot: bool = False) -> None:
        self.paths = _scene_paths(data_root)
        self.pilot = pilot
        self.geojson = json.loads(self.paths["roads"].read_text(encoding="utf-8"))
        self.grid = sc.load_grid(self.paths["grid"])
        self.road = road_polyline(self.geojson)

    def sweep(self) -> dict[str, Any]:
        if not self.pilot:
            return {}
        return {"step_m": 5.0, "lateral_m": (0.0,)}

    def encounter(self, target: str, *, doppler: bool = False) -> sc.Encounter:
        if doppler:
            return sc.build_encounter(
                self.road,
                self.grid,
                target="light-vehicle",
                start_range_m=80.0,
                end_range_m=20.0,
                step_m=11.11 / 10.0,
                lateral_m=(0.0,),
            )
        return sc.build_encounter(self.road, self.grid, target=target, **self.sweep())

    def step_inputs(self, step: str, work: Path) -> tuple[dict[str, Any], dict[str, Path], dict[str, Any]]:
        """The recipe, the stage inputs and the ground truth (a JSON-able dict) of `step`; files go under `work`."""
        root = self.paths["root"].as_posix()
        layer = work / "scenario.usda"
        if step == "doppler" or step.startswith(("s1-", "s4a-")):
            scenario = "S1" if step.startswith("s1-") else "S4a"
            target = "light-vehicle" if step == "doppler" else step.split("-", 1)[1]
            enc = self.encounter(target, doppler=step == "doppler")
            poses = sc.write_poses(work / "poses.parquet", enc)
            layer.write_text(sc.scene_layer(root, enc), encoding="utf-8", newline="\n")
            gt = json.loads(
                sc.write_ground_truth(work / "ground-truth.json", enc, scene=SCENE).read_text(encoding="utf-8")
            )
        elif step == "s3":
            scenario = "S3"
            scene = sc.build_crusher(node_xy(self.geojson, "n0"), None, self.grid)
            poses = sc.write_poses(work / "poses.parquet", scene.poses)
            layer.write_text(sc.scene_layer_boxes(root, scene.boxes), encoding="utf-8", newline="\n")
            gt = {"scene": SCENE, "boxes": {k: b.to_dict() for k, b in scene.boxes.items()}, "notes": scene.notes}
        elif step == "s2":
            scenario = "S2"
            centre = self._survey_centre()
            sp = sc.survey_poses(centre, self.grid)
            poses = sc.write_poses(work / "poses.parquet", sp)
            layer.write_text(sc.scene_layer_boxes(root, {}), encoding="utf-8", newline="\n")
            gt = {
                "scene": SCENE,
                "centre_xy": list(map(float, centre)),
                "altitude_m": sc.SURVEY_ALTITUDE_M,
                "poses": sp,
            }
        else:
            raise JobError(f"unknown step {step!r}")
        recipe = sc.sensor_recipe("S4a" if step == "doppler" else scenario, poses=f"traces/{step}.parquet")
        inputs = {recipe["poses"]: poses, "scene/scenario.usda": layer}
        return recipe, inputs, gt

    def _survey_centre(self) -> np.ndarray:
        i, j = sc.straight_window(self.road[:, :2])
        return (self.road[i, :2] + self.road[j, :2]) / 2.0


# ----------------------------------------------------------------------------------------------------------- steps
class _Ticking:
    """A backend that calls the GPU guard before every renderer step (the lane steps it frame by frame)."""

    def __init__(self, inner: SensorBackend, tick: Callable[[], None]) -> None:
        self.inner, self.tick = inner, tick

    def describe(self) -> Any:
        return self.inner.describe()

    def open(self, stage: str | None, sensors_: list[dict[str, Any]]) -> Any:
        return self.inner.open(stage, sensors_)

    def step(self, session: Any, pose: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
        self.tick()
        return self.inner.step(session, pose)

    def close(self, session: Any) -> None:
        self.inner.close(session)


def probe(
    backend: SensorBackend, out: Path, lock_path: Path, tick: Callable[[], None] = lambda: None
) -> dict[str, Any]:
    """Render every S1 lidar configuration once on the probe scene and write the DC-013-02 envelope (counts only)."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "studio" / "bench"))
    import probe_ovrtx

    recipe = sc.sensor_recipe("S1", poses="traces/probe.parquet")
    configs = probe_ovrtx.referenced_configurations([recipe])
    out.mkdir(parents=True, exist_ok=True)
    scene = out / "probe-scene.usda"
    scene.write_text(PROBE_SCENE, encoding="utf-8", newline="\n")
    warm = int(backend.describe().capabilities.get("warmup_frames", 0))
    pose = {"frame": 0, "t_s": 0.0, "world_from_platform": [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]}
    results = []
    for config in configs:
        sensor = next(s for s in recipe["sensors"] if all(s[k] == v for k, v in config.items()))
        session = backend.open(scene.as_posix(), [sensor])
        try:
            for _ in range(warm):
                tick()
                backend.step(session, pose)
            tick()
            frame = backend.step(session, pose)[sensor["id"]]
        finally:
            backend.close(session)
        results.append({**config, "valid_points": int(frame["valid_count"])})
    doc = probe_ovrtx.build_envelope(results, lock_path=lock_path)
    probe_ovrtx.write_envelope(doc, out / "lidar-envelope.json")
    return doc


def run_step(
    step: str,
    plan: Plan,
    out: Path,
    *,
    backend: SensorBackend,
    envelope: Path | None,
    work: Path,
    tick: Callable[[], None] = lambda: None,
) -> lane.StageOutcome:
    """One lane run into `out/<step>` (skipped when its index exists); the ground truth is written beside it."""
    target = out / step
    if (target / "shard-index.json").exists():
        return lane.StageOutcome(status="succeeded", exit_code=0, outputs=[], index={"resumed": True})
    folder = work / step
    folder.mkdir(parents=True, exist_ok=True)
    recipe, inputs, gt = plan.step_inputs(step, folder)
    outcome = lane.run_stage(
        "st53_sensors",
        recipe,
        out_dir=target,
        inputs=inputs,
        envelope_path=envelope,
        backend=_Ticking(backend, tick),
        run_id=f"{datetime.now(UTC):%Y%m%dT%H%M%SZ}-b1-sensors-{step}",
    )
    if outcome.status == "succeeded":
        (target / "ground-truth.json").write_text(
            json.dumps(gt, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n"
        )
        (target / "recipe.json").write_text(
            json.dumps(recipe, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n"
        )
        shutil.copyfile(inputs["scene/scenario.usda"], target / "scenario.usda")
        shutil.copyfile(inputs[recipe["poses"]], target / "poses.parquet")
    return outcome


def doppler_check(step_dir: Path) -> dict[str, Any]:
    """FR-013-23: the median normalised radial velocity of the detections on the approaching vehicle, against -11.11 m/s."""
    import pyarrow.parquet as pq

    gt = json.loads((step_dir / "ground-truth.json").read_text(encoding="utf-8"))
    box = sc.OrientedBox(tuple(gt["box"]["centre_m"]), tuple(gt["box"]["size_m"]), gt["box"]["yaw_deg"])
    recipe = json.loads((step_dir / "recipe.json").read_text(encoding="utf-8"))
    tolerance = max(float(recipe["sensors"][0]["velocity_resolution_m_per_s"]), 0.25)
    velocities: list[float] = []
    for path in sorted((step_dir / "sensors").rglob("detections-*.parquet")):
        t = pq.read_table(path).to_pydict()
        xyz = np.column_stack([t["x_m"], t["y_m"], t["z_m"]])
        on = sc.points_in_box(xyz, box, tol_m=1.0)
        velocities += [v for v, keep in zip(t["radial_velocity_m_per_s"], on, strict=True) if keep]
    median = float(np.median(velocities)) if velocities else None
    ok = median is not None and abs(median - (-11.11)) <= tolerance
    return {
        "expected_m_per_s": -11.11,
        "tolerance_m_per_s": tolerance,
        "median_m_per_s": median,
        "detections_on_target": len(velocities),
        "status": "pass" if ok else "fail",
        "note": "the sensor approaches a static vehicle at 11.11 m/s (the relative motion of FR-013-23), the pose re-authored per frame",
    }


def _clouds(step_dir: Path, sensor_id: str) -> list[dict[str, Any]]:
    import pyarrow.parquet as pq

    frames: dict[int, list[np.ndarray]] = {}
    for path in sorted((step_dir / "sensors").rglob(f"{sensor_id}/returns-*.parquet")):
        t = pq.read_table(path).to_pydict()
        pts = np.column_stack([t["x_m"], t["y_m"], t["z_m"]])
        ids = np.asarray(t["frame"])
        for f in np.unique(ids):
            frames.setdefault(int(f), []).append(pts[ids == f])
    return [{"points": np.vstack(v)} for _, v in sorted(frames.items())]


def rerun_step(
    step: str,
    plan: Plan,
    out: Path,
    *,
    backend: SensorBackend,
    envelope: Path | None,
    work: Path,
    tick: Callable[[], None] = lambda: None,
) -> dict[str, Any]:
    """FR-013-34, T-013-073: render `step` again into `out/rerun` and compare it with `out/<step>` (counts, Chamfer)."""
    from pitstudio_rtx import rerun

    again = out / "rerun"
    outcome = run_step(step, plan, again, backend=backend, envelope=envelope, work=work / "rerun", tick=tick)
    if outcome.status != "succeeded":
        raise JobError(f"re-run of {step}: {outcome.status} {outcome.error_class or ''} {outcome.message or ''}")
    recipe = json.loads((out / step / "recipe.json").read_text(encoding="utf-8"))
    results = []
    for sensor in recipe["sensors"]:
        if sensor["kind"] != "lidar":
            continue
        a, b = _clouds(out / step, sensor["id"]), _clouds(again / step, sensor["id"])
        verdict = rerun.rerun_check({"lidar": a}, {"lidar": b}, range_accuracy_m=float(sensor["range_accuracy_m"]))
        results.append({"sensor": sensor["id"], "frames": len(a), **verdict})
    status = "pass" if results and all(r["rerun_check"] == "pass" for r in results) else "fail"
    doc = {"rerun_check": status, "class": "statistical", "step": step, "sensors": results}
    again.mkdir(parents=True, exist_ok=True)
    (again / "rerun-check.json").write_text(json.dumps(doc, indent=1) + chr(10), encoding="utf-8", newline=chr(10))
    return doc


# ------------------------------------------------------------------------------------------------------------ main
def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m pitstudio_rtx.sensors_job", description=__doc__)
    p.add_argument("--step", action="append", help="a step (repeat for several); default all of the render job")
    p.add_argument("--out", type=Path, required=True, help="output folder; one folder per step inside")
    p.add_argument("--envelope", type=Path, help="lidar envelope (default: <out>/probe/lidar-envelope.json)")
    p.add_argument(
        "--rerun", metavar="STEP", help="after the steps, render this lidar step again and compare (FR-013-34)"
    )
    p.add_argument("--pilot", action="store_true", help="the reduced sweep: 5 m steps, no lateral repeats")
    p.add_argument(
        "--dry-run", action="store_true", help="check every prerequisite and plan; never starts the renderer"
    )
    return p


def dry_run(
    step_names: Sequence[str],
    plan: Plan,
    out: Path,
    lock: Path | None,
    run: Any = subprocess.run,
    env: Mapping[str, str] | None = None,
) -> None:
    device = assert_cuda_visible(run, env)
    print(f"CUDA device: {device.name} (driver {device.driver}, {device.temperature_c} C)")
    from importlib import metadata

    versions = {d: metadata.version(d) for d in ("ovrtx", "ovstage")}
    print(f"ovrtx {versions['ovrtx']}, ovstage {versions['ovstage']}")
    if lock is not None and not lock.parent.is_dir():
        raise JobError(f"the machine lock folder is not usable: {lock.parent}")
    envelope = out / "probe" / "lidar-envelope.json"
    print(
        f"envelope: {'present' if envelope.exists() else 'absent now, written by the probe step before the lidar steps'}"
    )
    with tempfile.TemporaryDirectory(prefix="b1-dry-", dir=os.environ.get("TEMP")) as tmp:
        for step in step_names:
            if step == "probe":
                print("step probe: 2 lidar configurations on the probe scene")
                continue
            recipe, inputs, _ = plan.step_inputs(step, Path(tmp) / step)
            lane.validate_recipe("st53_sensors", recipe, list(inputs))
            n = len(lane._read_poses(inputs[recipe["poses"]]))
            print(
                f"step {step}: recipe valid, {n} poses, scene layer {inputs['scene/scenario.usda'].stat().st_size} bytes"
            )
    print("dry run passed")


def main(argv: Sequence[str] | None = None, *, env: Mapping[str, str] | None = None) -> int:
    args = _parser().parse_args(argv)
    env = os.environ if env is None else env
    data_root, lock = env.get("PITSTUDIO_DATA"), env.get("PITSTUDIO_GPU_LOCK")
    if not data_root:
        print("error: PITSTUDIO_DATA is not set (the data root that holds processed/scene/)", file=sys.stderr)
        return 2
    if not args.dry_run and not lock:
        print("error: PITSTUDIO_GPU_LOCK is not set (the machine lock file gpu0.compute)", file=sys.stderr)
        return 2
    wanted = args.step or steps(args.pilot)
    unknown = [s for s in wanted if s not in steps(False)]
    if unknown:
        print(f"error: unknown step(s) {', '.join(unknown)}; expected {', '.join(steps(False))}", file=sys.stderr)
        return 2
    try:
        plan = Plan(data_root, pilot=args.pilot)
        if args.dry_run:
            dry_run(wanted, plan, args.out, Path(lock) if lock else None, env=env)
            return 0
        guard_stop = load_guard_module().GuardStop
        lock_path = Path(__file__).resolve().parents[2] / "uv.lock"
        work = Path(env.get("PITSTUDIO_TMP") or tempfile.gettempdir()) / "b1-sensors-work"
        try:
            with gpu_session(lock) as session:  # type: ignore[arg-type]
                backend = create_backend("ovrtx")
                for step in wanted:
                    envelope = args.envelope or (args.out / "probe" / "lidar-envelope.json")
                    if step == "probe":
                        if not (args.out / "probe" / "lidar-envelope.json").exists():
                            doc = probe(_Ticking(backend, session.tick), args.out / "probe", lock_path, session.tick)
                            print(
                                "probe:",
                                [(c["scan_type"], c["status"], c["valid_points"]) for c in doc["configurations"]],
                            )
                        continue
                    outcome = run_step(
                        step, plan, args.out, backend=backend, envelope=envelope, work=work, tick=session.tick
                    )
                    if outcome.status != "succeeded":
                        raise JobError(
                            f"step {step}: {outcome.status} {outcome.error_class or ''} {outcome.message or outcome.reason or ''}"
                        )
                    if step == "doppler":
                        check = doppler_check(args.out / "doppler")
                        (args.out / "doppler" / "doppler-check.json").write_text(
                            json.dumps(check, indent=1) + "\n", encoding="utf-8"
                        )
                        print("doppler:", check["status"], check["median_m_per_s"])
                    print(f"step {step}: done")
                if args.rerun:
                    envelope = args.envelope or (args.out / "probe" / "lidar-envelope.json")
                    doc = rerun_step(
                        args.rerun, plan, args.out, backend=backend, envelope=envelope, work=work, tick=session.tick
                    )
                    print("rerun:", doc["rerun_check"], [(r["sensor"], r["rerun_check"]) for r in doc["sensors"]])
        except guard_stop as stop:
            print(f"guard stop: {stop}; rerun the job to resume", file=sys.stderr)
            return 3
    except (JobError, GpuError, lane.RecipeError, lane.EnvelopeError, ValueError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
