"""T-007-095 - FR-007-49: the A2 replay, the A1 truck replay with the energy each drivetrain has drawn along the route travelled.

Oracles (none is the code under test): hand arithmetic on a two-node network (path lengths, the loaded and empty legs read from the
recorded events as in T-007-094); the wheel-force law written out here, F = m g (rr + grade) per segment of length L with small-angle
resistance, divided by the drivetrain efficiency (the constants are given explicitly, so no knowledge row is read); the affine decoder of
DC-018-03 and the replay check of FR-016-43.

Expected API (module `pitstudio_pipeline.haulage.replay_shard`): `PathExtra(channels, cumulative, reset_at_start=True)` where
`cumulative(line, loaded) -> (n_vertices, k) array` is the value accumulated at each vertex of a route polyline from 0 at its first vertex;
`truck_positions(bundle, cyclelog, times, extra=None)` returns (frames, trucks, 4 + k): the extra value at a time is the sum over the
completed legs plus the share of the leg being travelled (by arc length); `build_replay(..., extra=None)` writes the channels after
`loaded` and, with `reset_at_start`, counts them from the first frame.
Module `pitstudio_pipeline.haulage.a2_replay`: `energy_path(truck, rr_pct, constants=None) -> PathExtra` with the channels
`energy_diesel_kwh` and `energy_bev_kwh`.
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "support"))
from pitstudio_pipeline.haulage.a2_replay import energy_path
from pitstudio_pipeline.haulage.replay_shard import PathExtra, ReplayError, build_replay, truck_positions

from pitstudio.export import replay_shards as rs  # noqa: F401  (the shared checker)

A, B = [0.0, 0.0, 0.0], [100.0, 0.0, 10.0]
LEN_AB = math.hypot(100.0, 10.0)
SOLVER = {"name": "minehaulsim", "version": "0.12.1"}


def bundle():
    nodes = [{"id": 1, "kind": "face", "pos_m": A}, {"id": 2, "kind": "dump", "pos_m": B}]
    segs = [{"id": 1, "a": 1, "b": 2, "polyline_m": [A, B]}]
    return {
        "network": {"nodes": nodes, "segments": segs},
        "fleet": [{"id": 1, "truck_class": "X", "start_loader": 1}],
        "horizon_s": 100.0,
    }


def ev(t, event, node):
    return {"t_s": float(t), "truck": 1, "node": node, "event": event, "payload_t": 0.0}


EVENTS = [ev(0, "load", 1), ev(10, "haul", 1), ev(30, "dump", 2), ev(40, "return", 2), ev(60, "load", 1)]


def length_times(loaded_factor: float = 3.0, empty_factor: float = 1.0):
    def cumulative(line, loaded):
        seg = np.linalg.norm(np.diff(line, axis=0), axis=1)
        return (np.concatenate([[0.0], np.cumsum(seg)]) * (loaded_factor if loaded else empty_factor))[:, None]

    return PathExtra(channels=[("path_energy", "1")], cumulative=cumulative)


def test_the_extra_value_accumulates_along_the_legs_and_stands_still_at_a_node():
    times = np.array([0, 10, 20, 30, 35, 40, 50, 60, 70], dtype=float)
    out = truck_positions(bundle(), EVENTS, times, extra=length_times())
    assert out.shape == (9, 1, 5)
    loaded_leg, back_leg = 3.0 * LEN_AB, 1.0 * LEN_AB
    want = [0, 0, 0.5 * loaded_leg, loaded_leg, loaded_leg, loaded_leg, loaded_leg + 0.5 * back_leg, loaded_leg + back_leg, loaded_leg + back_leg]
    assert out[:, 0, 4].tolist() == pytest.approx(want)
    assert out[:, 0, :4].shape == truck_positions(bundle(), EVENTS, times).shape[:2] + (4,)


def test_without_extra_the_result_is_the_a1_result_unchanged():
    times = np.array([0, 5, 20, 45, 70], dtype=float)
    assert truck_positions(bundle(), EVENTS, times).shape == (5, 1, 4)


def test_the_replay_counts_the_extra_channels_from_the_first_frame_and_checks():
    rep = build_replay(
        bundle(), EVENTS, t0_s=20.0, window_s=40.0, fps=1.0, seed=0, solver=SOLVER, extra=length_times()
    )
    rs.check_replay(rep.manifest, rep.shards)
    header, payload = rep.shards[0]
    assert [c["name"] for c in header["channels"]] == ["x", "y", "z", "loaded", "path_energy"]
    assert len(payload) == 41 * 1 * 5 * 2
    dec = rs.decode_item_shard(header, payload)
    loaded_leg, back_leg = 3.0 * LEN_AB, 1.0 * LEN_AB
    step = (header["channels"][4]["max"] - header["channels"][4]["min"]) / 65535.0
    assert abs(dec[0, 0, 4]) <= step  # counted from the window start
    assert abs(dec[10, 0, 4] - 0.5 * loaded_leg) <= step  # t = 30: the loaded leg is done (t=20 was half way)
    assert abs(dec[-1, 0, 4] - (loaded_leg + back_leg - 0.5 * loaded_leg)) <= step


def test_a_non_finite_or_misshapen_extra_is_refused():
    bad = PathExtra(channels=[("e", "1")], cumulative=lambda line, loaded: np.full((len(line), 1), np.nan))
    with pytest.raises(ReplayError, match="finite"):
        truck_positions(bundle(), EVENTS, np.array([0.0, 20.0]), extra=bad)
    short = PathExtra(channels=[("e", "1"), ("f", "1")], cumulative=lambda line, loaded: np.zeros((len(line), 1)))
    with pytest.raises(ReplayError, match="shape"):
        truck_positions(bundle(), EVENTS, np.array([0.0, 20.0]), extra=short)


CONSTANTS = {
    "g": 9.81,
    "eta_diesel": 0.4,
    "eta_electric": 0.9,
    "eta_drive": 0.8,
    "eta_regen": 0.6,
    "fuel_energy_density_j_per_m3": 3.6e10,
    "diesel_co2_kg_per_m3": 2700.0,
}
TRUCK = {"empty_mass_t": 100.0, "payload_t": 100.0}


def hand_energy_j(mass_kg, rr, grade, length):
    return mass_kg * CONSTANTS["g"] * (rr + grade) * length


def test_the_energy_path_is_the_wheel_force_law_over_each_segment_per_drivetrain():
    line = np.array([[0.0, 0.0, 0.0], [100.0, 0.0, 0.0], [200.0, 0.0, 10.0]])
    extra = energy_path(TRUCK, 2.0, constants=CONSTANTS)
    assert [c[0] for c in extra.channels] == ["energy_diesel_kwh", "energy_bev_kwh"]
    cum = extra.cumulative(line, True)
    assert cum.shape == (3, 2) and cum[0].tolist() == [0.0, 0.0]
    m = 200_000.0
    seg2 = math.hypot(100.0, 10.0)
    flat = hand_energy_j(m, 0.02, 0.0, 100.0)
    climb = hand_energy_j(m, 0.02, 0.10, seg2)
    kwh = 3.6e6
    assert cum[1, 0] == pytest.approx(flat / 0.4 / kwh, rel=1e-9) and cum[1, 1] == pytest.approx(flat / 0.8 / kwh, rel=1e-9)
    assert cum[2, 0] == pytest.approx((flat + climb) / 0.4 / kwh, rel=1e-9)
    assert cum[2, 1] == pytest.approx((flat + climb) / 0.8 / kwh, rel=1e-9)
    empty = extra.cumulative(line, False)
    m0 = 100_000.0
    assert empty[2, 0] == pytest.approx((hand_energy_j(m0, 0.02, 0.0, 100.0) + hand_energy_j(m0, 0.02, 0.10, seg2)) / 0.4 / kwh, rel=1e-9)


def test_a_battery_truck_regenerates_on_the_way_down_and_a_diesel_truck_does_not():
    down = np.array([[0.0, 0.0, 0.0], [100.0, 0.0, -20.0]])
    cum = energy_path(TRUCK, 2.0, constants=CONSTANTS).cumulative(down, True)
    assert cum[1, 1] < 0.0
    assert cum[1, 0] >= 0.0


def test_the_energy_path_refuses_a_bad_truck():
    with pytest.raises(ValueError):
        energy_path({"empty_mass_t": 0.0, "payload_t": 100.0}, 2.0, constants=CONSTANTS).cumulative(
            np.array([[0.0, 0.0, 0.0], [10.0, 0.0, 0.0]]), True
        )
