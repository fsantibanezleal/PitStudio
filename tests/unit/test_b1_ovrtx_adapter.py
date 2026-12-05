# ruff: noqa: E501, PT018, RUF012, RUF034
"""The ovrtx sensor adapter authors the documented sensor prims and reads the documented point-cloud tensors (case B1).

Oracle: the vendor documentation of the OmniLidar and OmniRadar sensors (https://nvidia-omniverse.github.io/ovrtx/ sensors,
lidar and radar pages: `OmniSensorGenericLidarCoreAPI`, `OmniSensorGenericRadarWpmDmatAPI`, a RenderProduct whose RenderVar has
`sourceName = "PointCloud"` and a `channels` list, the tensors `Coordinates` [3, N], `Counts` [1], `Flags` with VALID 0x40,
`RCS`, `RadialVelocityMs` with approaching detections negative) and the hand calculation of the emitted beam count
(channels x azimuth span / resolution). A fake `ovrtx` module stands for the renderer: nothing here needs a GPU, so the
names are checked against the documents and the first GPU job (the probe) checks them against the live renderer.

Requirements: FR-013-01, FR-013-07, FR-013-19, FR-013-21, FR-013-22 (the adapter half).
"""

from __future__ import annotations

import contextlib
import re
import sys
import types
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "studio" / "rtx" / "src"))
sys.path.insert(0, str(ROOT / "tests" / "_sensor_kit"))
import sensor_kit as kit  # noqa: E402


class _Var:
    def __init__(self, tensors):
        self.tensors = tensors

    @contextlib.contextmanager
    def map(self, device=None):
        self.device = device
        yield self.tensors if isinstance(self.tensors, dict) else self.tensors


class _Frame:
    def __init__(self, render_vars):
        self.render_vars = render_vars


class _Product:
    def __init__(self, render_vars):
        self.frames = [_Frame(render_vars)]


class FakeRenderer:
    """Records the layers it is given; `script` returns the render variables of each product on `step`."""

    instances: list = []

    def __init__(self, config=None):
        self.config, self.layers, self.steps, self.destroyed = config, [], [], False
        FakeRenderer.instances.append(self)

    def open_usd_from_string(self, text):
        self.layers.append(text)

    def step(self, products, dt, **_):
        self.steps.append(sorted(products))
        return {p: _Product(FakeRenderer.script(p)) for p in products}

    def destroy(self):
        self.destroyed = True


class _Config:
    def __init__(self, **kw):
        self.kw = kw


@pytest.fixture
def fake_ovrtx(monkeypatch):
    module = types.ModuleType("ovrtx")
    module.Renderer = FakeRenderer
    module.RendererConfig = _Config
    module.Device = types.SimpleNamespace(CPU="cpu")
    FakeRenderer.instances = []
    FakeRenderer.script = staticmethod(lambda product: {})
    monkeypatch.setitem(sys.modules, "ovrtx", module)
    for name in ("pitstudio_rtx.backends.ovrtx_backend",):
        sys.modules.pop(name, None)
    return module


def _backend():
    from pitstudio_rtx.backends import ovrtx_backend

    return ovrtx_backend.OvrtxBackend()


POSE = {"frame": 0, "t_s": 0.0, "world_from_platform": [1, 0, 0, 100.0, 0, 1, 0, -20.0, 0, 0, 1, 5.0, 0, 0, 0, 1]}


def _layer(sensors):
    be = _backend()
    session = be.open("/scene/root.usda", sensors)
    return be, session, FakeRenderer.instances[-1].layers[-1]


def test_a_rotary_lidar_is_a_core_lidar_with_its_elevation_fan_and_a_point_cloud_product(fake_ovrtx):
    rec = kit.recipe("valid")
    lidar = rec["sensors"][0]
    _, _, text = _layer([lidar])
    assert "subLayers = [@/scene/root.usda@]" in text
    assert 'def OmniLidar "rotary_64"' in text
    assert 'prepend apiSchemas = ["OmniSensorGenericLidarCoreAPI"]' in text
    for line in (
        'token omni:sensor:Core:scanType = "ROTARY"',
        "uint omni:sensor:Core:numberOfChannels = 64",
        "uint omni:sensor:Core:numberOfEmitters = 64",
        'token omni:sensor:Core:elementsCoordsType = "CARTESIAN"',
        'token omni:sensor:Core:outputFrameOfReference = "WORLD"',
        "bool omni:sensor:Core:includeInvalidPoints = 0",
        "bool omni:sensor:Core:instantLidar = 1",
        "float omni:sensor:Core:farRangeM = 200.0",
        "float omni:sensor:Core:nearRangeM = 0.5",
        "float omni:sensor:Core:rangeAccuracyM = 0.02",
        "uint omni:sensor:Core:maxReturns = 2",
    ):
        assert line in text, line
    elevation = re.search(r"omni:sensor:Core:emitterState:s001:elevationDeg = \[([^\]]*)\]", text)
    assert elevation is not None
    values = [float(v) for v in elevation.group(1).split(",")]
    np.testing.assert_allclose(values, np.linspace(-22.5, 22.5, 64), atol=1e-9)  # the fan, end points included
    azimuth = re.search(r"omni:sensor:Core:emitterState:s001:azimuthDeg = \[([^\]]*)\]", text)
    assert azimuth is not None and len(azimuth.group(1).split(",")) == 64
    assert 'def RenderProduct "rotary_64"' in text and "rel camera = </Render/Sensors/rotary_64>" in text
    assert 'uniform string sourceName = "PointCloud"' in text
    for channel in ("Coordinates", "Intensity", "EchoId", "ChannelId", "ObjectId"):
        assert f'"{channel}"' in text, channel


def test_a_solid_state_lidar_has_its_azimuth_window(fake_ovrtx):
    lidar = kit.recipe("valid")["sensors"][1]
    _, _, text = _layer([lidar])
    assert 'token omni:sensor:Core:scanType = "SOLID_STATE"' in text
    assert "float omni:sensor:Core:validStartAzimuthDeg = -60.0" in text
    assert "float omni:sensor:Core:validEndAzimuthDeg = 60.0" in text
    assert "uint omni:sensor:Core:numberOfChannels = 128" in text


def test_a_radar_is_a_wpm_dmat_radar_in_a_renderer_with_motion_bvh(fake_ovrtx):
    radar = kit.recipe("valid-s4a")["sensors"][0]
    _, _, text = _layer([radar])
    assert 'def OmniRadar "' in text
    assert 'prepend apiSchemas = ["OmniSensorGenericRadarWpmDmatAPI"]' in text
    assert f"float omni:sensor:WpmDmat:waveLengthMm = {radar['wavelength_m'] * 1000.0!r}" in text
    assert 'token omni:sensor:WpmDmat:outputFrameOfReference = "WORLD"' in text
    assert 'token omni:sensor:WpmDmat:elementsCoordsType = "CARTESIAN"' in text
    for channel in ("Coordinates", "RCS", "RadialVelocityMs"):
        assert f'"{channel}"' in text, channel
    assert FakeRenderer.instances[-1].config.kw == {"motion_bvh": "enable"}


def test_a_camera_product_lists_its_render_variables_and_resolution(fake_ovrtx):
    cam = kit.recipe("valid-s3")["sensors"][0]
    _, _, text = _layer([cam])
    assert 'def Camera "' in text
    assert f"int2 resolution = ({cam['width_px']}, {cam['height_px']})" in text
    for product in cam["outputs"]:
        assert f'uniform string sourceName = "{product}"' in text, product


def test_the_sensor_follows_the_pose_times_the_mount(fake_ovrtx):
    lidar = kit.recipe("valid")["sensors"][0]  # mount (4.5, 0, 3.2), no rotation
    be, session, _ = _layer([lidar])
    FakeRenderer.script = staticmethod(lambda product: _lidar_vars(3))
    be.step(session, POSE)
    text = FakeRenderer.instances[-1].layers[-1]
    row = re.search(
        r"matrix4d xformOp:transform = \( \(1.0, 0.0, 0.0, 0.0\), \(0.0, 1.0, 0.0, 0.0\), \(0.0, 0.0, 1.0, 0.0\), \(([^)]*)\) \)",
        text,
    )
    assert row is not None
    np.testing.assert_allclose([float(v) for v in row.group(1).split(",")], [104.5, -20.0, 8.2, 1.0], atol=1e-9)


def _lidar_vars(n, valid=None):
    flags = np.full(n, 0x40, dtype=np.uint8)
    if valid is not None:
        flags = np.where(np.arange(n) < valid, 0x40, 0x01).astype(np.uint8)
    coordinates = np.stack([np.full(n, 110.0), np.full(n, -20.0), np.linspace(5.0, 6.0, n)]).astype(np.float32)
    return {
        "/Render/Vars/rotary_64": _Var(
            {
                "Coordinates": coordinates,
                "Intensity": np.linspace(0.1, 0.9, n).astype(np.float32),
                "Flags": flags,
                "Counts": np.array([n], dtype=np.int32),
                "EchoId": np.zeros(n, dtype=np.uint8),
                "ChannelId": np.arange(n, dtype=np.uint32),
                "ObjectId": np.stack([np.arange(n, dtype=np.uint32), *[np.zeros(n, dtype=np.uint32)] * 3], axis=1),
            }
        )
    }


def test_a_lidar_frame_is_bounded_by_counts_and_carries_world_points_and_exact_ranges(fake_ovrtx):
    lidar = kit.recipe("valid")["sensors"][0]
    be, session, _ = _layer([lidar])
    n_store = 12
    FakeRenderer.script = staticmethod(lambda product: _lidar_vars(n_store, valid=9))
    # the renderer can hand over a tensor longer than Counts: the adapter reads only the first Counts[0] entries
    out = be.step(session, POSE)["rotary-64"]
    assert out["kind"] == "lidar" and len(out["x"]) == n_store
    assert out["valid_count"] == 9 and int(((out["flags"] & 0x40) != 0).sum()) == 9
    origin = np.array([104.5, -20.0, 8.2])
    pts = np.stack([out["x"], out["y"], out["z"]], axis=1).astype(np.float64)
    np.testing.assert_allclose(out["range_m"], np.linalg.norm(pts - origin, axis=1), rtol=1e-6)
    # beams emitted: 64 channels x 360 deg / 0.2 deg per column = 64 x 1800 = 115,200 (hand calculation)
    assert out["beams_emitted"] == 64 * 1800
    for key, dtype in (
        ("x", np.float32),
        ("flags", np.uint8),
        ("object_id", np.uint32),
        ("beam", np.uint32),
        ("echo", np.uint8),
        ("material_class", np.uint8),
    ):
        assert out[key].dtype == dtype, key
    assert not out[
        "material_class"
    ].any()  # the renderer holds no retroreflective class: the lane marks every return diffuse


def test_a_lidar_frame_with_no_counts_is_an_empty_frame_the_lane_refuses(fake_ovrtx):
    lidar = kit.recipe("valid")["sensors"][0]
    be, session, _ = _layer([lidar])
    FakeRenderer.script = staticmethod(
        lambda product: {
            "/Render/Vars/rotary_64": _Var(
                {
                    "Coordinates": np.zeros((3, 0), np.float32),
                    "Flags": np.zeros(0, np.uint8),
                    "Counts": np.array([0], np.int32),
                }
            )
        }
    )
    out = be.step(session, POSE)["rotary-64"]
    assert out["valid_count"] == 0 and len(out["x"]) == 0


def test_radar_detections_keep_the_documented_sign_and_native_convention(fake_ovrtx):
    radar = kit.recipe("valid-s4a")["sensors"][0]
    be, session, _ = _layer([radar])
    var_name = "/Render/Vars/" + radar["id"].replace("-", "_")
    FakeRenderer.script = staticmethod(
        lambda product: {
            var_name: _Var(
                {
                    "Coordinates": np.array([[40.0, 41.0], [0.5, -0.5], [2.0, 2.1]], dtype=np.float32),
                    "RCS": np.array([5.0, 7.5], dtype=np.float32),
                    "RadialVelocityMs": np.array([-11.1, -11.2], dtype=np.float32),
                    "Flags": np.array([0x40, 0x40], dtype=np.uint8),
                    "Counts": np.array([2], dtype=np.int32),
                }
            )
        }
    )
    out = next(iter(be.step(session, POSE).values()))
    assert out["kind"] == "radar" and out["native_sign"] == "approaching-negative"
    np.testing.assert_allclose(out["radial_velocity_native"], [-11.1, -11.2], rtol=1e-6)
    np.testing.assert_allclose(out["rcs_dbsm"], [5.0, 7.5])
    np.testing.assert_allclose(out["x"], [40.0, 41.0])
    assert out["object_id"].dtype == np.uint32 and len(out["object_id"]) == 2


def test_a_camera_frame_keeps_the_requested_products(fake_ovrtx):
    cam = kit.recipe("valid-s3")["sensors"][0]
    h, w = cam["height_px"], cam["width_px"]
    be, session, _ = _layer([cam])
    base = "/Render/Vars/" + cam["id"].replace("-", "_") + "_"
    shapes = {
        "LdrColor": np.zeros((h, w, 4), np.uint8),
        "HdrColor": np.ones((h, w, 4), np.float16),
        "DistanceToCameraSD": np.ones((h, w, 1), np.float32),
        "DistanceToImagePlaneSD": np.ones((h, w, 1), np.float32),
        "SemanticSegmentation": np.zeros((h, w, 1), np.uint32),
    }
    FakeRenderer.script = staticmethod(lambda product: {base + p: _Var(shapes[p]) for p in cam["outputs"]})
    out = next(iter(be.step(session, POSE).values()))
    assert out["kind"] == "camera"
    if "HdrColor" in cam["outputs"]:
        assert out["hdr"].shape == (h, w, 3) and out["hdr"].dtype == np.float16
    if "DistanceToCameraSD" in cam["outputs"]:
        assert out["distance"].shape == (h, w)
    if "SemanticSegmentation" in cam["outputs"]:
        assert out["semantic"].shape == (h, w) and out["semantic"].dtype == np.uint32


def test_close_destroys_the_renderer_and_the_adapter_stays_within_its_line_budget(fake_ovrtx):
    be, session, _ = _layer([kit.recipe("valid")["sensors"][0]])
    be.close(session)
    assert FakeRenderer.instances[-1].destroyed
    source = (ROOT / "studio" / "rtx" / "src" / "pitstudio_rtx" / "backends" / "ovrtx_backend.py").read_text(
        encoding="utf-8"
    )
    code = [ln for ln in source.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    assert len(code) <= 400  # NFR-013-04
