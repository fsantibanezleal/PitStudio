# ruff: noqa: E501, PT018
"""T-017-106: the E2 survey pair from unclassified lidar tiles (2006) against a 1 m lidar DEM (2018) at 4 m: PDAL SMRF ground
surface, stable-ground check, volumes with bounds, a sensitivity row, and no volume when the tiles do not cover the outline
(pipeline test of the studio environment).

Requirements: FR-017-30, FR-017-31, FR-017-32, FR-017-33, FR-017-34, FR-017-51.

Spec: specs/017-planning-survey/spec.md FR-017-30..34. The older epoch has no recorded vertical datum, so the run declares a
constant vertical transform measured on stable ground (its source text says so) and reports the volume without it as a
sensitivity row; the bounds use the larger of the nominal RMSEz of the older epoch and the standard deviation measured on
stable ground.

Oracles (none of them is the code under test), on LAS tiles and a GeoTIFF written by the test:
- 2006 ground: the plane z = 1500 + 0.05 (x - x0) + 0.02 (y - y0) minus 0.5 m (the unknown datum offset), three 12 m boxes on
  stable ground (not ground);
- 2018 DEM (1 m, EPSG:26912): the plane minus a 100 x 100 m pit of depth 20 m whose edges lie on 4 m cell edges, so the 4 m
  block means are exact: V_cut over the outline (a 140 m square around the pit) is 100 x 100 x 20 = 200,000 m3 once the measured
  stable-ground offset (+0.5 m) is applied (tolerance 1 %: the means of 2006 points in a cell carry a centroid error), and
  100 x 100 x 19.5 = 195,000 m3 without it, with a fill of 0.5 x (140^2 - 100^2) = 4,800 m3;
- stable ground (cells farther than 80 m from the outline): mean of 2018 minus 2006 is 0.5 m within 0.03 m;
- the bounds from the formulas of FR-017-33 with the sigma values the run records;
- the outline must lie inside the extent of the tiles: with only the west tile (x up to the middle of the pit) the status is
  `not_run`, the reason names the outline, and no file holds a volume number;
- no output holds an absolute path.

Expected public API (module `pitstudio_studio.survey.lidar_pair`, studio environment):
    run_lidar(out_dir, *, tiles, dem, recipe, scratch, data_root=None, pdal=None) -> dict
        recipe: run_e2 keys plus `dem_metadata`, `grid` {cell_m, min_coverage}, `ground` {smrf, outlier, min_points},
        `stable_ground` {min_distance_m, area}, `rmse_nominal_m` (older epoch), `vertical_offset` {mode}, `sensitivity` (list of
        {id, smrf: {...}}). Writes the `run_e2` files, `charts/e2-ground-sensitivity.json` and `e2-run.json`, which holds
        `ground` {params, pdal_version, pipeline, points_read, points_ground}, `stable_ground`, `vertical_offset_m`,
        `sigma_before_m`, `sensitivity` (one row per variant, the base first, then `no offset applied`).
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "studio" / "src"))
sys.path.insert(0, str(ROOT / "tests"))

import _lidar_fixtures as fx  # noqa: E402
from pitstudio_studio.survey.lidar_pair import run_lidar  # noqa: E402

X0, Y0, SIDE = fx.X0, fx.Y0, fx.SIDE
D06 = -0.5
PIT = (X0 + 160, Y0 + 160, X0 + 260, Y0 + 260)
OUTLINE = [[X0 + 140, Y0 + 140], [X0 + 280, Y0 + 140], [X0 + 280, Y0 + 280], [X0 + 140, Y0 + 280]]
BOXES = [
    (X0 + 40, Y0 + 40, X0 + 52, Y0 + 52, 8.0),
    (X0 + 330, Y0 + 60, X0 + 342, Y0 + 72, 8.0),
    (X0 + 40, Y0 + 330, X0 + 52, Y0 + 342, 8.0),
]
GROUND = {
    "smrf": {"cell": 2.0, "slope": 0.5, "window": 32.0, "threshold": 0.5, "scalar": 1.25},
    "outlier": {"mean_k": 8, "multiplier": 3.0},
    "min_points": 2,
}


def _write_dem(path: Path) -> Path:
    import rasterio
    from rasterio.transform import from_origin

    n = int(SIDE)
    xs = X0 + np.arange(n) + 0.5
    ys = Y0 + SIDE - (np.arange(n) + 0.5)
    z = fx.plane(xs[None, :], ys[:, None]).astype(np.float64)
    gx, gy = np.meshgrid(xs, ys)
    z = np.where((gx > PIT[0]) & (gx < PIT[2]) & (gy > PIT[1]) & (gy < PIT[3]), z - 20.0, z)
    profile = {"driver": "GTiff", "height": n, "width": n, "count": 1, "dtype": "float32", "crs": "EPSG:26912",
               "transform": from_origin(X0, Y0 + SIDE, 1.0, 1.0), "nodata": -999999.0}  # fmt: skip
    with rasterio.open(path, "w", **profile) as dst:
        dst.write(z.astype(np.float32), 1)
    return path


def _recipe() -> dict:
    return {
        "id": "lidar-test",
        "licence": {
            "spdx": "LicenseRef-USGov-PD",
            "licence_class": "public-domain",
            "attribution": "USGS, public domain",
        },
        "epochs": ["2006", "2018"],
        "period": "2006 to 2018",
        "run_label": "survey 4 m, 2006 to 2018",
        "surface_paths": ["data/raw/lidar-2006-test/tile.las", "data/raw/lidar-2018-test/dem.tif"],
        "dem_metadata": {
            "before": {
                "project": "lidar 2006 test",
                "vertical_datum": "unverified",
                "geoid": "unverified",
                "source": "the test tiles carry no CRS record",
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
        "rmse_nominal_m": 0.15,
        "vertical_offset": {"mode": "stable-ground-median"},
        "sensitivity": [
            {"id": "slope-0.3", "smrf": {"slope": 0.3}},
            {"id": "window-16", "smrf": {"window": 16.0}},
        ],
        "areas": [{"id": "pit", "label": "test pit", "footprint": OUTLINE}],
        "map_area": "pit",
    }


def _tiles(tmp: Path, *, west_only: bool = False) -> list[Path]:
    x, y, z = fx.make_points(lambda a, b: fx.plane(a, b) + D06, boxes=BOXES)
    tiles = fx.split_tiles(tmp / "tiles", x, y, z, cut_x=X0 + 210.0)
    return tiles[:1] if west_only else tiles


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("lidar-pair")
    dem = _write_dem(tmp / "dem.tif")
    out = tmp / "out"
    summary = run_lidar(out, tiles=_tiles(tmp), dem=dem, recipe=_recipe(), scratch=tmp / "scratch")
    return tmp, out, summary


def _vol(out: Path) -> dict:
    return json.loads((out / "survey-volume.json").read_text(encoding="utf-8"))["volumes"][0]


@pytest.mark.req("FR-017-55")
@pytest.mark.req("FR-017-30")
@pytest.mark.req("FR-017-34")
def test_volume_matches_the_pit_once_the_stable_ground_offset_is_applied(run):
    _tmp, out, summary = run
    assert summary["status"] == "ok"
    v = _vol(out)
    assert v["status"] == "ok"
    assert v["v_cut_m3"] == pytest.approx(200_000.0, rel=0.01)
    assert v["v_fill_m3"] < 1_000.0
    assert v["v_net_m3"] == pytest.approx(v["v_fill_m3"] - v["v_cut_m3"], abs=1e-6)
    assert v["polygon"]["overlap_ratio"] == pytest.approx(1.0, abs=1e-9)


@pytest.mark.req("FR-017-55")
@pytest.mark.req("FR-017-32")
def test_stable_ground_offset_is_measured_declared_and_recorded(run):
    _tmp, out, summary = run
    sg = summary["stable_ground"]
    assert sg["mean_m"] == pytest.approx(0.5, abs=0.03)
    assert sg["sd_m"] < 0.15
    assert sg["n_cells"] > 1000
    assert sg["min_distance_m"] == 80.0
    assert summary["vertical_offset_m"] == pytest.approx(0.5, abs=0.03)
    vt = _vol(out)["surfaces"]["before"]
    assert vt["vertical_datum"] == "unverified"
    t = _vol(out)["vertical_transform"]
    assert t["kind"] == "constant" and "stable" in t["source"].lower()
    assert t["offset_m"] == pytest.approx(summary["vertical_offset_m"])


@pytest.mark.req("FR-017-33")
def test_bounds_follow_the_formulas_with_the_recorded_sigma(run):
    _tmp, out, summary = run
    v = _vol(out)
    n = v["cells"]["valid"]
    s0, s1 = summary["sigma_before_m"], 0.1
    assert s0 == pytest.approx(max(0.15, summary["stable_ground"]["clipped"]["sd_m"]))
    root = math.sqrt(s0**2 + s1**2)
    assert v["uncertainty_m3"]["uncorrelated"] == pytest.approx(16.0 * math.sqrt(n) * root, rel=1e-6)
    assert v["uncertainty_m3"]["correlated"] == pytest.approx(16.0 * n * root, rel=1e-6)


@pytest.mark.req("FR-017-54")
def test_ground_parameters_pdal_version_and_counts_are_in_the_run(run):
    _tmp, _out, summary = run
    g = summary["ground"]
    assert g["params"] == GROUND
    assert g["pdal_version"].startswith("pdal ")
    assert any(s.get("type") == "filters.smrf" and s["slope"] == 0.5 for s in g["pipeline"])
    assert 0 < g["points_ground"] < g["points_read"]
    assert g["tiles"] and all(len(t["sha256"]) == 64 for t in g["tiles"])


@pytest.mark.req("FR-017-55")
def test_sensitivity_has_the_base_the_two_variants_and_the_unapplied_offset(run):
    _tmp, out, summary = run
    rows = summary["sensitivity"]
    assert [r["id"] for r in rows] == ["base", "slope-0.3", "window-16", "no offset applied"]
    assert rows[0]["v_cut_m3"] == pytest.approx(_vol(out)["v_cut_m3"], rel=1e-9)
    for r in rows[:3]:
        assert r["v_cut_m3"] == pytest.approx(200_000.0, rel=0.02)
    no_offset = rows[3]
    assert no_offset["v_cut_m3"] == pytest.approx(195_000.0, rel=0.01)
    assert no_offset["v_fill_m3"] == pytest.approx(4_800.0, rel=0.05)
    chart = json.loads((out / "charts" / "e2-ground-sensitivity.json").read_text(encoding="utf-8"))
    assert chart["chart_type"] == "table"
    assert len(chart["table"]["rows"]) == 4


@pytest.mark.req("FR-017-51")
def test_every_chart_file_is_written_with_the_producer_label(run):
    _tmp, out, _summary = run
    for name in ("e2-volume-bars", "e2-difference-map", "e2-volume-table", "e2-ground-sensitivity"):
        doc = json.loads((out / "charts" / f"{name}.json").read_text(encoding="utf-8"))
        assert "measurement, not validation" in doc["producer"]["label"]
        assert "survey 4 m, 2006 to 2018" in doc["producer"]["label"]


@pytest.mark.req("FR-017-51")
def test_no_output_holds_an_absolute_path(run):
    tmp, out, _summary = run
    needles = {str(tmp), str(tmp).replace("\\", "/"), "C:\\Users", "C:/Users"}
    for f in out.rglob("*.json"):
        text = f.read_text(encoding="utf-8")
        assert not any(n in text for n in needles), f.name
        assert "\r" not in text


@pytest.mark.req("FR-017-55")
def test_tiles_that_do_not_cover_the_outline_give_no_volume(tmp_path):
    dem = _write_dem(tmp_path / "dem.tif")
    out = tmp_path / "out"
    summary = run_lidar(
        out, tiles=_tiles(tmp_path, west_only=True), dem=dem, recipe=_recipe(), scratch=tmp_path / "scratch"
    )
    assert summary["status"] == "not_run"
    assert "outline" in summary["label"].lower()
    doc = json.loads((out / "survey-volume.json").read_text(encoding="utf-8"))
    assert all(v["status"] == "not_run" for v in doc["volumes"])
    for f in out.rglob("*.json"):
        text = f.read_text(encoding="utf-8")
        assert "v_cut_m3" not in text and "v_net_m3" not in text, f.name
