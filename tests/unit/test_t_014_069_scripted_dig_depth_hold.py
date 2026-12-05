# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: E501
"""T-014-069: the drag phase of the scripted dig holds its depth (negative feedback on the boom command).

Requirements: FR-014-30.

Spec: FR-014-30 (a scripted joint-space dig: penetrate, drag, curl, lift) and `ScriptedDig`'s own convention: in the penetrate phase the boom command
is -1 (lower the boom, the tip goes down) and in the lift phase it is +1 (raise it), so a positive boom command raises the tip. The drag phase holds
the tip at `penetration_m` below the surface: a tip that is too deep must be raised (positive command) and one that is too shallow must be lowered
(negative command). The first implementation commanded `+DEPTH_GAIN * (penetration - depth)`, which lowers a tip that is already too deep and raises
one that is too shallow (positive feedback); running it in the Isaac Lab task drove the tip 8 m underground in 2 s.

Oracle: the sign argument above, and the gain by hand (DEPTH_GAIN = 2 per metre, clipped to [-1, 1]): depth 0.1 m below a 0.4 m target gives a boom command of -0.6, depth 0.9 m gives +1.0 (clipped from +1.0), depth equal to the target gives 0.

Expected API: unchanged (`ScriptedDig(frozen).act(obs) -> (4,)`); only the sign of the drag-phase boom command changes.
"""

from __future__ import annotations

import numpy as np
import pytest

from pitstudio.robots.baselines import ScriptedDig, freeze_params

PARAMS = {"penetration_m": 0.4, "drag_speed_m_s": 0.35, "curl_rate_rad_s": 0.8, "lift_height_m": 0.7, "approach_angle_deg": 60.0}


def _obs(tip_x: float, tip_z: float, surface: float, pitch: float = -1.5, fill: float = 0.0) -> np.ndarray:
    o = np.zeros(46)
    o[12], o[13], o[14], o[15], o[45] = tip_x, tip_z, pitch, surface, fill
    return o


def _in_drag() -> ScriptedDig:
    ctl = ScriptedDig(freeze_params(PARAMS))
    ctl.act(_obs(9.0, 0.0, 1.0))  # depth 1.0 >= 0.4: the penetrate phase ends at once
    assert ctl.phase == "drag"
    return ctl


@pytest.mark.req("FR-014-30")
@pytest.mark.parametrize(("depth", "expected"), [(0.1, -0.6), (0.4, 0.0), (0.7, 0.6), (0.9, 1.0), (3.0, 1.0)])
def test_the_drag_boom_command_has_the_sign_that_returns_the_tip_to_the_penetration_depth(depth: float, expected: float) -> None:
    ctl = _in_drag()
    cmd = ctl.act(_obs(9.0, 1.0 - depth, 1.0))  # surface 1.0 m, tip depth below it
    assert cmd[1] == pytest.approx(expected, abs=1e-9)
    assert ctl.phase == "drag"


@pytest.mark.req("FR-014-30")
def test_the_penetrate_phase_lowers_and_the_lift_phase_raises_the_boom() -> None:
    ctl = ScriptedDig(freeze_params(PARAMS))
    assert ctl.act(_obs(9.0, 0.9, 1.0))[1] == -1.0  # depth 0.1 < 0.4: penetrate, lower
    ctl.phase = "lift"
    assert ctl.act(_obs(9.0, 1.2, 1.0))[1] == 1.0  # clearance 0.2 < 0.7: lift, raise
