"""The E2 survey pair from lidar tiles: an older, unclassified airborne lidar survey (the 2006 USGS point clouds)
against the newer 1 m lidar DEM (3DEP 2018) on one grid (FR-017-54, FR-017-55).

Steps: the ground of the older tiles is classified by PDAL SMRF and gridded at the cell of the recipe (`lidar_ground`);
the newer DEM is block-averaged onto the same grid (`coarse_pair.aggregate_dem`); the stable ground (cells farther than
a stated distance from the area of interest) gives the median of newer minus older, which is declared as a constant
vertical transform when the older vertical datum is not recorded; `run_e2` then differences the pair over each area and
writes the volume file and the three charts. The volume is written only when every area of interest lies inside the
extent of the tiles: otherwise the result is `not_run` with that reason and no number. A sensitivity table repeats the
run for the filter variants of the recipe and for no offset applied.

Usage: python -m pitstudio_studio.survey.lidar_pair RECIPE.yaml OUT_DIR --data-root DIR --scratch DIR
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np

from pitstudio.survey.real_volume import LABEL
from pitstudio_studio.survey.coarse_pair import _grid, _write_tif, aggregate_dem
from pitstudio_studio.survey.dem_prepare import EM_DASH
from pitstudio_studio.survey.e2_shards import write_e2_shards
from pitstudio_studio.survey.lidar_ground import GroundFilterError, ground_grid
from pitstudio_studio.survey.plausibility import build_plausibility
from pitstudio_studio.survey.real_run import (
    METHOD,
    SERVES,
    _chart,
    _en_es,
    _footprint,
    _not_run_chart,
    _write,
    run_e2,
)

COVERAGE_TOLERANCE_M = (
    1.0  # LAS bounds are the extreme point coordinates, so neighbouring tiles meet within centimetres
)
OFFSET_SOURCE = (
    "median of the newer minus older elevation on stable ground (cells at least {d:g} m from the area of interest, "
    "after 3-sigma clipping of real change), an empirical co-registration: the vertical datum of the older survey is "
    "not recorded"
)
NO_OFFSET_SOURCE = "no offset applied (sensitivity row): the vertical datum of the older survey is not recorded"


def _tile_entries(tiles: Sequence[Any]) -> list[tuple[Path, tuple[float, float, float, float] | None]]:
    out = []
    for t in tiles:
        if isinstance(t, (str, Path)):
            out.append((Path(t), None))
        else:
            out.append((Path(t[0]), tuple(t[1]) if t[1] is not None else None))  # type: ignore[arg-type]
    return out


def _tile_extents(tiles: Sequence[tuple[Path, tuple[float, float, float, float] | None]]) -> list[tuple[float, ...]]:
    """(xmin, ymin, xmax, ymax) of each tile from its header, cut by the clip window of the recipe."""
    import laspy

    boxes = []
    for path, clip in tiles:
        with laspy.open(path) as f:
            h = f.header
            x0, y0, x1, y1 = float(h.x_min), float(h.y_min), float(h.x_max), float(h.y_max)
        if clip is not None:
            x0, x1, y0, y1 = max(x0, clip[0]), min(x1, clip[1]), max(y0, clip[2]), min(y1, clip[3])
        if x1 > x0 and y1 > y0:
            boxes.append((x0, y0, x1, y1))
    return boxes


def _uncovered(
    areas: Sequence[Mapping[str, Any]], boxes: Sequence[tuple[float, ...]], data_root: Path | None
) -> list[str]:
    """Labels of the areas whose footprint is not inside the union of the tile extents."""
    from shapely.geometry import Polygon, box
    from shapely.ops import unary_union

    union = unary_union([box(*b).buffer(COVERAGE_TOLERANCE_M) for b in boxes]) if boxes else None
    bad = []
    for a in areas:
        fp, _ = _footprint(a, data_root)
        if len(fp) < 3:
            continue  # an area without a footprint is the whole grid: handled by the cell coverage counts
        if union is None or not union.contains(Polygon(fp)):
            bad.append(str(a["label"]))
    return bad


def _hash(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _titles(recipe: Mapping[str, Any]) -> tuple[dict, dict, dict, dict]:
    period = recipe.get("period", "2006 to 2018")
    period_es = period.replace(" to ", " a ")
    return (
        _en_es(f"Cut, fill and net surface change {period}", f"Corte, relleno y cambio neto de superficie {period_es}"),
        _en_es(f"Elevation change {period}", f"Cambio de elevación {period_es}"),
        _en_es("Cut, fill and net volume", "Volumen de corte, relleno y neto"),
        _en_es(f"Ground-filter sensitivity {period}", f"Sensibilidad del filtro de suelo {period_es}"),
    )


def _producer(recipe: Mapping[str, Any]) -> dict:
    label = LABEL if not recipe.get("run_label") else f"{LABEL}; {recipe['run_label']}"[:200]
    return {"tool": "pitstudio", "method": METHOD, "version": "pitstudio-survey-1.0", "label": label}


def _not_run(out_dir: Path, recipe: Mapping[str, Any], reason: str) -> dict:
    (out_dir / "charts").mkdir(parents=True, exist_ok=True)
    producer = _producer(recipe)
    bars, dmap, table, sens = _titles(recipe)
    doc = {
        "schema_version": "1.0",
        "volumes": [
            {
                "id": recipe["id"],
                "scope": "real",
                "method": "dem-differencing",
                "status": "not_run",
                "reason": reason[:300],
                "label": LABEL,
                "licence": dict(recipe["licence"]),
            }
        ],
    }
    _write(out_dir, "survey-volume.json", doc)
    for cid, ctype, title in (
        ("e2-volume-bars", "bar", bars),
        ("e2-difference-map", "raster", dmap),
        ("e2-volume-table", "table", table),
        ("e2-ground-sensitivity", "table", sens),
    ):
        _write(out_dir, f"charts/{cid}.json", _not_run_chart(cid, ctype, title, producer, reason[:300]))
    summary = {"kind": "e2-run", "case": "E2", "status": "not_run", "label": reason[:300], "volumes": []}
    _write(out_dir, "e2-run.json", summary)
    return summary


def _merge(base: Mapping[str, Any], row: Mapping[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(dict(base))
    for key in ("smrf", "outlier"):
        out[key] = {**out[key], **dict(row.get(key, {}))}
    if "min_points" in row:
        out["min_points"] = row["min_points"]
    return out


CLIP_SIGMA = 3.0
CLIP_MAX_ITERATIONS = 20


def _stable_values(before: np.ndarray, after: np.ndarray, transform: tuple, footprint: np.ndarray, distance: float):
    """Newer minus older on the valid cells whose centre is farther than `distance` from the footprint."""
    import shapely
    from shapely.geometry import Polygon

    a, _, c, _, e, f = transform
    ny, nx = after.shape
    gx, gy = np.meshgrid(c + (np.arange(nx) + 0.5) * a, f + (np.arange(ny) + 0.5) * e)
    near = shapely.contains_xy(Polygon(footprint).buffer(distance), gx.ravel(), gy.ravel()).reshape(after.shape)
    d = (after - before)[~near & np.isfinite(after) & np.isfinite(before)]
    if d.size < 2:
        raise ValueError("no stable-ground cell farther than the minimum distance from the area of interest")
    return d


def _clipped(d: np.ndarray) -> dict:
    """Iterative 3-sigma clipping from the median and the normalised median absolute deviation: the stable cells that
    remain once real change (waste dumps, pit walls outside the outline, a slide) is rejected."""
    med = float(np.median(d))
    sd = 1.4826 * float(np.median(np.abs(d - med)))
    keep = np.abs(d - med) <= CLIP_SIGMA * sd
    iterations = 0
    while iterations < CLIP_MAX_ITERATIONS and keep.sum() > 2:
        iterations += 1
        kept = d[keep]
        med, sd = float(np.median(kept)), float(np.std(kept, ddof=1))
        again = np.abs(d - med) <= CLIP_SIGMA * sd
        if np.array_equal(again, keep):
            break
        keep = again
    kept = d[keep]
    return {
        "n_cells": int(kept.size),
        "median_m": float(np.median(kept)),
        "mean_m": float(np.mean(kept)),
        "sd_m": float(np.std(kept, ddof=1)),
        "k_sigma": CLIP_SIGMA,
        "iterations": iterations,
    }


def _stable(
    before: np.ndarray, after: np.ndarray, transform: tuple, recipe: Mapping[str, Any], data_root: Path | None
) -> dict:
    sg = recipe["stable_ground"]
    areas = {a["id"]: a for a in recipe["areas"]}
    footprint, _ = _footprint(areas[sg["area"]], data_root)
    d = _stable_values(before, after, transform, footprint, float(sg["min_distance_m"]))
    n = int(d.size)
    med = float(np.median(d))
    var_pop = float(np.var(d))
    return {
        "mean_m": float(np.mean(d)),
        "sd_m": float(np.std(d, ddof=1)),
        "median_m": med,
        "nmad_m": 1.4826 * float(np.median(np.abs(d - med))),
        "p05_m": float(np.percentile(d, 5)),
        "p95_m": float(np.percentile(d, 95)),
        "n_cells": n,
        "min_distance_m": float(sg["min_distance_m"]),
        "rmse_after_offset_m": float(np.sqrt(var_pop + (float(np.mean(d)) - med) ** 2)),
        "clipped": _clipped(d),
    }


def _prepare_recipe(recipe: Mapping[str, Any], sigma: float, transform: dict) -> dict:
    meta = copy.deepcopy(dict(recipe["dem_metadata"]))
    meta["before"]["rmse_z_m"] = sigma
    return {**recipe, "dem_metadata": meta, "vertical_transform": transform}


def _volume_row(out: Path) -> dict:
    doc = json.loads((out / "survey-volume.json").read_text(encoding="utf-8"))
    area = doc["volumes"][0]
    return area


def _plausibility_chart(out_dir: Path, recipe: Mapping[str, Any], summary: Mapping[str, Any], producer: dict) -> dict:
    """The plausibility table against the operator's reported rock mined, as a chart-series table with its sources."""
    spec = recipe["plausibility"]
    cuts = {v["id"]: v for v in json.loads((out_dir / "survey-volume.json").read_text(encoding="utf-8"))["volumes"]}
    measured: dict[str, dict[str, Any]] = {}
    for pair in spec["pairs"]:
        m = pair["measured"]
        if m == "this-run":
            outline = cuts[f"{recipe['id']}-{spec['outline_area']}"]
            entry: dict[str, Any] = {"cut_m3": outline["v_cut_m3"], "source": f"this run, area {spec['outline_area']}"}
            wide = cuts.get(f"{recipe['id']}-{spec['wide_area']}") if spec.get("wide_area") else None
            if wide is not None and wide.get("status") == "ok":
                entry["cut_all_m3"] = wide["v_cut_m3"]
            measured[pair["id"]] = entry
        else:
            measured[pair["id"]] = dict(m)
    result = build_plausibility(spec, measured)
    cols = [
        {"id": "item", "label": _en_es("Quantity", "Magnitud"), "type": "text"},
        {"id": "value", "label": _en_es("Value", "Valor"), "type": "number", "unit": "1"},
        {"id": "unit", "label": _en_es("Unit", "Unidad"), "type": "text"},
        {"id": "basis", "label": _en_es("Basis", "Base"), "type": "text"},
        {"id": "source", "label": _en_es("Source document", "Documento fuente"), "type": "text"},
    ]
    rows = [[r["item"], r["value"], r["unit"], r["basis"], r["source"]] for r in result["rows"]]
    rows += [[f"Why they differ: {t}"[:200], None, "", "reason", ""] for t in result["reasons"]["en"]]
    period = recipe.get("period", "")
    chart = _chart(
        "e2-plausibility",
        "table",
        _en_es(
            f"Measured cut against the reported rock mined, {period}",
            f"Corte medido frente a la roca extraída informada, {period.replace(' to ', ' a ')}",
        ),
        SERVES,
        producer,
        table={"columns": cols, "rows": rows},
        caption=_en_es(
            "The last rows list why the measured cut and the reported rock mined differ.",
            "Las últimas filas indican por qué difieren el corte medido y la roca extraída informada.",
        ),
    )
    _write(out_dir, "charts/e2-plausibility.json", chart)
    return {"pairs": result["pairs"], "density_t_m3": result["density_t_m3"], "reasons": result["reasons"]}


def _release(text: str) -> str:
    """The release number of a PDAL version line such as `pdal 2.10.2 (git-version: Release)`."""
    m = re.search(r"[0-9]+[.][0-9]+[.][0-9]+", str(text))
    if m is None:
        raise ValueError(f"no release number in {text!r}")
    return m.group(0)


def _shards(out_dir, recipe, summary, producer, ground, after, offset, sigma, t6, data_root, scratch) -> dict:
    """The dz field, the footprint volume with the outline row beside it, and the ground point sample (FR-017-57)."""
    spec = recipe["shards"]
    area = next(a for a in recipe["areas"] if a["id"] == spec["area"])
    polygon, _ = _footprint(area, data_root)
    sigma_after = float(recipe["dem_metadata"]["after"]["rmse_z_m"])
    res = write_e2_shards(
        out_dir,
        before=ground.z + offset,
        after=after,
        transform=t6,
        pit_polygon=polygon,
        sigma_m=float(np.hypot(sigma, sigma_after)),
        site_origin_m=spec["site_origin_m"],
        z0_m=float(spec["z0_m"]),
        las_path=Path(scratch) / "base" / "ground.las",
        sample_n=int(spec["sample_n"]),
        seed=int(spec["seed"]),
        offset_m=offset,
        solver={"name": "pdal", "version": _release(ground.report["pdal_version"])},
    )
    fp, ol = res["footprint"], res["outline"]
    columns = [
        {"id": "area", "label": _en_es("Area of interest", "Area de interés"), "type": "text"},
        {"id": "cut", "label": _en_es("Cut", "Corte"), "type": "number", "unit": "m3"},
        {"id": "fill", "label": _en_es("Fill", "Relleno"), "type": "number", "unit": "m3"},
        {"id": "net", "label": _en_es("Net", "Neto"), "type": "number", "unit": "m3"},
        {"id": "cells", "label": _en_es("Cells", "Celdas"), "type": "number", "unit": "1"},
    ]
    rows = [
        [
            f"Change footprint (|dz| above {fp['threshold_m']:.3f} m, connected to the pit)",
            fp["v_cut_m3"],
            fp["v_fill_m3"],
            fp["v_net_m3"],
            fp["cells"],
        ],
        ["A1 pit outline (sensitivity row)", ol["v_cut_m3"], ol["v_fill_m3"], ol["v_net_m3"], ol["cells"]],
    ]
    chart = _chart(
        "e2-footprint-volume",
        "table",
        _en_es(
            "Volume over the change footprint and over the A1 outline",
            "Volumen sobre la huella de cambio y sobre el contorno A1",
        ),
        SERVES,
        producer,
        table={"columns": columns, "rows": rows},
        caption=_en_es(
            "The change footprint is the area of the dz field; the A1 outline volume stays as a sensitivity row.",
            "La huella de cambio es el área del campo dz; el volumen del contorno A1 queda como fila de sensibilidad.",
        ),
    )
    _write(out_dir, "charts/e2-footprint-volume.json", chart)
    return res


def run_lidar(
    out_dir: Path,
    *,
    tiles: Sequence[Any],
    dem: Path,
    recipe: Mapping[str, Any],
    scratch: Path,
    data_root: Path | None = None,
    pdal: Path | None = None,
) -> dict:
    """Ground surface, stable-ground offset, volumes, bounds, sensitivity table; returns the `e2-run.json` content."""
    out_dir, scratch = Path(out_dir), Path(scratch)
    out_dir.mkdir(parents=True, exist_ok=True)
    scratch.mkdir(parents=True, exist_ok=True)
    entries = _tile_entries(tiles)
    boxes = _tile_extents(entries)
    missing = _uncovered(recipe["areas"], boxes, data_root)
    if missing:
        reason = (
            f"Not run {EM_DASH} the tiles do not cover the whole outline of the area of interest ({'; '.join(missing)})"
        )
        return _not_run(out_dir, recipe, reason)

    cell = float(recipe["grid"]["cell_m"])
    transform, shape, crs = _grid(dem, cell)
    t6 = tuple(float(v) for v in tuple(transform)[:6])
    after = aggregate_dem(dem, transform, crs, shape, float(recipe["grid"].get("min_coverage", 0.95)))
    after_path = _write_tif(scratch / "dem-newer-grid.tif", after, transform, crs)

    def build(params: Mapping[str, Any], name: str):
        ground = ground_grid(
            entries, transform=t6, shape=shape, params=params, scratch=scratch / name, crs=crs, pdal=pdal
        )
        path = _write_tif(scratch / f"ground-{name}.tif", ground.z, transform, crs)
        return ground, path

    def run_variant(offset: float | None, target: Path, ground_path: Path, ground: Any):
        stable = _stable(ground.z, after, t6, recipe, data_root)
        applied = stable["clipped"]["median_m"] if offset is None else offset
        source = (
            OFFSET_SOURCE.format(d=float(recipe["stable_ground"]["min_distance_m"]))
            if offset is None
            else NO_OFFSET_SOURCE
        )
        sigma = max(float(recipe.get("rmse_nominal_m", 0.0)), stable["clipped"]["sd_m"])
        vt = {"kind": "constant", "offset_m": float(applied), "source": source}
        summary = run_e2(
            target,
            path_2018=ground_path,
            path_2023=after_path,
            recipe=_prepare_recipe(recipe, sigma, vt),
            data_root=data_root,
        )
        return summary, stable, sigma, float(applied)

    base_params = copy.deepcopy(dict(recipe["ground"]))
    mode = recipe.get("vertical_offset", {}).get("mode", "stable-ground-median")
    if mode != "stable-ground-median":
        raise ValueError(f"unknown vertical_offset mode {mode!r}")
    base_ground, base_path = build(base_params, "base")
    summary, stable, sigma, offset = run_variant(None, out_dir, base_path, base_ground)
    if summary["status"] != "ok":
        return summary

    def row(
        rid: str, label: str, params: Mapping[str, Any], applied: float, stable_stats: dict, vol: dict, ground: Any
    ) -> dict:
        return {
            "id": rid,
            "label": label,
            "smrf": dict(params["smrf"]),
            "outlier": dict(params["outlier"]),
            "min_points": params["min_points"],
            "vertical_offset_m": applied,
            "v_cut_m3": vol["v_cut_m3"],
            "v_fill_m3": vol["v_fill_m3"],
            "v_net_m3": vol["v_net_m3"],
            "cells_valid": vol["cells"]["valid"],
            "nodata_fraction": vol["cells"]["nodata_fraction"],
            "stable_median_m": stable_stats["clipped"]["median_m"],
            "stable_sd_m": stable_stats["clipped"]["sd_m"],
            "stable_cells": stable_stats["clipped"]["n_cells"],
            "points_ground": ground.report["points_ground"],
        }

    base_vol = _volume_row(out_dir)
    rows = [row("base", "base parameters", base_params, offset, stable, base_vol, base_ground)]
    for var in recipe.get("sensitivity", []):
        params = _merge(base_params, var)
        g, p = build(params, f"var-{var['id']}")
        s_dir = scratch / f"run-{var['id']}"
        s_dir.mkdir(parents=True, exist_ok=True)
        _, st, _, off = run_variant(None, s_dir, p, g)
        rows.append(row(var["id"], var.get("label", var["id"]), params, off, st, _volume_row(s_dir), g))
    zero_dir = scratch / "run-no-offset"
    zero_dir.mkdir(parents=True, exist_ok=True)
    run_variant(0.0, zero_dir, base_path, base_ground)
    rows.append(
        row("no offset applied", "no offset applied", base_params, 0.0, stable, _volume_row(zero_dir), base_ground)
    )

    areas = {a["id"]: a for a in recipe["areas"]}
    extra_stable = []
    for dist in recipe["stable_ground"].get("sensitivity_distances_m", []):
        alt = {**recipe, "stable_ground": {**recipe["stable_ground"], "min_distance_m": float(dist)}}
        extra_stable.append(_stable(base_ground.z, after, t6, alt, data_root))
    sens_title = _titles(recipe)[3]
    producer = _producer(recipe)
    columns = [
        {"id": "variant", "label": _en_es("Variant", "Variante"), "type": "text"},
        {"id": "slope", "label": _en_es("SMRF slope", "Pendiente SMRF"), "type": "number", "unit": "1"},
        {"id": "window", "label": _en_es("SMRF window", "Ventana SMRF"), "type": "number", "unit": "m"},
        {"id": "cut", "label": _en_es("Cut", "Corte"), "type": "number", "unit": "m3"},
        {"id": "fill", "label": _en_es("Fill", "Relleno"), "type": "number", "unit": "m3"},
        {"id": "net", "label": _en_es("Net", "Neto"), "type": "number", "unit": "m3"},
        {"id": "offset", "label": _en_es("Offset applied", "Desfase aplicado"), "type": "number", "unit": "m"},
        {
            "id": "sd",
            "label": _en_es("Stable-ground sd, clipped", "Desv. est. terreno estable, recortada"),
            "type": "number",
            "unit": "m",
        },
        {"id": "ground", "label": _en_es("Ground points", "Puntos de suelo"), "type": "number", "unit": "1"},
        {"id": "cells", "label": _en_es("Valid cells", "Celdas válidas"), "type": "number", "unit": "1"},
    ]
    table_rows = [
        [
            r["label"],
            r["smrf"]["slope"],
            r["smrf"]["window"],
            r["v_cut_m3"],
            r["v_fill_m3"],
            r["v_net_m3"],
            r["vertical_offset_m"],
            r["stable_sd_m"],
            r["points_ground"],
            r["cells_valid"],
        ]
        for r in rows
    ]
    chart = _chart(
        "e2-ground-sensitivity",
        "table",
        sens_title,
        SERVES,
        producer,
        table={"columns": columns, "rows": table_rows},
        caption=_en_es(
            "Volume over the area of interest for the SMRF slope and window variants, and with no vertical offset.",
            "Volumen sobre el área de interés para las variantes de pendiente y ventana SMRF y sin desfase vertical.",
        ),
    )
    _write(out_dir, "charts/e2-ground-sensitivity.json", chart)

    summary["charts"] = [*summary.get("charts", []), "e2-ground-sensitivity"]
    if "plausibility" in recipe:
        summary["plausibility"] = _plausibility_chart(out_dir, recipe, summary, producer)
        summary["charts"].append("e2-plausibility")
    if "shards" in recipe:
        summary["shards"] = _shards(
            out_dir, recipe, summary, producer, base_ground, after, offset, sigma, t6, data_root, scratch
        )
        summary["charts"].append("e2-footprint-volume")
    summary.update(
        {
            "ground": base_ground.report,
            "stable_ground": stable,
            "stable_ground_sensitivity": extra_stable,
            "vertical_offset_m": offset,
            "sigma_before_m": sigma,
            "sensitivity": rows,
            "grid": {"cell_m": cell, "shape": [int(shape[0]), int(shape[1])], "crs": crs},
            "dem_source_sha256": _hash(Path(dem)),
            "area_labels": {k: v["label"] for k, v in areas.items()},
        }
    )
    _write(out_dir, "e2-run.json", summary)
    return summary


def main(argv: Sequence[str] | None = None) -> int:
    import yaml

    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("recipe", type=Path, help="a recipe YAML: the params of its first stage are the run parameters")
    p.add_argument("out_dir", type=Path)
    p.add_argument("--data-root", type=Path, required=True)
    p.add_argument("--scratch", type=Path, required=True)
    a = p.parse_args(argv)
    doc = yaml.safe_load(a.recipe.read_text(encoding="utf-8"))
    recipe = doc["stages"][0]["params"] if "stages" in doc else doc
    tiles = [(a.data_root / t["file"], t.get("clip")) for t in recipe["tiles"]]
    summary = run_lidar(
        a.out_dir, tiles=tiles, dem=a.data_root / recipe["dem"], recipe=recipe, scratch=a.scratch, data_root=a.data_root
    )
    keys = ("status", "label", "stable_ground", "vertical_offset_m", "sigma_before_m", "volumes")
    print(json.dumps({k: summary[k] for k in keys if k in summary}, indent=1))
    return 0 if summary["status"] == "ok" else 2


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["GroundFilterError", "main", "run_lidar"]
