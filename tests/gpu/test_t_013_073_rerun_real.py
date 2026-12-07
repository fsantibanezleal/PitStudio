# ruff: noqa: E501
"""T-013-073 (GPU, reference machine): the statistical re-run check on one real S1 shard (counts within 1 %, Chamfer within 3 range accuracies).

Marked `gpu`: never run in CI (`--ignore=tests/gpu`) and not run in the red phase. Requirements: FR-013-34.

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
@pytest.mark.req("FR-013-34")
def test_a_second_render_of_the_pilot_shard_passes_the_statistical_check() -> None:
    check = _json(_root() / "pilot" / "rerun" / "rerun-check.json")
    assert check["class"] == "statistical"
    assert {r["sensor"] for r in check["sensors"]} == {"rotary-64", "solid-state-120"}
    assert check["rerun_check"] == "pass", [r.get("failing") for r in check["sensors"]]
