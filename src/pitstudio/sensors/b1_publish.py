"""Case B1 sensor results bundle: chart series, sample frames, web cloud shards, the results summary and the import spec.

`build_bundle(root, out)` reads the folders the sensor render job wrote under `root` (`probe`, `doppler`, `s1-<target>`,
`s4a-<target>`, `s3`, `s2`, optionally `rerun` and `rain-*`) and writes a folder that `studio import-run` and
`studio publish` take as it is. A scenario whose folder is absent is written as a "not yet run" chart with its reason and no
value (FR-013-41, ADR-0040). Every chart names its producer, method, version and label; the label says the dust is the
open post-model on the clean returns and that the radar is assumed immune (FR-013-24). No timing, throughput or GPU figure
is written (FR-013-32). Run in the pipeline environment (pyarrow, zarr, Pillow, matplotlib, `pitstudio_pipeline.chartkit`).
"""

# ruff: noqa: E501, PERF401
from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np

from pitstudio.sensors import b1_post as post
from pitstudio.sensors import b1_scenario as sc
from pitstudio.sensors import camera, metrics, quantise

CASE = "B1"
JOB = "b1-sensors"
RADAR_LABEL = metrics.RADAR_LABEL
HAZE_CONCENTRATIONS = (0.0, 100.0, 301.3, 1000.0, 3000.0, 5800.0, 10000.0, 30210.0)
TARGET_EN = {
    "light-vehicle": "light vehicle",
    "person-vest": "person with a retroreflective vest",
    "boulder": "boulder (box proxy)",
    "oncoming-truck": "oncoming haul truck (box proxy)",
}
TARGET_ES = {
    "light-vehicle": "vehiculo liviano",
    "person-vest": "persona con chaleco retrorreflectante",
    "boulder": "roca (caja equivalente)",
    "oncoming-truck": "camion de acarreo en sentido contrario (caja equivalente)",
}
DUST_EN = "Dust is not rendered: open post-model on clean RTX returns; radar dust immunity assumed (UNVERIFIED)."
DUST_ES = (
    "Polvo no renderizado: posmodelo abierto sobre retornos limpios; radar inmune al polvo supuesto (SIN VERIFICAR)."
)
DUST_NOTE = (
    "Dust is not rendered: it is PitStudio's open Beer-Lambert post-model (Phillips, Guenther and McAree 2017 thresholds) applied to the clean RTX returns, "
    "as a uniform layer from 5 m ahead of the sensor to the target centre. The radar output does not depend on dust: "
    + RADAR_LABEL
    + "."
)
DUST_NOTE_ES = (
    "El polvo no se renderiza: es el posmodelo abierto de Beer-Lambert de PitStudio (umbrales de Phillips, Guenther y McAree 2017) aplicado a los retornos limpios de RTX, "
    "como una capa uniforme desde 5 m delante del sensor hasta el centro del objetivo. La salida del radar no depende del polvo: radar inmune al polvo supuesto (SIN VERIFICAR)."
)


def c3_concentrations(assets_root: str | Path, run: str = post.C3_RUN) -> dict[str, float]:
    """The PM10 levels of the published C3 plume run: the receptor mean, the map colour-scale maximum and the map maximum."""
    base = Path(assets_root) / run
    summary = json.loads((base / "results-summary.json").read_text(encoding="utf-8"))
    mean = next(h["value"] for h in summary["headline"] if h["kpi"] == "receptor_concentration")
    chart = json.loads((base / "charts" / "c3-plume-map.json").read_text(encoding="utf-8"))
    vmax = float(chart["raster"]["colour"]["vmax"])
    top = next(m["value_text"] for m in chart["markers"] if m["id"] == "max-concentration")
    maximum = float(top.split()[0])
    return {"receptor mean": float(mean), "map scale maximum": vmax, "map maximum": maximum}


def _bi(en: str, es: str) -> dict[str, str]:
    return {"en": en, "es": es}


def _prod(version: str) -> dict[str, str]:
    from pitstudio_pipeline import chartkit

    label = f"{post.LABEL}; RTX renders, dust by the open post-model, radar dust immunity assumed (UNVERIFIED)"
    return chartkit.producer(post.PRODUCER_TOOL, post.METHOD, version, label)


def _write(doc: dict[str, Any], folder: Path) -> Path:
    from pitstudio_pipeline import chartkit

    errors = chartkit.problems(doc)
    if errors:
        raise ValueError(f"chart {doc['id']}: {'; '.join(e[:90] for e in errors[:6])}")
    return chartkit.write(doc, folder)


def _x_levels() -> list[float]:
    return list(post.LEVELS)[::-1]  # ascending transmittance: 0.02 ... 1.0


# ---------------------------------------------------------------------------------------------------------- charts
def _pd_chart(a: dict[str, Any], prod: dict[str, str], version: str) -> dict[str, Any]:
    from pitstudio_pipeline import chartkit

    target = a["target"]
    keys = [f"T{t:g}" for t in _x_levels()]
    series = []
    names = {
        "rotary-64": ("Rotary 64-channel lidar", "Lidar rotatorio de 64 canales"),
        "solid-state-120": ("Solid-state 120 degree lidar", "Lidar de estado solido de 120 grados"),
        post.RADAR: ("77 GHz radar (dust-independent, assumed)", "Radar de 77 GHz (independiente del polvo, supuesto)"),
    }
    for sid, (en, es) in names.items():
        if sid not in a["sensors"]:
            continue
        cells = [a["sensors"][sid]["pd"][k] for k in keys]
        series.append(
            chartkit.series(
                sid,
                _bi(en, es),
                _x_levels(),
                [c["pd"] for c in cells],
                n=cells[0]["n"],
                lo=[c["lo"] for c in cells],
                hi=[c["hi"] for c in cells],
                band_label=_bi("95 % Wilson interval", "Intervalo de Wilson de 95 %"),
            )
        )
    return chartkit.chart(
        f"b1-sensors-pd-{target}",
        CASE,
        "line",
        _bi(
            f"Detection probability of a {TARGET_EN[target]} against dust transmittance",
            f"Probabilidad de deteccion de {TARGET_ES[target]} segun la transmitancia del polvo",
        ),
        prod,
        post.SERVES,
        caption=_bi(
            f"Frames within 100 m with at least {post.K_MIN} target points (radar: 1 detection); T1 from sensor to target. "
            + DUST_EN,
            f"Cuadros a menos de 100 m con {post.K_MIN}+ puntos (radar: 1 deteccion); T1 sensor-objetivo. " + DUST_ES,
        ),
        x_axis=chartkit.axis(
            "One-way transmittance T1 of the dust layer", "Transmitancia unidireccional T1 de la capa de polvo", "1"
        ),
        y_axis=chartkit.axis("Detection probability", "Probabilidad de deteccion", "1"),
        series=series,
    )


def _points_chart(analyses: list[dict[str, Any]], prod: dict[str, str]) -> dict[str, Any]:
    from pitstudio_pipeline import chartkit

    keys = [f"T{t:g}" for t in _x_levels()]
    series = [
        chartkit.series(
            a["target"],
            _bi(TARGET_EN[a["target"]], TARGET_ES[a["target"]]),
            _x_levels(),
            [a["sensors"]["rotary-64"]["pd"][k]["points"] for k in keys],
            n=a["sensors"]["rotary-64"]["pd"][keys[0]]["n"],
        )
        for a in analyses
        if "rotary-64" in a["sensors"]
    ]
    return chartkit.chart(
        "b1-sensors-points-on-target",
        CASE,
        "line",
        _bi(
            "Points on target of the rotary lidar against dust transmittance",
            "Puntos sobre el objetivo del lidar rotatorio segun la transmitancia del polvo",
        ),
        prod,
        post.SERVES,
        caption=_bi(
            "Mean returns inside the target box within 100 m after the dust rule. " + DUST_EN,
            "Media de retornos en la caja del objetivo a menos de 100 m tras la regla de polvo. " + DUST_ES,
        ),
        x_axis=chartkit.axis(
            "One-way transmittance T1 of the dust layer", "Transmitancia unidireccional T1 de la capa de polvo", "1"
        ),
        y_axis=chartkit.axis("Points on target", "Puntos sobre el objetivo", "1"),
        series=series,
    )


def _range_chart(analyses: list[dict[str, Any]], prod: dict[str, str]) -> dict[str, Any]:
    from pitstudio_pipeline import chartkit

    keys = [f"T{t:g}" for t in _x_levels()]
    series = []
    for a in analyses:
        if "rotary-64" in a["sensors"]:
            series.append(
                chartkit.series(
                    f"lidar-{a['target']}",
                    _bi(f"Lidar, {TARGET_EN[a['target']]}", f"Lidar, {TARGET_ES[a['target']]}"),
                    _x_levels(),
                    [post.r_det(a, "rotary-64", k) for k in keys],
                )
            )
    for a in analyses:
        if post.RADAR in a["sensors"] and a["target"] in ("light-vehicle", "person-vest"):
            series.append(
                chartkit.series(
                    f"radar-{a['target']}",
                    _bi(f"Radar, {TARGET_EN[a['target']]}", f"Radar, {TARGET_ES[a['target']]}"),
                    _x_levels(),
                    [post.r_det(a, post.RADAR, k) for k in keys],
                    draw="step",
                )
            )
    return chartkit.chart(
        "b1-sensors-detection-range",
        CASE,
        "line",
        _bi(
            "Detection range against dust transmittance: lidar and radar",
            "Alcance de deteccion segun la transmitancia del polvo: lidar y radar",
        ),
        prod,
        post.SERVES,
        caption=_bi(
            "R_det: lower edge of the largest 5 m bin with P_d at least 0.9; a gap means none reached 0.9. " + DUST_EN,
            "R_det: borde inferior del mayor intervalo de 5 m con P_d >= 0,9; hueco: ninguno llego. " + DUST_ES,
        ),
        x_axis=chartkit.axis(
            "One-way transmittance T1 of the dust layer", "Transmitancia unidireccional T1 de la capa de polvo", "1"
        ),
        y_axis=chartkit.axis("Detection range", "Alcance de deteccion", "m"),
        series=series[:12],
    )


def _dust_chart(analyses: list[dict[str, Any]], prod: dict[str, str]) -> dict[str, Any]:
    from pitstudio_pipeline import chartkit

    keys = [f"T{t:g}" for t in _x_levels()]
    series = []
    for sid, (en, es) in (
        ("rotary-64", ("Rotary lidar (2 echoes)", "Lidar rotatorio (2 ecos)")),
        ("solid-state-120", ("Solid-state lidar (1 echo)", "Lidar de estado solido (1 eco)")),
    ):
        vals = [[a["sensors"][sid]["pd"][k]["dust_per_1e4"] for a in analyses if sid in a["sensors"]] for k in keys]
        if vals and vals[0]:
            series.append(
                chartkit.series(sid, _bi(en, es), _x_levels(), [float(np.mean(v)) for v in vals], n=len(vals[0]))
            )
    return chartkit.chart(
        "b1-sensors-false-dust-returns",
        CASE,
        "line",
        _bi(
            "False dust returns per 10,000 beams against dust transmittance",
            "Retornos falsos de polvo por 10.000 haces segun la transmitancia del polvo",
        ),
        prod,
        post.SERVES,
        caption=_bi(
            "Dust returns at the 5 m leading edge, mean of the four targets. " + DUST_EN,
            "Retornos de polvo en el borde de 5 m, media de los cuatro objetivos. " + DUST_ES,
        ),
        x_axis=chartkit.axis(
            "One-way transmittance T1 of the dust layer", "Transmitancia unidireccional T1 de la capa de polvo", "1"
        ),
        y_axis=chartkit.axis("False dust returns", "Retornos falsos de polvo", "1/(10^4 beams)"),
        series=series,
    )


def _ttc_chart(analyses: list[dict[str, Any]], prod: dict[str, str]) -> dict[str, Any]:
    from pitstudio_pipeline import chartkit

    keys = [f"T{t:g}" for t in _x_levels()]
    series = []
    for a in analyses:
        if "rotary-64" in a["sensors"]:
            series.append(
                chartkit.series(
                    f"lidar-{a['target']}",
                    _bi(f"Lidar, {TARGET_EN[a['target']]}", f"Lidar, {TARGET_ES[a['target']]}"),
                    _x_levels(),
                    [post.ttc_margin(a, "rotary-64", k, 40.0) for k in keys],
                )
            )
    return chartkit.chart(
        "b1-sensors-ttc-margin",
        CASE,
        "line",
        _bi(
            "Time-to-collision margin at 40 km/h against dust transmittance",
            "Margen de tiempo hasta la colision a 40 km/h segun la transmitancia del polvo",
        ),
        prod,
        post.SERVES,
        caption=_bi(
            "Margin = R_det / v - 3 s at 40 km/h; negative: cannot stop in time; a gap: no R_det. " + DUST_EN,
            "Margen = R_det / v - 3 s a 40 km/h; negativo: no alcanza a frenar; hueco: sin R_det. " + DUST_ES,
        ),
        x_axis=chartkit.axis(
            "One-way transmittance T1 of the dust layer", "Transmitancia unidireccional T1 de la capa de polvo", "1"
        ),
        y_axis=chartkit.axis("TTC margin", "Margen de TTC", "s"),
        series=series,
    )


def _verdict_chart(analyses: list[dict[str, Any]], prod: dict[str, str]) -> dict[str, Any]:
    from pitstudio_pipeline import chartkit

    keys = [f"T{t:g}" for t in _x_levels()]
    rows = []
    for a in analyses:
        verdict = a.get("verdict", {}).get("rotary-64")
        if not verdict:
            continue
        for k in keys:
            v = verdict[k]
            rows.append(
                [
                    TARGET_EN[a["target"]],
                    float(k[1:]),
                    post.r_det(a, "rotary-64", k),
                    post.r_det(a, post.RADAR, k),
                    v["verdict"],
                    None if v.get("mean_diff") is None else round(float(v["mean_diff"]), 4),
                    None if v.get("ci_low") is None else round(float(v["ci_low"]), 4),
                    None if v.get("ci_high") is None else round(float(v["ci_high"]), 4),
                    v["n"],
                ]
            )
    if not rows:
        return _not_run_chart(
            "b1-sensors-lidar-vs-radar",
            _bi("Lidar versus radar", "Lidar contra radar"),
            _bi(
                "No approach has both a lidar run and a radar run yet.",
                "Ningun acercamiento tiene aun una corrida de lidar y una de radar.",
            ),
            prod,
        )
    cols = [
        {"id": "target", "label": _bi("Target", "Objetivo"), "type": "text"},
        {"id": "t1", "label": _bi("Transmittance T1", "Transmitancia T1"), "type": "number", "unit": "1"},
        {"id": "r-lidar", "label": _bi("Lidar detection range", "Alcance del lidar"), "type": "number", "unit": "m"},
        {"id": "r-radar", "label": _bi("Radar detection range", "Alcance del radar"), "type": "number", "unit": "m"},
        {"id": "verdict", "label": _bi("Decision rule", "Regla de decision"), "type": "text"},
        {
            "id": "mean-diff",
            "label": _bi("Mean score difference lidar - radar", "Diferencia media de puntaje lidar - radar"),
            "type": "number",
            "unit": "1",
        },
        {
            "id": "ci-low",
            "label": _bi("95 % interval, low", "Intervalo de 95 %, inferior"),
            "type": "number",
            "unit": "1",
        },
        {
            "id": "ci-high",
            "label": _bi("95 % interval, high", "Intervalo de 95 %, superior"),
            "type": "number",
            "unit": "1",
        },
        {"id": "n", "label": _bi("Paired frames", "Cuadros pareados"), "type": "number", "unit": "1"},
    ]
    return chartkit.chart(
        "b1-sensors-lidar-vs-radar",
        CASE,
        "table",
        _bi(
            "Lidar versus radar: one sensor is better only when the paired 95 % interval excludes 0",
            "Lidar contra radar: un sensor es mejor solo cuando el intervalo pareado de 95 % excluye 0",
        ),
        prod,
        post.SERVES,
        caption=_bi(
            "Paired frames within 100 m; one sensor is better only if the 95 % interval excludes 0. " + DUST_EN,
            "Cuadros pareados a menos de 100 m; mejor solo si el intervalo de 95 % excluye 0. " + DUST_ES,
        ),
        table={"columns": cols, "rows": rows},
    )


def _c3_chart(
    a: dict[str, Any] | None, levels: list[dict[str, Any]], prod: dict[str, str], assets: Mapping[str, float]
) -> dict[str, Any]:
    from pitstudio_pipeline import chartkit

    title = _bi(
        "Detection probability of the light vehicle at the PM10 levels of the C3 plume run",
        "Probabilidad de deteccion del vehiculo liviano en los niveles de PM10 de la corrida de pluma C3",
    )
    if a is None or "rotary-64" not in a["sensors"]:
        return chartkit.not_run(
            "b1-sensors-pd-c3",
            CASE,
            "line",
            title,
            prod,
            post.SERVES,
            _bi(
                "The light-vehicle approach has not been rendered yet.",
                "El acercamiento al vehiculo liviano aun no se ha renderizado.",
            ),
        )
    keys = [lv["key"] for lv in levels]
    x = [lv["ug_m3"] for lv in levels]
    series = [
        chartkit.series(
            "rotary-64",
            _bi("Rotary 64-channel lidar", "Lidar rotatorio de 64 canales"),
            x,
            [a["sensors"]["rotary-64"]["pd"][k]["pd"] for k in keys],
        )
    ]
    if post.RADAR in a["sensors"]:
        series.append(
            chartkit.series(
                "radar",
                _bi("77 GHz radar (assumed dust-independent)", "Radar de 77 GHz (independiente del polvo, supuesto)"),
                x,
                [a["sensors"][post.RADAR]["pd"][k]["pd"] for k in keys],
            )
        )
    return chartkit.chart(
        "b1-sensors-pd-c3",
        CASE,
        "line",
        title,
        prod,
        post.SERVES,
        caption=_bi(
            "k_ext = 1 m2/g ASSUMED (UNVERIFIED); uniform layer from 5 m. " + DUST_EN,
            "k_ext = 1 m2/g SUPUESTO (SIN VERIFICAR); capa uniforme desde 5 m. " + DUST_ES,
        ),
        x_axis=chartkit.axis("PM10 concentration", "Concentracion de PM10", "ug/m3"),
        y_axis=chartkit.axis("Detection probability", "Probabilidad de deteccion", "1"),
        series=series,
    )


def _not_run_chart(cid: str, title: dict[str, str], reason: dict[str, str], prod: dict[str, str]) -> dict[str, Any]:
    from pitstudio_pipeline import chartkit

    return chartkit.not_run(cid, CASE, "line", title, prod, post.SERVES, reason)


def _validation_chart(validation: dict[str, Any], prod: dict[str, str]) -> dict[str, Any]:
    from pitstudio_pipeline import chartkit

    cols = [
        {"id": "check", "label": _bi("Check", "Verificacion"), "type": "text"},
        {"id": "status", "label": _bi("Status", "Estado"), "type": "text"},
        {"id": "detail", "label": _bi("Detail", "Detalle"), "type": "text"},
    ]
    rows = [[k, v["status"], str(v["detail"])[:190]] for k, v in validation.items()]
    return chartkit.chart(
        "b1-sensors-validation",
        CASE,
        "table",
        _bi("Sensor lane checks of the B1 run", "Verificaciones de la linea de sensores de la corrida B1"),
        prod,
        post.SERVES,
        caption=_bi(
            "Michelson contrast, target box against its ring, after haze I = J t + A (1 - t); k_ext = 1 m2/g ASSUMED (UNVERIFIED); the haze is the open post-model.",
            "Contraste de Michelson, caja contra su anillo, tras la bruma I = J t + A (1 - t); k_ext = 1 m2/g SUPUESTO (SIN VERIFICAR); la bruma es el posmodelo abierto.",
        ),
        table={"columns": cols, "rows": rows or [["none", "not yet run", ""]]},
    )


# ----------------------------------------------------------------------------------------------------- S3 and frames
def s3_contrast(folder: Path, levels: Sequence[float] = HAZE_CONCENTRATIONS) -> dict[str, Any]:
    """Michelson contrast of every crusher-camera target against its surround at each haze level, and the hazy frames."""
    import zarr
    from PIL import Image

    gt = json.loads((folder / "ground-truth.json").read_text(encoding="utf-8"))
    recipe = json.loads((folder / "recipe.json").read_text(encoding="utf-8"))
    cam = recipe["sensors"][0]
    ldr = (
        np.asarray(
            Image.open(next((folder / "sensors" / "s3" / cam["id"]).glob("ldr-*.png"))).convert("RGB"), dtype=np.float64
        )
        / 255.0
    )
    distance = np.asarray(
        zarr.open_array(str(next((folder / "sensors" / "s3" / cam["id"]).glob("distance-*.zarr"))), mode="r")[...],
        dtype=np.float64,
    )
    import pyarrow.parquet as pq

    rec = pq.read_table(folder / "sensors" / "s3" / cam["id"] / "images.parquet").to_pydict()
    pose = np.asarray(rec["world_from_camera"][0], dtype=np.float64).reshape(4, 4)
    k = camera.intrinsics(
        cam["focal_length_m"], cam["pixel_pitch_m"], cam["width_px"], cam["height_px"], cam["principal_point_px"]
    )
    lin = np.where(ldr <= 0.04045, ldr / 12.92, ((ldr + 0.055) / 1.055) ** 2.4)
    airlight = np.asarray(recipe["haze"]["airlight_rgb"], dtype=np.float64)
    boxes = {}
    for name, b in gt["boxes"].items():
        box = sc.OrientedBox(tuple(b["centre_m"]), tuple(b["size_m"]), b["yaw_deg"])
        corners = _corners(box)
        try:
            px, depth = camera.project(k, pose, corners)
        except ValueError:  # a corner behind the camera: the box is not in view
            continue
        x0, y0 = np.floor(px.min(axis=0)).astype(int), np.floor(px.max(axis=0)).astype(int)
        boxes[name] = {
            "px": (
                int(max(x0[0], 0)),
                int(max(x0[1], 0)),
                int(min(y0[0], cam["width_px"] - 1)),
                int(min(y0[1], cam["height_px"] - 1)),
            ),
            "depth": (float(depth.min()) - 0.5, float(depth.max()) + 0.5),
        }
    luma = np.array([0.2126, 0.7152, 0.0722])
    out: dict[str, Any] = {"levels": list(levels), "contrast": {n: [] for n in boxes}, "boxes": boxes, "frames": {}}
    for conc in levels:
        beta = post.K_EXT_M2_PER_G * conc * 1e-6
        hazy = camera.haze(
            lin.astype(np.float32), np.where(np.isfinite(distance), distance, 2000.0), airlight, beta=beta
        ).astype(np.float64)
        out["frames"][conc] = hazy
        y_lum = hazy @ luma
        for name, box in boxes.items():
            x0, y0, x1, y1 = box["px"]
            mask = np.zeros(y_lum.shape, bool)
            mask[y0 : y1 + 1, x0 : x1 + 1] = True
            on = mask & (distance >= box["depth"][0]) & (distance <= box["depth"][1])
            pad = max(8, (x1 - x0) // 2)
            ring = np.zeros_like(mask)
            ring[max(y0 - pad, 0) : y1 + pad + 1, max(x0 - pad, 0) : x1 + pad + 1] = True
            ring &= ~mask
            if on.sum() < 4 or ring.sum() < 4:
                out["contrast"][name].append(None)
                continue
            lt, lb = float(y_lum[on].mean()), float(y_lum[ring].mean())
            out["contrast"][name].append(abs(lt - lb) / (lt + lb) if lt + lb > 0 else None)
    return out


def _corners(box: sc.OrientedBox) -> np.ndarray:
    half = np.asarray(box.size) / 2.0
    c, s = math.cos(math.radians(box.yaw_deg)), math.sin(math.radians(box.yaw_deg))
    pts = []
    for sx in (-1, 1):
        for sy in (-1, 1):
            for sz in (-1, 1):
                lx, ly = sx * half[0], sy * half[1]
                pts.append(
                    [box.centre[0] + c * lx - s * ly, box.centre[1] + s * lx + c * ly, box.centre[2] + sz * half[2]]
                )
    return np.asarray(pts)


def _srgb(lin: np.ndarray) -> np.ndarray:
    lin = np.clip(lin, 0.0, 1.0)
    return np.where(lin <= 0.0031308, lin * 12.92, 1.055 * np.power(lin, 1 / 2.4) - 0.055)


def _contrast_chart(s3: dict[str, Any] | None, prod: dict[str, str]) -> dict[str, Any]:
    from pitstudio_pipeline import chartkit

    title = _bi(
        "Crusher camera: target contrast against dust haze",
        "Camara del chancador: contraste del objetivo segun la bruma de polvo",
    )
    if s3 is None:
        return _not_run_chart(
            "b1-sensors-camera-contrast",
            title,
            _bi(
                "The crusher camera scenario has not been rendered yet.",
                "El escenario de la camara del chancador aun no se ha renderizado.",
            ),
            prod,
        )
    series = [
        chartkit.series(n, _bi(TARGET_EN.get(n, n), TARGET_ES.get(n, n)), s3["levels"], v)
        for n, v in s3["contrast"].items()
    ]
    return chartkit.chart(
        "b1-sensors-camera-contrast",
        CASE,
        "line",
        title,
        prod,
        ["FR-013-16", "FR-013-17", "SC-013-04"],
        caption=_bi(
            "Counts and checks only; rendering performance is measured locally and not published (licence).",
            "Solo conteos y verificaciones; el rendimiento de render se mide localmente y no se publica (licencia).",
        ),
        x_axis=chartkit.axis("PM10 concentration (assumed k_ext)", "Concentracion de PM10 (k_ext supuesto)", "ug/m3"),
        y_axis=chartkit.axis("Michelson contrast", "Contraste de Michelson", "1"),
        series=series,
    )


def _save_webp(image: np.ndarray, path: Path, quality: int = 80) -> Path:
    from PIL import Image

    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(np.asarray(np.clip(image, 0, 255), dtype=np.uint8)).save(path, "WEBP", quality=quality, method=6)
    return path


def crusher_image(s3: dict[str, Any], path: Path, picks: Sequence[float] = (0.0, 301.3, 5800.0, 30210.0)) -> Path:
    """Four hazy crusher frames in a strip, the ground-truth boxes drawn, each panel labelled with its concentration."""
    from PIL import Image, ImageDraw

    panels = []
    for conc in picks:
        frame = Image.fromarray((255 * _srgb(s3["frames"][conc])).astype(np.uint8))
        draw = ImageDraw.Draw(frame)
        for name, box in s3["boxes"].items():
            x0, y0, x1, y1 = box["px"]
            draw.rectangle((x0, y0, x1, y1), outline=(255, 220, 0), width=2)
            draw.text((x0 + 2, max(y0 - 12, 0)), name, fill=(255, 220, 0))
        draw.text((6, 6), f"PM10 {conc:g} ug/m3 (assumed k_ext), haze post-model", fill=(255, 255, 255))
        panels.append(frame.resize((frame.width // 2, frame.height // 2)))
    w, h = panels[0].size
    sheet = Image.new("RGB", (2 * w, 2 * h))
    for i, p in enumerate(panels):
        sheet.paste(p, ((i % 2) * w, (i // 2) * h))
    return _save_webp(np.asarray(sheet), path)


def lidar_plan_image(run: post.Run, path: Path, *, near_range_m: float = 40.0, seed: int = post.SEED) -> Path:
    """A plan view of one rotary-lidar frame near `near_range_m`: clean, and with the dust rule at T1 0.5 and 0.06."""
    import io

    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from PIL import Image

    sid = "rotary-64"
    frames = list(run.frames(sid))
    ranges = {i: r for i, r in enumerate(run.gt["ranges_m"])}
    fr = min(frames, key=lambda f: abs(ranges[f["frame"]] - near_range_m))
    xyz = np.column_stack([fr["x_m"], fr["y_m"], fr["z_m"]]).astype(np.float64)
    origin = run.origin(sid, fr["frame"])
    box = run.box
    u = post.beam_value_array(fr["frame"], fr["beam"].astype(np.uint32), seed)
    on = sc.points_in_box(xyz, box, tol_m=post.TOL_LIDAR_M)
    target_range = ranges[fr["frame"]]
    heading = math.radians(run.gt["heading_deg"])
    rot = np.array([[math.cos(heading), math.sin(heading)], [-math.sin(heading), math.cos(heading)]])
    fig, axes = plt.subplots(1, 3, figsize=(12, 4), dpi=100)
    for ax, t1 in zip(axes, (1.0, 0.5, 0.06), strict=True):
        level = {"kind": "grid", "t1": t1}
        tau = post.tau_of(level, fr["range_m"].astype(np.float64), target_range)
        kept, emit = post.dust_masks(
            tau, u, on & (run.gt["material_class"] == "retro"), int(run.sensors[sid]["max_returns"])
        )
        local = (xyz[:, :2] - origin[:2]) @ rot.T
        ax.scatter(local[kept & ~on, 0], local[kept & ~on, 1], s=0.3, c="0.55", linewidths=0)
        ax.scatter(local[kept & on, 0], local[kept & on, 1], s=6, c="tab:red", linewidths=0, label="target returns")
        if emit.any():
            edge = np.full(int(emit.sum()), post.LAYER_START_M)
            direction = local[emit] / np.maximum(np.linalg.norm(local[emit], axis=1, keepdims=True), 1e-9)
            ax.scatter(
                direction[:, 0] * edge,
                direction[:, 1] * edge,
                s=0.3,
                c="tab:orange",
                linewidths=0,
                label="dust returns",
            )
        ax.set_xlim(0, min(1.15 * target_range, 120)), ax.set_ylim(-35, 35), ax.set_aspect("equal")
        ax.set_title(
            f"T1 {t1:g}: {int(kept.sum())} kept, {int(emit.sum())} dust, {int((kept & on).sum())} on target", fontsize=8
        )
        ax.set_xlabel("ahead of the sensor (m)", fontsize=8), ax.set_ylabel("lateral (m)", fontsize=8)
    axes[0].legend(fontsize=7, loc="upper right")
    fig.suptitle(
        f"Rotary lidar, {run.gt['target']} at {target_range:.0f} m: RTX clean returns, dust by the open post-model",
        fontsize=9,
    )
    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png")
    plt.close(fig)
    buf.seek(0)
    return _save_webp(np.asarray(Image.open(buf).convert("RGB")), path)


# ------------------------------------------------------------------------------------------------------ cloud shards
def cloud_shards(run: post.Run, out: Path, *, near_range_m: float = 40.0) -> list[Path]:
    """The web cloud shard of one clean frame and the baked dust-slider frame of the same frame (DC-013-04, DC-013-05)."""
    sid = "rotary-64"
    frames = list(run.frames(sid))
    ranges = {i: r for i, r in enumerate(run.gt["ranges_m"])}
    fr = min(frames, key=lambda f: abs(ranges[f["frame"]] - near_range_m))
    xyz = np.column_stack([fr["x_m"], fr["y_m"], fr["z_m"]]).astype(np.float64)
    on = sc.points_in_box(xyz, run.box, tol_m=post.TOL_LIDAR_M)
    retro = run.gt["material_class"] == "retro"
    source = {"run_id": str(run.index["run_id"]), "scenario": "S1", "sensor": sid, "frame": int(fr["frame"])}
    labels = {0: "other", 1: "target"}
    classes = on.astype(np.uint8)
    shards = quantise.shard_cloud(
        xyz,
        np.clip(fr["intensity"], 0, 1),
        classes,
        source=source,
        class_labels=labels,
        payload_prefix="clouds/b1-lidar-clean",
    )
    files: list[Path] = []
    for i, s in enumerate(shards):
        stem = out / "clouds" / f"b1-lidar-clean-{i:03d}"
        stem.parent.mkdir(parents=True, exist_ok=True)
        payload = stem.with_suffix(".bin")
        payload.write_bytes(s.payload)
        header = dict(s.header)
        header["payload"] = {**header["payload"], "path": f"b1-lidar-clean-{i:03d}.bin"}
        stem.with_suffix(".json").write_text(json.dumps(header, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        files += [stem.with_suffix(".json"), payload]
    tr = ranges[fr["frame"]]
    rel = np.clip(fr["range_m"].astype(np.float64) - post.LAYER_START_M, 0.0, tr - post.LAYER_START_M)
    tau_unit = rel / (tr - post.LAYER_START_M)  # tau at unit load: tau of the layer is 1 at the target centre
    slider = quantise.bake_slider(
        xyz,
        np.rint(np.clip(fr["intensity"], 0, 1) * 255).astype(np.uint8),
        np.where(on & retro, 0, 1).astype(np.uint8),
        tau_unit,
        np.full(len(xyz), post.LAYER_START_M),
        fr["beam"],
        frame=int(fr["frame"]),
        seed=post.SEED,
        tau_ref=1.0,
        source={k: v for k, v in source.items() if k != "scenario"},
        payload_path="b1-lidar-dust-slider.bin",
        dust_return_intensity=0.05,
    )
    (out / "clouds" / "b1-lidar-dust-slider.bin").write_bytes(slider.payload)
    (out / "clouds" / "b1-lidar-dust-slider.json").write_text(
        json.dumps(slider.header, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    return [*files, out / "clouds" / "b1-lidar-dust-slider.json", out / "clouds" / "b1-lidar-dust-slider.bin"]


def survey_image(folder: Path, path: Path, *, image: int = 4) -> Path:
    """The centre frame of the S2 survey grid after the exposure post-model (FR-013-18) on the rendered HDR luminance.

    The HDR unit of the renderer is not mapped to physical radiance (UNVERIFIED), so the digital numbers show the post-model
    at the recipe settings, not a calibrated exposure; the pose, intrinsics and the 4.5 cm ground sample distance are exact.
    """
    import zarr

    recipe = json.loads((folder / "recipe.json").read_text(encoding="utf-8"))
    cam, exp = recipe["sensors"][0], recipe["exposure"]
    arr = np.asarray(
        zarr.open_array(str(next((folder / "sensors" / "s2" / cam["id"]).glob(f"hdr-{image:05d}.zarr"))), mode="r")[
            ...
        ],
        dtype=np.float64,
    )
    luma = arr @ np.array([0.2126, 0.7152, 0.0722])
    k = camera.intrinsics(
        cam["focal_length_m"], cam["pixel_pitch_m"], cam["width_px"], cam["height_px"], cam["principal_point_px"]
    )
    dn = camera.expose(
        luma,
        exposure_time_s=exp["exposure_time_s"],
        f_number=exp["f_number"],
        kappa=exp["kappa_e_m2_sr_per_w_s"],
        gain=exp["gain_dn_per_e"],
        read_noise_e=exp["read_noise_e"],
        dn_max=exp["dn_max"],
        vignetting=exp["vignetting"],
        intrinsics={"fx_px": k[0, 0], "fy_px": k[1, 1], "cx_px": k[0, 2], "cy_px": k[1, 2]},
        seed=post.SEED,
        image_index=image,
    )
    grey = 255.0 * _srgb(dn.astype(np.float64) / exp["dn_max"])
    if float(grey.std()) < 1.0:
        raise post.PostError(
            "the survey frame is blank after the exposure post-model: the HDR unit does not map to the recipe exposure"
        )
    return _save_webp(np.repeat(grey[..., None], 3, axis=2), path)


# ------------------------------------------------------------------------------------------------------------ bundle
def _version(root: Path) -> str:
    env = root / "probe" / "lidar-envelope.json"
    if not env.is_file():
        raise post.PostError(
            "probe/lidar-envelope.json is missing: the lidar probe did not run, so the renderer version is unknown"
        )
    v = json.loads(env.read_text(encoding="utf-8"))["versions"]
    return f"{v['ovrtx']}+ovstage{v['ovstage']}"


def build_bundle(
    root: str | Path, out: str | Path, *, c3: Mapping[str, float], skip_missing: bool = True
) -> dict[str, Any]:
    """Write the results bundle of the runs under `root` into `out`; returns the list of files and the summary."""
    root, out = Path(root), Path(out)
    out.mkdir(parents=True, exist_ok=True)
    version = _version(root)
    prod = _prod(version)
    levels = post.grid_levels() + post.c3_levels(c3)
    analyses: dict[str, dict[str, Any]] = {}
    not_run: list[str] = []
    for target in sc.TARGETS:
        s1, s4a = root / f"s1-{target}", root / f"s4a-{target}"
        if not (s1 / "shard-index.json").is_file():
            not_run.append(f"s1-{target}")
            continue
        radar = post.Run(s4a) if (s4a / "shard-index.json").is_file() else None
        if radar is None:
            not_run.append(f"s4a-{target}")
        analyses[target] = post.analyse_target(post.Run(s1), radar, levels)
    charts = []
    ordered = [analyses[t] for t in sc.TARGETS if t in analyses]
    for t in sc.TARGETS:
        title = _bi(
            f"Detection probability of a {TARGET_EN[t]} against dust transmittance",
            f"Probabilidad de deteccion de {TARGET_ES[t]} segun la transmitancia del polvo",
        )
        charts.append(
            _pd_chart(analyses[t], prod, version)
            if t in analyses
            else _not_run_chart(
                f"b1-sensors-pd-{t}",
                title,
                _bi("This approach has not been rendered yet.", "Este acercamiento aun no se ha renderizado."),
                prod,
            )
        )
    if ordered:
        charts += [
            _points_chart(ordered, prod),
            _range_chart(ordered, prod),
            _dust_chart(ordered, prod),
            _ttc_chart(ordered, prod),
            _verdict_chart(ordered, prod),
        ]
    charts.append(_c3_chart(analyses.get("light-vehicle"), post.c3_levels(c3), prod, c3))
    s3 = s3_contrast(root / "s3") if (root / "s3" / "shard-index.json").is_file() else None
    if s3 is None:
        not_run.append("s3")
    charts.append(_contrast_chart(s3, prod))
    rain = [p for p in root.glob("rain-*") if (p / "shard-index.json").is_file()]
    charts.append(
        _not_run_chart(
            "b1-sensors-rain",
            _bi("Rotary lidar in rain: 0 and 50 mm/h", "Lidar rotatorio bajo lluvia: 0 y 50 mm/h"),
            _bi(
                "The rain arm has not run: it needs the Isaac Sim probe to pass (FR-013-30).",
                "El brazo de lluvia no se ejecuto: requiere que la sonda de Isaac Sim pase (FR-013-30).",
            ),
            prod,
        )
        if not rain
        else _not_run_chart(
            "b1-sensors-rain",
            _bi("Rotary lidar in rain: 0 and 50 mm/h", "Lidar rotatorio bajo lluvia: 0 y 50 mm/h"),
            _bi(
                "Rain shards exist but their comparison is not part of this bundle yet.",
                "Existen cuadros de lluvia pero su comparacion aun no forma parte de este conjunto.",
            ),
            prod,
        )
    )
    validation = _validation(root)
    charts.append(_validation_chart(validation, prod))
    files = [_write(c, out / "charts") for c in charts]
    images = []
    if "light-vehicle" in analyses:
        images.append(
            lidar_plan_image(post.Run(root / "s1-light-vehicle"), out / "frames" / "b1-lidar-plan-light-vehicle.webp")
        )
    if s3 is not None:
        images.append(crusher_image(s3, out / "frames" / "b1-crusher-haze.webp"))
    if (root / "s2" / "shard-index.json").is_file():
        try:
            images.append(survey_image(root / "s2", out / "frames" / "b1-survey-frame.webp"))
        except post.PostError:
            not_run.append("s2 (blank after the exposure post-model)")
    else:
        not_run.append("s2")
    clouds = cloud_shards(post.Run(root / "s1-light-vehicle"), out) if "light-vehicle" in analyses else []
    summary = _summary(analyses, validation, not_run, version, c3)
    summary_path = out / "results-summary.json"
    summary_path.write_text(
        json.dumps(summary, indent=1, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8", newline="\n"
    )
    return {
        "charts": files,
        "images": images,
        "clouds": clouds,
        "summary": summary_path,
        "not_run": not_run,
        "validation": validation,
        "version": version,
    }


def _validation(root: Path) -> dict[str, Any]:
    out: dict[str, Any] = {}
    env = root / "probe" / "lidar-envelope.json"
    if env.is_file():
        for c in json.loads(env.read_text(encoding="utf-8"))["configurations"]:
            out[f"lidar probe {c['scan_type']}"] = {
                "status": c["status"],
                "detail": f"{c['valid_points']} valid points on the probe scene, fan {c['elevation_fan_deg']} deg",
            }
    else:
        out["lidar probe"] = {"status": "not yet run", "detail": "no probe result"}
    dop = root / "doppler" / "doppler-check.json"
    if dop.is_file():
        d = json.loads(dop.read_text(encoding="utf-8"))
        out["radar Doppler sweep"] = {
            "status": d["status"],
            "detail": f"median {d['median_m_per_s']} m/s against {d['expected_m_per_s']} m/s, tolerance {d['tolerance_m_per_s']} m/s, {d['detections_on_target']} detections",
        }
    else:
        out["radar Doppler sweep"] = {"status": "not yet run", "detail": "no Doppler result"}
    rr = next(
        (
            c
            for c in (root / "rerun" / "rerun-check.json", root / "pilot" / "rerun" / "rerun-check.json")
            if c.is_file()
        ),
        root / "rerun" / "rerun-check.json",
    )
    out["statistical re-run"] = (
        {"status": "not yet run", "detail": "no re-run result"}
        if not rr.is_file()
        else {
            "status": json.loads(rr.read_text(encoding="utf-8"))["rerun_check"],
            "detail": "counts within 1 %, Chamfer within 3 range accuracies",
        }
    )
    return out


def _summary(
    analyses: dict[str, dict[str, Any]],
    validation: dict[str, Any],
    not_run: list[str],
    version: str,
    c3: Mapping[str, float],
) -> dict[str, Any]:
    rows = []
    for t, a in analyses.items():
        for k in ("T1", "T0.5", "T0.1", "T0.02"):
            row = {
                "target": t,
                "t1": float(k[1:]),
                "lidar_rotary_r_det_m": post.r_det(a, "rotary-64", k) if "rotary-64" in a["sensors"] else None,
                "lidar_solid_state_r_det_m": post.r_det(a, "solid-state-120", k)
                if "solid-state-120" in a["sensors"]
                else None,
                "radar_r_det_m": post.r_det(a, post.RADAR, k) if post.RADAR in a["sensors"] else None,
            }
            rows.append(row)
    headline = []
    lv = analyses.get("light-vehicle")
    if lv and "rotary-64" in lv["sensors"]:
        headline.append(
            {
                "kpi": "lidar_detection_range",
                "name": "Rotary lidar detection range of a light vehicle in clear air",
                "unit": "m",
                "value": post.r_det(lv, "rotary-64", "T1"),
                "note": "lower edge of the largest 5 m bin with P_d >= 0.9; RTX render of the pit scene; calibrated synthetic",
            }
        )
        headline.append(
            {
                "kpi": "ttc_margin",
                "name": "TTC margin of the rotary lidar at 40 km/h, light vehicle, T1 0.1",
                "unit": "s",
                "value": post.ttc_margin(lv, "rotary-64", "T0.1", 40.0),
                "note": "R_det / v - 3 s; dust is the open post-model; calibrated synthetic",
            }
        )
    return {
        "title": "Truck lidar, proximity radar and cameras in clear air and dust on the Bingham pit scene (RTX renders, open dust post-model)",
        "label": f"{post.LABEL}. RTX renders of PitStudio's own USD pit scene with exact box ground truth; dust is the open Beer-Lambert post-model on the clean returns (not a renderer effect); {RADAR_LABEL}.",
        "methods": ["M23"],
        "verdict": "ok" if not not_run else "partial",
        "headline": headline,
        "rows": rows,
        "extra": {
            "renderer": version,
            "levels_t1": list(post.LEVELS),
            "layer_start_m": post.LAYER_START_M,
            "k_min": post.K_MIN,
            "range_bin_m": post.RANGE_BIN_M,
            "tolerances_m": {"lidar": post.TOL_LIDAR_M, "radar": post.TOL_RADAR_M},
            "c3_run": post.C3_RUN,
            "c3_concentrations_ug_m3": dict(c3),
            "k_ext_m2_per_g": {"value": post.K_EXT_M2_PER_G, "status": "assumed, UNVERIFIED (no value read)"},
            "not_run": not_run,
            "validation": validation,
            "assumptions": [
                "targets are boxes with the footprint of the B1 traffic model and declared heights (UNVERIFIED); a person's vest is the only retroreflective target and the class is assigned from the label",
                "the dust layer is uniform from 5 m ahead of the sensor to the target centre; the renderer holds no dust",
                "the number of beams emitted per scan is computed from the recipe, not read from the renderer (UNVERIFIED until the probe)",
                "the radar score is the same at every dust level by assumption (UNVERIFIED), and its Doppler is validated by a separate sweep",
                "rendering performance is measured locally and not published (licence)",
            ],
        },
    }


def import_spec(bundle: dict[str, Any], out: Path, *, notes: list[str]) -> Path:
    """The `studio import-run` specification of a bundle (every file listed by its relative path)."""
    out = Path(out)
    attribution = "RTX renders: NVIDIA Omniverse RTX (ovrtx) of PitStudio's USD pit scene (USGS 3DEP terrain, USDA NAIP imagery); dust post-model: PitStudio (Apache-2.0) with thresholds of Phillips, Guenther and McAree 2017; PM10 levels: PitStudio C3 plume run."
    base = {
        "budget_class": "studio-showcase",
        "publish": True,
        "licence_class": "own",
        "spdx": "CC-BY-4.0",
        "attribution": attribution,
    }
    outputs: list[dict[str, Any]] = [
        {
            "name": "results-summary.json",
            "from": "results-summary.json",
            "kind": "table",
            "id": "b1-sensors-results",
            "media_type": "application/json",
            "required_fields": ["headline", "extra"],
            **base,
        }
    ]
    for p in sorted(bundle["charts"]):
        rel = p.relative_to(out).as_posix()
        outputs.append(
            {"name": rel, "from": rel, "kind": "chart-series", "id": p.stem, "media_type": "application/json", **base}
        )
    for p in sorted(bundle["images"]):
        rel = p.relative_to(out).as_posix()
        outputs.append({"name": rel, "from": rel, "kind": "image", "id": p.stem, "media_type": "image/webp", **base})
    for p in sorted(bundle["clouds"]):
        rel = p.relative_to(out).as_posix()
        outputs.append(
            {
                "name": rel,
                "from": rel,
                "kind": "shard",
                "id": p.stem + ("-header" if p.suffix == ".json" else ""),
                "media_type": "application/json" if p.suffix == ".json" else "application/octet-stream",
                **base,
            }
        )
    spec = {
        "job": JOB,
        "kind": "cpu",
        "case": CASE,
        "recipe": "cases/b1-sensors.yaml",
        "slug": JOB,
        "seed": post.SEED,
        "label": f"{post.LABEL}; RTX renders of the pit scene with exact box ground truth, dust and haze by open post-models, radar dust immunity assumed (UNVERIFIED)",
        "producer_paths": [
            "src/pitstudio/sensors",
            "studio/rtx/src/pitstudio_rtx",
            "studio/recipes/sensors",
            "studio/recipes/cases/b1-sensors.yaml",
        ],
        "notes": notes,
        "stages": [{"id": "s05_synthesize", "tool": "pitstudio", "outputs": outputs}],
    }
    path = out / "import-spec.json"
    path.write_text(json.dumps(spec, indent=1) + "\n", encoding="utf-8", newline="\n")
    return path


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


NOTES = [
    "The clean lidar and radar returns and the camera images are rendered by NVIDIA Omniverse RTX (ovrtx) on the pit scene in GPU queue jobs a1-b1-sensors-*; this run is the CPU post stage (pitstudio.sensors.b1_publish) on those shards: no GPU time is used here.",
    "Dust and haze are not rendered: they are PitStudio's open Beer-Lambert post-model on the clean returns, calibrated to the thresholds of Phillips, Guenther and McAree 2017 (abstract read; full text not readable).",
    "The radar output does not depend on dust (assumed, UNVERIFIED); the lidar-versus-radar verdict is the decision rule on paired frames.",
    "Ground truth is exact: every target is a box of known size and pose; the retroreflective class is assigned from the label of the person target.",
    "The PM10 levels are those of the published C3 plume run; the mass extinction coefficient that turns them into extinction is ASSUMED (UNVERIFIED).",
    "The rain arm (Isaac Sim) is published as not yet run with its reason; rendering performance is not published (licence).",
]


def main(argv: Sequence[str] | None = None) -> int:
    """`python -m pitstudio.sensors.b1_publish --root <renders> --out <bundle> [--assets web/public/assets]`."""
    import argparse
    import sys

    parser = argparse.ArgumentParser(prog="python -m pitstudio.sensors.b1_publish", description=__doc__)
    parser.add_argument(
        "--root", type=Path, required=True, help="folder the sensor render job wrote (probe, s1-*, s4a-*, s3, s2)"
    )
    parser.add_argument("--out", type=Path, required=True, help="bundle folder for `studio import-run --from`")
    parser.add_argument(
        "--assets", type=Path, default=Path("web/public/assets"), help="published assets (the C3 run is read from here)"
    )
    args = parser.parse_args(argv)
    try:
        bundle = build_bundle(args.root, args.out, c3=c3_concentrations(args.assets))
        spec = import_spec(bundle, args.out, notes=NOTES)
    except (post.PostError, OSError, KeyError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(
        f"bundle: {len(bundle['charts'])} charts, {len(bundle['images'])} images, {len(bundle['clouds'])} cloud files; not run: {bundle['not_run'] or 'none'}; spec: {spec}"
    )
    return 0


if __name__ == "__main__":
    import sys

    sys.exit(main())
