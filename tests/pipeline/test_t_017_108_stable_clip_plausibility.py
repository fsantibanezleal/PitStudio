# ruff: noqa: E501
"""T-017-108: the stable-ground offset survives real change on the stable ground, and the plausibility table combines only
cited figures (pipeline test of the studio environment).

Requirements: FR-017-55, FR-017-33.

Found by the first run on the real 2006 tiles: the ring around the pit outline holds real change (the south wall and waste dumps
outside the outline, 60 to 160 m of height), so the plain mean and standard deviation of newer minus older were -18.9 m and 46 m
while the median was -0.16 m; the offset and the sigma of the bounds are the median and the standard deviation of the stable cells
that remain after 3-sigma clipping.

Oracles (not the code under test):
- the scene of T-017-106 (2006 ground = plane - 0.5 m, 2018 = plane minus a 100 x 100 x 20 m pit) with a 40 x 100 m dump of +30 m in
  2018 only, 60 m west of the outline: the raw standard deviation of the stable cells is above 5 m (a 23 % share at +30 m), the
  clipped standard deviation below 0.1 m, the offset 0.5 m within 0.03 m, the cut 200,000 m3 within 1 %;
- the plausibility arithmetic by hand: years 2001 to 2003, cited rock mined 100,000 kt (2001) and 200,000 kt (2002), density 2.0
  t/m3: cited 300 Mt, implied 150 Mm3, mean 150 Mt, all three years 450 Mt, implied 225 Mm3, measured cut 90 Mm3, ratios 0.6 and 0.4;
- hostile inputs: a cited figure without its source, a density of zero, a pair without a cited year, a pair without a measured cut
  all raise `PlausibilityError`.
"""

from __future__ import annotations

import copy
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "studio" / "src"))
sys.path.insert(0, str(ROOT / "tests"))

import _lidar_fixtures as fx  # noqa: E402
from pitstudio_studio.survey.lidar_pair import run_lidar  # noqa: E402
from pitstudio_studio.survey.plausibility import PlausibilityError, build_plausibility  # noqa: E402

X0, Y0, SIDE = fx.X0, fx.Y0, fx.SIDE
PIT = (X0 + 160, Y0 + 160, X0 + 260, Y0 + 260)
DUMP = (X0 + 20, Y0 + 150, X0 + 60, Y0 + 250)
OUTLINE = [[X0 + 140, Y0 + 140], [X0 + 280, Y0 + 140], [X0 + 280, Y0 + 280], [X0 + 140, Y0 + 280]]
GROUND = {
    "smrf": {"cell": 2.0, "slope": 0.5, "window": 32.0, "threshold": 0.5, "scalar": 1.25},
    "outlier": {"mean_k": 8, "multiplier": 3.0},
    "min_points": 2,
}


def _dem(path: Path) -> Path:
    import rasterio
    from rasterio.transform import from_origin

    n = int(SIDE)
    xs = X0 + np.arange(n) + 0.5
    ys = Y0 + SIDE - (np.arange(n) + 0.5)
    gx, gy = np.meshgrid(xs, ys)
    z = fx.plane(gx, gy).astype(np.float64)
    z = np.where((gx > PIT[0]) & (gx < PIT[2]) & (gy > PIT[1]) & (gy < PIT[3]), z - 20.0, z)
    z = np.where((gx > DUMP[0]) & (gx < DUMP[2]) & (gy > DUMP[1]) & (gy < DUMP[3]), z + 30.0, z)
    profile = {"driver": "GTiff", "height": n, "width": n, "count": 1, "dtype": "float32", "crs": "EPSG:26912",
               "transform": from_origin(X0, Y0 + SIDE, 1.0, 1.0), "nodata": -999999.0}  # fmt: skip
    with rasterio.open(path, "w", **profile) as dst:
        dst.write(z.astype(np.float32), 1)
    return path


def _recipe() -> dict:
    return {
        "id": "clip-test",
        "licence": {
            "spdx": "LicenseRef-USGov-PD",
            "licence_class": "public-domain",
            "attribution": "USGS, public domain",
        },
        "epochs": ["2006", "2018"],
        "period": "2006 to 2018",
        "surface_paths": ["data/raw/a/tile.las", "data/raw/b/dem.tif"],
        "dem_metadata": {
            "before": {
                "project": "lidar 2006 test",
                "vertical_datum": "unverified",
                "geoid": "unverified",
                "source": "test",
            },
            "after": {
                "project": "lidar 2018 test",
                "vertical_datum": "NAVD88",
                "geoid": "GEOID18",
                "rmse_z_m": 0.1,
                "source": "test",
            },
        },
        "grid": {"cell_m": 4.0, "min_coverage": 0.95},
        "ground": GROUND,
        "stable_ground": {"min_distance_m": 80.0, "area": "pit"},
        "rmse_nominal_m": 0.0,
        "vertical_offset": {"mode": "stable-ground-median"},
        "areas": [{"id": "pit", "label": "test pit", "footprint": OUTLINE}],
        "map_area": "pit",
    }


@pytest.mark.req("FR-017-55")
@pytest.mark.req("FR-017-33")
def test_a_dump_on_the_stable_ground_does_not_move_the_offset_or_the_sigma(tmp_path):
    x, y, z = fx.make_points(lambda a, b: fx.plane(a, b) - 0.5)
    tiles = fx.split_tiles(tmp_path / "tiles", x, y, z, cut_x=X0 + 210.0)
    summary = run_lidar(
        tmp_path / "out", tiles=tiles, dem=_dem(tmp_path / "dem.tif"), recipe=_recipe(), scratch=tmp_path / "s"
    )
    assert summary["status"] == "ok"
    sg = summary["stable_ground"]
    assert sg["sd_m"] > 5.0
    assert sg["clipped"]["sd_m"] < 0.1
    assert sg["clipped"]["n_cells"] < sg["n_cells"]
    assert summary["vertical_offset_m"] == pytest.approx(0.5, abs=0.03)
    assert summary["sigma_before_m"] == pytest.approx(sg["clipped"]["sd_m"])
    assert summary["volumes"][0]["v_cut_m3"] == pytest.approx(200_000.0, rel=0.01)


SPEC = {
    "density": {"value_t_m3": 2.0, "source": "test density document, table 1"},
    "rock_mined_kt": [
        {"year": 2001, "value_kt": 100_000, "source": "test annual filing 2001, page 5"},
        {"year": 2002, "value_kt": 200_000, "source": "test annual filing 2002, page 6"},
    ],
    "pairs": [{"id": "p", "label": "pair p", "years": [2001, 2002, 2003]}],
    "reasons": {"en": ["outline extent"], "es": ["extensión del contorno"]},
}
MEASURED = {"p": {"cut_m3": 90e6, "source": "test run"}}


@pytest.mark.req("FR-017-55")
def test_the_plausibility_arithmetic_matches_the_hand_calculation():
    out = build_plausibility(SPEC, MEASURED)
    p = out["pairs"][0]
    assert p["years_cited"] == [2001, 2002]
    assert p["cited_rock_mined_mt"] == pytest.approx(300.0)
    assert p["implied_volume_cited_mm3"] == pytest.approx(150.0)
    assert p["assumed_rock_mined_mt"] == pytest.approx(450.0)
    assert p["implied_volume_assumed_mm3"] == pytest.approx(225.0)
    assert p["measured_cut_mm3"] == pytest.approx(90.0)
    assert p["ratio_measured_to_cited"] == pytest.approx(0.6)
    assert p["ratio_measured_to_assumed"] == pytest.approx(0.4)
    assert all(r["source"] for r in out["rows"])
    assert {r["basis"] for r in out["rows"]} >= {"cited", "derived", "assumption", "measured"}


@pytest.mark.req("FR-017-55")
@pytest.mark.parametrize(
    "mutate",
    [
        lambda s, m: s["rock_mined_kt"][0].pop("source"),
        lambda s, m: s["density"].update(value_t_m3=0.0),
        lambda s, m: s["pairs"][0].update(years=[1999]),
        lambda s, m: m.pop("p"),
    ],
)
def test_hostile_plausibility_inputs_raise(mutate):
    spec, measured = copy.deepcopy(SPEC), copy.deepcopy(MEASURED)
    mutate(spec, measured)
    with pytest.raises(PlausibilityError):
        build_plausibility(spec, measured)
