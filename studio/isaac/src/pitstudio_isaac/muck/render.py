"""Isaac Sim renderer of the D1 muck piles (spec 012, FR-012-13, T-012-022): rgb, instance ids = fragment ids, depth.

Runs in the Isaac Sim environment (Python 3.12) under Replicator and is local-only (never part of CI). It follows the
render path that the B2 dataset proved on Isaac Sim 6.1 (`pitstudio_isaac.sdg.scene_render`): the timeline is played and
updated twice before the first step (the annotators return empty arrays while it is stopped), a step is repeated until
rgb, depth and instance segmentation all hold data, the first capture of a process is thrown away (black first frame),
the RTX exposure is the set of `render_settings` of the B2 calibration (film ISO of the sunny-16 reference, no auto
exposure, no temporal anti-aliasing) and instance ids reach the code through `idToSemantics` (the `idToLabels` paths are
empty after the first frame on this version).

Each fragment is one mesh prim `/World/Pile/f<id>`: a seeded convex rock of the library `LIBRARY` rocks (unit volume
equivalent diameter, `pitstudio_pipeline.fragmentation.mesh`), scaled by the fragment's size (so its enclosed volume is
exactly pi x^3 / 6, FR-012-12), rotated and placed by the settled pile, with the semantic label `fid = <fragment id>`.
Everything that needs Isaac Sim is imported inside the class, so importing the module never starts the application.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import numpy as np

from pitstudio_isaac.sdg import render_settings
from pitstudio_isaac.sdg.render import _start_isaac
from pitstudio_isaac.sdg.scene_render import APERTURE_MM, NOMINAL_SUN_INTENSITY, STRUCTURED_SUN_TEMPERATURE_K, capture_until_ready

LIBRARY = 256  # distinct rock shapes shared by the fragments (mesh seed modulo LIBRARY); every fragment is volume exact
GROUND_HALF_M = 6.0
SHADES = 8
SIZE_PX = 1024
SUN_ELEVATION_DEG = 55.0
MIN_LABELLED_PX = 2000  # a view with fewer labelled pixels is not a view of the pile
CAMERA_PATH = "/World/MuckCamera"
PILE_ROOT = "/World/Pile"


def quaternion_matrix(q: np.ndarray) -> np.ndarray:
    """3 x 3 rotation matrices (column-vector convention) of unit quaternions (w, x, y, z), shape [N, 4]."""
    w, x, y, z = q[:, 0], q[:, 1], q[:, 2], q[:, 3]
    return np.stack(
        [
            np.stack([1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)], axis=1),
            np.stack([2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)], axis=1),
            np.stack([2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)], axis=1),
        ],
        axis=1,
    )


def world_points(library: list[np.ndarray], size_m: np.ndarray, mesh_seed: np.ndarray, placements: np.ndarray) -> list[np.ndarray]:
    """World-space vertices of every fragment: size * R @ unit_rock + position (float32)."""
    rot = quaternion_matrix(placements[:, 3:])
    out = []
    for i in range(len(size_m)):
        unit = library[int(mesh_seed[i]) % LIBRARY]
        out.append((size_m[i] * (rot[i] @ unit.T).T + placements[i, :3]).astype(np.float32))
    return out


def fragment_ids_of_instances(data: np.ndarray, id_to_semantics: Mapping[Any, Any]) -> np.ndarray:
    """Per-pixel fragment ids (uint32, 0 = ground and sky) from the instance ids and the `fid` semantic of each instance."""
    lut = {}
    for key, value in id_to_semantics.items():
        if isinstance(value, Mapping) and "fid" in value:
            label = value["fid"]
            lut[int(key)] = int(label[0] if isinstance(label, (list, tuple)) else label)
    unique, inverse = np.unique(np.asarray(data), return_inverse=True)
    mapped = np.array([lut.get(int(u), 0) for u in unique], dtype=np.uint32)
    return mapped[inverse].reshape(np.asarray(data).shape)


class MuckRenderer:
    """One SimulationApp; `render_pile` builds the pile on a fresh stage and returns one (rgb, ids, depth) per camera."""

    def __init__(self) -> None:
        from pitstudio_pipeline.fragmentation import mesh

        self._library = [mesh.rock_mesh(1.0, k)[0] for k in range(LIBRARY)]
        self._faces = [mesh.rock_mesh(1.0, k)[1] for k in range(LIBRARY)]
        self._app: Any = None
        self._primed = False
        self._start()

    # -- start-up ------------------------------------------------------------------------------------------------
    def _start(self) -> None:
        self._app = _start_isaac()
        import carb
        import omni.replicator.core as rep
        import omni.timeline
        import omni.usd
        from pxr import Gf, UsdGeom, UsdLux

        self._carb, self._rep = carb, rep
        rep.orchestrator.set_capture_on_play(False)
        context = omni.usd.get_context()
        context.new_stage()
        self._stage = context.get_stage()
        UsdGeom.SetStageUpAxis(self._stage, UsdGeom.Tokens.z)
        UsdGeom.SetStageMetersPerUnit(self._stage, 1.0)
        UsdGeom.Xform.Define(self._stage, "/World")
        self._materials = [self._material(f"/World/Materials/rock{k}", self._shade(k)) for k in range(SHADES)]
        ground_material = self._material("/World/Materials/ground", (0.26, 0.24, 0.21))
        self._ground(ground_material)
        sun = UsdLux.DistantLight.Define(self._stage, "/World/Lights/Sun")
        self._sun_op = UsdGeom.Xformable(sun.GetPrim()).AddOrientOp(UsdGeom.XformOp.PrecisionDouble)
        el = math.radians(SUN_ELEVATION_DEG)
        direction = Gf.Vec3d(math.cos(el) * 0.6, math.cos(el) * 0.8, math.sin(el))
        self._sun_op.Set(Gf.Rotation(Gf.Vec3d(0.0, 0.0, -1.0), -direction).GetQuat())
        sun.GetIntensityAttr().Set(float(NOMINAL_SUN_INTENSITY))
        sun.GetEnableColorTemperatureAttr().Set(True)
        sun.GetColorTemperatureAttr().Set(float(STRUCTURED_SUN_TEMPERATURE_K))
        dome = UsdLux.DomeLight.Define(self._stage, "/World/Lights/Sky")
        dome.GetIntensityAttr().Set(float(render_settings.dome_intensity_for(NOMINAL_SUN_INTENSITY, SUN_ELEVATION_DEG)))
        dome.GetEnableColorTemperatureAttr().Set(True)
        dome.GetColorTemperatureAttr().Set(float(STRUCTURED_SUN_TEMPERATURE_K))
        camera = UsdGeom.Camera.Define(self._stage, CAMERA_PATH)
        camera.CreateClippingRangeAttr(Gf.Vec2f(0.05, 100.0))
        self._camera, self._camera_op = camera, UsdGeom.Xformable(camera.GetPrim()).AddTransformOp()
        row = {"arm": "structured", "dr": {"sun_elevation_deg": SUN_ELEVATION_DEG, "dust_extinction_per_km": 0.0}}
        settings = carb.settings.get_settings()
        for path, value in render_settings.render_settings(row).items():
            settings.set(path, value)
        for _ in range(30):
            self._app.update()
        self._product = rep.create.render_product(CAMERA_PATH, (SIZE_PX, SIZE_PX))
        self._annotators = {}
        for name, init in (("rgb", None), ("distance_to_image_plane", None), ("instance_segmentation", {"colorize": False})):
            annotator = rep.AnnotatorRegistry.get_annotator(name, init_params=init) if init else rep.AnnotatorRegistry.get_annotator(name)
            annotator.attach([self._product])
            self._annotators[name] = annotator
        omni.timeline.get_timeline_interface().play()  # the annotators render nothing while the timeline is stopped
        for _ in range(2):
            self._app.update()

    @staticmethod
    def _shade(k: int) -> tuple[float, float, float]:
        g = 0.20 + 0.28 * (k / (SHADES - 1))
        return (g, g * 0.93, g * 0.84)

    def _material(self, path: str, colour: tuple[float, float, float]) -> Any:
        from pxr import Gf, Sdf, UsdShade

        material = UsdShade.Material.Define(self._stage, path)
        shader = UsdShade.Shader.Define(self._stage, f"{path}/Shader")
        shader.SetSourceAsset(Sdf.AssetPath("OmniPBR.mdl"), "mdl")
        shader.SetSourceAssetSubIdentifier("OmniPBR", "mdl")
        shader.CreateInput("diffuse_color_constant", Sdf.ValueTypeNames.Color3f).Set(Gf.Vec3f(*colour))
        shader.CreateInput("reflection_roughness_constant", Sdf.ValueTypeNames.Float).Set(0.85)
        shader.CreateOutput("out", Sdf.ValueTypeNames.Token)
        material.CreateSurfaceOutput("mdl").ConnectToSource(shader.ConnectableAPI(), "out")
        return material

    def _ground(self, material: Any) -> None:
        from pxr import Gf, UsdGeom, UsdShade

        mesh = UsdGeom.Mesh.Define(self._stage, "/World/Ground")
        h = GROUND_HALF_M
        mesh.GetPointsAttr().Set([Gf.Vec3f(-h, -h, 0), Gf.Vec3f(h, -h, 0), Gf.Vec3f(h, h, 0), Gf.Vec3f(-h, h, 0)])
        mesh.GetFaceVertexCountsAttr().Set([4])
        mesh.GetFaceVertexIndicesAttr().Set([0, 1, 2, 3])
        UsdShade.MaterialBindingAPI.Apply(mesh.GetPrim()).Bind(material)

    # -- one pile ------------------------------------------------------------------------------------------------
    def _build_pile(self, fragments: Mapping[str, np.ndarray], placements: np.ndarray) -> None:
        from pxr import Gf, UsdGeom, UsdSemantics, UsdShade, Vt

        if self._stage.GetPrimAtPath(PILE_ROOT).IsValid():
            self._stage.RemovePrim(PILE_ROOT)
        UsdGeom.Xform.Define(self._stage, PILE_ROOT)
        ids, sizes, seeds = fragments["fragment_id"], fragments["size_m"], fragments["mesh_seed"]
        points = world_points(self._library, sizes, seeds, placements)
        for i, fid in enumerate(ids.tolist()):
            lib = int(seeds[i]) % LIBRARY
            faces = self._faces[lib]
            prim = UsdGeom.Mesh.Define(self._stage, f"{PILE_ROOT}/f{fid}")
            prim.GetPointsAttr().Set(Vt.Vec3fArray.FromNumpy(points[i]))
            prim.GetFaceVertexCountsAttr().Set(Vt.IntArray.FromNumpy(np.full(len(faces), 3, dtype=np.int32)))
            prim.GetFaceVertexIndicesAttr().Set(Vt.IntArray.FromNumpy(faces.astype(np.int32).ravel()))
            prim.GetSubdivisionSchemeAttr().Set("none")
            UsdSemantics.LabelsAPI.Apply(prim.GetPrim(), "fid").CreateLabelsAttr().Set([str(fid)])
            UsdShade.MaterialBindingAPI.Apply(prim.GetPrim()).Bind(self._materials[fid % SHADES])

    def _apply_camera(self, cam: Mapping[str, Any]) -> None:
        from pxr import Gf

        eye = Gf.Vec3d(*cam["position_m"])
        view = Gf.Matrix4d().SetLookAt(eye, Gf.Vec3d(*cam["look_at_m"]), Gf.Vec3d(*cam["up"]))
        self._camera_op.Set(view.GetInverse())
        self._camera.GetFocalLengthAttr().Set(float(cam["focal_length_px"]) * APERTURE_MM / SIZE_PX)
        self._camera.GetHorizontalApertureAttr().Set(APERTURE_MM)
        self._camera.GetVerticalApertureAttr().Set(APERTURE_MM)

    def _capture(self) -> tuple[Any, Any, Any]:
        def step() -> None:
            self._rep.orchestrator.step(delta_time=0.0, rt_subframes=render_settings.RT_SUBFRAMES, pause_timeline=False)

        return capture_until_ready(
            step,
            lambda: (
                np.asarray(self._annotators["rgb"].get_data()),
                np.asarray(self._annotators["distance_to_image_plane"].get_data(), dtype=np.float32),
                self._annotators["instance_segmentation"].get_data(),
            ),
        )

    def render_pile(self, pile_folder: Path) -> list[tuple[np.ndarray, np.ndarray, np.ndarray]]:
        """Build the prepared pile (`fragments.npz`, `placements.npy`, `cameras.json`) and render its views."""
        folder = Path(pile_folder)
        z = np.load(folder / "fragments.npz")
        fragments = {k: z[k] for k in ("fragment_id", "size_m", "mesh_seed")}
        placements = np.load(folder / "placements.npy")
        cams = json.loads((folder / "cameras.json").read_text(encoding="utf-8"))
        self._build_pile(fragments, placements)
        for _ in range(4):
            self._app.update()
        views = []
        for cam in cams:
            self._apply_camera(cam)
            if not self._primed:
                self._primed = True
                self._capture()  # the first capture of a process shows a black frame: thrown away
            rgb, depth, seg = self._capture()
            data = np.asarray(seg["data"]).reshape(SIZE_PX, SIZE_PX)
            ids = fragment_ids_of_instances(data, seg["info"].get("idToSemantics", {}))
            if int((ids > 0).sum()) < MIN_LABELLED_PX:
                raise RuntimeError(f"a view of {folder.name} labels only {int((ids > 0).sum())} px with fragment ids")
            views.append((rgb[..., :3].astype(np.uint8), ids, np.asarray(depth, dtype=np.float32).reshape(SIZE_PX, SIZE_PX)))
        return views

    def close(self) -> None:
        if self._app is not None:
            self._app.close()
            self._app = None
