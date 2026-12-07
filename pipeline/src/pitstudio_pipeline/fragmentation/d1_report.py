"""D1 evaluation report, charts and summary from a run folder (spec 012, DC-012-03, ADR-0040).

    python -m pitstudio_pipeline.fragmentation.d1_report --job job.json     (runner stage entry; params: run_dir)

The run folder holds the outputs of the evaluation stages (`d1_eval`, `d1_models`). Every section of DC-012-03 is built from
the stage output that measured it; a stage whose output is absent (a queued job that has not run, an input that failed)
gives a "not_run" section with its reason, never a number. The assembled document is validated against the contract before
it is written, the success criteria are recomputed from its numbers (`acceptance`), and the charts carry only series that
exist. Only metrics derived from the Mendeley images leave this module (FR-012-38).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime
from importlib import metadata
from pathlib import Path
from typing import Any

import numpy as np

from pitstudio_pipeline import chartkit
from pitstudio_pipeline._contracts import schema_errors
from pitstudio_pipeline.fragmentation import acceptance, d1_eval, pile, synthetic

bi = chartkit.bi
ATTRIBUTION = "Si, Zhu, Di, Wang (2019). Rock fragment image segmentation combining CNN and watershed algorithm. Mendeley Data, V1. https://doi.org/10.17632/78ht3pjsr4.1. Licensed under CC BY 4.0."  # noqa: E501
TSTR_LABEL = "real images (Mendeley Data 78ht3pjsr4, CC BY 4.0), metrics only; synthetic piles of the pile generator of spec 012"
METHOD = "D1 evaluation of spec 012: U-Net arms, scikit-image watershed with a Swebrec fit, paired cluster bootstrap"
QUEUE_REASON = "its queue job has not run yet"
CC_NOTE = "Mendeley Data 78ht3pjsr4, CC BY 4.0."  # chart captions hold 200 characters; the artefact record carries the full text


def _pitstudio_version() -> str:
    try:
        return metadata.version("pitstudio")
    except metadata.PackageNotFoundError:
        return "0.0.0"


def _not_run(reason: str) -> dict[str, Any]:
    return {"status": "not_run", "reason": reason[:300]}


def sections(run: Path, synthetic_root: Path | None) -> tuple[dict[str, Any], dict[str, Any]]:
    """The DC-012-03 sections that the run folder supports, and the raw stage documents they came from."""
    base = d1_eval.read_stage(run, "baseline-real.json")
    unet = d1_eval.read_stage(run, "unet-real.json")
    syn = d1_eval.read_stage(run, "synthetic.json")
    c2 = d1_eval.read_stage(run, "c2st.json")
    split_doc, _ = d1_eval._fold_inputs(run)
    group_of = d1_eval._group_of_original(split_doc)
    out: dict[str, Any] = {}
    folds = base["folds"] if base and base.get("profile") == "full" else None
    out["watershed"] = (
        {"status": "succeeded", "fold_iou": [f["fold_iou"] for f in folds], "parameters": [f["parameters"] for f in folds]}
        if folds else _not_run("the real baseline stage (`baseline-real`) has not produced its full output")
    )  # fmt: skip
    full_unet = unet is not None and unet.get("profile") == "full"
    trtr = [f.get("trtr") for f in unet["folds"]] if full_unet else []
    tstr = [f.get("tstr") for f in unet["folds"]] if full_unet else []
    out["trtr"] = (
        {"status": "succeeded", "fold_iou": [t["fold_iou"] for t in trtr]}
        if trtr and all(trtr) else _not_run("the TRTR models of the spec 008 folds are not trained: the queue job a0-d1-5-train-trtr has not run")
    )  # fmt: skip
    if tstr and all(tstr) and out["trtr"]["status"] == "succeeded":
        t_iou = [t["fold_iou"] for t in tstr]
        rho = np.array(t_iou) / np.array(out["trtr"]["fold_iou"])
        out["tstr"] = {"status": "succeeded", "fold_iou": t_iou, "rho": rho.tolist(), "rho_mean": float(rho.mean()), "rho_min": float(rho.min()),
                       "rho_std": float(rho.std()), "threshold": 0.9, "verdict": "pass" if rho.mean() >= acceptance.RHO_THRESHOLD else "fail"}  # fmt: skip
    else:
        out["tstr"] = _not_run("the TSTR U-Net is not trained or not compared with TRTR: the queue jobs a0-d1-4 and a0-d1-5 have not run")
    cmp_real = d1_eval.real_comparison(unet, base, group_of) if full_unet and base and base.get("profile") == "full" and tstr and all(tstr) else None
    if cmp_real and cmp_real["units"] == 240 and cmp_real["clusters"] == 72:
        out["real_comparison"] = {"status": "succeeded", "pairing_unit": "original", "units": 240, "clusters": 72, "bootstrap_b": 10000,
                                  "mean_difference": cmp_real["mean_difference"], "interval": cmp_real["interval"], "verdict": cmp_real["verdict"], "no_fit": cmp_real["no_fit"]}  # fmt: skip
    else:
        out["real_comparison"] = _not_run("involves the TSTR model: " + QUEUE_REASON)
    if syn and syn.get("profile") == "full":
        s = d1_eval.synthetic_summary(syn)
        if s["held_out_piles"] >= 50:
            out["synthetic_x50"] = {"status": "succeeded", "held_out_piles": s["held_out_piles"], "views": s["views"], "mre_unet": s["mre_unet"], "mre_unet_interval": s["mre_unet_interval"],
                                    "mre_watershed": s["mre_watershed"], "occlusion_bias_mean": s["occlusion_bias_mean"], "threshold": 0.15,
                                    "verdict": "pass" if s["mre_unet"] <= acceptance.MRE_THRESHOLD else "fail"}  # fmt: skip
            c = s["comparison"]
            out["synthetic_comparison"] = {"status": "succeeded", "pairing_unit": "pile", "units": c["units"], "bootstrap_b": 10000, "mean_difference": c["mean_difference"],
                                           "interval": c["interval"], "verdict": c["verdict"], "no_fit": c["no_fit"]}  # fmt: skip
    for name in ("synthetic_x50", "synthetic_comparison"):
        out.setdefault(name, _not_run("the synthetic held-out views are not rendered or not evaluated: the queue jobs a0-d1-1 to a0-d1-6 have not run"))
    if c2 and c2.get("profile") == "full":
        out["c2st"] = c2["c2st"]
        leaks = c2["duplicates"]["cross_group_leaks"]
        if leaks:  # FR-012-36 stops the run on such a flag; the contract holds the constant 0, so the section is not run
            out["duplicates"] = _not_run(f"split-leak: {leaks} real pairs of different groups and folds have a DINOv2 cosine of 0.95 or more (the nine links of spec 008 miss them); the split needs more links")  # noqa: E501
        else:
            out["duplicates"] = {"status": "succeeded", "phash_hamming_max": 4, "cosine_min": 0.95, "real_files": 960, **{k: c2["duplicates"][k] for k in ("synthetic_tiles", "synthetic_real_flags", "train_test_flags", "cross_group_leaks")}}  # fmt: skip
    else:
        out["c2st"] = _not_run("the DINOv2 C2ST needs the synthetic tiles: " + QUEUE_REASON)
        out["duplicates"] = _not_run("the duplicate scan needs the synthetic tiles: " + QUEUE_REASON)
    return out, {"baseline": base, "unet": unet, "synthetic": syn, "c2st": c2}


def isaac_status(synthetic_root: Path | None) -> str:
    """"passing" iff a verified synthetic dataset rendered by Isaac Sim exists (the capability report's meaning here)."""
    if synthetic_root is None:
        return "not-passing"
    report = Path(synthetic_root) / "dataset-report.json"
    if not report.is_file():
        return "not-passing"
    doc = json.loads(report.read_text(encoding="utf-8"))
    return "passing" if doc.get("renderer") == "isaac-sim" and doc.get("records_verified") else "not-passing"


def assemble(run: Path, synthetic_root: Path | None, run_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    secs, raw = sections(run, synthetic_root)
    meta = Path(d1_eval.Roots().real) / "meta.json"
    archive = "verified" if meta.is_file() and len(json.loads(meta.read_text(encoding="utf-8"))["files"]) == 960 else "unavailable"
    forced = synthetic.evaluation_statuses(isaac_sim=isaac_status(synthetic_root), archive_status=archive)
    doc: dict[str, Any] = {"run_id": run_id, "attribution": ATTRIBUTION, **secs}
    for key, value in forced.items():  # the availability rules override whatever a stage produced (FR-012-39, FR-012-40)
        doc[key] = value
    errors = schema_errors("fragmentation-eval.schema.json", doc)
    if errors:
        raise ValueError(f"the report is not valid against DC-012-03: {errors[:3]}")
    return doc, raw


def _pile_curves(seeds: list[int]) -> list[Any]:
    series = []
    for seed in seeds:
        from pitstudio_pipeline.fragmentation import pileset

        p = pileset.draw_parameters(seed)
        table = pile.generate_pile(**{k: p[k] for k in ("x50", "x_max", "x_min", "b", "volume", "density")}, seed=seed)
        edges = pile.class_edges(p["x_min"], p["x_max"])[1:]
        target = pile.target_passing(edges, x50=p["x50"], x_max=p["x_max"], x_min=p["x_min"], b=p["b"])
        series += [
            chartkit.series(f"target-{seed}", bi(f"Target, pile {seed}", f"Objetivo, pila {seed}"), edges.tolist(), target.tolist()),
            chartkit.series(f"realised-{seed}", bi(f"Realised, pile {seed}", f"Realizado, pila {seed}"), edges.tolist(), pile.realised_passing(table).tolist(),
                            draw="step", n=table.count),  # fmt: skip
        ]
    return series


def charts(doc: Mapping[str, Any], raw: Mapping[str, Any]) -> list[dict[str, Any]]:
    prod = chartkit.producer("pitstudio", METHOD, _pitstudio_version(), TSTR_LABEL)
    out = [
        chartkit.chart(
            "d1-pile-passing", "D1", "line",
            bi("Synthetic piles: realised passing against the target curve", "Pilas sinteticas: pasante realizado contra la curva objetivo"), prod,
            ["FR-012-09", "FR-012-10"],
            caption=bi("Volume passing at the 20 class boundaries of three generated piles; the realised curve stays within v_max / V_real of the target (FR-012-10).",
                       "Pasante en volumen en los 20 limites de clase de tres pilas generadas; la curva realizada queda dentro de v_max / V_real del objetivo (FR-012-10)."),  # fmt: skip
            x_axis=chartkit.axis("Sieve size", "Tamano de tamiz", "m", "log"), y_axis=chartkit.axis("Passing, by volume", "Pasante, por volumen", "1"),
            series=_pile_curves([200000, 200001, 200002]),
        )
    ]  # fmt: skip
    ws = doc["watershed"]
    if ws["status"] == "succeeded":
        cats = [{"id": f"fold-{i}", "label": bi(f"Fold {i}", f"Particion {i}")} for i in range(5)]
        series = [chartkit.series("watershed", bi("Watershed + Swebrec (tuned per fold)", "Watershed + Swebrec (ajustado por particion)"), None, ws["fold_iou"])]
        for key, label in (("trtr", bi("U-Net trained on real images (TRTR)", "U-Net entrenado con imagenes reales (TRTR)")), ("tstr", bi("U-Net trained on synthetic piles only (TSTR)", "U-Net entrenado solo con pilas sinteticas (TSTR)"))):
            if doc[key]["status"] == "succeeded":
                series.append(chartkit.series(key, label, None, doc[key]["fold_iou"]))
        out.append(
            chartkit.chart(
                "d1-fold-iou-spec008", "D1", "bar", bi("Foreground IoU per fold of the spec 008 split", "IoU de primer plano por particion de la division de la spec 008"), prod,
                ["FR-012-29", "FR-012-28"], caption=bi(f"Mean over the 48 test originals of each fold. {CC_NOTE}", f"Media sobre los 48 originales de prueba de cada particion. {CC_NOTE}"),
                y_axis=chartkit.axis("Foreground IoU", "IoU de primer plano", "1"), categories=cats, series=series,
            )
        )  # fmt: skip
        base = raw["baseline"]
        med = [float(np.median([r["error"] for r in f["test"] if r["error"] is not None])) for f in base["folds"]]
        nofit = [sum(r["no_fit"] for r in f["test"]) for f in base["folds"]]
        out.append(
            chartkit.chart(
                "d1-watershed-x50-error", "D1", "bar", bi("Watershed + Swebrec: x50 error on the real test originals", "Watershed + Swebrec: error de x50 en los originales de prueba"), prod,
                ["FR-012-31", "FR-012-25"], caption=bi(f"Median relative error of x50 against the labelled instances, in px; no-fit images per fold {nofit} count as 1.0. {CC_NOTE}",
                                                       f"Mediana del error relativo de x50 frente a las instancias etiquetadas, en px; imagenes sin ajuste por particion {nofit} cuentan 1.0. {CC_NOTE}"),  # fmt: skip
                y_axis=chartkit.axis("Relative error of x50", "Error relativo de x50", "1"), categories=cats,
                series=[chartkit.series("median-error", bi("Median over test originals", "Mediana de los originales de prueba"), None, med)],
            )
        )  # fmt: skip
    if doc["tstr"]["status"] == "succeeded":
        out.append(
            chartkit.chart(
                "d1-tstr-rho", "D1", "bar", bi("Synthetic-to-real ratio per fold", "Razon sintetico a real por particion"), prod, ["FR-012-30", "SC-012-02"],
                caption=bi(f"rho_f = IoU of TSTR over IoU of TRTR on the same test originals; threshold 0.90 on the mean. {CC_NOTE}", f"rho_f = IoU de TSTR sobre IoU de TRTR en los mismos originales de prueba; umbral 0.90 sobre la media. {CC_NOTE}"),  # fmt: skip
                y_axis=chartkit.axis("Ratio", "Razon", "1"), categories=[{"id": f"fold-{i}", "label": bi(f"Fold {i}", f"Particion {i}")} for i in range(5)],
                series=[chartkit.series("rho", bi("rho per fold", "rho por particion"), None, doc["tstr"]["rho"])],
            )
        )  # fmt: skip
    return out


def summary(doc: Mapping[str, Any], raw: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "run_id": doc["run_id"],
        "label": TSTR_LABEL,
        "report": dict(doc),
        "criteria": {"SC-012-01": acceptance.sc_012_01(doc), "SC-012-02": acceptance.sc_012_02(doc), "SC-012-03": acceptance.sc_012_03(doc), "SC-012-04": acceptance.sc_012_04(doc)},
        "not_run": [k for k in ("trtr", "tstr", "watershed", "synthetic_x50", "real_comparison", "synthetic_comparison", "c2st", "duplicates") if doc[k]["status"] == "not_run"],
        "interval_method": (raw.get("c2st") or {}).get("interval_method"),
        "attribution": ATTRIBUTION,
    }  # fmt: skip


def stage(job: Mapping[str, Any]) -> dict[str, Any]:
    params, out = job["params"], Path(job["output_dir"])
    run = Path(params["run_dir"])
    syn_root = Path(params["synthetic_root"]) if params.get("synthetic_root") else None
    run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "-d1-fragmentation"
    doc, raw = assemble(run, syn_root, run_id)
    out.mkdir(parents=True, exist_ok=True)
    paths = [out / "fragmentation-eval.json", out / "results-summary.json"]
    paths[0].write_text(json.dumps(doc, indent=1, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8")
    paths[1].write_text(json.dumps(summary(doc, raw), indent=1, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8")
    from pitstudio_pipeline.fragmentation import d1_report_extra as extra

    paths += [chartkit.write(c, out / "charts") for c in (*charts(doc, raw), *extra.extra_charts(doc), *extra.dem_charts(run))]
    if syn_root is not None and isaac_status(syn_root) == "passing":
        paths += extra.render_sheets(syn_root, out)
    return {"outputs": [{"path": p.relative_to(out).as_posix()} for p in paths]}


def main(argv: list[str] | None = None) -> int:
    from pitstudio_stagekit import main as kit_main

    return kit_main(stage, argv)


if __name__ == "__main__":
    raise SystemExit(main())

