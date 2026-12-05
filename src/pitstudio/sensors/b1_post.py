"""Case B1 sensor results: the dust post-model, the S1 metrics and the lidar-versus-radar verdict on the rendered clean shards.

Reads the folders the sensor render job wrote (`s1-<target>`, `s4a-<target>`, `s3`, `s2`, `doppler`, `probe`), degrades
the clean lidar returns with the open Beer-Lambert post-model (`pitstudio.sensors.dust`: the renderer holds no dust),
labels every return against the exact ground truth (the target is an oriented box of known size and pose: a return is on
the target when it lies inside the box grown by the range-noise tolerance), and writes the published results: chart
series, a results summary, sample frame images, web cloud shards and the import specification.

Dust arms (all of them the post-model on clean returns; a uniform layer starts `LAYER_START_M` ahead of the sensor):
- the pre-registered grid of one-way transmittance T1 over the sensor-to-target path (FR-013-36);
- the concentrations of the published C3 plume run through an ASSUMED mass extinction coefficient (U2, UNVERIFIED).

The radar output does not depend on dust (FR-013-24): its score is the same at every level and every comparison carries
the label "radar dust immunity assumed (UNVERIFIED)". Nothing here reads or writes a timing, throughput or GPU figure.
A scenario whose folder is absent is published as "not yet run", never as a value. Run in the pipeline environment
(pyarrow, zarr, Pillow, matplotlib and `pitstudio_pipeline.chartkit` are imported where used).
"""

# ruff: noqa: E501
from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np

from pitstudio.sensors import b1_scenario as sc
from pitstudio.sensors import dust, metrics
from pitstudio.sensors.beamhash import beam_value_array

SEED = 20261201
LEVELS: tuple[float, ...] = (1.0, 0.9, 0.74, 0.5, 0.3, 0.1, 0.06, 0.02)
LAYER_START_M = 5.0  # the dust layer starts here ahead of the sensor, so the leading edge of the cloud is at 5 m
TOL_LIDAR_M = (
    0.15  # five range accuracies of the coarser lidar (0.03 m): a return this close to the box is on the target
)
TOL_RADAR_M = 1.0  # a radar detection within this distance of the box is on the target (range cell 0.15 m, beam width at 50 m about 0.9 m)
K_EXT_M2_PER_G = 1.0  # ASSUMED mass extinction coefficient (U2, UNVERIFIED): no value was read
RADAR_MAX_RANGE_M = 100.0
K_MIN = 3
RANGE_BIN_M = 5.0
LIDARS = ("rotary-64", "solid-state-120")
RADAR = "proximity-77"
LABEL = "calibrated synthetic — not validated against real data"  # FR-000-09 literal, the dash is U+2014
PRODUCER_TOOL = "ovrtx"
METHOD = "RTX renders of the USD pit scene, exact box ground truth, open Beer-Lambert dust post-model on clean returns (Phillips et al. 2017)"
SERVES = ["FR-013-36", "FR-013-37", "SC-013-04"]
C3_RUN = "20261125T001358Z-c3-dust"


class PostError(ValueError):
    """An input of the post stage is missing or unreadable; the message names it."""


# ------------------------------------------------------------------------------------------------------------- input
def _table(path: Path) -> dict[str, np.ndarray]:
    import pyarrow.parquet as pq

    return {k: np.asarray(v) for k, v in pq.read_table(path).to_pydict().items()}


class Run:
    """One rendered step: its ground truth, recipe, poses and the per-frame arrays of one sensor."""

    def __init__(self, folder: str | Path) -> None:
        self.folder = Path(folder)
        for name in ("shard-index.json", "ground-truth.json", "recipe.json"):
            if not (self.folder / name).is_file():
                raise PostError(f"{self.folder.name}: {name} is missing, the step did not finish")
        self.index = json.loads((self.folder / "shard-index.json").read_text(encoding="utf-8"))
        self.gt = json.loads((self.folder / "ground-truth.json").read_text(encoding="utf-8"))
        self.recipe = json.loads((self.folder / "recipe.json").read_text(encoding="utf-8"))
        if self.index.get("fixture"):
            raise PostError(f"{self.folder.name}: fixture shards are never published (FR-013-43)")
        self.sensors = {s["id"]: s for s in self.recipe["sensors"]}
        poses_path = self.folder / "poses.parquet"
        self.poses = _table(poses_path) if poses_path.is_file() else None

    @property
    def box(self) -> sc.OrientedBox:
        b = self.gt["box"]
        return sc.OrientedBox(tuple(b["centre_m"]), tuple(b["size_m"]), b["yaw_deg"])

    def origin(self, sensor_id: str, frame: int) -> np.ndarray:
        """World position of the sensor origin of `frame`: platform pose times the mount (rotation does not move it)."""
        if self.poses is None:
            raise PostError(f"{self.folder.name}: poses.parquet is missing")
        m = np.asarray(self.poses["world_from_platform"][frame], dtype=np.float64).reshape(4, 4)
        return m[:3, :3] @ np.asarray(self.sensors[sensor_id]["mount_position_m"], dtype=np.float64) + m[:3, 3]

    def has_sensor(self, sensor_id: str) -> bool:
        return any((self.folder / "sensors").rglob(f"{sensor_id}/*.parquet"))

    def frames(self, sensor_id: str) -> Sequence[dict[str, Any]]:
        """Per frame: index, arrays of the valid returns (or detections) and, for a lidar, the emitted beam count."""
        files = sorted((self.folder / "sensors").rglob(f"{sensor_id}/*.parquet"))
        files = [f for f in files if f.stem.startswith(("returns-", "detections-"))]
        if not files:
            raise PostError(f"{self.folder.name}: no shard of sensor {sensor_id}")
        emitted = {r["frame"]: r["beams_emitted"] for r in self.index["frames"] if r["sensor"] == sensor_id}
        out: list[dict[str, Any]] = []
        for file in files:
            t = _table(file)
            frame_col = t["frame"].astype(np.int64)
            for f in np.unique(frame_col):
                sel = frame_col == f
                out.append({**{k: v[sel] for k, v in t.items()}, "frame": int(f), "beams_emitted": emitted.get(int(f))})
        out.sort(key=lambda r: r["frame"])
        return out


# ---------------------------------------------------------------------------------------------------------- dust arms
def grid_levels() -> list[dict[str, Any]]:
    return [{"key": f"T{t:g}", "kind": "grid", "t1": t, "label": f"T1 {t:g}"} for t in LEVELS]


def c3_levels(concentrations: Mapping[str, float]) -> list[dict[str, Any]]:
    return [
        {"key": f"C{c:g}", "kind": "conc", "ug_m3": float(c), "label": f"{c:g} ug/m3 ({name})"}
        for name, c in sorted(concentrations.items(), key=lambda kv: kv[1])
    ]


def tau_of(level: Mapping[str, Any], ranges: np.ndarray, target_range_m: float) -> np.ndarray:
    """Optical depth of each return of a frame for one dust level (uniform layer from `LAYER_START_M`)."""
    if level["kind"] == "grid":
        if level["t1"] >= 1.0:
            return np.zeros_like(ranges)
        beta = -math.log(level["t1"]) / (target_range_m - LAYER_START_M)
        return beta * np.clip(
            ranges - LAYER_START_M, 0.0, target_range_m - LAYER_START_M
        )  # the layer ends at the target
    beta = K_EXT_M2_PER_G * level["ug_m3"] * 1e-6  # m2/g x g/m3
    return beta * np.clip(ranges - LAYER_START_M, 0.0, None)


def dust_masks(tau: np.ndarray, u: np.ndarray, retro: np.ndarray, max_returns: int) -> tuple[np.ndarray, np.ndarray]:
    """The keep mask and the dust-return mask of FR-013-12 and FR-013-13 for one frame at one level."""
    kept = dust.classify(tau, u, retro)
    emit = dust.emit_dust(tau, kept, max_returns)
    return kept, emit


def lidar_observations(
    run: Run, sensor_id: str, levels: Sequence[Mapping[str, Any]], *, seed: int = SEED
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Frame-level observations for `metrics.s1_metrics` and per-frame scores (target points kept, dust returns)."""
    sensor = run.sensors[sensor_id]
    box, retro_target = run.box, run.gt["material_class"] == "retro"
    max_returns = int(sensor["max_returns"])
    target = run.gt["target"]
    observations: list[dict[str, Any]] = []
    scores: list[dict[str, Any]] = []
    for fr in run.frames(sensor_id):
        origin = run.origin(sensor_id, fr["frame"])
        xyz = np.column_stack([fr["x_m"], fr["y_m"], fr["z_m"]]).astype(np.float64)
        r = fr["range_m"].astype(np.float64)
        on = sc.points_in_box(xyz, box, tol_m=TOL_LIDAR_M)
        retro = on & retro_target
        target_range = float(np.hypot(*(np.asarray(box.centre[:2]) - origin[:2])))
        if fr["beams_emitted"] is None or fr["beams_emitted"] < 1:
            raise PostError(f"{run.folder.name}: frame {fr['frame']} has no emitted beam count")
        u = beam_value_array(fr["frame"], fr["beam"].astype(np.uint32), seed)
        for level in levels:
            tau = tau_of(level, r, target_range)
            kept, emit = dust_masks(tau, u, retro, max_returns)
            n_on, n_dust = int((on & kept).sum()), int(emit.sum())
            observations.append(
                {
                    "target": target,
                    "level": level["key"],
                    "target_range_m": target_range,
                    "beams_emitted": int(fr["beams_emitted"]),
                    "object_id": np.r_[np.full(n_on, 1), np.zeros(n_dust, dtype=int)],
                    "material_class": np.r_[
                        np.full(n_on, "retro" if retro_target else "diffuse"), np.full(n_dust, "dust")
                    ],
                }
            )
            scores.append(
                {
                    "frame": fr["frame"],
                    "level": level["key"],
                    "range_m": target_range,
                    "on_target": n_on,
                    "dust": n_dust,
                }
            )
    return observations, scores


def radar_observations(run: Run, sensor_id: str = RADAR) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Radar frames as metric observations (one level, `radar`); detections inside the grown box count as on target."""
    box, target = run.box, run.gt["target"]
    observations: list[dict[str, Any]] = []
    scores: list[dict[str, Any]] = []
    present = {fr["frame"]: fr for fr in run.frames(sensor_id)} if run.has_sensor(sensor_id) else {}
    n_frames = len(run.gt["ranges_m"])
    for frame in range(n_frames):
        origin = run.origin(sensor_id, frame)
        fr = present.get(frame)
        n_on = 0
        if fr is not None and len(fr["x_m"]):
            xyz = np.column_stack([fr["x_m"], fr["y_m"], fr["z_m"]]).astype(np.float64)
            n_on = int(sc.points_in_box(xyz, box, tol_m=TOL_RADAR_M).sum())
        target_range = float(np.hypot(*(np.asarray(box.centre[:2]) - origin[:2])))
        observations.append(
            {
                "target": target,
                "level": "radar",
                "target_range_m": target_range,
                "beams_emitted": 1,
                "object_id": np.full(n_on, 1),
                "material_class": np.full(n_on, "diffuse"),
            }
        )
        scores.append({"frame": frame, "level": "radar", "range_m": target_range, "on_target": n_on, "dust": 0})
    return observations, scores


def wilson(k: int, n: int, z: float = 1.959963984540054) -> tuple[float, float]:
    if n < 1:
        return (0.0, 1.0)
    p = k / n
    den = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return (max(0.0, centre - half), min(1.0, centre + half))


def pd_by_level(
    scores: Sequence[Mapping[str, Any]], levels: Sequence[str], *, k_min: int, max_range_m: float
) -> dict[str, dict[str, Any]]:
    """P_d over the frames within `max_range_m`, the mean points on target and the Wilson 95 % interval, per level key."""
    out: dict[str, dict[str, Any]] = {}
    for key in levels:
        rows = [s for s in scores if s["level"] == key and s["range_m"] <= max_range_m]
        n = len(rows)
        k = sum(1 for s in rows if s["on_target"] >= k_min)
        lo, hi = wilson(k, n)
        out[key] = {
            "n": n,
            "pd": k / n if n else None,
            "lo": lo,
            "hi": hi,
            "points": float(np.mean([s["on_target"] for s in rows])) if n else None,
            "dust_per_1e4": None,
        }
    return out


def compare_levels(
    lidar_scores: Sequence[Mapping[str, Any]],
    radar_scores: Sequence[Mapping[str, Any]],
    levels: Sequence[str],
    *,
    k_min: int,
) -> dict[str, dict[str, Any]]:
    """The decision rule per level on paired frames within the radar range: lidar score 1 when it has `k_min` points on the target, radar 1 when it has a detection."""
    radar_by_frame = {s["frame"]: s for s in radar_scores}
    result: dict[str, dict[str, Any]] = {}
    for key in levels:
        pairs = [
            (1.0 if s["on_target"] >= k_min else 0.0, 1.0 if radar_by_frame[s["frame"]]["on_target"] >= 1 else 0.0)
            for s in lidar_scores
            if s["level"] == key and s["range_m"] <= RADAR_MAX_RANGE_M and s["frame"] in radar_by_frame
        ]
        if len(pairs) < 2:
            result[key] = {
                "verdict": "not enough paired frames",
                "n": len(pairs),
                "mean_diff": None,
                "ci_low": None,
                "ci_high": None,
                "label": metrics.RADAR_LABEL,
            }
            continue
        a, b = (np.array(v) for v in zip(*pairs, strict=True))
        if np.all(a == b):
            result[key] = {
                "verdict": "no significant difference",
                "n": len(pairs),
                "mean_diff": 0.0,
                "ci_low": 0.0,
                "ci_high": 0.0,
                "label": metrics.RADAR_LABEL,
            }
        else:
            result[key] = metrics.compare_sensors(a, b, a_name="lidar", b_name="radar")
    return result


# ------------------------------------------------------------------------------------------------------------ analysis
def analyse_target(s1: Run, s4a: Run | None, levels: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Everything of one target: per lidar and radar the binned metrics, P_d per level, and the verdict per level."""
    keys = [lv["key"] for lv in levels]
    target = s1.gt["target"]
    out: dict[str, Any] = {"target": target, "levels": list(levels), "sensors": {}}
    lidar_scores: dict[str, list[dict[str, Any]]] = {}
    for sid in LIDARS:
        if sid not in s1.sensors or not s1.has_sensor(sid):
            continue
        obs, scores = lidar_observations(s1, sid, levels)
        lidar_scores[sid] = scores
        m = metrics.s1_metrics(obs, target_ids={target: 1}, levels=keys, k_min=K_MIN, range_bin_m=RANGE_BIN_M)
        pd = pd_by_level(scores, keys, k_min=K_MIN, max_range_m=RADAR_MAX_RANGE_M)
        for key in keys:
            beams = sum(o["beams_emitted"] for o in obs if o["level"] == key)
            dust_n = sum(int((np.asarray(o["material_class"]) == "dust").sum()) for o in obs if o["level"] == key)
            pd[key]["dust_per_1e4"] = dust_n / beams * 1e4 if beams else None
        out["sensors"][sid] = {"metrics": m, "pd": pd}
    if s4a is not None:
        obs, scores = radar_observations(s4a)
        m = metrics.s1_metrics(obs, target_ids={target: 1}, levels=["radar"], k_min=1, range_bin_m=RANGE_BIN_M)
        rp = pd_by_level(scores, ["radar"], k_min=1, max_range_m=RADAR_MAX_RANGE_M)["radar"]
        out["sensors"][RADAR] = {
            "metrics": m,
            "pd": {key: dict(rp) for key in keys},
        }  # the same at every level (FR-013-24)
        out["verdict"] = {sid: compare_levels(sc_, scores, keys, k_min=K_MIN) for sid, sc_ in lidar_scores.items()}
    return out


def r_det(analysis: Mapping[str, Any], sensor: str, level_key: str) -> float | None:
    """Detection range of a sensor at a level: the largest 5 m bin with P_d >= 0.9 (FR-013-36)."""
    key = "radar" if sensor == RADAR else level_key
    for row in analysis["sensors"][sensor]["metrics"]["detection"]:
        if row["level"] == key:
            return row["r_det_m"]
    return None


def ttc_margin(analysis: Mapping[str, Any], sensor: str, level_key: str, speed_km_h: float = 40.0) -> float | None:
    key = "radar" if sensor == RADAR else level_key
    for row in analysis["sensors"][sensor]["metrics"]["detection"]:
        if row["level"] == key:
            return row["ttc_margin_s"].get(float(speed_km_h))
    return None
