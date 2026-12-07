"""T-010-122: the C1 radar run writes the line-of-sight field of the wall sector at the scans as a field replay (pipeline environment).

Requirements: FR-010-49, FR-010-36, FR-016-42.

Oracles (none is the code under test): the closed form per pixel written out here from the radar module's geometry, los = weight x
(down-dip . unit line of sight) x (omega at the scan - omega at the first scan), with the event's own omega; the map of the last scan
(`sector_map`) which the last frame must equal; the scan grid of the event (`scan_times`); the Float32 tile and the replay check.

Expected API (module `pitstudio_pipeline.slope.c1_radar`):
    sector_frames(doc, sector, psi_deg, *, wavelength_mm, scan_min, range_m, every_scans) -> dict with `t_h` (F,), `scan_index` (F,),
        `los_mm` (F, pixels), `ambiguous` (pixels,) bool, `radar_position_m`; the frames are every `every_scans`-th scan counted back from the last
    frames_replay(frames, sector, *, site_origin_m, z0_m, scan_min, every_scans) -> Replay   (field tile, channels `los` in m and `ambiguous`)
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pitstudio_pipeline.slope import c1_radar
from test_t_010_121_c1_radar_run import _event, plane_dem, sector_of

from pitstudio.export import replay_shards as rs
from pitstudio.slope import radar

KW = {"wavelength_mm": 17.4, "scan_min": 6.0, "range_m": 1000.0}


@pytest.fixture(scope="module")
def world():
    doc = _event(2001320)
    s = sector_of(plane_dem(30.0))
    return doc, s, c1_radar.sector_frames(doc, s, 45, every_scans=3, **KW)


def test_frames_are_scans_of_the_event_ending_at_the_last_one(world):
    doc, s, f = world
    t = c1_radar.scan_times(doc, 6.0)
    idx = np.asarray(f["scan_index"])
    assert idx[-1] == len(t) - 1 and (np.diff(idx) == 3).all()
    assert np.array_equal(np.asarray(f["t_h"]), t[idx])  # the times are scan times, never between two scans
    assert np.asarray(f["los_mm"]).shape == (len(idx), s.positions.shape[0])


def test_every_frame_is_the_closed_form_per_pixel(world):
    doc, s, f = world
    t = c1_radar.scan_times(doc, 6.0)
    omega = c1_radar.event_omega(doc, t)
    peak = s.positions[s.peak_index]
    e = radar.los_unit_vectors(np.asarray(f["radar_position_m"]), s.positions)
    w = radar.gaussian_weight(s.positions, peak)
    c = np.einsum("nc,nc->n", s.dip, e)
    for row, k in enumerate(f["scan_index"]):
        assert np.allclose(np.asarray(f["los_mm"])[row], w * c * (omega[k] - omega[0]), rtol=0, atol=1e-9)


def test_the_last_frame_is_the_map_of_the_last_scan(world):
    doc, s, f = world
    m = c1_radar.sector_map(doc, s, 45, **KW)
    assert np.array_equal(np.asarray(f["los_mm"])[-1], np.asarray(m["los_mm"]))
    assert np.array_equal(np.asarray(f["ambiguous"]), np.asarray(m["ambiguous"], dtype=bool))


def test_one_scan_apart_starts_at_the_first_scan_with_no_displacement():
    doc = _event(2001320)
    s = sector_of(plane_dem(30.0))
    f = c1_radar.sector_frames(doc, s, 45, every_scans=1, **KW)
    assert f["scan_index"][0] == 0 and not np.asarray(f["los_mm"])[0].any()


def test_the_replay_is_a_valid_field_tile_in_the_site_frame(world):
    doc, s, f = world
    origin = (s.extent["x0"] - 100.0, s.extent["y0"] - 50.0)
    rep = c1_radar.frames_replay(f, s, site_origin_m=origin, z0_m=10.0, scan_min=6.0, every_scans=3)
    assert rep.manifest is None
    for header, payload in rep.shards:
        rs.check_shard(header, payload)
    h = rep.shards[0][0]
    assert h["kind"] == "field" and h["grid"] == {"width": s.nx, "height": s.ny}
    assert [c["name"] for c in h["channels"]] == ["los", "ambiguous"] and h["channels"][0]["unit"] == "m"
    assert abs(h["fps"] - 1.0 / (3 * 6.0 * 60.0)) < 1e-15
    assert h["bbox_m"]["min"][:2] == pytest.approx([100.0, 50.0]) and h["bbox_m"]["max"][:2] == pytest.approx([100.0 + s.nx * s.step_m, 50.0 + s.ny * s.step_m])
    dec = np.concatenate([rs.decode_field_shard(*sh) for sh in rep.shards])
    assert dec.shape[0] == len(f["scan_index"])
    for i in (0, s.peak_index, s.positions.shape[0] - 1):
        r, c = s.grid_index[i]  # row counted from the north edge
        want = np.asarray(f["los_mm"])[:, i] / 1000.0
        assert np.allclose(dec[:, s.ny - 1 - r, c, 0], want, atol=1e-7)
    wall = np.zeros((s.ny, s.nx), dtype=bool)
    wall[s.grid_index[:, 0], s.grid_index[:, 1]] = True
    assert np.isnan(dec[0, ::-1][~wall][:, 0]).all() and not np.isnan(dec[0, ::-1][wall][:, 0]).any()


def test_hostile_arguments_are_refused(world):
    doc, s, _ = world
    with pytest.raises(ValueError, match="every_scans"):
        c1_radar.sector_frames(doc, s, 45, every_scans=0, **KW)
    with pytest.raises(ValueError, match="every_scans"):
        c1_radar.sector_frames(doc, s, 45, every_scans=10**7, **KW)
