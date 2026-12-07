# SPDX-License-Identifier: Apache-2.0
"""Thin `ovrtx` adapter of the sensor backend protocol (FR-013-01, NFR-013-04): at most 400 lines of code.

This is the only module of the lane that imports the renderer, and it does so inside `open`, after the isolation
check of `pitstudio_rtx.backend` has passed. Everything that is a guard (recipe, envelope, warm-up, point count,
output validation) lives in `lane.py`; this adapter only authors the sensor layer, steps the renderer and copies
render variables into the arrays of the output contract.

Written from the API documentation only (https://nvidia-omniverse.github.io/ovrtx/ sensors: lidar, radar, cameras and
reading sensor point clouds) and the USD schema definition the renderer package ships (the attribute names of
`OmniSensorGenericLidarCoreAPI` and `OmniSensorGenericRadarWpmDmatAPI`). No vendor sample and no vendor sensor profile
is used: every sensor is authored from the recipe's datasheet-style parameters.

What the documents state and this module relies on: a sensor prim is paired with a RenderProduct whose RenderVar has
`sourceName = "PointCloud"` and a `channels` list; the tensors are `Coordinates` [3, N], `Intensity`, `EchoId`,
`ChannelId`, `ObjectId` [N, 4] (lidar) and `RCS`, `RadialVelocityMs` (radar) next to the auto-enabled `Counts` [1] and
`Flags`; only the first `Counts[0]` entries are delivered and an entry is valid when `Flags & 0x40`; the sensor looks
along its +X axis in a Z-up scene; approaching radar detections have a negative radial velocity. Outputs are requested
in the world frame, so a cloud is in scene coordinates and its range is the distance to the sensor origin.

UNVERIFIED against a live renderer until the first GPU job (the lidar-envelope probe, task T-013-070): the numbers of
beams emitted per scan (computed from the recipe, not read from the renderer), the azimuth step of a rotary scan
(`rotPatternFiringResDeg`) and the elevation fan of the solid-state unit follow the schema text only. A wrong name or an
empty cloud fails loudly (a `KeyError` naming the tensor, or the lane's `lidar-zero-points`).
"""

from __future__ import annotations

import importlib
import math
from collections.abc import Mapping
from typing import Any

import numpy as np

from pitstudio_rtx import ovrtx_modes
from pitstudio_rtx.backend import BackendInfo, RenderProductError, check_runtime_isolation
from pitstudio_rtx.lane import mount_matrix

DT = 1.0 / 60.0
WARMUP_FRAMES = 40  # frames the lane renders and discards after `open` (FR-013-07)
VALID = 0x40
LIDAR_CHANNELS = ("Coordinates", "Intensity", "EchoId", "ChannelId", "ObjectId")
RADAR_CHANNELS = ("Coordinates", "RCS", "RadialVelocityMs", "TimeOffsetNs")
CAMERA_VARS = {
    "HdrColor": ("hdr", np.float16),
    "LdrColor": ("ldr", np.uint8),
    "DistanceToCameraSD": ("distance", np.float32),
    "DistanceToImagePlaneSD": ("distance", np.float32),
    "SemanticSegmentation": ("semantic", np.uint32),
}
# a USD camera looks along -Z with +Y up; a sensor frame has +X forward, +Y left, +Z up
_CAMERA_FROM_SENSOR = np.array(
    [[0.0, 0.0, -1.0, 0.0], [-1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0], [0.0, 0.0, 0.0, 1.0]]
)


def _f(value: Any) -> str:
    return repr(float(value))


def _vec(values: Any) -> str:
    return "(" + ", ".join(_f(v) for v in values) + ")"


def _array(values: Any) -> str:
    return "[" + ", ".join(_f(v) for v in values) + "]"


def _name(sensor_id: str) -> str:
    return sensor_id.replace("-", "_")


def _xform(sensor: Mapping[str, Any], pose: Mapping[str, Any]) -> np.ndarray:
    world = np.asarray(pose["world_from_platform"], dtype=np.float64).reshape(4, 4) @ mount_matrix(sensor)
    return world @ _CAMERA_FROM_SENSOR if sensor["kind"] == "camera" else world


def _xform_text(world: np.ndarray) -> str:
    rows = ", ".join(_vec(world.T[i]) for i in range(4))
    return f'matrix4d xformOp:transform = ( {rows} )\n        uniform token[] xformOpOrder = ["xformOp:transform"]'


def beams_per_scan(sensor: Mapping[str, Any]) -> int:
    """Emitted beams of one full scan: channels times the azimuth span over the azimuth step (recipe numbers)."""
    lo, hi = sensor["azimuth_fan_deg"]
    return int(sensor["channels"]) * max(1, math.ceil((hi - lo) / float(sensor["horizontal_resolution_deg"]) - 1e-9))


class _Session:
    def __init__(self, renderer: Any, scene: str, sensors: list[dict[str, Any]], device: Any) -> None:
        self.renderer, self.scene, self.sensors, self.device = renderer, scene, sensors, device
        self.products = {s["id"]: f"/Render/Products/{_name(s['id'])}" for s in sensors}
        self.steps = 0  # renderer steps taken by this session, warm-up included


class OvrtxBackend:
    """The `ovrtx` sensor backend: one Kit-less renderer per session, S1 to S4a (rain is Isaac-only, FR-013-30)."""

    def __init__(self, modes: Mapping[str, str] | None = None, **options: Any) -> None:
        unknown = sorted(options)
        if unknown:
            raise TypeError(f"unexpected options: {', '.join(unknown)}")
        # sensor id -> solid-state window mode (`ovrtx_modes.SOLID_STATE_MODES`), set by the probe; none means native
        self.modes: dict[str, str] = dict(modes or {})

    def describe(self) -> BackendInfo:
        versions: dict[str, str] = {}
        try:
            from importlib import metadata

            for dist in ("ovrtx", "ovstage"):
                versions[dist] = metadata.version(dist)
        except Exception:  # the distribution is absent: the lane then refuses on the envelope version check
            pass
        return BackendInfo(
            name="ovrtx", versions=versions, capabilities={"warmup_frames": WARMUP_FRAMES, "rain": False}
        )

    def open(self, stage: str | None, sensors: list[dict[str, Any]]) -> _Session:
        if stage is None:
            raise ValueError("the ovrtx backend needs a USD scene among the stage inputs")
        check_runtime_isolation("ovrtx")
        ovrtx = importlib.import_module("ovrtx")
        # Motion BVH is fixed at creation and is what a radar needs for Doppler (FR-013-21)
        config = ovrtx.RendererConfig(motion_bvh="enable") if any(s["kind"] == "radar" for s in sensors) else None
        renderer = ovrtx.Renderer(config) if config is not None else ovrtx.Renderer()
        session = _Session(renderer, stage, [dict(s) for s in sensors], ovrtx.Device.CPU)
        renderer.open_usd_from_string(self._layer(session, {"world_from_platform": np.eye(4).reshape(16)}))
        return session

    def step(self, session: _Session, pose: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
        # The sensor layer is re-authored per pose: the attribute write path did not move a live renderer (job 41).
        session.renderer.open_usd_from_string(self._layer(session, pose))
        session.steps += 1
        frames = session.renderer.step(set(session.products.values()), DT)
        out: dict[str, dict[str, Any]] = {}
        for sensor in session.sensors:
            raw = self._grab(session, self._product(frames, session.products[sensor["id"]]), sensor["id"])
            out[sensor["id"]] = getattr(self, f"_{sensor['kind']}")(sensor, raw, _xform(sensor, pose))
        return out

    def close(self, session: _Session) -> None:
        session.renderer.destroy()

    # -- authoring ------------------------------------------------------------------------------------------------
    def _layer(self, session: _Session, pose: Mapping[str, Any]) -> str:
        prims, products, variables = [], [], []
        for sensor in session.sensors:
            name = _name(sensor["id"])
            schema, api = self._schema(sensor)
            head = f'        def {schema} "{name}"' + (
                f'\n        (\n            prepend apiSchemas = ["{api}"]\n        )' if api else ""
            )
            body = f"{self._attrs(sensor, self.modes.get(sensor['id']))}        {_xform_text(_xform(sensor, pose))}\n"
            prims.append(head + "\n        {\n" + body + "        }")
            ordered = []
            for var, tokens in self._vars(sensor, name):
                ordered.append(f"</Render/Vars/{var[0]}>")
                channels = (
                    f"            token[] channels = [{', '.join(chr(34) + t + chr(34) for t in tokens)}]\n"
                    if tokens
                    else ""
                )
                var_head = f'        def RenderVar "{var[0]}"\n        {{\n'
                variables.append(f'{var_head}            uniform string sourceName = "{var[1]}"\n{channels}        }}')
            size = (
                f"            int2 resolution = ({sensor['width_px']}, {sensor['height_px']})\n"
                if sensor["kind"] == "camera"
                else ""
            )
            products.append(
                f'        def RenderProduct "{name}"\n        {{\n            rel camera = </Render/Sensors/{name}>\n'
                f"{size}            rel orderedVars = [{', '.join(ordered)}]\n        }}"
            )
        return (
            f'#usda 1.0\n(\n    subLayers = [@{session.scene}@]\n    upAxis = "Z"\n    metersPerUnit = 1\n)\n\n'
            'def Scope "Render"\n{\n'
            '    def Scope "Sensors"\n    {\n' + "\n".join(prims) + "\n    }\n"
            '    def Scope "Products"\n    {\n' + "\n".join(products) + "\n    }\n"
            '    def Scope "Vars"\n    {\n' + "\n".join(variables) + "\n    }\n}\n"
        )

    @staticmethod
    def _schema(sensor: Mapping[str, Any]) -> tuple[str, str]:
        return {
            "lidar": ("OmniLidar", "OmniSensorGenericLidarCoreAPI"),
            "radar": ("OmniRadar", "OmniSensorGenericRadarWpmDmatAPI"),
            "camera": ("Camera", ""),
        }[sensor["kind"]]

    @staticmethod
    def _vars(sensor: Mapping[str, Any], name: str) -> list[tuple[tuple[str, str], tuple[str, ...]]]:
        if sensor["kind"] == "lidar":
            return [((name, "PointCloud"), LIDAR_CHANNELS)]
        if sensor["kind"] == "radar":
            return [((name, "PointCloud"), RADAR_CHANNELS)]
        return [((f"{name}_{product}", product), ()) for product in sensor["outputs"]]

    @staticmethod
    def _attrs(sensor: Mapping[str, Any], mode: str | None = None) -> str:
        kind = sensor["kind"]
        if kind == "camera":
            return (
                f"        float focalLength = {_f(sensor['focal_length_m'] * 1000.0)}\n"
                f"        float horizontalAperture = {_f(sensor['pixel_pitch_m'] * sensor['width_px'] * 1000.0)}\n"
                f"        float verticalAperture = {_f(sensor['pixel_pitch_m'] * sensor['height_px'] * 1000.0)}\n"
                "        float2 clippingRange = (0.5, 20000.0)\n"
            )
        if kind == "radar":
            p = "omni:sensor:WpmDmat"
            return "".join(
                f"        {line}\n"
                for line in (
                    f"double2 omni:sensor:frameRate = ({_f(sensor.get('frame_rate_hz', 20.0))}, 1)",
                    f'token {p}:elementsCoordsType = "CARTESIAN"',
                    f'token {p}:outputFrameOfReference = "WORLD"',
                    f"float {p}:waveLengthMm = {_f(sensor['wavelength_m'] * 1000.0)}",
                    f"float {p}:scan:s001:maxRangeM = {_f(sensor['max_range_m'])}",
                    f"float {p}:scan:s001:rangeResM = {_f(sensor['range_resolution_m'])}",
                    f"float {p}:scan:s001:boreAzResDeg = {_f(sensor['azimuth_resolution_deg'])}",
                    f"float {p}:scan:s001:boreElResDeg = {_f(sensor['elevation_resolution_deg'])}",
                    f"float {p}:scan:s001:velResMps = {_f(sensor['velocity_resolution_m_per_s'])}",
                )
            )
        p = "omni:sensor:Core"
        lo, hi = sensor["elevation_fan_deg"]
        channels = int(sensor["channels"])
        fan = np.linspace(lo, hi, channels) if channels > 1 else np.array([(lo + hi) / 2.0])
        az_lo, az_hi = sensor["azimuth_fan_deg"]
        solid = (
            sensor["scan_type"] == "solid-state" and mode != "rotary-clip"
        )  # rotary-clip: a full circle, clipped in `_lidar`
        if mode == "wrapped":  # the renderer documents the window in [0, 360): -60..60 becomes 300..60
            az_lo, az_hi = az_lo % 360.0, az_hi % 360.0
        elif mode == "rotary-clip":
            az_lo, az_hi = -180.0, 180.0
        state = f"{p}:emitterState:s001"
        lines = [
            f"double2 omni:sensor:frameRate = ({_f(sensor.get('frame_rate_hz', 10.0))}, 1)",
            f'token {p}:scanType = "{"SOLID_STATE" if solid else "ROTARY"}"',
            f"uint {p}:numberOfChannels = {channels}",
            f"uint {p}:numberOfEmitters = {channels}",
            f"uint {p}:maxReturns = {int(sensor['max_returns'])}",
            f"float {p}:nearRangeM = {_f(sensor['min_range_m'])}",
            f"float {p}:farRangeM = {_f(sensor['max_range_m'])}",
            f"float {p}:rangeAccuracyM = {_f(sensor['range_accuracy_m'])}",
            f"float {p}:validStartAzimuthDeg = {_f(az_lo)}",
            f"float {p}:validEndAzimuthDeg = {_f(az_hi)}",
            f"float {p}:rotPatternFiringResDeg = {_f(sensor['horizontal_resolution_deg'])}",
            f'token {p}:elementsCoordsType = "CARTESIAN"',
            f'token {p}:outputFrameOfReference = "WORLD"',
            f"bool {p}:includeInvalidPoints = 0",
            f"bool {p}:instantLidar = 1",
            f"float[] {state}:elevationDeg = {_array(fan)}",
            f"float[] {state}:azimuthDeg = {_array(np.zeros(channels))}",
            f"uint[] {state}:channelId = [{', '.join(str(i + 1) for i in range(channels))}]",
            f"uint[] {state}:fireTimeNs = [{', '.join('0' for _ in range(channels))}]",
        ]
        return "".join(f"        {line}\n" for line in lines)

    @staticmethod
    def _product(frames: Any, path: str) -> Any:
        """The result of one render product; the renderer's result set is indexable only, an absent one is `None`."""
        try:
            return frames[path]
        except (KeyError, IndexError):
            return None

    # -- output copy ----------------------------------------------------------------------------------------------
    @staticmethod
    def _grab(session: _Session, product: Any, sensor_id: str) -> dict[str, Any]:
        """Copy every render variable of the last frame to host arrays, keyed by the variable's name."""
        if product is None or not getattr(product, "frames", None):
            raise RenderProductError(
                f"render product {session.products[sensor_id]!r} (sensor {sensor_id}) "
                f"returned no result at step {session.steps}"
            )
        raw: dict[str, Any] = {}
        for path, var in product.frames[-1].render_vars.items():
            with var.map(device=session.device) as mapped:
                key = path.rsplit("/", 1)[-1]
                if hasattr(mapped, "keys"):
                    raw[key] = {n: np.array(np.from_dlpack(mapped[n]), copy=True) for n in mapped}
                else:
                    raw[key] = np.array(np.from_dlpack(mapped), copy=True)
        return raw

    @staticmethod
    def _cloud(raw: Mapping[str, Any], sensor: Mapping[str, Any]) -> dict[str, np.ndarray]:
        found = raw.get(_name(sensor["id"]))
        if not isinstance(found, dict):
            raise KeyError(f"point-cloud variable {_name(sensor['id'])!r} not returned; got {sorted(raw)}")
        return found

    @staticmethod
    def _tensor(cloud: Mapping[str, np.ndarray], name: str, count: int) -> np.ndarray:
        if name not in cloud:
            if count == 0:  # an empty frame: the lane refuses it, so no tensor is needed to say so
                return np.zeros((0, 3) if name == "Coordinates" else (0,))
            raise KeyError(f"tensor {name!r} not returned; got {sorted(cloud)}")
        arr = np.asarray(cloud[name])
        return arr[:, :count].T if name == "Coordinates" else arr[:count]

    def _lidar(self, sensor: Mapping[str, Any], raw: Mapping[str, Any], world: np.ndarray) -> dict[str, Any]:
        origin = world[:3, 3]
        cloud = self._cloud(raw, sensor)
        count = int(np.asarray(cloud["Counts"]).reshape(-1)[0])
        xyz = self._tensor(cloud, "Coordinates", count).astype(np.float32)
        flags = self._tensor(cloud, "Flags", count).astype(np.uint8)
        object_id = np.asarray(cloud["ObjectId"])[:count] if "ObjectId" in cloud else np.zeros(count, dtype=np.uint32)
        keep = np.ones(count, dtype=bool)
        if self.modes.get(sensor["id"]) == "rotary-clip":  # a solid-state unit is the rotary scan clipped to its window
            keep = ovrtx_modes.in_window(ovrtx_modes.azimuth_deg(xyz, world), *sensor["azimuth_fan_deg"])
            xyz, flags, object_id = xyz[keep], flags[keep], object_id[keep]
        valid = int(((flags & VALID) != 0).sum())
        return {
            "kind": "lidar",
            "beams_emitted": max(beams_per_scan(sensor), valid),
            "valid_count": valid,
            "x": xyz[:, 0],
            "y": xyz[:, 1],
            "z": xyz[:, 2],
            "range_m": np.linalg.norm(xyz.astype(np.float64) - origin, axis=1).astype(np.float32),
            "intensity": self._tensor(cloud, "Intensity", count).astype(np.float32)[keep],
            "flags": flags,
            "material_class": np.zeros(
                int(keep.sum()), dtype=np.uint8
            ),  # diffuse: the post stage labels classes from the ground truth
            "object_id": (object_id[:, 0] if object_id.ndim == 2 else object_id).astype(np.uint32),
            "beam": self._tensor(cloud, "ChannelId", count).astype(np.uint32)[keep],
            "echo": self._tensor(cloud, "EchoId", count).astype(np.uint8)[keep],
        }

    def _radar(self, sensor: Mapping[str, Any], raw: Mapping[str, Any], world: np.ndarray) -> dict[str, Any]:
        del world
        cloud = self._cloud(raw, sensor)
        count = int(np.asarray(cloud["Counts"]).reshape(-1)[0])
        xyz = self._tensor(cloud, "Coordinates", count).astype(np.float32)
        return {
            "kind": "radar",
            "native_sign": "approaching-negative",  # documented: approaching detections are negative
            "x": xyz[:, 0],
            "y": xyz[:, 1],
            "z": xyz[:, 2],
            "rcs_dbsm": self._tensor(cloud, "RCS", count).astype(np.float32),
            "radial_velocity_native": self._tensor(cloud, "RadialVelocityMs", count).astype(np.float32),
            "object_id": np.zeros(count, dtype=np.uint32),  # the radar product carries no object id tensor
        }

    def _camera(self, sensor: Mapping[str, Any], raw: Mapping[str, Any], world: np.ndarray) -> dict[str, Any]:
        del world
        out: dict[str, Any] = {"kind": "camera"}
        for product in sensor["outputs"]:
            field, dtype = CAMERA_VARS[product]
            key = f"{_name(sensor['id'])}_{product}"
            if key not in raw:
                raise KeyError(f"render variable {key!r} not returned; got {sorted(raw)}")
            image = np.squeeze(raw[key])
            out[field] = (image[..., :3] if field in ("hdr", "ldr") else image).astype(dtype)
        return out
