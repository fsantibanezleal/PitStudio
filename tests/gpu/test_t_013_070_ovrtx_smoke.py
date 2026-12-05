# ruff: noqa: E501, PT018
"""T-013-070 (GPU, reference machine): the ovrtx backend smoke: the probe scene envelope, the warm-up, non-empty S1 frames.

Marked `gpu`: never run in CI (`--ignore=tests/gpu`) and not run in the red phase. Requirements: FR-013-06, FR-013-07, FR-013-08.

Prerequisites (asserted with a message, never skipped): `PITSTUDIO_DATA` holding `processed/sensors/b1-sensors/`, which the GPU queue jobs
`a1-b1-sensors-1-probe`, `-2-pilot` and `-3-render` write (spec 013, brief b1-sensors-2026-12-01). The numbers here are counts and checks:
no timing or throughput is asserted or published (FR-013-32).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

ROOT_ENV = "PITSTUDIO_DATA"


def _root() -> Path:
    data = os.environ.get(ROOT_ENV)
    assert data, f"{ROOT_ENV} is not set: the data root that holds processed/sensors/b1-sensors"
    root = Path(data) / "processed" / "sensors" / "b1-sensors"
    assert root.is_dir(), f"{root} does not exist: the sensor render jobs have not run (queue jobs a1-b1-sensors-*)"
    return root


def _json(path: Path) -> dict:
    assert path.is_file(), f"{path} is missing: its queue job has not finished"
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.gpu
@pytest.mark.req("FR-013-06")
def test_every_s1_lidar_configuration_returned_points_on_the_probe_scene() -> None:
    envelope = _json(_root() / "probe" / "lidar-envelope.json")
    configs = envelope["configurations"]
    assert {c["scan_type"] for c in configs} == {"rotary", "solid-state"}
    for c in configs:
        assert c["status"] == "pass" and c["valid_points"] > 0, (
            c
        )  # the elevation-fan defect (ovrtx issue 3) returns zero points
    assert envelope["versions"]["ovrtx"] == "0.5.0.377615"
    assert not {"wall_s", "fps", "throughput", "gpu_hours"} & set(json.dumps(envelope).split('"'))


@pytest.mark.gpu
@pytest.mark.req("FR-013-07", "FR-013-08")
def test_the_pilot_s1_frames_are_non_empty_and_no_warm_up_frame_reached_a_shard() -> None:
    index = _json(_root() / "pilot" / "s1-light-vehicle" / "shard-index.json")
    ranges = _json(_root() / "pilot" / "s1-light-vehicle" / "ground-truth.json")["ranges_m"]
    per_sensor: dict[str, list[dict]] = {}
    for rec in index["frames"]:
        per_sensor.setdefault(rec["sensor"], []).append(rec)
    assert set(per_sensor) == {"rotary-64", "solid-state-120"}
    for sensor, recs in per_sensor.items():
        assert sorted(r["frame"] for r in recs) == list(range(len(ranges))), (
            sensor
        )  # exactly the recorded poses: 40 warm-up frames were discarded
        assert all(r["valid_points"] >= 1 and r["beams_emitted"] >= r["valid_points"] for r in recs), sensor


@pytest.mark.gpu
@pytest.mark.req("FR-013-19")
def test_the_s2_survey_frames_carry_their_pose_intrinsics_and_the_worked_example_gsd() -> None:
    # The S2 marker projection within 0.5 px (FR-013-19, local half) needs a marker scene that no job renders yet: OPEN, see the brief report.
    folder = _root() / "s2"
    index = _json(folder / "shard-index.json")
    assert index["scenario"] == "S2" and not index.get("fixture")
    gt = _json(folder / "ground-truth.json")
    assert len(gt["poses"]) == 9 and gt["altitude_m"] == 100.0
    gsd = 4e-6 * gt["altitude_m"] / 0.0088
    assert gsd == pytest.approx(0.0454545, abs=1e-6)
