# ruff: noqa: E501
"""T-013-072 (GPU, reference machine): the Isaac Sim rain arm renders the S1 poses at 0 and 50 mm/h.

Marked `gpu`: never run in CI (`--ignore=tests/gpu`) and not run in the red phase. Requirements: FR-013-29, FR-013-30.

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
@pytest.mark.req("FR-013-29")
def test_the_rain_arm_rendered_at_zero_and_fifty_millimetres_per_hour_with_the_applied_rate_read_back() -> None:
    runs = sorted(_root().glob("rain-*"))
    assert runs, (
        "no rain-* folder: the rain arm has not run (needs the Isaac Sim probe and the lane dependencies in the isaac environment)"
    )
    index = _json(runs[0] / "shard-index.json")
    rates = {r.get("rain_rate_mm_h") for r in index["frames"]}
    assert {0.0, 50.0} <= rates, rates
