# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: E501
"""Procedural USD of the haul truck on its ramp and of the excavator (FR-014-05, FR-014-06); no asset is referenced.

The Isaac Lab Newton backend builds its model from a USD stage, and the MJCF importer of Isaac Sim is not part of the lock
(FR-014-04), so this module authors the same machines as ``pitstudio.robots.machines`` (the MJCF generators) directly with
``pxr.UsdPhysics``: rigid bodies, boxes and cylinders, revolute joints with the declared limits, and the static ramp as
overlapping tilted boxes. Mass, wheelbase and track come from the machine parameter file and equal the MJCF model's.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np

WHEELS_FRONT = ("wheel_front_left", "wheel_front_right")
WHEELS_REAR = ("wheel_rear_left_inner", "wheel_rear_left_outer", "wheel_rear_right_inner", "wheel_rear_right_outer")
RAMP_WIDTH_M = 30.0
RAMP_THICKNESS_M = 2.0
RAMP_OVERLAP_M = 1.0
ROAD_FRICTION = 0.05
WHEEL_COLLIDER_FRACTION = 0.9


def _stage(path: Path) -> Any:
    from pxr import Usd, UsdGeom, UsdPhysics

    path.parent.mkdir(parents=True, exist_ok=True)
    stage = Usd.Stage.CreateNew(str(path))
    UsdGeom.SetStageUpAxis(stage, UsdGeom.Tokens.z)
    UsdGeom.SetStageMetersPerUnit(stage, 1.0)
    scene = UsdPhysics.Scene.Define(stage, "/physicsScene")
    scene.CreateGravityDirectionAttr().Set((0.0, 0.0, -1.0))
    scene.CreateGravityMagnitudeAttr().Set(9.81)
    return stage


def _body(stage: Any, path: str, pos: Sequence[float], mass: float, inertia: Sequence[float]) -> Any:
    from pxr import Gf, UsdGeom, UsdPhysics

    xf = UsdGeom.Xform.Define(stage, path)
    xf.AddTranslateOp().Set(Gf.Vec3d(*pos))
    prim = xf.GetPrim()
    UsdPhysics.RigidBodyAPI.Apply(prim)
    mass_api = UsdPhysics.MassAPI.Apply(prim)
    mass_api.CreateMassAttr().Set(float(mass))
    mass_api.CreateCenterOfMassAttr().Set(Gf.Vec3f(0.0, 0.0, 0.0))
    mass_api.CreateDiagonalInertiaAttr().Set(Gf.Vec3f(*[float(i) for i in inertia]))
    return prim


def _material(stage: Any, path: str, mu: float) -> Any:
    from pxr import UsdPhysics, UsdShade

    mat = UsdShade.Material.Define(stage, path)
    api = UsdPhysics.MaterialAPI.Apply(mat.GetPrim())
    api.CreateStaticFrictionAttr().Set(float(mu))
    api.CreateDynamicFrictionAttr().Set(float(mu))
    api.CreateRestitutionAttr().Set(0.0)
    return mat


def _collider(prim: Any, material: Any | None = None) -> None:
    from pxr import UsdPhysics, UsdShade

    UsdPhysics.CollisionAPI.Apply(prim)
    if material is not None:
        UsdShade.MaterialBindingAPI.Apply(prim).Bind(material, UsdShade.Tokens.weakerThanDescendants, "physics")


def _revolute(
    stage: Any, path: str, parent: str, child: str, anchor_parent: Sequence[float], axis: str,
    limits_deg: tuple[float, float] | None = None, drive: tuple[float, float, float] | None = None,
) -> Any:  # fmt: skip
    """A revolute joint at ``anchor_parent`` (in the parent frame) with the child body frame offset accordingly."""
    from pxr import Gf, Sdf, UsdPhysics

    joint = UsdPhysics.RevoluteJoint.Define(stage, path)
    joint.CreateBody0Rel().SetTargets([Sdf.Path(parent)])
    joint.CreateBody1Rel().SetTargets([Sdf.Path(child)])
    joint.CreateAxisAttr().Set(axis)
    parent_pos = stage.GetPrimAtPath(parent).GetAttribute("xformOp:translate").Get()
    child_pos = stage.GetPrimAtPath(child).GetAttribute("xformOp:translate").Get()
    anchor = Gf.Vec3d(*anchor_parent)
    joint.CreateLocalPos0Attr().Set(Gf.Vec3f(*(anchor - Gf.Vec3d(0, 0, 0))))
    joint.CreateLocalPos1Attr().Set(Gf.Vec3f(*(parent_pos + anchor - child_pos)))
    joint.CreateLocalRot0Attr().Set(Gf.Quatf(1.0))
    joint.CreateLocalRot1Attr().Set(Gf.Quatf(1.0))
    if limits_deg is not None:
        joint.CreateLowerLimitAttr().Set(float(limits_deg[0]))
        joint.CreateUpperLimitAttr().Set(float(limits_deg[1]))
    if drive is not None:
        api = UsdPhysics.DriveAPI.Apply(joint.GetPrim(), "angular")
        api.CreateTypeAttr().Set("force")
        api.CreateStiffnessAttr().Set(float(drive[0]))
        api.CreateDampingAttr().Set(float(drive[1]))
        api.CreateMaxForceAttr().Set(float(drive[2]))
    return joint


def _quat_zy(yaw: float, pitch: float) -> tuple[float, float, float, float]:
    """(w, x, y, z) of Rz(yaw) Ry(pitch)."""
    cy, sy, cp, sp = math.cos(yaw / 2.0), math.sin(yaw / 2.0), math.cos(pitch / 2.0), math.sin(pitch / 2.0)
    return (cy * cp, -sy * sp, cy * sp, sy * cp)


def ramp_boxes(route_xyz: np.ndarray, width_m: float = RAMP_WIDTH_M) -> list[dict[str, Any]]:
    """One tilted box per route segment (its top face is the road surface), overlapping the next one by RAMP_OVERLAP_M.

    ``route_xyz`` is an (N, 3) polyline of the road centre line in the task frame. The surface is level across the road
    (no cross slope), so every box is yawed by the segment heading and pitched by its grade.
    """
    boxes = []
    pts = np.asarray(route_xyz, dtype=np.float64)
    for a, b in zip(pts[:-1], pts[1:], strict=True):
        d = b - a
        horiz = math.hypot(d[0], d[1])
        length = float(np.linalg.norm(d)) + RAMP_OVERLAP_M
        yaw = math.atan2(d[1], d[0])
        pitch = -math.atan2(d[2], horiz)  # a rotation about +y by a negative angle raises +x
        normal = np.array([math.sin(pitch) * math.cos(yaw), math.sin(pitch) * math.sin(yaw), math.cos(pitch)])
        centre = 0.5 * (a + b) - 0.5 * RAMP_THICKNESS_M * normal
        boxes.append({"centre": centre.tolist(), "quat": _quat_zy(yaw, pitch), "size": [length, width_m, RAMP_THICKNESS_M]})
    return boxes


def write_truck_ramp_usd(
    machine: Mapping[str, Any], route_xyz: np.ndarray, out: Path | str, *, friction: float = 0.65,
    steer_drive: tuple[float, float] = (5.0e7, 5.0e6),
) -> Path:  # fmt: skip
    """USD with the truck articulation (``/Robot``) and the static ramp boxes (``/Robot/ramp``); returns the file path."""
    from pxr import Gf, UsdGeom

    p = machine
    path = Path(out)
    stage = _stage(path)
    root = UsdGeom.Xform.Define(stage, "/Robot")
    stage.SetDefaultPrim(root.GetPrim())
    wheel_m = float(p["wheel_mass_kg"])
    chassis_m = float(p["empty_mass_kg"]) - 6.0 * wheel_m
    r, ww = float(p["wheel_radius_m"]), float(p["wheel_width_m"])
    track, base = float(p["track_width_m"]), float(p["wheelbase_m"])
    x_front = float(p["cg_to_front_axle_m"])
    x_rear = x_front - base
    cg_h = float(p["cg_height_m"])
    z_axle = r - cg_h
    cl, cw, ch = (float(p[k]) for k in ("chassis_length_m", "chassis_width_m", "chassis_height_m"))
    ixx = chassis_m * (cw * cw + ch * ch) / 12.0
    iyy = chassis_m * (cl * cl + ch * ch) / 12.0
    izz = float(p["yaw_inertia_kg_m2"])
    wi_t = wheel_m * (3.0 * r * r + ww * ww) / 12.0
    wi_a = 0.5 * wheel_m * r * r
    steer = float(p["max_steer_deg"])
    mat = _material(stage, "/Robot/materials/tyre", friction)
    road_mat = _material(stage, "/Robot/materials/road", ROAD_FRICTION)  # contact friction is the larger of the two: the tyre governs
    chassis = _body(stage, "/Robot/chassis", (0.0, 0.0, cg_h), chassis_m, (ixx, iyy, izz))
    del chassis  # the chassis box is visual only: the evaluation reads contacts with light vehicles kinematically
    box = UsdGeom.Cube.Define(stage, "/Robot/chassis/shape")
    box.CreateSizeAttr().Set(1.0)
    UsdGeom.Xformable(box).AddScaleOp().Set(Gf.Vec3d(cl, cw, ch))
    _body(stage, "/Robot/front_axle", (x_front, 0.0, cg_h + z_axle), 1.0, (1.0, 1.0, 1.0))
    _revolute(stage, "/Robot/joints/steer", "/Robot/chassis", "/Robot/front_axle", (x_front, 0.0, z_axle), "Z",
              (-steer, steer), (steer_drive[0], steer_drive[1], 1.0e9))  # fmt: skip

    def wheel(name: str, axle: str, axle_xy: tuple[float, float], y: float, anchor_z: float) -> None:
        pos = (axle_xy[0], y, cg_h + z_axle)
        _body(stage, f"/Robot/{name}", pos, wheel_m, (wi_t, wi_a, wi_t))
        cyl = UsdGeom.Cylinder.Define(stage, f"/Robot/{name}/shape")
        cyl.CreateRadiusAttr().Set(r)
        cyl.CreateHeightAttr().Set(WHEEL_COLLIDER_FRACTION * ww)  # dual rear tyres never touch each other
        cyl.CreateAxisAttr().Set("Y")
        _collider(cyl.GetPrim(), mat)
        anchor = (0.0, y, 0.0) if axle == "front_axle" else (axle_xy[0], y, anchor_z)
        _revolute(stage, f"/Robot/joints/{name}_spin", f"/Robot/{axle}", f"/Robot/{name}", anchor, "Y")

    for name, y in zip(WHEELS_FRONT, (track / 2.0, -track / 2.0), strict=True):
        wheel(name, "front_axle", (x_front, 0.0), y, 0.0)
    rear_y = []
    for sign in (1.0, -1.0):
        for off in (-ww / 2.0, ww / 2.0):
            rear_y.append(sign * (track / 2.0 + off))
    for name, y in zip(WHEELS_REAR, rear_y, strict=True):
        wheel(name, "chassis", (x_rear, 0.0), y, z_axle)
    UsdGeom.Xform.Define(stage, "/Robot/ramp")
    for i, bx in enumerate(ramp_boxes(route_xyz)):
        cube = UsdGeom.Cube.Define(stage, f"/Robot/ramp/seg_{i:03d}")
        cube.CreateSizeAttr().Set(1.0)
        xf = UsdGeom.Xformable(cube)
        xf.AddTranslateOp().Set(Gf.Vec3d(*bx["centre"]))
        xf.AddOrientOp(UsdGeom.XformOp.PrecisionDouble).Set(Gf.Quatd(*bx["quat"]))
        xf.AddScaleOp().Set(Gf.Vec3d(*bx["size"]))
        _collider(cube.GetPrim(), road_mat)
    stage.GetRootLayer().Save()
    from pxr import UsdPhysics

    UsdPhysics.ArticulationRootAPI.Apply(stage.GetPrimAtPath("/Robot/chassis"))
    stage.GetRootLayer().Save()
    return path


def write_excavator_usd(machine: Mapping[str, Any], out: Path | str) -> Path:
    """USD of the excavator articulation (``/Robot``): a base fixed to the world, swing about z, boom, stick and bucket about y.

    The planar convention of the twin (``pitstudio.robots.twins``) holds in the task: link angles accumulate counter-clockwise in the
    x-z plane and the boom pivot sits at ``boom_pivot_m`` above the ground in the machine frame; USD hinges about +y turn the other
    way, so the task negates the three arm joints. Links are slender rods along their x axis (no collision shape: the soil is the FEE
    force and the terrain profile). Joint limits, torque limits and masses are those of the parameter file.
    """
    from pxr import Gf, Sdf, UsdGeom, UsdPhysics

    p = machine
    path = Path(out)
    stage = _stage(path)
    root = UsdGeom.Xform.Define(stage, "/Robot")
    stage.SetDefaultPrim(root.GetPrim())
    j = p["joints"]
    links = p["links"]
    px, pz = (float(v) for v in p["boom_pivot_m"])
    base = _body(stage, "/Robot/base", (0.0, 0.0, 0.8), float(p["base_mass_kg"]), (float(p["base_mass_kg"]) / 12.0 * 16.0,) * 3)
    del base
    fixed = UsdPhysics.FixedJoint.Define(stage, "/Robot/joints/base_fixed")
    fixed.CreateBody1Rel().SetTargets([Sdf.Path("/Robot/base")])
    fixed.CreateLocalPos0Attr().Set(Gf.Vec3f(0.0, 0.0, 0.8))
    fixed.CreateLocalPos1Attr().Set(Gf.Vec3f(0.0, 0.0, 0.0))
    fixed.CreateLocalRot0Attr().Set(Gf.Quatf(1.0))
    fixed.CreateLocalRot1Attr().Set(Gf.Quatf(1.0))
    _body(stage, "/Robot/turret", (0.0, 0.0, 0.0), 1.0, (1.0, 1.0, 1.0))
    _body_com(stage, "/Robot/boom", (px, 0.0, pz), float(links["boom"]["mass_kg"]), float(links["boom"]["length_m"]))
    _body_com(stage, "/Robot/stick", (px + float(links["boom"]["length_m"]), 0.0, pz), float(links["stick"]["mass_kg"]), float(links["stick"]["length_m"]))
    _body_com(stage, "/Robot/bucket", (px + float(links["boom"]["length_m"]) + float(links["stick"]["length_m"]), 0.0, pz), float(links["bucket"]["mass_kg"]), float(links["bucket"]["length_m"]))
    for name, parent, child, anchor, axis, negate in (
        ("swing", "/Robot/base", "/Robot/turret", (0.0, 0.0, -0.8), "Z", False),
        ("boom", "/Robot/turret", "/Robot/boom", (px, 0.0, pz), "Y", True),
        ("stick", "/Robot/boom", "/Robot/stick", (float(links["boom"]["length_m"]), 0.0, 0.0), "Y", True),
        ("bucket", "/Robot/stick", "/Robot/bucket", (float(links["stick"]["length_m"]), 0.0, 0.0), "Y", True),
    ):
        lo, hi = float(j[name]["lower_deg"]), float(j[name]["upper_deg"])
        limits = (-hi, -lo) if negate else (lo, hi)
        tau = float(j[name]["torque_max_n_m"])
        _revolute(stage, f"/Robot/joints/{name}", parent, child, anchor, axis, limits, (tau / 0.2, tau / math.radians(float(j[name]["velocity_max_deg_per_s"])), tau))
    stage.GetRootLayer().Save()
    UsdPhysics.ArticulationRootAPI.Apply(stage.GetPrimAtPath("/Robot/base"))
    stage.GetRootLayer().Save()
    return path


def _body_com(stage: Any, path: str, pos: Sequence[float], mass: float, length: float) -> Any:
    """A slender rod along its x axis: centre of mass at half length, inertia m L^2 / 12 about y and z."""
    from pxr import Gf, UsdPhysics

    prim = _body(stage, path, pos, mass, (1.0, mass * length * length / 12.0, mass * length * length / 12.0))
    UsdPhysics.MassAPI(prim).CreateCenterOfMassAttr().Set(Gf.Vec3f(length / 2.0, 0.0, 0.0))
    return prim
