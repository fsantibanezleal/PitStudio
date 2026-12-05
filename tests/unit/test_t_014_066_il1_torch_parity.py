# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: E501
"""T-014-066: the torch IL-1 cores of the Isaac Lab task agree with the NumPy references (CPU, float64).

Requirements: FR-014-08, FR-014-11, FR-014-29, FR-014-34, P-014-08, P-014-09.

Spec: P-014-09 (the observation of the task equals the reference builder), P-014-08 (TTC of oriented footprints), FR-014-11 (v_lim from the
rimpull and retarder envelopes) and FR-014-29 (pure pursuit + PID with the policy's action limits). The task code runs vectorised in torch
(`studio/isaaclab/src/pitstudio_isaaclab/il1_cores.py`); the references are `pitstudio.robots.{obs,ttc,reward,baselines,twins}`. The cores run in
the Python 3.12 environment of `studio/isaaclab`, so the test starts `python -m pitstudio_isaaclab.il1_parity` as a child process
(the launcher of the GPU tests, CPU only here) and reads its last stdout line.

Oracle: the NumPy float64 references evaluated scene by scene on 200 random scenes (3 light vehicles, 60 % active) and 600 random
agent pairs; tolerance 1e-8 (float64 on both sides, the same arithmetic), except the observation, which the reference rounds to float32
(error scaled by 1 + |value|, tolerance 1e-6).

Expected API: `python -m pitstudio_isaaclab.il1_parity --n N --seed S` prints one JSON object with obs_max_abs_error, ttc_same_infinity,
ttc_max_rel_error, ttc_max_abs_error_in_the_obs, speed_limit_max_abs_error, envelope_force_max_abs_error, baseline_max_abs_error.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "support"))
import il_gpu_kit as kit  # noqa: E402


@pytest.fixture(scope="module")
def parity() -> dict:
    return kit.run_module("il1_parity", "--n", "200", "--seed", "0", timeout=900)


@pytest.mark.req("P-014-09")
def test_the_63_element_observation_matches_the_reference_builder(parity: dict) -> None:
    assert parity["obs_max_abs_error"] < 1e-6, parity["obs_max_abs_error_by_segment"]  # scaled by 1 + |value|: the reference returns float32


@pytest.mark.req("P-014-08")
def test_ttc_matches_the_reference_including_the_infinities(parity: dict) -> None:
    assert parity["ttc_same_infinity"] is True
    assert parity["ttc_max_rel_error"] < 1e-8
    assert parity["ttc_max_abs_error_in_the_obs"] < 1e-8


@pytest.mark.req("FR-014-11")
def test_the_speed_limit_and_the_envelope_force_match_the_reference(parity: dict) -> None:
    assert parity["speed_limit_max_abs_error"] < 1e-8
    assert parity["envelope_force_max_abs_error"] < 1e-6


@pytest.mark.req("FR-014-29")
def test_the_pure_pursuit_pid_baseline_matches_the_reference_over_thirty_steps(parity: dict) -> None:
    assert parity["baseline_max_abs_error"] < 1e-8
