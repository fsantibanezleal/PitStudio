"""T-012-022 acceptance on Isaac Sim: one sphere of radius r at depth z covers pi (f r / z)^2 px within 2 % and has depth z.

`python -m pitstudio_isaac.muck.sphere_check [--dry-run]` renders one labelled sphere (`UsdGeom.Sphere`, fragment id 1) on
an empty stage with the camera of the muck renderer (focal length 1,400 px, 1,024 x 1,024) and checks the instance mask
against the pinhole formula of FR-012-13 and the depth map at the sphere's centre against z - r (the nearest point of the
sphere along the axis) within 0.01 m. Exit 0 when both hold, 1 otherwise; the numbers are printed as JSON. With `--dry-run`
the CPU reference renderer takes the place of Isaac Sim, so the arithmetic of the check is exercised without the GPU.
"""

from __future__ import annotations

import argparse
import json
import math
import sys

import numpy as np

FOCAL_PX = 1400.0
SIZE_PX = 1024
RADIUS_M = 0.2
DEPTH_M = 3.0
AREA_TOLERANCE = 0.02
DEPTH_TOLERANCE_M = 0.01


def expected_area_px(radius_m: float = RADIUS_M, depth_m: float = DEPTH_M) -> float:
    return math.pi * (FOCAL_PX * radius_m / depth_m) ** 2


def judge(ids: np.ndarray, depth: np.ndarray) -> dict[str, object]:
    covered = int((ids == 1).sum())
    centre = float(depth[SIZE_PX // 2, SIZE_PX // 2])
    area_ok = abs(covered - expected_area_px()) / expected_area_px() <= AREA_TOLERANCE
    depth_ok = abs(centre - (DEPTH_M - RADIUS_M)) <= DEPTH_TOLERANCE_M
    return {"covered_px": covered, "expected_px": expected_area_px(), "centre_depth_m": centre, "expected_depth_m": DEPTH_M - RADIUS_M,
            "area_ok": bool(area_ok), "depth_ok": bool(depth_ok), "ok": bool(area_ok and depth_ok)}  # fmt: skip


def _camera() -> dict[str, object]:
    return {"position_m": [0.0, 0.0, DEPTH_M], "look_at_m": [0.0, 0.0, 0.0], "up": [0.0, 1.0, 0.0], "focal_length_px": FOCAL_PX,
            "cx_px": (SIZE_PX - 1) / 2.0, "cy_px": (SIZE_PX - 1) / 2.0}  # fmt: skip


def render_reference() -> tuple[np.ndarray, np.ndarray]:
    from pitstudio_pipeline.fragmentation import pilecam

    _, ids, depth = pilecam.render_spheres(np.array([2 * RADIUS_M]), np.array([1]), 1, np.array([[0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0]]), _camera())
    return ids, depth


def render_isaac() -> tuple[np.ndarray, np.ndarray]:
    from pxr import Gf, UsdGeom, UsdSemantics

    from pitstudio_isaac.muck.render import MuckRenderer, fragment_ids_of_instances

    renderer = MuckRenderer.__new__(MuckRenderer)  # the stage and the annotators of the muck renderer, without a rock library
    renderer._library, renderer._faces, renderer._app, renderer._primed = [], [], None, False  # noqa: SLF001
    renderer._start()  # noqa: SLF001
    try:
        stage = renderer._stage  # noqa: SLF001
        sphere = UsdGeom.Sphere.Define(stage, "/World/Pile/f1")
        sphere.GetRadiusAttr().Set(RADIUS_M)
        UsdGeom.XformCommonAPI(sphere).SetTranslate(Gf.Vec3d(0.0, 0.0, 0.0))
        UsdSemantics.LabelsAPI.Apply(sphere.GetPrim(), "fid").CreateLabelsAttr().Set(["1"])
        for _ in range(4):
            renderer._app.update()  # noqa: SLF001
        renderer._apply_camera(_camera())  # noqa: SLF001
        renderer._capture()  # noqa: SLF001  (thrown away: the first capture of a process shows a black frame)
        _, depth, seg = renderer._capture()  # noqa: SLF001
        data = np.asarray(seg["data"]).reshape(SIZE_PX, SIZE_PX)
        return fragment_ids_of_instances(data, seg["info"].get("idToSemantics", {})), np.asarray(depth, dtype=np.float32).reshape(SIZE_PX, SIZE_PX)
    finally:
        renderer.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    ids, depth = render_reference() if args.dry_run else render_isaac()
    result = judge(ids, depth)
    print(json.dumps(result, sort_keys=True))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
