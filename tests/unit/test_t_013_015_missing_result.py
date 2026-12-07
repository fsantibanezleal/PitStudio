# ruff: noqa: E501, PT018, RUF012
"""A render product that yields no result is named and fails its step; the radar fits in GPU memory (case B1, job probe failure).

Evidence of the failure (queue log a1-b1-sensors-1-probe, 2026-12-06): the radar `proximity_77` of the Doppler step returned no
frame after `ERROR_OUT_OF_DEVICE_MEMORY` and the adapter indexed the empty list (`IndexError`). The solid-state lidar of the
probe returned 0 valid points. Oracles: the failure text of the log (product path, step), hand calculations of the radar
data-cube size and of the sensor-frame azimuth (a point at (10, 10, 0) is at 45 degrees), and the schema defaults of
`OmniSensorGenericRadarWpmDmatAPI` (velResMps documented as the recipe's velocity resolution, DC-013-01).

No GPU is used: a fake `ovrtx` module stands for the renderer, a stub for the subprocess that runs one rung.

Requirements: FR-013-01, FR-013-05, FR-013-06, FR-013-19, FR-013-21, FR-013-32.
"""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "studio" / "rtx" / "src"))
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests" / "_sensor_kit"))
import sensor_kit as kit  # noqa: E402
import test_b1_ovrtx_adapter as adapter  # noqa: E402
from pitstudio_rtx import lane  # noqa: E402
from pitstudio_rtx import sensors_job as job  # noqa: E402
from pitstudio_rtx.backends import fake  # noqa: E402

fake_ovrtx = adapter.fake_ovrtx
POSE = adapter.POSE
LOCK = ROOT / "studio" / "rtx" / "uv.lock"


class _EmptyProduct:
    frames: list = []


def _backend_with_one_dead_product(monkeypatch, dead_after: int, dead: str = "/Render/Products/proximity_77"):
    """A renderer whose `dead` product returns an empty frame list from its `dead_after`-th step on (1-based)."""

    def step(self, products, dt, **_):
        self.steps.append(sorted(products))
        out = {}
        for p in products:
            if p == dead and len(self.steps) >= dead_after:
                out[p] = _EmptyProduct()
            else:
                out[p] = adapter._Product(adapter.FakeRenderer.script(p))
        return out

    monkeypatch.setattr(adapter.FakeRenderer, "step", step)


def _two_sensors():
    rec = kit.recipe("valid-s4a")
    radar = dict(rec["sensors"][0])
    lidar = kit.recipe("valid")["sensors"][0]
    return [lidar, radar]


# -- D2: the empty result is detected, named, never indexed -------------------------------------------------------------
def test_an_empty_frame_list_raises_an_error_that_names_the_product_not_an_index_error(fake_ovrtx):
    from pitstudio_rtx.backends import ovrtx_backend

    session = types.SimpleNamespace(device="cpu", products={"proximity-77": "/Render/Products/proximity_77"}, steps=3)
    with pytest.raises(RuntimeError, match="proximity_77"):
        ovrtx_backend.OvrtxBackend._grab(session, _EmptyProduct(), "proximity-77")


def test_a_step_names_the_dead_product_and_the_step(fake_ovrtx, monkeypatch):
    radar = kit.recipe("valid-s4a")["sensors"][0]
    be = adapter._backend()
    session = be.open("/scene/root.usda", [radar])
    _backend_with_one_dead_product(monkeypatch, dead_after=3, dead=session.products[radar["id"]])
    adapter.FakeRenderer.script = staticmethod(lambda product: {})
    for _ in range(2):  # two good steps: no result needed here, the radar variable check comes later
        with pytest.raises(KeyError):
            be.step(session, POSE)
    with pytest.raises(RuntimeError) as err:
        be.step(session, POSE)
    text = str(err.value)
    assert session.products[radar["id"]] in text and "step 3" in text and radar["id"] in text


class _IndexOnly:
    """What the renderer returns (`RenderProductSetOutputs`, job a1-b1-sensors-4-probe): indexing, no `.get`, no `in`."""

    def __init__(self, items: dict) -> None:
        self._items = items

    def __getitem__(self, key):
        return self._items[key]


def test_the_step_result_is_read_by_indexing_only_as_the_renderer_object_allows(fake_ovrtx, monkeypatch):
    lidar = kit.recipe("valid")["sensors"][0]
    be = adapter._backend()
    session = be.open("/scene/root.usda", [lidar])
    adapter.FakeRenderer.script = staticmethod(lambda product: adapter._lidar_vars(12, valid=9))

    def step(self, products, dt, **_):
        self.steps.append(sorted(products))
        return _IndexOnly({p: adapter._Product(adapter.FakeRenderer.script(p)) for p in products})

    monkeypatch.setattr(adapter.FakeRenderer, "step", step)
    assert be.step(session, POSE)["rotary-64"]["valid_count"] == 9
    monkeypatch.setattr(adapter.FakeRenderer, "step", lambda self, products, dt, **_: _IndexOnly({}))
    with pytest.raises(RuntimeError, match=session.products[lidar["id"]]):
        be.step(session, POSE)


def test_a_product_missing_from_the_step_result_is_named_too(fake_ovrtx, monkeypatch):
    radar = kit.recipe("valid-s4a")["sensors"][0]
    be = adapter._backend()
    session = be.open("/scene/root.usda", [radar])
    monkeypatch.setattr(adapter.FakeRenderer, "step", lambda self, products, dt, **_: {})
    with pytest.raises(RuntimeError, match=session.products[radar["id"]]):
        be.step(session, POSE)


class _DyingBackend(fake.FakeBackend):
    """The fake backend whose third step fails the way the adapter now fails on a dead product."""

    def step(self, session, pose):
        if self.step_calls == 2:
            from pitstudio_rtx.backend import RenderProductError

            raise RenderProductError(
                "render product '/Render/Products/proximity_77' (sensor proximity-77) returned no result at step 3"
            )
        return super().step(session, pose)


def test_the_lane_turns_the_dead_product_into_a_failed_outcome_and_publishes_no_partial_sequence(
    tmp_path: Path,
) -> None:
    rec = kit.recipe("valid-s4a")
    poses = kit.write_poses(tmp_path / "poses.parquet", 6)
    out = tmp_path / "out"
    out.mkdir()
    outcome = lane.run_stage(
        "st53_sensors",
        rec,
        out_dir=out,
        inputs={rec["poses"]: poses},
        envelope_path=None,
        backend=_DyingBackend(versions=kit.OVRTX_VERSIONS, warmup_frames=0),
    )
    assert outcome.status == "failed" and outcome.exit_code == 1
    assert outcome.error_class == "backend-output-invalid"
    assert "proximity_77" in (outcome.message or "") and "step 3" in (outcome.message or "")
    assert not list(out.rglob("shard-index.json")) and outcome.outputs == []


# -- the causes: authoring the recipe's velocity resolution, the solid-state window ----------------------------------------
def test_the_radar_velocity_resolution_of_the_recipe_is_authored(fake_ovrtx):
    radar = dict(kit.recipe("valid-s4a")["sensors"][0], velocity_resolution_m_per_s=0.2)
    _, _, text = adapter._layer([radar])
    assert "float omni:sensor:WpmDmat:scan:s001:velResMps = 0.2" in text


def test_the_radar_data_cube_estimate_is_the_product_of_the_four_bin_counts_by_hand() -> None:
    from pitstudio_rtx import ovrtx_modes as modes

    radar = {
        "max_range_m": 100,
        "range_resolution_m": 0.15,
        "velocity_resolution_m_per_s": 0.1,
        "azimuth_resolution_deg": 1.0,
        "elevation_resolution_deg": 2.0,
    }
    # 100/0.15 = 666.7 -> 667 range bins; 110/0.1 = 1100 velocity bins; 132/1 = 132 azimuth bins; 40/2 = 20 elevation bins
    assert modes.radar_cube_cells(radar) == 667 * 1100 * 132 * 20


def test_the_radar_rungs_coarsen_one_resolution_step_at_a_time_and_never_the_range_or_the_field_of_view() -> None:
    from pitstudio_rtx import ovrtx_modes as modes

    radar = kit.recipe("valid-s4a")["sensors"][0]
    cells = [modes.radar_cube_cells(modes.radar_rung(radar, k)) for k in range(len(modes.RADAR_RUNGS))]
    assert cells == sorted(cells, reverse=True) and len(set(cells)) == len(cells)
    assert modes.radar_rung(radar, 0) == radar  # rung 0 is the recipe
    last = modes.radar_rung(radar, len(modes.RADAR_RUNGS) - 1)
    assert last["max_range_m"] == radar["max_range_m"] and last["mount_position_m"] == radar["mount_position_m"]
    assert last["range_resolution_m"] >= radar["range_resolution_m"]


def test_the_sensor_frame_azimuth_follows_the_mount_by_hand() -> None:
    from pitstudio_rtx import ovrtx_modes as modes

    world = np.eye(4)
    world[:3, 3] = [100.0, 0.0, 0.0]
    xyz = np.array([[110.0, 10.0, 0.0], [110.0, -10.0, 0.0], [90.0, 0.0, 0.0]])
    np.testing.assert_allclose(modes.azimuth_deg(xyz, world), [45.0, -45.0, 180.0], atol=1e-9)
    assert modes.in_window(np.array([45.0, -45.0, 180.0, -179.0]), -60, 60).tolist() == [True, True, False, False]


def test_a_solid_state_wrapped_window_is_authored_inside_zero_to_360(fake_ovrtx):
    lidar = dict(kit.recipe("valid")["sensors"][1])
    be = adapter._backend()
    be.modes[lidar["id"]] = "wrapped"
    session = be.open("/scene/root.usda", [lidar])
    text = adapter.FakeRenderer.instances[-1].layers[-1]
    assert session is not None
    assert "float omni:sensor:Core:validStartAzimuthDeg = 300.0" in text
    assert "float omni:sensor:Core:validEndAzimuthDeg = 60.0" in text
    assert 'token omni:sensor:Core:scanType = "SOLID_STATE"' in text


def _solid_state_cloud(az_deg):
    n = len(az_deg)
    a = np.radians(np.asarray(az_deg, dtype=np.float64))
    xyz = np.stack([100.0 + 30 * np.cos(a), -20.0 + 30 * np.sin(a), np.full(n, 5.0)]).astype(
        np.float32
    )  # around the pose (100, -20, 5)
    return {
        "/Render/Vars/solid_state_120": adapter._Var(
            {
                "Coordinates": xyz,
                "Intensity": np.ones(n, dtype=np.float32),
                "Flags": np.full(n, 0x40, dtype=np.uint8),
                "Counts": np.array([n], dtype=np.int32),
                "EchoId": np.zeros(n, dtype=np.uint8),
                "ChannelId": np.arange(n, dtype=np.uint32),
                "ObjectId": np.zeros((n, 4), dtype=np.uint32),
            }
        )
    }


def test_the_rotary_clip_mode_scans_a_full_circle_and_keeps_only_the_window_of_the_unit(fake_ovrtx):
    lidar = dict(kit.recipe("valid")["sensors"][1], mount_rotation_deg=[0, 0, 0], mount_position_m=[0, 0, 0])
    be = adapter._backend()
    be.modes[lidar["id"]] = "rotary-clip"
    session = be.open("/scene/root.usda", [lidar])
    text = adapter.FakeRenderer.instances[-1].layers[-1]
    assert 'token omni:sensor:Core:scanType = "ROTARY"' in text
    assert "float omni:sensor:Core:validStartAzimuthDeg = -180.0" in text and "validEndAzimuthDeg = 180.0" in text
    azimuths = [-170, -90, -59, -10, 0, 10, 59, 61, 90, 170]
    adapter.FakeRenderer.script = staticmethod(lambda product: _solid_state_cloud(azimuths))
    out = be.step(session, POSE)["solid-state-120"]
    assert out["valid_count"] == 5 and len(out["x"]) == 5  # -59, -10, 0, 10, 59 inside the +-60 window
    local = np.degrees(np.arctan2(out["y"] + 20.0, out["x"] - 100.0))
    assert np.all(np.abs(local) <= 60.0) and int(((out["flags"] & 0x40) != 0).sum()) == 5


# -- the probe tries the window variants in order and records the one that returned the unit's field of view ---------------
class _WindowBackend:
    """Stub of the adapter with a `modes` dict: `wrapped` returns `wrapped` points (none, or ones outside the window)."""

    def __init__(self, wrapped: str = "empty") -> None:
        self.modes: dict[str, str] = {}
        self.wrapped = wrapped

    def describe(self):
        return types.SimpleNamespace(name="stub", versions={}, capabilities={"warmup_frames": 0})

    def open(self, stage, sensors):
        self.sensor = sensors[0]
        return types.SimpleNamespace()

    def step(self, session, pose):
        s = self.sensor
        lo, hi = s["azimuth_fan_deg"]
        n, span = 200, (lo, hi)
        if s["scan_type"] == "solid-state" and self.modes.get(s["id"]) != "rotary-clip":
            if self.wrapped == "empty":
                n = 0
            else:
                span = (80.0, 170.0)  # points exist but lie outside the +-60 degree window
        az = np.radians(np.linspace(span[0], span[1], n))
        local = np.stack([20.0 * np.cos(az), 20.0 * np.sin(az), np.zeros(n)], axis=1)
        from pitstudio_rtx.lane import mount_matrix

        world = (mount_matrix(s) @ np.vstack([local.T, np.ones(n)]))[:3].T
        cloud = {k: world[:, i].astype(np.float32) for i, k in enumerate("xyz")}
        return {s["id"]: {"valid_count": n, **cloud}}

    def close(self, session):
        pass


def test_the_probe_falls_back_through_the_window_variants_until_the_unit_returns_its_field_of_view(
    tmp_path: Path,
) -> None:
    be = _WindowBackend()
    doc = job.probe(be, tmp_path / "probe", LOCK)
    status = {c["scan_type"]: (c["status"], c["valid_points"]) for c in doc["configurations"]}
    assert status == {"rotary": ("pass", 200), "solid-state": ("pass", 200)}
    assert be.modes == {"solid-state-120": "rotary-clip"}
    written = json.loads((tmp_path / "probe" / "sensor-modes.json").read_text(encoding="utf-8"))
    tried = written["lidar"]["solid-state-120"]["tried"]
    assert [t["mode"] for t in tried] == ["wrapped", "rotary-clip"] and [t["valid_points"] for t in tried] == [0, 200]
    assert [t["accepted"] for t in tried] == [False, True]
    assert written["lidar"]["solid-state-120"]["mode"] == "rotary-clip"
    assert "solid-state-120" not in json.dumps(doc)  # counts only: the envelope carries no sensor id or mode


def test_a_variant_that_returns_points_outside_the_window_is_rejected_not_accepted(tmp_path: Path) -> None:
    be = _WindowBackend(wrapped="outside")
    doc = job.probe(be, tmp_path / "probe", LOCK)
    assert {c["scan_type"]: c["status"] for c in doc["configurations"]}["solid-state"] == "pass"
    tried = json.loads((tmp_path / "probe" / "sensor-modes.json").read_text(encoding="utf-8"))["lidar"][
        "solid-state-120"
    ]["tried"]
    assert tried[0]["mode"] == "wrapped" and tried[0]["valid_points"] == 200 and tried[0]["accepted"] is False
    assert be.modes["solid-state-120"] == "rotary-clip"


# -- the radar fit: the first rung that renders; every rung failing is an error that says so --------------------------------
def _unit(fits_from: int):
    calls = []

    def run_unit(spec: dict) -> dict:
        calls.append(spec["rung"])
        ok = spec["rung"] >= fits_from
        return {
            "status": "ok" if ok else "failed",
            "detections": 17 if ok else 0,
            "vram_mib": 9000 if ok else None,
            "error": None if ok else "no result at step 1",
        }

    return run_unit, calls


def test_the_radar_fit_stops_at_the_first_rung_that_renders_and_records_every_attempt(tmp_path: Path) -> None:
    run_unit, calls = _unit(fits_from=2)
    radar = kit.recipe("valid-s4a")["sensors"][0]
    doc = job.fit_radar(radar, tmp_path / "scene.usda", tmp_path / "probe", run_unit)
    assert calls == [0, 1, 2] and doc["rung"] == 2
    assert [t["status"] for t in doc["tried"]] == ["failed", "failed", "ok"]
    assert doc["realised"]["velocity_resolution_m_per_s"] >= radar["velocity_resolution_m_per_s"]
    assert doc["requested"]["velocity_resolution_m_per_s"] == radar["velocity_resolution_m_per_s"]
    assert "coarser" in doc["note"] and radar["id"] in doc["note"]
    saved = json.loads((tmp_path / "probe" / "sensor-modes.json").read_text(encoding="utf-8"))
    assert saved["radar"][radar["id"]]["rung"] == 2


def test_the_radar_fit_with_rung_zero_ok_says_the_recipe_was_realised_as_requested(tmp_path: Path) -> None:
    run_unit, calls = _unit(fits_from=0)
    radar = kit.recipe("valid-s4a")["sensors"][0]
    doc = job.fit_radar(radar, tmp_path / "scene.usda", tmp_path / "probe", run_unit)
    assert calls == [0] and doc["realised"] == doc["requested"] and "as requested" in doc["note"]


def test_a_radar_that_fits_no_rung_is_a_job_error_naming_every_rung(tmp_path: Path) -> None:
    from pitstudio_rtx import ovrtx_modes as modes

    run_unit, calls = _unit(fits_from=99)
    radar = kit.recipe("valid-s4a")["sensors"][0]
    with pytest.raises(job.JobError, match="no radar rung"):
        job.fit_radar(radar, tmp_path / "scene.usda", tmp_path / "probe", run_unit)
    assert calls == list(range(len(modes.RADAR_RUNGS)))


def test_the_realised_radar_reaches_the_recipe_of_the_steps_and_the_modes_file_is_read_back(tmp_path: Path) -> None:
    radar = kit.recipe("valid-s4a")["sensors"][0]
    realised = dict(radar, velocity_resolution_m_per_s=0.4, range_resolution_m=0.3)
    recipe = {"scenario": "S4a", "backend": "ovrtx", "poses": "p", "sensors": [dict(radar)]}
    out = job.apply_realised(recipe, {"radar": {radar["id"]: {"realised": realised}}})
    assert out["sensors"][0]["velocity_resolution_m_per_s"] == 0.4 and recipe["sensors"][0] == radar
    assert job.apply_realised(recipe, None) == recipe
    assert job.load_modes(tmp_path / "absent") == {}
    (tmp_path / "sensor-modes.json").write_text(json.dumps({"lidar": {"a": {"mode": "x"}}}), encoding="utf-8")
    assert job.load_modes(tmp_path)["lidar"]["a"]["mode"] == "x"
