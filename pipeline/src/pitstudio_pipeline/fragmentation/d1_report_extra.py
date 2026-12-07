"""Charts and stills of the D1 report that only a full evaluation fills (spec 012): x50 of the synthetic views, the paired
differences, the C2ST, the DEM-against-height-field difference and the Isaac Sim stills (the case's render layer).

Kept apart from `d1_report` so that the report assembly stays small; every function returns nothing for a section that did
not run (a chart without a series is never published, ADR-0040).
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import numpy as np

from pitstudio_pipeline import chartkit
from pitstudio_pipeline.fragmentation import d1_eval, synthetic
from pitstudio_pipeline.fragmentation.d1_report import METHOD, TSTR_LABEL, _pitstudio_version

bi = chartkit.bi


def _prod() -> dict[str, str]:
    return chartkit.producer("pitstudio", METHOD, _pitstudio_version(), TSTR_LABEL)


def extra_charts(doc: Mapping[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    sx = doc["synthetic_x50"]
    if sx["status"] == "succeeded":
        lo, hi = sx["mre_unet_interval"]
        out.append(
            chartkit.chart(
                "d1-x50-synthetic", "D1", "bar", bi("x50 error on synthetic held-out views", "Error de x50 en vistas sinteticas retenidas"), _prod(), ["FR-012-31", "SC-012-01"],
                caption=bi(f"Mean relative error of x50 against the exact pile x50; U-Net 95 % pile-bootstrap interval [{lo:.3f}, {hi:.3f}]; threshold 0.15.",
                           f"Error relativo medio de x50 frente al x50 exacto de la pila; intervalo bootstrap 95 % del U-Net [{lo:.3f}, {hi:.3f}]; umbral 0.15."),
                y_axis=chartkit.axis("Mean relative error", "Error relativo medio", "1"),
                categories=[{"id": "unet", "label": bi("U-Net (TSTR)", "U-Net (TSTR)")}, {"id": "watershed", "label": bi("Watershed + Swebrec", "Watershed + Swebrec")}],
                series=[chartkit.series("mre", bi("MRE", "MRE"), None, [sx["mre_unet"], sx["mre_watershed"]])],
            )
        )  # fmt: skip
    rc, sc = doc["real_comparison"], doc["synthetic_comparison"]
    if rc["status"] == "succeeded" and sc["status"] == "succeeded":
        out.append(
            chartkit.chart(
                "d1-x50-paired", "D1", "bar", bi("Watershed minus U-Net x50 error, paired", "Error de x50 del watershed menos el del U-Net, pareado"), _prod(), ["FR-012-32", "SC-012-03"],
                caption=bi(f"Mean difference; 95 % intervals real [{rc['interval'][0]:.3f}, {rc['interval'][1]:.3f}] ({rc['verdict']}), synthetic [{sc['interval'][0]:.3f}, {sc['interval'][1]:.3f}] ({sc['verdict']}).",
                           f"Diferencia media; intervalos 95 % real [{rc['interval'][0]:.3f}, {rc['interval'][1]:.3f}], sintetico [{sc['interval'][0]:.3f}, {sc['interval'][1]:.3f}]."),
                y_axis=chartkit.axis("Error difference", "Diferencia de error", "1"),
                categories=[{"id": "real", "label": bi("Real originals", "Originales reales")}, {"id": "synthetic", "label": bi("Synthetic piles", "Pilas sinteticas")}],
                series=[chartkit.series("difference", bi("Mean of e_watershed - e_unet", "Media de e_watershed - e_unet"), None, [rc["mean_difference"], sc["mean_difference"]])],
            )
        )  # fmt: skip
    c2 = doc["c2st"]
    if c2["status"] == "succeeded":
        fam = c2["families"]
        labels = (("auc", "synthetic vs real"), ("real_vs_real_auc", "real vs real"), ("shift_auc", "injected dust shift"), ("train_vs_test_auc", "train vs held-out"))
        out.append(
            chartkit.chart(
                "d1-c2st-auc", "D1", "bar", bi("Realism of the synthetic tiles: classifier AUC", "Realismo de los tiles sinteticos: AUC del clasificador"), _prod(), ["FR-012-33", "FR-012-34", "SC-012-04"],
                caption=bi(f"DINOv2 C2ST, out-of-fold AUC; verdict {c2['verdict']}; the shift AUC shows the power, real versus real is the baseline.",
                           f"C2ST con DINOv2, AUC fuera de pliegue; veredicto {c2['verdict']}; el AUC de desplazamiento muestra la potencia."),
                y_axis=chartkit.axis("AUC", "AUC", "1"), categories=[{"id": f["family"], "label": bi(f["family"], f["family"])} for f in fam],
                series=[chartkit.series(k, bi(lbl, lbl), None, [f[k] for f in fam]) for k, lbl in labels],
            )
        )  # fmt: skip
    return out


def dem_charts(run: Path) -> list[dict[str, Any]]:
    """The DEM-against-height-field chart, when `dem-subset.json` of the full profile exists (job a0-d1-5)."""
    doc = d1_eval.read_stage(run, "dem-subset.json")
    if not doc or doc.get("profile") != "full":
        return []
    prod = chartkit.producer("pitstudio", "Warp soft-sphere DEM column collapse against height-field deposition, visible surface of four views", _pitstudio_version(), "synthetic piles, no real data")
    lo, hi = doc["interval_relative_delta_x50"]
    return [
        chartkit.chart(
            "d1-dem-surface", "D1", "bar", bi("Visible x50: Warp DEM settle against height-field settle", "x50 visible: asentamiento DEM Warp frente a deposicion"), prod, ["FR-012-13"],
            caption=bi(f"Relative difference of the visible x50 per pile (DEM minus height field); mean {doc['mean_relative_delta_x50']:+.3f}, 95 % interval [{lo:+.3f}, {hi:+.3f}], {doc['n']} piles.",
                       f"Diferencia relativa del x50 visible por pila (DEM menos campo de alturas); media {doc['mean_relative_delta_x50']:+.3f}, intervalo 95 % [{lo:+.3f}, {hi:+.3f}], {doc['n']} pilas."),
            y_axis=chartkit.axis("Relative difference", "Diferencia relativa", "1"),
            categories=[{"id": f"p{r['pile_seed']}", "label": bi(str(r["pile_seed"]), str(r["pile_seed"]))} for r in doc["piles"]],
            series=[chartkit.series("delta-x50", bi("DEM minus height field", "DEM menos campo de alturas"), None, [r["delta_x50_m"] / r["exact_x50_m"] for r in doc["piles"]])],
        )
    ]  # fmt: skip


def render_sheets(synthetic_root: Path, out: Path, n: int = 6) -> list[Path]:
    """Two WebP sheets of Isaac Sim stills (rgb, and instance ids coloured) of held-out piles, with the producer label."""
    from PIL import Image, ImageDraw

    from pitstudio_pipeline.fragmentation import pileio

    root = Path(synthetic_root)
    seeds = synthetic.split_piles(sorted(int(p.name) for p in (root / "piles").iterdir() if p.name.isdigit()))["held_out"][:n]
    cell, head = 340, 30
    out.mkdir(parents=True, exist_ok=True)
    sheets = []
    for name, mask in (("renders-sample.webp", False), ("renders-sample-masks.webp", True)):
        img = Image.new("RGB", (3 * cell, 2 * cell + head), (20, 20, 20))
        label = "NVIDIA Isaac Sim 6.1.0.0 Replicator | D1 synthetic muck piles, held-out | instance ids = fragment ids"
        ImageDraw.Draw(img).text((6, 8), label + (" (one colour per fragment)" if mask else ""), fill=(235, 235, 235))
        for k, seed in enumerate(seeds):
            rgb, ids, _ = pileio.read_full(root, seed, 0)
            if mask:
                lut = np.random.default_rng(7).integers(40, 255, size=(int(ids.max()) + 1, 3)).astype(np.uint8)
                lut[0] = 0
                tile = lut[ids]
            else:
                tile = rgb
            img.paste(Image.fromarray(tile).resize((cell, cell)), ((k % 3) * cell, head + (k // 3) * cell))
        img.save(out / name, quality=82)
        sheets.append(out / name)
    return sheets
