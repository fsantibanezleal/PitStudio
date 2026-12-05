# ruff: noqa: E501
"""T-013-071 (GPU, reference machine): the S4a Doppler validation scene: a vehicle at 11.11 m/s from 80 m to 20 m on the boresight.

Marked `gpu`: never run in CI (`--ignore=tests/gpu`) and not run in the red phase. Requirements: FR-013-22, FR-013-23.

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
@pytest.mark.req("FR-013-23")
def test_the_median_normalised_radial_velocity_on_the_vehicle_is_minus_11_11_within_the_resolution() -> None:
    check = _json(_root() / "doppler" / "doppler-check.json")
    assert check["detections_on_target"] > 0, "the radar saw the vehicle in no frame"
    assert check["median_m_per_s"] is not None
    assert abs(check["median_m_per_s"] - (-11.11)) <= max(0.1, 0.25), check  # max(velResMps, 0.25 m/s)
    assert check["status"] == "pass"
