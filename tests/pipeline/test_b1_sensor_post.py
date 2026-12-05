# ruff: noqa: E501, PT018
"""Case B1 sensor post stage: the dust arms, the metrics and the lidar-versus-radar verdict on synthetic clean shards.

Oracles (hand calculations, none of them the code under test): with no dust every face point is kept; at T1 = 0.5 a
diffuse return at the layer end keeps with probability (tau_floor - tau) / (tau_floor - tau_on) with tau_floor = -ln 0.06,
tau_on = 0.3216 (spec 013 FR-013-12) so a 600-point face still has far more than 3 points kept; at T1 = 0.02 every diffuse
return is beyond its floor and is dropped, while a retroreflective return (floor -ln 0.02) at the front face, which is
closer than the layer end, keeps a fraction (3.912 - tau) / 3.5904; the leading edge of the dust is at the layer start
(5 m); radar scores are the same at every level (FR-013-24); the detection range of a fully detected sweep is the
lower edge of its last 5 m bin (150 m) and the TTC margin at 40 km/h is 150 / (40 / 3.6) - 3 = 10.5 s.

Requirements: FR-013-11 to FR-013-14, FR-013-24, FR-013-36, FR-013-37, SC-013-04.
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "_sensor_kit"))
import b1_kit as kit  # noqa: E402

from pitstudio.sensors import b1_post as post  # noqa: E402


def _levels() -> list[dict]:
    return post.grid_levels()


def _run(tmp_path: Path, target: str = "light-vehicle", radar: bool = True):
    enc = kit.encounter(target)
    s1 = post.Run(kit.write_s1(tmp_path / f"s1-{target}", enc))
    s4a = post.Run(kit.write_s4a(tmp_path / f"s4a-{target}", enc)) if radar else None
    return s1, s4a


def test_the_run_reads_its_frames_and_the_sensor_origin(tmp_path: Path) -> None:
    s1, _ = _run(tmp_path, radar=False)
    frames = s1.frames("rotary-64")
    assert [f["frame"] for f in frames] == list(range(29)) and frames[0]["beams_emitted"] == 115200
    origin = s1.origin("rotary-64", 0)
    assert origin[0] == pytest.approx(
        s1.box.centre[0] - 150.0, abs=1e-6
    )  # the sweep starts 150 m before the target centre
    assert s1.has_sensor("rotary-64") and not s1.has_sensor("solid-state-120")


def test_a_missing_or_fixture_run_is_refused_by_name(tmp_path: Path) -> None:
    with pytest.raises(post.PostError, match=r"shard-index\.json is missing"):
        post.Run(tmp_path)
    s1, _ = _run(tmp_path, radar=False)
    import json

    p = s1.folder / "shard-index.json"
    d = json.loads(p.read_text(encoding="utf-8"))
    d["fixture"] = True
    p.write_text(json.dumps(d), encoding="utf-8")
    with pytest.raises(post.PostError, match="fixture"):
        post.Run(s1.folder)


def test_without_dust_every_frame_detects_and_the_range_and_margin_are_the_hand_values(tmp_path: Path) -> None:
    s1, s4a = _run(tmp_path)
    a = post.analyse_target(s1, s4a, _levels())
    clear = a["sensors"]["rotary-64"]["pd"]["T1"]
    assert clear["pd"] == 1.0 and clear["points"] == pytest.approx(600.0) and clear["dust_per_1e4"] == 0.0
    assert post.r_det(a, "rotary-64", "T1") == 150.0
    assert post.ttc_margin(a, "rotary-64", "T1", 40.0) == pytest.approx(150.0 / (40.0 / 3.6) - 3.0, abs=1e-9)


def test_a_diffuse_target_is_lost_in_heavy_dust_and_a_retroreflective_one_is_not(tmp_path: Path) -> None:
    lv, lv_radar = _run(tmp_path)
    person, person_radar = _run(tmp_path, "person-vest")
    a_lv, a_p = post.analyse_target(lv, lv_radar, _levels()), post.analyse_target(person, person_radar, _levels())
    assert a_lv["sensors"]["rotary-64"]["pd"]["T0.5"]["pd"] == 1.0  # keeps about 85 % of 600 points
    # the front face is closer than the target centre the layer ends at: tau_front = 3.912 (R - 2.64 - 5) / (R - 5) is below the
    # diffuse floor 2.8134 only for R < 14.1 m (R = 10: 1.85), so beyond 15 m every diffuse return is dropped at T1 = 0.02
    bins = a_lv["sensors"]["rotary-64"]["metrics"]["bins"]
    far = [b for b in bins if b["level"] == "T0.02" and b["bin_lo_m"] >= 15.0]
    assert far and all(b["p_d"] == 0.0 for b in far)
    pd_diffuse = a_lv["sensors"]["rotary-64"]["pd"]["T0.02"]["pd"]
    assert pd_diffuse <= 0.1  # only the 10 m frame detects (1 of 19 frames within the 100 m range)
    # a retroreflective face keeps (3.912 - tau_front) / 3.5904 of its points; with a 0.25 m depth that is a few points at 50 m
    assert a_p["sensors"]["rotary-64"]["pd"]["T0.02"]["pd"] > 0.3 > pd_diffuse


def test_dust_returns_appear_with_dust_and_not_without(tmp_path: Path) -> None:
    s1, s4a = _run(tmp_path)
    a = post.analyse_target(s1, s4a, _levels())
    pd = a["sensors"]["rotary-64"]["pd"]
    # the layer ends at the target, so tau never exceeds -ln T1: no dust return before tau_on = 0.3216 (T1 = 0.725), i.e. none at 0.74
    assert pd["T1"]["dust_per_1e4"] == 0.0 and pd["T0.9"]["dust_per_1e4"] == 0.0 and pd["T0.74"]["dust_per_1e4"] == 0.0
    assert pd["T0.5"]["dust_per_1e4"] > 0.0  # two echoes: a dust return on every return past tau_on
    assert pd["T0.02"]["dust_per_1e4"] >= pd["T0.3"]["dust_per_1e4"] >= pd["T0.5"]["dust_per_1e4"]


def test_radar_does_not_depend_on_dust_and_the_verdict_follows_the_decision_rule(tmp_path: Path) -> None:
    s1, s4a = _run(tmp_path)
    a = post.analyse_target(s1, s4a, _levels())
    radar = a["sensors"][post.RADAR]["pd"]
    assert len({(v["pd"], v["points"]) for v in radar.values()}) == 1 and radar["T1"]["pd"] == 1.0
    verdict = a["verdict"]["rotary-64"]
    assert verdict["T1"]["verdict"] == "no significant difference"  # both detect every frame
    assert verdict["T0.02"]["verdict"] == "radar better"  # lidar 0, radar 1 on every paired frame
    assert verdict["T0.02"]["label"] == "radar dust immunity assumed (UNVERIFIED)"
    assert verdict["T0.02"]["n"] == sum(1 for r in s1.gt["ranges_m"] if r <= post.RADAR_MAX_RANGE_M)
    assert post.r_det(a, post.RADAR, "T0.02") == 95.0  # frames at most 100 m: bin 95 to 100 is the last with detections


def test_the_c3_arm_turns_concentrations_into_optical_depth_with_the_assumed_coefficient(tmp_path: Path) -> None:
    levels = post.c3_levels({"mean": 301.3, "scale": 5800.0, "map maximum": 30210.0})
    assert [lv["ug_m3"] for lv in levels] == [301.3, 5800.0, 30210.0]
    r = np.array([5.0, 55.0, 105.0, 205.0])
    tau = post.tau_of(levels[1], r, 50.0)
    np.testing.assert_allclose(tau, post.K_EXT_M2_PER_G * 5800.0e-6 * np.array([0.0, 50.0, 100.0, 200.0]), rtol=1e-12)
    s1, s4a = _run(tmp_path)
    a = post.analyse_target(s1, s4a, post.grid_levels() + levels)
    cell = a["sensors"]["rotary-64"]["pd"]
    assert cell["C301.3"]["pd"] == 1.0 and cell["C301.3"]["dust_per_1e4"] == 0.0  # tau stays below 0.3216 within 100 m
    assert (
        cell["C30210"]["points"] < 0.6 * cell["C301.3"]["points"]
    )  # the map maximum removes over 40 % of the diffuse points (327 of 600 kept on average within 100 m)
    assert cell["C30210"]["dust_per_1e4"] > cell["C5800"]["dust_per_1e4"] > 0.0


def test_the_analysis_is_deterministic_for_its_seed(tmp_path: Path) -> None:
    s1, s4a = _run(tmp_path)
    one = post.analyse_target(s1, s4a, _levels())
    two = post.analyse_target(s1, s4a, _levels())
    assert one["sensors"]["rotary-64"]["pd"] == two["sensors"]["rotary-64"]["pd"]


def test_the_wilson_interval_by_hand() -> None:
    lo, hi = post.wilson(8, 10)
    assert (lo, hi) == (
        pytest.approx(0.4902, abs=2e-4),
        pytest.approx(0.9433, abs=2e-4),
    )  # the textbook value for 8 of 10
    assert post.wilson(0, 0) == (0.0, 1.0)
