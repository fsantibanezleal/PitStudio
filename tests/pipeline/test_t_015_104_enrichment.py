# ruff: noqa: E501, PERF401
"""T-015-104: frame-state enrichment for the VLM questions: dust field, terrain grid, ray distance, agreement with the rendered depth.

Requirements: FR-015-57, FR-015-58, FR-015-59.

Spec: specs/015-vlm/spec.md
- FR-015-57: the enrichment shall give a frame a uniform dust field of extinction fog_density_per_km / 1000 per metre (the fog the renderer applied, recorded in the
  frame's measured render settings) in a box holding the site, and the terrain grid `.npz` (`x0_m`, `y0_m`, `spacing_m`, `z_m` south-up) cut from the north-up elevation
  raster whose digest the frame's terrain tiles record; it shall write them, and the enriched frame state, to a new folder and never change its input; a fog value that
  is missing, negative or not finite is refused.
- FR-015-58: the rendered depth is the distance to the image plane; before the optical depth is integrated it shall be converted to the distance along the ray,
  r = z sqrt(1 + ((u - cx) / fx)^2 + ((v - cy) / fy)^2); question types 2 and 5 stay not asked, each with its reason.
- FR-015-59: the enriched geometry shall be checked against the rendered depth: the agreement of a frame is the share of its background pixels (stride 16, finite
  depth, inside the grid) whose back-projected height is within 1.0 m (one DEM cell) of the terrain grid, and the check passes at an agreement of 0.90 or more.

Oracle: hand calculations. A uniform extinction of 5 per km over a ray of 100 m is an optical depth of 0.5 (at or above 0.3216: "yes"), 0.5 per km gives 0.05 (at or
below 0.1054: "no"), 2 per km gives 0.2 (between: not asked). A pixel at the corner of a 1280 x 720 image with f = 640 px has (u-cx)/fx = 1 and (v-cy)/fy = 0.5625, so
its ray distance is z sqrt(1 + 1 + 0.31640625). A flat plane z = 0 seen by a camera 10 m above it looking straight down gives plane depth 10 m for every pixel and an
agreement of 1; the same grid lifted by 3 m gives 0.
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import numpy as np
import pytest
from pitstudio.reason import queries
from pitstudio_pipeline.reason import enrich

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "unit"))
import _p015_kit as kit

DOWN = [0.0, 0.0, 0.0, 1.0]  # identity: the OpenGL camera looks along its -Z, which is world -Z, straight down


def _frame(**kw) -> dict:
    f = kit.frame_state([kit.truck(10.0, 0.0)], frame_id="pit-s-00001", **kw)
    f["camera"] = {
        "intrinsics": {"fx_px": 640.0, "fy_px": 640.0, "cx_px": 640.0, "cy_px": 360.0},
        "pose": {"translation_m": [0.0, 0.0, 10.0], "rotation_xyzw": DOWN},
    }
    return f


@pytest.mark.req("FR-015-57")
@pytest.mark.parametrize(("fog", "expected"), [(5.0, "yes"), (0.5, "no"), (2.0, None)])
def test_the_dust_field_is_uniform_and_gives_the_hand_optical_depth(fog: float, expected: str | None) -> None:
    arrays = enrich.dust_arrays(fog)
    assert np.all(arrays["sigma_per_m"] == fog / 1000.0)
    assert arrays["sigma_per_m"].ndim == 3
    from pitstudio.reason import truth

    origin = np.array([0.0, 0.0, 0.0])
    tau = truth.optical_depth(
        origin,
        np.array([1.0, 0.0, 0.0]),
        100.0,
        {"origin_m": arrays["origin_m"], "spacing_m": float(arrays["spacing_m"]), "sigma_per_m": arrays["sigma_per_m"]},
    )
    assert tau == pytest.approx(fog / 1000.0 * 100.0)
    verdict = "yes" if tau >= truth.TAU_YES else "no" if tau <= truth.TAU_NO else None
    assert verdict == expected


@pytest.mark.req("FR-015-57")
@pytest.mark.parametrize("bad", [None, -0.1, math.nan, math.inf, "3", True])
def test_a_fog_value_that_is_missing_or_unusable_is_refused(bad: object) -> None:
    with pytest.raises(enrich.EnrichError, match="fog"):
        enrich.dust_arrays(bad)  # type: ignore[arg-type]


@pytest.mark.req("FR-015-57")
def test_the_terrain_grid_is_south_up_and_answers_the_hand_heights() -> None:
    # a north-up raster of 3 rows x 4 cols, cell 2 m, top-left corner (x = -10, y = 4): row 0 is y = 4, row 2 is y = 0
    elevation = np.array([[40.0, 41.0, 42.0, 43.0], [20.0, 21.0, 22.0, 23.0], [0.0, 1.0, 2.0, 3.0]])
    arrays = enrich.terrain_arrays(elevation, x_min_m=-10.0, y_max_m=4.0, cell_size_m=2.0)
    assert float(arrays["x0_m"]) == -10.0
    assert float(arrays["y0_m"]) == 0.0
    assert float(arrays["spacing_m"]) == 2.0
    grid = queries.GridTerrain(float(arrays["x0_m"]), float(arrays["y0_m"]), float(arrays["spacing_m"]), arrays["z_m"])
    assert grid(-10.0, 0.0) == pytest.approx(0.0)  # the south-west node
    assert grid(-4.0, 4.0) == pytest.approx(43.0)  # the north-east node
    assert grid(-9.0, 1.0) == pytest.approx(10.5)  # the centre of the first cell: mean of 0, 1, 20, 21


@pytest.mark.req("FR-015-57")
def test_the_enriched_state_is_valid_references_its_files_and_leaves_the_input_alone(tmp_path: Path) -> None:
    from pitstudio.reason.frames import load_frame_state

    kit.write_frame_files(tmp_path)
    frame = _frame()
    before = json.dumps(frame, sort_keys=True)
    terrain = tmp_path / "terrain" / "site.npz"
    terrain.parent.mkdir(parents=True)
    np.savez(terrain, **enrich.terrain_arrays(np.zeros((3, 3)), x_min_m=-2.0, y_max_m=2.0, cell_size_m=2.0))
    from pitstudio_pipeline.download.hashing import sha256_file

    ref = {"path": "terrain/site.npz", "sha256": sha256_file(terrain)}
    out = enrich.enrich_frame_state(
        frame, fog_per_km=1.5, terrain_ref=ref, root=tmp_path, dust_relpath="dust/pit-s-00001.npz"
    )
    assert json.dumps(frame, sort_keys=True) == before
    assert out["terrain"] == ref
    assert out["dust_field"]["path"] == "dust/pit-s-00001.npz"
    assert out["dust_field"]["sha256"] == sha256_file(tmp_path / "dust" / "pit-s-00001.npz")
    load_frame_state(out, root=tmp_path)  # valid against the frame-state contract and its image digest
    blob = np.load(tmp_path / "dust" / "pit-s-00001.npz", allow_pickle=False)
    assert float(blob["sigma_per_m"][0, 0, 0]) == pytest.approx(0.0015)


@pytest.mark.req("FR-015-58")
def test_the_plane_depth_is_converted_to_the_ray_distance() -> None:
    k = {"fx_px": 640.0, "fy_px": 640.0, "cx_px": 640.0, "cy_px": 360.0}
    z = np.full((720, 1280), 10.0)
    r = enrich.plane_to_range(z, k)
    assert r[360, 640] == pytest.approx(
        10.0 * math.sqrt(1 + (0.5 / 640) ** 2 * 2), rel=1e-6
    )  # pixel centre (640.5, 360.5)
    assert r[0, 1279] == pytest.approx(10.0 * math.sqrt(1 + ((1279.5 - 640) / 640) ** 2 + ((0.5 - 360) / 640) ** 2))
    assert np.all(r >= z)


@pytest.mark.req("FR-015-58")
def test_types_2_and_5_are_not_asked_with_their_reason_and_the_others_follow_the_truth(tmp_path: Path) -> None:
    kit.write_frame_files(tmp_path)
    t = enrich.EnrichedTruth(tmp_path)
    frame = _frame()
    assert t(frame, 2) is None
    assert t(frame, 5) is None
    assert set(enrich.NOT_ASKED) == {2, 5}
    assert all(len(r) > 20 for r in enrich.NOT_ASKED.values())
    assert t(frame, 3) == "1"  # one visible truck: the base truth


@pytest.mark.req("FR-015-58")
def test_the_enriched_truth_integrates_the_dust_along_the_ray_not_the_plane(tmp_path: Path) -> None:
    from pitstudio_pipeline.download.hashing import sha256_file

    kit.write_frame_files(tmp_path)
    # plane depth 100 m everywhere, fog 3.2 per km: the plane distance gives tau = 0.32 (< 0.3216, not asked) at the image centre, the ray distance of the
    # median ray is larger, so the answer is "yes"; the median ray of the 16 x 9 grid is off-axis (about 1.03 times longer)
    np.save(tmp_path / "depth.npy", np.full((720, 1280), 100.0, dtype=np.float32))
    arrays = enrich.dust_arrays(3.2)
    np.savez(tmp_path / "dust.npz", **arrays)
    frame = _frame(condition="dust")
    frame["depth"] = {"path": "depth.npy", "sha256": sha256_file(tmp_path / "depth.npy")}
    frame["dust_field"] = {"path": "dust.npz", "sha256": sha256_file(tmp_path / "dust.npz")}
    assert enrich.EnrichedTruth(tmp_path)(frame, 4) == "yes"
    base = queries.SceneTruth(tmp_path)(frame, 4)
    assert base != "yes"  # the plane depth read as a ray distance stays under the onset value


@pytest.mark.req("FR-015-59")
def test_a_flat_plane_agrees_and_a_lifted_grid_does_not() -> None:
    frame = _frame()
    depth = np.full((720, 1280), 10.0)
    background = np.ones((720, 1280), dtype=bool)
    flat = queries.GridTerrain(-100.0, -100.0, 10.0, np.zeros((21, 21)))
    lifted = queries.GridTerrain(-100.0, -100.0, 10.0, np.full((21, 21), 3.0))
    assert enrich.terrain_agreement(frame, depth, background, flat) == 1.0
    assert enrich.terrain_agreement(frame, depth, background, lifted) == 0.0
    assert enrich.AGREEMENT_THRESHOLD == 0.90
    assert enrich.GROUND_TOLERANCE_M == 1.0


@pytest.mark.req("FR-015-59")
def test_object_pixels_and_sky_are_not_counted_and_an_empty_count_is_refused() -> None:
    frame = _frame()
    depth = np.full((720, 1280), 10.0)
    depth[:, :640] = np.inf  # sky on the left half
    background = np.ones((720, 1280), dtype=bool)
    background[:, 960:] = False  # objects on the right quarter
    flat = queries.GridTerrain(-100.0, -100.0, 10.0, np.zeros((21, 21)))
    assert enrich.terrain_agreement(frame, depth, background, flat) == 1.0
    with pytest.raises(enrich.EnrichError, match="background"):
        enrich.terrain_agreement(frame, np.full((720, 1280), np.inf), background, flat)
