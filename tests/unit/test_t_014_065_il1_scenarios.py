# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: E501
"""T-014-065: the per-seed IL-1 scenario table (randomisation sample, light-vehicle paths and their timing).

Requirements: FR-014-13, FR-014-14, FR-014-32.

Spec: specs/014-robot-learning/spec.md FR-014-13 (per-episode randomisation from the derived seed), FR-014-14 (0 to 3 light vehicles
at 20 to 40 km/h on paths that conflict with the route; the evaluation seed set holds exactly 25 episodes each with 0, 1, 2 and 3
light vehicles) and FR-014-32 (the same seeds for the policy and its baseline: a pure function of the seed). The spec fixes the paths
and the speeds but not when a light vehicle enters; this task fixes it (declared in `il1_seed_table`): a light vehicle appears so that it
reaches the middle of its path when a truck at `nominal_speed` would be at the conflict arc length, plus a uniform jitter of +-3 s.

Oracle: the reference samplers (`sample_il1`, `light_vehicle_scenario`, `eval_light_vehicle_counts`) called one by one; the arithmetic of
the entry time by hand on a straight route.

Expected API of the implementation (module `pitstudio.robots.scenario`):
    Il1SeedTable: frozen dataclass of numpy arrays, one row per seed: seeds (S,) int64, payload (S,), rolling_resistance (S,), friction
        (S,), wet (S,) bool, delay_steps (S,) int64, n_lv (S,) int64, lv_waypoints (S, 3, K, 2) float64 (padded with the last waypoint),
        lv_n_waypoints (S, 3) int64 (0 for an absent vehicle), lv_speed (S, 3) m/s, lv_start_s (S, 3) seconds after the episode start
    il1_seed_table(seeds, route_xy, randomisation, *, lv_counts=None, nominal_speed=6.0) -> Il1SeedTable
        lv_counts: the light-vehicle count of each seed (evaluation: `eval_light_vehicle_counts`); None draws it uniformly from 0..3
        as a pure function of the seed; ValueError for an empty or duplicated seed list, a count outside 0..3 or a bad length
"""

from __future__ import annotations

import numpy as np
import pytest

from pitstudio.robots.episodes import eval_light_vehicle_counts, light_vehicle_scenario
from pitstudio.robots.randomise import sample_il1
from pitstudio.robots.scenario import Il1SeedTable, il1_seed_table

ROUTE = np.stack([np.linspace(0.0, 250.0, 101), np.zeros(101)], axis=1)
BLOCK = {"payload_fraction": [0, 1], "rolling_resistance_pct": [2, 8], "friction_dry": [0.55, 0.75], "friction_wet": [0.25, 0.45], "wet_probability": 0.5, "actuator_delay_steps": [0, 3]}


def test_the_sample_columns_equal_the_reference_sampler_seed_by_seed() -> None:
    seeds = [11, 12, 13, 99999]
    t = il1_seed_table(seeds, ROUTE, BLOCK, lv_counts=[0, 1, 2, 3])
    assert isinstance(t, Il1SeedTable)
    for i, seed in enumerate(seeds):
        ref = sample_il1(seed, 0, BLOCK)
        assert t.payload[i] == ref.payload_fraction
        assert t.rolling_resistance[i] == ref.rolling_resistance
        assert t.friction[i] == ref.friction
        assert bool(t.wet[i]) is ref.wet
        assert t.delay_steps[i] == ref.actuator_delay_steps


def test_the_light_vehicle_paths_are_those_of_the_reference_scenario_and_absent_vehicles_are_zero() -> None:
    t = il1_seed_table([5, 6], ROUTE, BLOCK, lv_counts=[2, 0])
    ref = light_vehicle_scenario(5, 2, ROUTE)
    assert list(t.lv_n_waypoints[0]) == [len(ref[0].waypoints), len(ref[1].waypoints), 0]
    for j in range(2):
        assert np.allclose(t.lv_waypoints[0, j, : len(ref[j].waypoints)], ref[j].waypoints)
        assert t.lv_speed[0, j] == pytest.approx(ref[j].speed_kmh / 3.6)
    assert list(t.lv_n_waypoints[1]) == [0, 0, 0]
    assert t.n_lv.tolist() == [2, 0]


def test_the_waypoint_padding_repeats_the_last_waypoint() -> None:
    t = il1_seed_table([5], ROUTE, BLOCK, lv_counts=[1])
    n = t.lv_n_waypoints[0, 0]
    assert np.allclose(t.lv_waypoints[0, 0, n:], t.lv_waypoints[0, 0, n - 1])


def test_the_entry_time_puts_the_light_vehicle_at_the_conflict_when_a_nominal_truck_gets_there() -> None:
    for seed in (21, 22, 23, 24, 25, 26):
        t = il1_seed_table([seed], ROUTE, BLOCK, lv_counts=[1], nominal_speed=6.0)
        wp = t.lv_waypoints[0, 0, : t.lv_n_waypoints[0, 0]]
        seg = np.hypot(*np.diff(wp, axis=0).T)
        path_len = float(seg.sum())
        cum = np.concatenate([[0.0], np.cumsum(seg)])
        k = int(np.searchsorted(cum, 0.5 * path_len, side="right")) - 1
        mid = wp[k] + (0.5 * path_len - cum[k]) / seg[k] * (wp[k + 1] - wp[k])
        s_conf = float(mid[0])  # the route is the x axis, so the conflict arc length is x
        expected = s_conf / 6.0 - 0.5 * path_len / t.lv_speed[0, 0]
        assert t.lv_start_s[0, 0] >= 0.0
        assert max(0.0, expected - 3.0) - 1e-9 <= t.lv_start_s[0, 0] <= max(0.0, expected + 3.0) + 1e-9


def test_the_table_is_a_pure_function_of_the_seeds_and_the_evaluation_mix_is_25_each() -> None:
    seeds = list(range(1_000_000, 1_000_100))
    counts = eval_light_vehicle_counts(1_000_000)
    a = il1_seed_table(seeds, ROUTE, BLOCK, lv_counts=counts)
    b = il1_seed_table(seeds, ROUTE, BLOCK, lv_counts=counts)
    assert np.array_equal(a.lv_waypoints, b.lv_waypoints)
    assert np.array_equal(a.lv_start_s, b.lv_start_s)
    assert [int((a.n_lv == k).sum()) for k in range(4)] == [25, 25, 25, 25]


def test_the_default_count_is_drawn_per_seed_and_covers_zero_to_three() -> None:
    t = il1_seed_table(list(range(400)), ROUTE, BLOCK)
    assert set(t.n_lv.tolist()) == {0, 1, 2, 3}
    again = il1_seed_table(list(range(400)), ROUTE, BLOCK)
    assert np.array_equal(t.n_lv, again.n_lv)


@pytest.mark.parametrize(("seeds", "counts"), [([], None), ([1, 1], None), ([1, 2], [0]), ([1], [4]), ([1], [-1])])
def test_hostile_seed_lists_and_counts_are_refused(seeds: list[int], counts: list[int] | None) -> None:
    with pytest.raises(ValueError):
        il1_seed_table(seeds, ROUTE, BLOCK, lv_counts=counts)
