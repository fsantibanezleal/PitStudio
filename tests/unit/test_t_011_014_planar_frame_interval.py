"""Planar generator, frame interval (T-011-014, FR-011-02, FR-011-03; gns-stability): the frames of a rollout are taken
every `steps_per_frame` solver steps, so the connectivity radius can exceed the per-frame grain displacement.

The published GNS rule (Sanchez-Gonzalez et al. 2020, arXiv:2002.09405; Choi and Kumar 2023, arXiv:2305.05218): the
connectivity radius must exceed the distance a particle moves in one step, or a particle crosses a wall or a neighbour
unseen. In gns-rollouts-v2 the 99th percentile of the per-frame displacement of the grains (training split) is 2.245 d
(collapse), 3.31 d (pile) and 3.095 d (dump) against R = 2.5 d. Taking a frame every 140 solver steps instead of 420
divides the displacement per frame by three: 2.245 / 3 = 0.75 d, 3.31 / 3 = 1.10 d, 3.095 / 3 = 1.03 d, each below
R / 2 = 1.25 d.

Oracles by hand: the default is 420 steps (6 graph launches of 70); 140 steps is a third of the frame interval; the rest
condition keeps its physical length (3 frames of 420 steps = 1260 solver steps), so 140-step frames need 9 static
frames and 210-step frames need 6; a frame interval that is not a whole number of graph launches (a multiple of 70) is
refused, because the CUDA graph advances 70 steps at a time.
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "studio" / "src"))

from pitstudio_studio.physics.planar import engine, generate, space  # noqa: E402
from pitstudio_studio.physics.planar.__main__ import build_parser  # noqa: E402

BASE = space.SimConfig(1.0, 0.5)
THIRD = space.SimConfig(1.0, 0.5, steps_per_frame=140)


@pytest.mark.req("FR-011-03")
def test_011_the_default_frame_is_420_solver_steps_and_a_third_of_it_is_140() -> None:
    assert BASE.steps_per_frame == 420 == space.STEPS_PER_FRAME
    assert BASE.frame_dt == pytest.approx(420 * BASE.dt, rel=1e-12)
    assert THIRD.frame_dt == pytest.approx(140 * BASE.dt, rel=1e-12)
    assert THIRD.frame_dt == pytest.approx(BASE.frame_dt / 3.0, rel=1e-12)
    assert THIRD.dt == BASE.dt  # the contact law and its step are unchanged


@pytest.mark.req("FR-011-10")
def test_011_the_rest_window_keeps_its_physical_length_when_the_frames_are_closer() -> None:
    assert BASE.rest_frames == space.REST_FRAMES == 3
    assert THIRD.rest_frames == 9
    assert space.SimConfig(1.0, 0.5, steps_per_frame=210).rest_frames == 6
    assert THIRD.rest_frames * THIRD.frame_dt == pytest.approx(BASE.rest_frames * BASE.frame_dt, rel=1e-12)


@pytest.mark.req("FR-011-03")
@pytest.mark.parametrize("bad", [0, -70, 100, 421, 70.0, True, "140"])
def test_011_a_frame_that_is_not_a_whole_number_of_graph_launches_is_refused(bad) -> None:
    with pytest.raises(ValueError, match="steps_per_frame"):
        space.SimConfig(1.0, 0.5, steps_per_frame=bad)


@pytest.mark.req("FR-011-03")
def test_011_a_feed_records_frames_one_frame_interval_apart_and_rests_on_the_longer_window() -> None:
    p = {"x_p_D": 0.0, "z_o_D": 12.0, "w_o_D": 10.0, "n": 24}
    (res,) = engine.simulate_feed(
        "pile-formation", [{"p": p, "seed": 1, "geom_seed": 1}], engine.NoPacer(), THIRD, "cpu", t_cap=2.0
    )
    assert res["status"] == "rest"
    times = np.asarray(res["frame_times"], dtype=np.float64)
    assert len(times) > THIRD.rest_frames
    assert np.diff(times) == pytest.approx(np.full(len(times) - 1, THIRD.frame_dt), rel=1e-6)
    tail = res["frames"][-(THIRD.rest_frames + 1) :]
    assert tail.shape[0] == THIRD.rest_frames + 1  # the judge needed the 9 static frames, not 3


@pytest.mark.req("FR-011-03")
def test_011_the_generate_command_takes_the_frame_interval_and_passes_it_on() -> None:
    parser = build_parser()
    default = parser.parse_args(["generate", "--out", "x", "--mu-r", "1.0", "--mu-s", "0.5"])
    assert default.steps_per_frame == 420
    third = parser.parse_args(["generate", "--out", "x", "--mu-r", "1.0", "--mu-s", "0.5", "--steps-per-frame", "140"])
    assert third.steps_per_frame == 140
    assert generate.RunArgs(out=Path("x"), mu_r=1.0, mu_s=0.5, steps_per_frame=140).steps_per_frame == 140
    assert generate.RunArgs(out=Path("x"), mu_r=1.0, mu_s=0.5).steps_per_frame == 420


@pytest.mark.req("FR-011-03")
def test_011_a_dataset_is_never_resumed_with_another_frame_interval() -> None:
    state = generate.new_state(THIRD)
    assert state["steps_per_frame"] == 140
    generate.check_frame_interval(state, THIRD)  # the same interval: no error
    with pytest.raises(SystemExit, match="steps_per_frame"):
        generate.check_frame_interval(state, BASE)
    old = generate.new_state(BASE)
    old.pop("steps_per_frame")  # a state written before this field existed holds 420-step frames
    generate.check_frame_interval(old, BASE)
    with pytest.raises(SystemExit, match="steps_per_frame"):
        generate.check_frame_interval(old, THIRD)
