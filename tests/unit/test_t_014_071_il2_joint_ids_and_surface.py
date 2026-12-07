# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: E501
"""T-014-071: the IL-2 task reads the joints of the loaded excavator asset by name and its terrain lookup never indexes outside the profile.

Requirements: FR-014-15, FR-014-16, FR-014-10.

Spec: FR-014-15 (joint positions, velocities and torques of swing, boom, stick and bucket, in that order) and FR-014-16 (four joint-velocity
commands) need the task to map its four joints to the joint ids of the loaded asset by NAME, never by position, and a joint name the asset
lacks must fail at task build with that name, before any CUDA work. FR-014-10 (a non-finite value ends the episode as `invalid_value`) needs
the terrain lookup, which every state read goes through, to return a value for a tip radius at or beyond the end of the profile and for a
non-finite radius: the first GPU training run of the task died in a device-side assert ("scatter gather kernel index out of bounds", gather
of the profile heights) at its first state read of the 3072 environments.

Oracle: (1) `resolve_joint_ids` on hand-written name lists (permuted asset order, a missing name, a duplicate); (2) the joint names the
loaded procedural excavator USD reports, compared with the names of the ids the task uses, in a CPU child process of the Isaac Lab environment
(`pitstudio_isaaclab.il2_checks`); (3) the lookup on an affine profile h = 2 x + 1 (exact by hand) at radii 0, 7.3, 14.9, 15.0, beyond the end,
infinite and NaN; (4) 20 random-action steps of 8 CPU environments run without an exception and with finite observations.

Expected API: `pitstudio_isaaclab.joints.resolve_joint_ids(asset_names, wanted) -> list[int]` (ids in the order of `wanted`; ValueError naming
every missing or duplicated joint); `python -m pitstudio_isaaclab.il2_checks --envs N --steps K` prints one JSON object with asset_joint_names,
joint_ids, names_by_ids, joints_wanted, surface{error, values, affine_max_error} and smoke{error, obs_finite, obs_dim}.
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "support"))
sys.path.insert(0, str(ROOT / "studio" / "isaaclab" / "src"))
import il_gpu_kit as kit  # noqa: E402


@pytest.fixture(scope="module")
def checks() -> dict:
    return kit.run_module("il2_checks", "--envs", "8", "--steps", "20", timeout=900)


@pytest.mark.req("FR-014-15")
def test_resolve_joint_ids_follows_the_requested_order_not_the_asset_order() -> None:
    from pitstudio_isaaclab.joints import resolve_joint_ids

    assert resolve_joint_ids(["bucket", "swing", "stick", "boom"], ("swing", "boom", "stick", "bucket")) == [1, 3, 2, 0]
    assert resolve_joint_ids(["swing", "boom", "stick", "bucket", "extra"], ("bucket", "swing")) == [3, 0]


@pytest.mark.req("FR-014-15")
def test_a_joint_name_the_asset_lacks_fails_with_its_name() -> None:
    from pitstudio_isaaclab.joints import resolve_joint_ids

    with pytest.raises(ValueError, match="stick"):
        resolve_joint_ids(["swing", "boom", "bucket"], ("swing", "boom", "stick", "bucket"))
    with pytest.raises(ValueError, match="bucket.*stick|stick.*bucket"):
        resolve_joint_ids(["swing", "boom"], ("swing", "boom", "stick", "bucket"))


@pytest.mark.req("FR-014-15")
def test_a_duplicate_joint_name_in_the_asset_or_the_request_is_refused() -> None:
    from pitstudio_isaaclab.joints import resolve_joint_ids

    with pytest.raises(ValueError, match="boom"):
        resolve_joint_ids(["swing", "boom", "boom", "bucket"], ("swing", "boom"))
    with pytest.raises(ValueError, match="swing"):
        resolve_joint_ids(["swing", "boom"], ("swing", "swing"))


@pytest.mark.req("FR-014-15")
def test_every_joint_id_of_the_task_names_the_joint_it_stands_for_on_the_loaded_asset(checks: dict) -> None:
    assert checks["joints_wanted"] == ["swing", "boom", "stick", "bucket"]
    assert len(checks["joint_ids"]) == 4 and len(set(checks["joint_ids"])) == 4
    assert all(0 <= i < len(checks["asset_joint_names"]) for i in checks["joint_ids"]), checks["joint_ids"]
    assert checks["names_by_ids"] == checks["joints_wanted"]


@pytest.mark.req("FR-014-10")
def test_the_terrain_lookup_never_indexes_outside_the_profile(checks: dict) -> None:
    s = checks["surface"]
    assert s["error"] is None, s["error"]  # radius 15.0 m = the last cell edge: i + 1 must not leave the 151 cells; inf and NaN must not either
    assert len(s["values"]) == len(s["radii"])
    assert s["affine_max_error"] < 1e-4  # inside the profile the lookup is the exact linear interpolation


@pytest.mark.req("FR-014-10")
def test_the_terrain_lookup_beyond_the_ends_holds_the_end_cell_and_nan_is_finite(checks: dict) -> None:
    s = checks["surface"]
    assert s["error"] is None, s["error"]
    by_radius = dict(zip(s["radii"], s["values"], strict=True))
    end = 2.0 * 15.0 + 1.0
    for key in ("15.0", "15.01", "20.0", "1000000.0", "inf"):
        assert by_radius[key] == pytest.approx(end, abs=1e-4), key
    for key in ("-3.0", "-inf"):
        assert by_radius[key] == pytest.approx(1.0, abs=1e-4), key
    assert math.isfinite(by_radius["nan"])


@pytest.mark.req("FR-014-16")
def test_twenty_random_steps_of_eight_cpu_environments_run_with_finite_observations(checks: dict) -> None:
    m = checks["smoke"]
    assert m["error"] is None, m["error"]
    assert m["obs_finite"] is True
    assert m["obs_dim"] == 46
