# ruff: noqa: E501, PT018, RUF007
"""Case B1 sensor results bundle on synthetic shards: charts, images, cloud shards, summary, import spec, honesty.

Oracles: the chart-series contract (`chartkit.problems`), the DC-013-04 and DC-013-05 schemas (the sensor kit validator),
hand-computed values of the synthetic geometry (see test_b1_sensor_post.py), the published C3 run for the PM10 levels, and
the rules of the spec: a scenario that was not rendered is "not-run" and carries no value (FR-013-41), the radar label is on
every comparison (FR-013-24), no timing or throughput word is written (FR-013-32), every file is at most 10 MB (FR-013-31).

Requirements: FR-013-16, FR-013-24, FR-013-31, FR-013-32, FR-013-35, FR-013-36, FR-013-37, FR-013-41, SC-013-04.
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "_sensor_kit"))
sys.path.insert(0, str(ROOT / "studio" / "rtx" / "src"))
import b1_kit as kit  # noqa: E402
import sensor_kit as skit  # noqa: E402

from pitstudio.sensors import b1_post as post  # noqa: E402
from pitstudio.sensors import b1_publish as pub  # noqa: E402
from pitstudio.sensors import b1_scenario as sc  # noqa: E402
from pitstudio.sensors import camera as cam_model  # noqa: E402

C3 = {"receptor mean": 301.3, "map scale maximum": 5800.0, "map maximum": 30210.0}


def _envelope(root: Path) -> None:
    (root / "probe").mkdir(parents=True)
    doc = {
        "schema_version": "1.0",
        "generated": "2026-12-01T00:00:00Z",
        "versions": {"ovrtx": "0.5.0.377615", "ovstage": "0.2.0.377349"},
        "probe_scene": {"cube_edge_m": 2, "cube_range_m": 20},
        "configurations": [
            {
                "scan_type": "rotary",
                "elevation_fan_deg": [-22.5, 22.5],
                "azimuth_fan_deg": [-180, 180],
                "mount_rotation_deg": [0, 0, 0],
                "status": "pass",
                "valid_points": 15000,
            },
            {
                "scan_type": "solid-state",
                "elevation_fan_deg": [-15, 15],
                "azimuth_fan_deg": [-60, 60],
                "mount_rotation_deg": [0, 5, 0],
                "status": "pass",
                "valid_points": 9000,
            },
        ],
    }
    (root / "probe" / "lidar-envelope.json").write_text(json.dumps(doc), encoding="utf-8")


def _s3(folder: Path) -> None:
    """A crafted S3 run: grey image, each target box a brighter patch at its distance, the rest of the scene at 90 m."""
    from pitstudio_rtx import lane, shards

    grid = {"elevation": np.zeros((400, 400)), "x_min_m": -200.0, "y_max_m": 200.0, "cell_size_m": 1.0}
    scene = sc.build_crusher((0.0, 0.0), (0.0, -1.0), grid)
    recipe = sc.sensor_recipe("S3", poses="traces/s3.parquet")
    cam = recipe["sensors"][0]
    pose = lane._world_from_camera(scene.poses[0]["world_from_platform"], cam)
    kmat = cam_model.intrinsics(
        cam["focal_length_m"], cam["pixel_pitch_m"], cam["width_px"], cam["height_px"], cam["principal_point_px"]
    )
    h, w = cam["height_px"], cam["width_px"]
    ldr = np.full((h, w, 3), 90, np.uint8)
    dist = np.full((h, w), 90.0, np.float32)
    for box in scene.boxes.values():
        px, depth = cam_model.project(kmat, np.asarray(pose).reshape(4, 4), pub._corners(box))
        x0, y0 = np.clip(np.floor(px.min(axis=0)).astype(int), 0, [w - 1, h - 1])
        x1, y1 = np.clip(np.ceil(px.max(axis=0)).astype(int), 0, [w - 1, h - 1])
        ldr[y0 : y1 + 1, x0 : x1 + 1] = 230
        dist[y0 : y1 + 1, x0 : x1 + 1] = float(depth.mean())
    writer = shards.ShardWriter(
        folder, run_id="20261201T000000Z-b1-sensors-s3", stage="st53_sensors", scenario="S3", backend="ovrtx"
    )
    record = shards.image_record(cam, image=0, file="-", world_from_camera=pose)
    for key in ("image", "sensor", "file"):
        del record[key]
    writer.add_image(cam["id"], 0, {"ldr": ldr, "hdr": np.full((h, w, 3), 0.5, np.float16), "distance": dist}, record)
    writer.finish()
    (folder / "ground-truth.json").write_text(
        json.dumps({"scene": "x", "boxes": {n: b.to_dict() for n, b in scene.boxes.items()}}), encoding="utf-8"
    )
    (folder / "recipe.json").write_text(json.dumps(recipe), encoding="utf-8")


def _s2(folder: Path, hdr_high: float = 50.0, hdr_low: float = 10.0) -> None:
    from pitstudio_rtx import lane, shards

    grid = {"elevation": np.zeros((400, 600)), "x_min_m": -300.0, "y_max_m": 200.0, "cell_size_m": 1.0}
    poses = sc.survey_poses((0.0, 0.0), grid)
    recipe = sc.sensor_recipe("S2", poses="traces/s2.parquet")
    cam = recipe["sensors"][0]
    writer = shards.ShardWriter(
        folder, run_id="20261201T000000Z-b1-sensors-s2", stage="st53_sensors", scenario="S2", backend="ovrtx"
    )
    h, w = cam["height_px"], cam["width_px"]
    rec = shards.image_record(
        cam, image=4, file="-", world_from_camera=lane._world_from_camera(poses[4]["world_from_platform"], cam)
    )
    for key in ("image", "sensor", "file"):
        del rec[key]
    hdr = np.full((h, w, 3), hdr_low, np.float16)
    hdr[: h // 2] = hdr_high
    writer.add_image(cam["id"], 4, {"hdr": hdr, "distance": np.full((h, w), 100.0, np.float32)}, rec)
    writer.finish()
    (folder / "recipe.json").write_text(json.dumps(recipe), encoding="utf-8")
    (folder / "ground-truth.json").write_text(
        json.dumps({"scene": "x", "poses": poses, "altitude_m": 100.0}), encoding="utf-8"
    )


@pytest.fixture(scope="module")
def runs(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("b1runs")
    _envelope(root)
    for target in sc.TARGETS:
        enc = kit.encounter(target)
        kit.write_s1(root / f"s1-{target}", enc)
        kit.write_s4a(root / f"s4a-{target}", enc)
    _s3(root / "s3")
    _s2(root / "s2")
    return root


@pytest.fixture(scope="module")
def bundle(runs: Path, tmp_path_factory: pytest.TempPathFactory) -> tuple[dict, Path]:
    out = tmp_path_factory.mktemp("b1out")
    return pub.build_bundle(runs, out, c3=C3), out


def test_the_pm10_levels_come_from_the_published_c3_run() -> None:
    levels = pub.c3_concentrations(ROOT / "web" / "public" / "assets")
    assert levels == {"receptor mean": 301.3, "map scale maximum": 5800.0, "map maximum": 30210.0}


def test_every_chart_is_valid_and_the_set_is_complete(bundle: tuple[dict, Path]) -> None:
    result, _ = bundle
    names = sorted(p.stem for p in result["charts"])
    assert names == sorted(
        [f"b1-sensors-pd-{t}" for t in sc.TARGETS]
        + [
            "b1-sensors-points-on-target",
            "b1-sensors-detection-range",
            "b1-sensors-false-dust-returns",
            "b1-sensors-ttc-margin",
            "b1-sensors-lidar-vs-radar",
            "b1-sensors-pd-c3",
            "b1-sensors-camera-contrast",
            "b1-sensors-rain",
            "b1-sensors-validation",
        ]
    )
    docs = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in result["charts"]}
    assert all(d["producer"]["version"].startswith("0.5.0.377615") for d in docs.values())
    assert all(d["producer"]["label"].startswith("calibrated synthetic") for d in docs.values())
    assert docs["b1-sensors-rain"]["status"] == "not-run" and "series" not in docs["b1-sensors-rain"]
    assert docs["b1-sensors-camera-contrast"]["status"] == "ok"


def test_the_radar_label_and_the_dust_note_are_on_every_comparison(bundle: tuple[dict, Path]) -> None:
    result, _ = bundle
    checked = 0
    for p in result["charts"]:
        d = json.loads(p.read_text(encoding="utf-8"))
        if (
            d["id"].startswith(("b1-sensors-pd-", "b1-sensors-detection", "b1-sensors-lidar-vs-radar"))
            and d["status"] == "ok"
        ):
            assert "radar dust immunity assumed (UNVERIFIED)" in d["caption"]["en"]
            assert "Dust is not rendered" in d["caption"]["en"]  # the post-model is credited, not the renderer
            checked += 1
    assert checked >= 6


def test_the_published_values_are_the_hand_values_of_the_synthetic_geometry(bundle: tuple[dict, Path]) -> None:
    result, _ = bundle
    docs = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in result["charts"]}
    pd = {s["id"]: s for s in docs["b1-sensors-pd-light-vehicle"]["series"]}
    assert pd["rotary-64"]["x"][-1] == 1.0
    assert pd["rotary-64"]["y"][-1] == 1.0  # clear air: every frame detects
    assert pd["rotary-64"]["y"][0] <= 0.1  # T1 0.02: the diffuse target is lost
    assert pd["proximity-77"]["y"][0] == 1.0  # the radar is not
    rows = docs["b1-sensors-lidar-vs-radar"]["table"]["rows"]
    verdicts = {(r[0], r[1]): r[4] for r in rows}
    assert verdicts[("light vehicle", 0.02)] == "radar better"
    assert verdicts[("light vehicle", 1.0)] == "no significant difference"
    ttc = {s["id"]: s for s in docs["b1-sensors-ttc-margin"]["series"]}
    assert ttc["lidar-light-vehicle"]["y"][-1] == pytest.approx(150.0 / (40.0 / 3.6) - 3.0, abs=1e-6)


def test_the_frames_and_the_cloud_shards_are_written_within_their_contracts(bundle: tuple[dict, Path]) -> None:
    result, out = bundle
    assert {p.name for p in result["images"]} == {
        "b1-lidar-plan-light-vehicle.webp",
        "b1-crusher-haze.webp",
        "b1-survey-frame.webp",
    }
    assert all(p.stat().st_size > 2000 for p in result["images"])
    web = json.loads((out / "clouds" / "b1-lidar-clean-000.json").read_text(encoding="utf-8"))
    assert skit.schema_errors("web-cloud-shard.schema.json", web) == []
    payload = (out / "clouds" / "b1-lidar-clean-000.bin").read_bytes()
    assert len(payload) == web["payload"]["bytes"]
    slider = json.loads((out / "clouds" / "b1-lidar-dust-slider.json").read_text(encoding="utf-8"))
    assert skit.schema_errors("dust-slider.schema.json", slider) == []
    assert all(p.stat().st_size <= 10_000_000 for p in result["clouds"])


def test_nothing_published_names_a_timing_a_throughput_or_a_drive(bundle: tuple[dict, Path]) -> None:
    result, _ = bundle
    text = "".join(p.read_text(encoding="utf-8") for p in [*result["charts"], result["summary"]])
    for word in ("wall_s", "gpu_hours", "throughput", "frame_time", "fps", "C:/", "RTX 5000"):
        assert word not in text
    summary = json.loads(result["summary"].read_text(encoding="utf-8"))
    assert summary["extra"]["k_ext_m2_per_g"]["status"].startswith("assumed, UNVERIFIED")
    assert summary["verdict"] == "ok"


def test_the_import_spec_lists_every_file_once_with_a_kind(bundle: tuple[dict, Path]) -> None:
    result, out = bundle
    path = pub.import_spec(result, out, notes=["synthetic"])
    spec = json.loads(path.read_text(encoding="utf-8"))
    outputs = spec["stages"][0]["outputs"]
    assert len({o["id"] for o in outputs}) == len(outputs)
    assert all((out / o["from"]).is_file() for o in outputs)
    assert {o["kind"] for o in outputs} == {"table", "chart-series", "image", "shard"}
    assert spec["job"] == "b1-sensors"
    assert spec["recipe"] == "cases/b1-sensors.yaml"


def test_a_missing_scenario_is_not_run_and_a_missing_probe_is_refused(runs: Path, tmp_path: Path) -> None:
    partial = tmp_path / "partial"
    _envelope(partial)
    shutil.copytree(runs / "s1-boulder", partial / "s1-boulder")
    result = pub.build_bundle(partial, tmp_path / "out", c3=C3)
    assert {"s4a-boulder", "s3", "s1-light-vehicle"} <= set(result["not_run"])
    docs = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in result["charts"]}
    assert docs["b1-sensors-pd-light-vehicle"]["status"] == "not-run"
    assert docs["b1-sensors-pd-boulder"]["status"] == "ok"
    assert docs["b1-sensors-camera-contrast"]["status"] == "not-run"
    assert json.loads(result["summary"].read_text(encoding="utf-8"))["verdict"] == "partial"
    with pytest.raises(post.PostError, match=r"lidar-envelope\.json is missing"):
        pub.build_bundle(runs / "s1-boulder", tmp_path / "o2", c3=C3)


def test_the_haze_contrast_never_rises_with_the_concentration(bundle: tuple[dict, Path]) -> None:
    result, _ = bundle
    d = json.loads(
        next(p for p in result["charts"] if p.stem == "b1-sensors-camera-contrast").read_text(encoding="utf-8")
    )
    for s in d["series"]:
        y = [v for v in s["y"] if v is not None]
        assert len(y) >= 6, s["id"]
        assert y[0] > y[-1], s["id"]
        assert all(b <= a + 1e-9 for a, b in zip(y, y[1:], strict=False)), s[
            "id"
        ]  # I = J t + A (1 - t) never raises contrast


def test_the_survey_frame_is_exposed_by_the_post_model_and_a_blank_one_is_not_published(
    runs: Path, tmp_path: Path
) -> None:
    from PIL import Image

    out = pub.survey_image(runs / "s2", tmp_path / "survey.webp")
    img = np.asarray(Image.open(out).convert("L"), dtype=np.float64)
    assert img.shape == (1080, 1920)
    assert img[:270].mean() > img[810:].mean() + 5  # the brighter half stays brighter after exposure and tone curve
    dark = tmp_path / "dark"
    _s2(
        dark / "s2", hdr_high=0.02, hdr_low=0.004
    )  # at the recipe exposure these HDR values give digital numbers of 0 or 1
    with pytest.raises(post.PostError, match="blank"):
        pub.survey_image(dark / "s2", tmp_path / "dark.webp")
    shutil.copytree(runs / "s1-boulder", dark / "s1-boulder")
    _envelope(dark)
    result = pub.build_bundle(dark, tmp_path / "b", c3=C3)
    assert "s2 (blank after the exposure post-model)" in result["not_run"]
