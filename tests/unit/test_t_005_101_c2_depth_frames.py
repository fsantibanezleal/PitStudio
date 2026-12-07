"""T-005-101 - FR-005-59: the C2 breach run records depth frames equal to the solver state and its volume.

Oracles: (1) the triangular hydrograph of FR-005-31 integrated by hand, V(t) = Q_p t^2 / (2 t_p) up to the peak time t_p = V / Q_p, so
the first frame of a breach inland of every boundary holds exactly the released volume; (2) the solver's own domain volume of the
series at each snapshot; (3) recording is passive: a run with frames and a run without end on the same maps, KPIs and series;
(4) the orientation of the field is rows ascending in y from the south edge, so the cell of the deepest water of the first frame
is the breach cell, whose row follows from the breach y (hand arithmetic on the cell size); (5) the shard check of FR-016-43.

Expected public API (module `pitstudio_studio.physics.c2_breach`):

    run_scenario(terrain, sc, run, pit, device, guard=None, frames=False): with frames=True the result holds
        "frames": {"t_s": (F,) float, "depth_m": (F, ny, nx) float32}, F = 1 + the number of snapshots (frame 0 is the dry initial state)
    field_replay(result, terrain, *, site_origin_m, z0_m, stem) -> Replay   (kind field, channel depth in m, fps = 1 / snapshot)
        x, y of `bbox_m` in the site frame (UTM metres minus `site_origin_m`), z of it the bed elevation minus `z0_m`
    run_c2(...): a recipe key `replay: {scenarios: [ids], site_origin_m: [E, N], z0_m: z}` writes
        shards/c2-<id>-<n>.json|bin for each listed scenario and lists them in the summary under "replay"
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "studio" / "src"))
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests" / "unit"))

from pitstudio_studio.physics import c2_breach  # noqa: E402
from test_c2_breach_run import SIZE, X0, Y0, recipe, write_terrain  # noqa: E402

from pitstudio.export import replay_shards as rs  # noqa: E402


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    root = tmp_path_factory.mktemp("c2f")
    write_terrain(root)
    rec = recipe()
    run = dict(rec["run"])
    terrain = c2_breach.prepare_terrain(root / rec["dem"], rec["window"], float(run["cell_m"]), 0.95)
    pit = c2_breach.pit_mask(root / rec["pit_outline"], rec["pit_outline_origin_m"], terrain)
    sc = rec["scenarios"][0]
    plain = c2_breach.run_scenario(terrain, sc, run, pit, "cpu")
    framed = c2_breach.run_scenario(terrain, sc, run, pit, "cpu", frames=True)
    return root, rec, terrain, pit, plain, framed


def test_recording_frames_does_not_change_the_result(world):
    _, _, _, _, plain, framed = world
    assert plain["kpi"] == framed["kpi"]
    assert plain["series"] == framed["series"]
    assert plain["steps"] == framed["steps"]
    for k in ("max_depth_m", "arrival_time_s", "max_speed_m_s"):
        assert np.array_equal(plain["maps"][k], framed["maps"][k], equal_nan=True)
    assert "frames" not in plain


def test_frames_are_the_snapshots_with_the_dry_initial_state_first(world):
    _, rec, terrain, _, _, framed = world
    f = framed["frames"]
    assert np.allclose(f["t_s"], np.arange(0, 2100 + 1, 300))
    assert f["depth_m"].shape == (8, terrain["shape"][0], terrain["shape"][1]) and f["depth_m"].dtype == np.float32
    assert not f["depth_m"][0].any()
    assert np.isfinite(f["depth_m"]).all() and (f["depth_m"] >= 0).all()


def test_the_volume_in_a_frame_is_the_solver_volume_at_that_time(world):
    _, _, terrain, _, _, framed = world
    area = terrain["cell_m"] ** 2
    vol = framed["frames"]["depth_m"].astype(np.float64).sum(axis=(1, 2)) * area
    series = np.array([s["domain_volume_m3"] for s in framed["series"]])
    assert np.allclose(vol[1:], series, rtol=1.0e-6)
    assert abs(vol[-1] - framed["balance"]["domain_m3"]) <= 1.0e-6 * framed["balance"]["domain_m3"]


def test_the_first_frame_holds_the_volume_released_by_the_hydrograph_so_far(world):
    _, rec, terrain, _, _, framed = world
    sc = rec["scenarios"][0]
    v, q = sc["volume_m3"], sc["peak_discharge_m3_s"]
    tp = v / q  # the peak at half the base time 2 V / Q_p
    t = 300.0
    assert t <= tp
    want = q * t * t / (2.0 * tp)
    got = float(framed["frames"]["depth_m"][1].astype(np.float64).sum()) * terrain["cell_m"] ** 2
    assert abs(got - want) <= 1.0e-4 * want


def test_rows_ascend_in_y_so_the_first_water_sits_at_the_breach_row(world):
    _, rec, terrain, _, _, framed = world
    first = framed["frames"]["depth_m"][1]
    row, col = np.unravel_index(int(np.argmax(first)), first.shape)
    want_row = int((rec["run"]["breach"]["y_m"] - terrain["y0"]) // terrain["cell_m"])
    want_col = int((rec["run"]["breach"]["x_m"] - terrain["x0"]) // terrain["cell_m"])
    assert abs(row - want_row) <= 1 and abs(col - want_col) <= 2


def test_the_field_replay_is_a_valid_float32_tile_in_the_site_frame(world):
    _, rec, terrain, _, _, framed = world
    origin = [X0 - 100.0, Y0 - 50.0]
    rep = c2_breach.field_replay(framed, terrain, site_origin_m=origin, z0_m=1000.0, stem="c2-a")
    assert rep.manifest is None
    ny, nx = terrain["shape"]
    for header, payload in rep.shards:
        rs.check_shard(header, payload)
        assert header["kind"] == "field" and header["encoding"] == "float32"
        assert header["grid"] == {"width": nx, "height": ny}
        assert [c["name"] for c in header["channels"]] == ["depth"] and header["channels"][0]["unit"] == "m"
    h0 = rep.shards[0][0]
    assert abs(h0["fps"] - 1.0 / 300.0) < 1.0e-12
    assert h0["bbox_m"]["min"][:2] == [100.0, 50.0] and h0["bbox_m"]["max"][:2] == [100.0 + SIZE, 50.0 + SIZE]
    z = terrain["z"]
    assert abs(h0["bbox_m"]["min"][2] - (float(z.min()) - 1000.0)) < 1.0e-9
    assert abs(h0["bbox_m"]["max"][2] - (float(z.max()) - 1000.0)) < 1.0e-9
    back = np.concatenate([rs.decode_field_shard(h, p) for h, p in rep.shards])[..., 0]
    assert np.array_equal(back, framed["frames"]["depth_m"])


def test_run_c2_writes_the_shards_of_the_listed_scenarios_only(tmp_path):
    write_terrain(tmp_path)
    rec = recipe()
    rec["replay"] = {"scenarios": ["a"], "site_origin_m": [X0, Y0], "z0_m": 1500.0}
    out = tmp_path / "out"
    summary = c2_breach.run_c2(out, rec, tmp_path, "cpu", None)
    assert (out / "shards" / "c2-a-000.json").is_file() and (out / "shards" / "c2-a-000.bin").is_file()
    assert not list((out / "shards").glob("c2-b-*"))
    header = json.loads((out / "shards" / "c2-a-000.json").read_text(encoding="utf-8"))
    payload = (out / "shards" / "c2-a-000.bin").read_bytes()
    rs.check_shard(header, payload)
    assert header["payload"]["path"] == "c2-a-000.bin"
    rep = summary["replay"]
    assert [r["id"] for r in rep] == ["a"] and rep[0]["frames"] == 8 and rep[0]["depth_threshold_m"] == 0.05
    assert rep[0]["shards"][0]["bytes"] == len(payload)
    manifest = json.loads((out / "replay-manifest.json").read_text(encoding="utf-8"))  # the field manifest of schema 1.1
    assert manifest["kind"] == "field" and manifest["frames"] == 8 and manifest["shards"][0]["header"] == "shards/c2-a-000.json"
    rs.check_replay(manifest, [(header, payload)])


def test_a_replay_of_an_unknown_scenario_or_without_an_origin_is_refused(tmp_path):
    write_terrain(tmp_path)
    rec = recipe()
    rec["replay"] = {"scenarios": ["nope"], "site_origin_m": [X0, Y0], "z0_m": 0.0}
    with pytest.raises(ValueError, match="nope"):
        c2_breach.run_c2(tmp_path / "o1", rec, tmp_path, "cpu", None)
    rec["replay"] = {"scenarios": ["a"], "z0_m": 0.0}
    with pytest.raises(ValueError, match="site_origin_m"):
        c2_breach.run_c2(tmp_path / "o2", rec, tmp_path, "cpu", None)
