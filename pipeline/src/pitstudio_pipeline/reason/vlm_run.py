"""The VLM run of case B2: metrics, answer records, charts and summary of the reason stages (spec 015, FR-015-53).

    python -m pitstudio_pipeline.reason.vlm_run --vqa DIR --captions DIR --out DIR [--git-sha SHA] [--generated YYYY-MM-DD]

Reads only the outputs of `st59a_vqa` (`summary.json`, `queries.json`, `qwen-base/records.jsonl`, `constant-rows.json`) and
`st59c_captions` (`task_c_rows.json`, `captions.jsonl`, `summary.json`). Every task-A row of the control is recomputed from
the answer records against the ground truth they carry, and that truth is checked against the query set (which the stage
built from the frame states). An arm that did not run is a row with its reason: Cosmos Reason 2 has no weights for this
account (the licence is not accepted), the detector rule has no detections, and task B (plausibility) has no pair index
because its producers (granular runs and renders) do not exist. A fixture input, a record whose truth differs from the
query set and an error rate above 2 % are refused.
"""
# ruff: noqa: E501, PERF401

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import textwrap
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from pitstudio.reason import _schemas, bench, captions, config, gate, records, stats
from pitstudio_pipeline import chartkit
from pitstudio_pipeline.reason import runtime
from pitstudio_pipeline.reason.enrich import NOT_ASKED
from pitstudio_pipeline.reason.jobs import COSMOS_WAITING, SEED

CASE = "B2"
MAX_ERROR_RATE = 0.02
COSMOS_REASON = "Cosmos Reason 2 not run: " + COSMOS_WAITING + " (the model hub answers 403 for this account)"
DETECTOR_REASON = "no D-FINE detections of spec 009 exist for these frames yet"
TASK_B_REASON = (
    "plausibility pairs not built: the granular runs and their renders (the pair producers) do not exist yet"
)
GATE_REASON = "agreement gate not evaluable: it compares Cosmos Q8_0 with the Cosmos BF16 reference, and no Cosmos weights are available"
BENCH_REASON = "the footprint bench measures the Cosmos paths and needs the Cosmos weights"
SERVES = ["FR-015-28", "FR-015-30", "FR-015-38", "FR-015-40", "FR-015-53"]
LABEL = "zero-shot 2B VLM on synthetic frames; Cosmos Reason 2 not run (licence); synthetic, sim-to-real not measured"
TYPE_NAMES = {
    1: ("person within 30 m of a haul truck", "persona a menos de 30 m de un camion"),
    2: ("berm along the bench edge", "berma en el borde del banco"),
    3: ("number of haul trucks", "numero de camiones"),
    4: ("visibility reduced by dust", "visibilidad reducida por polvo"),
    5: ("light vehicle in the blind zone", "vehiculo liviano en la zona ciega"),
    6: ("truck on a ramp over 10 %", "camion en rampa de mas de 10 %"),
}
ARMS_NOT_RUN_A = (("cosmos-q8_0", False), ("cosmos-q8_0", True), ("cosmos-bf16", False))
bi = chartkit.bi


class VlmRunError(ValueError):
    """The stage outputs cannot make a published run (a fixture, a truth mismatch, too many errors, a missing file)."""


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise VlmRunError(f"{path.name}: cannot be read ({type(exc).__name__})") from None


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    try:
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    except (OSError, ValueError) as exc:
        raise VlmRunError(f"{path.name}: cannot be read ({type(exc).__name__})") from None


def _write(path: Path, doc: Mapping[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=1, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8", newline="\n")
    return path


# ------------------------------------------------------------------------------------------------------ inputs
def _check_answers(answers: Sequence[Mapping[str, Any]], queries: Mapping[str, Any]) -> None:
    if any(r.get("fixture") for r in answers):
        raise VlmRunError("a record is marked fixture: a fixture run publishes no accuracy (FR-015-50)")
    truth = {q["query_id"]: q for q in queries["queries"]}
    for r in answers:
        q = truth.get(r["query_id"])
        if q is None:
            raise VlmRunError(f"record {r['query_id']} is not in the query set")
        for mine, theirs in (("truth", "truth"), ("question_type", "type"), ("condition", "condition")):
            if r[mine] != q[theirs]:
                raise VlmRunError(
                    f"record {r['query_id']}: {mine} {r[mine]!r} differs from the query set ({q[theirs]!r}); truth is the frame-state truth"
                )
    errors = sum(1 for r in answers if r["status"] != "ok")
    if not answers or errors / len(answers) > MAX_ERROR_RATE:
        raise VlmRunError(f"error rate {errors}/{len(answers)} is above {MAX_ERROR_RATE:.0%}")


def _score_rows(answers: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for qtype in sorted({r["question_type"] for r in answers}):
        mine = [
            {
                k: v
                for k, v in {
                    "truth": r["truth"],
                    "parsed": r["parsed"],
                    "condition": r["condition"],
                    "score": r.get("score"),
                    "status": "ok" if r["status"] == "ok" else "error",
                }.items()
                if v is not None
            }
            for r in answers
            if r["question_type"] == qtype
        ]
        rows.append(stats.score_row(mine, arm="qwen-base", qtype=qtype, seed=SEED))
    return rows


def _not_run_row(
    arm: str, qtype: int, reason: str, *, reasoning: bool = False, status: str = "not_run"
) -> dict[str, Any]:
    return {
        "arm": arm,
        "reasoning": reasoning,
        "type": qtype,
        "status": status,
        "reason": reason,
        "n": 0,
        "balanced_accuracy": None,
        "f1": None,
        "unparseable_rate": None,
        "error_rate": None,
        "auroc": None,
        "by_condition": [],
    }


def _task_a_rows(
    qwen: list[dict[str, Any]], constant: list[dict[str, Any]], types: Sequence[int]
) -> list[dict[str, Any]]:
    rows = [*qwen, *constant]
    for t in range(1, 7):
        if t not in types:
            reason = "type not asked: " + NOT_ASKED.get(t, "no frame gives an unambiguous label of this type")
            rows += [_not_run_row("qwen-base", t, reason), _not_run_row("constant", t, reason)]
    for t in range(1, 7):
        rows += [_not_run_row(arm, t, COSMOS_REASON, reasoning=r) for arm, r in ARMS_NOT_RUN_A]
        if t in (2, 4, 6):
            rows.append(
                _not_run_row(
                    "detector-rule", t, "the detector rule answers types 1, 3 and 5 only", status="not_applicable"
                )
            )
        else:
            rows.append(_not_run_row("detector-rule", t, DETECTOR_REASON))
    return rows


def _caption_rows(measured: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    rows = [dict(r) for r in measured]
    for arm in ("cosmos-q8_0", "cosmos-bf16"):
        rows.append(
            {
                "arm": arm,
                "status": "not_run",
                "reason": COSMOS_REASON,
                "n_captions": 0,
                "chair_i": None,
                "chair_s": None,
                "recall": None,
                "no_object_rate": None,
                "condition_ba": None,
            }
        )
    return rows


# ------------------------------------------------------------------------------------------------- documents
def _metrics(
    run_id: str, git_sha: str, generated: str, task_a: list[dict[str, Any]], task_c: list[dict[str, Any]]
) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "run_id": run_id,
        "git_sha": git_sha,
        "generated": generated,
        "notices": dict(records.NOTICES),
        "bench": bench.not_run_bench(BENCH_REASON),
        "gate": gate.not_run_gate(GATE_REASON),
        "task_a": {"status": "measured", "rows": task_a, "mcnemar": []},
        "task_b": {"status": "not_run", "reason": TASK_B_REASON, "n_pairs": 100, "rows": []},
        "task_c": {"status": "measured", "rows": task_c},
        "real_probe": records.real_probe_not_measured(),
    }


def _answer_records(
    answers: Sequence[Mapping[str, Any]], prompts: Mapping[str, str], prov: Mapping[str, Any]
) -> list[dict[str, Any]]:
    out = []
    for r in answers:
        out.append(
            {
                "task": "A",
                "record_id": f"qwen-base-{r['query_id']}",
                "query_id": r["query_id"],
                "arm": "qwen-base",
                "frames": [r["query_id"].rsplit("-t", 1)[0]],
                "question_type": r["question_type"],
                "condition": r["condition"],
                "question": prompts[f"task_a_type_{r['question_type']}"],
                "output": r["output"],
                "parsed": r["parsed"],
                "truth": r["truth"],
                "correct": bool(r["correct"]),
                "licence_class": "own",
                "provenance": dict(prov),
            }
        )
    return out


def _caption_records(
    lines: Sequence[Mapping[str, Any]], prompts: Mapping[str, str], prov: Mapping[str, Any]
) -> list[dict[str, Any]]:
    out = []
    for c in lines:
        out.append(
            {
                "task": "C",
                "record_id": f"c-{c['arm']}-{c['frame_id']}",
                "arm": c["arm"],
                "frames": [c["frame_id"]],
                "condition": c["condition"],
                "question": prompts["task_c_caption"],
                "output": c["caption"],
                "mentioned_classes": c["mentioned_classes"],
                "visible_classes": c["visible_classes"],
                "hallucinated_classes": c["hallucinated_classes"],
                "correct": not c["hallucinated_classes"],
                "licence_class": "own",
                "provenance": dict(prov) if c["arm"] == "qwen-base" else None,
            }
        )
    return out


def _producer(prov: Mapping[str, Any]) -> dict[str, str]:
    return chartkit.producer(
        "pitstudio-reason",
        "Qwen3-VL-2B-Instruct Q8_0 through llama.cpp b11381, greedy decoding, scored against the frame-state ground truth",
        f"qwen3-vl-2b-{prov['revision'][:7]}-llamacpp-b11381",
        LABEL,
    )


def _ci(est: Mapping[str, float]) -> tuple[float, float, float]:
    return est["value"], est["lo"], est["hi"]


def _charts(
    task_a: Sequence[Mapping[str, Any]],
    task_c: Sequence[Mapping[str, Any]],
    shortfall: Mapping[str, int],
    prov: Mapping[str, Any],
) -> list[dict[str, Any]]:
    ax, p = chartkit.axis, _producer(prov)
    measured = [r for r in task_a if r["status"] == "measured"]
    types = sorted({r["type"] for r in measured})
    cats = [
        {"id": f"type-{t}", "label": bi(f"Type {t}: {TYPE_NAMES[t][0]}", f"Tipo {t}: {TYPE_NAMES[t][1]}")}
        for t in types
    ]
    arm_label = {
        "qwen-base": bi("Qwen3-VL-2B (zero-shot)", "Qwen3-VL-2B (cero disparos)"),
        "constant": bi("Constant answer", "Respuesta constante"),
    }
    series = []
    for arm in ("qwen-base", "constant"):
        by_type = {r["type"]: r for r in measured if r["arm"] == arm}
        vals = [_ci(by_type[t]["balanced_accuracy"]) if t in by_type else (None, None, None) for t in types]
        series.append(
            chartkit.series(
                arm,
                arm_label[arm],
                None,
                [v[0] for v in vals],
                lo=[v[1] for v in vals],
                hi=[v[2] for v in vals],
                band_label=bi(
                    "95 % bootstrap interval over the queries", "Intervalo bootstrap del 95 % sobre las consultas"
                ),
            )
        )
    charts = [
        chartkit.chart(
            "b2-vlm-task-a",
            CASE,
            "bar",
            bi(
                "Hazard questions: balanced accuracy by question type",
                "Preguntas de peligro: exactitud balanceada por tipo de pregunta",
            ),
            p,
            SERVES,
            caption=bi(
                "One question per synthetic frame and type, answered from the image alone; truth computed from the frame state. Only types with truth inputs are asked. Cosmos not run.",
                "Una pregunta por cuadro sintetico y tipo, solo con la imagen; verdad calculada del estado del cuadro. Solo se preguntan los tipos con entradas de verdad. Cosmos no se ejecuto.",
            ),
            y_axis=ax("Balanced accuracy", "Exactitud balanceada", "1"),
            categories=cats,
            series=series,
        )
    ]
    conditions = [
        c
        for c in ("day", "night", "dust", "rain")
        if any(b["condition"] == c for r in measured if r["arm"] == "qwen-base" for b in r["by_condition"])
    ]
    cond_series = []
    for t in types:
        row = next(r for r in measured if r["arm"] == "qwen-base" and r["type"] == t)
        by_c = {b["condition"]: b["balanced_accuracy"] for b in row["by_condition"]}
        cond_series.append(
            chartkit.series(f"type-{t}", bi(f"Type {t}", f"Tipo {t}"), None, [by_c.get(c) for c in conditions])
        )
    charts.append(
        chartkit.chart(
            "b2-vlm-task-a-conditions",
            CASE,
            "bar",
            bi(
                "Hazard questions of the open model by scene condition",
                "Preguntas de peligro del modelo abierto por condicion de escena",
            ),
            p,
            SERVES,
            caption=bi(
                "Balanced accuracy of the open model per scene condition present; a missing bar means too few labels of both answers. Synthetic.",
                "Exactitud balanceada del modelo abierto por condicion de escena presente; una barra ausente indica pocas etiquetas de ambas respuestas. Sintetico.",
            ),
            y_axis=ax("Balanced accuracy", "Exactitud balanceada", "1"),
            categories=[{"id": c, "label": bi(c.capitalize(), c.capitalize())} for c in conditions],
            series=cond_series,
        )
    )
    cap = {r["arm"]: r for r in task_c if r["status"] == "measured"}
    keys = (
        ("chair_i", bi("CHAIR_i (hallucinated mentions)", "CHAIR_i (menciones alucinadas)")),
        ("chair_s", bi("CHAIR_s (sentences with a hallucination)", "CHAIR_s (oraciones con alucinacion)")),
        ("recall", bi("Object recall", "Recall de objetos")),
        ("no_object_rate", bi("No object mentioned", "Sin objeto mencionado")),
    )
    cap_label = {
        "qwen-base": arm_label["qwen-base"],
        "template-caption": bi("Template caption (baseline)", "Descripcion de plantilla (linea base)"),
    }
    charts.append(
        chartkit.chart(
            "b2-vlm-captions",
            CASE,
            "bar",
            bi("Captions scored against the scene graph", "Descripciones puntuadas contra el grafo de escena"),
            p,
            SERVES,
            caption=bi(
                "CHAIR_i and CHAIR_s: lower is better; recall: higher is better. The template baseline states the visible classes, so CHAIR_i = 0 and recall = 1 by construction.",
                "CHAIR_i y CHAIR_s: menor es mejor; recall: mayor es mejor. La linea base de plantilla enuncia las clases visibles, asi CHAIR_i = 0 y recall = 1 por construccion.",
            ),
            y_axis=ax("Share", "Proporcion", "1"),
            categories=[{"id": k.replace("_", "-"), "label": lab} for k, lab in keys],
            series=[
                chartkit.series(a, cap_label[a], None, [cap[a][k] for k, _ in keys])
                for a in ("qwen-base", "template-caption")
                if a in cap
            ],
        )
    )
    rows = [
        ["Cosmos Reason 2 (all tasks)", "not run", COSMOS_REASON],
        ["Task B, physical plausibility", "not run", TASK_B_REASON],
        ["Detector rule", "not run", DETECTOR_REASON],
        ["Agreement gate and footprint bench", "not run", GATE_REASON],
        *[
            [
                f"Question type {t}: {TYPE_NAMES[int(t)][0]}",
                "not asked",
                f"{n} queries short: " + NOT_ASKED.get(int(t), "too few frames give an unambiguous label of this type"),
            ]
            for t, n in sorted(shortfall.items(), key=lambda kv: int(kv[0]))
            if int(t) not in types
        ],
    ]
    charts.append(
        chartkit.chart(
            "b2-vlm-status",
            CASE,
            "table",
            bi("What did not run, and why", "Que no se ejecuto, y por que"),
            p,
            SERVES,
            caption=bi(
                "Arms and question types without a result are listed with their reason; nothing is filled in.",
                "Los brazos y tipos de pregunta sin resultado se listan con su razon; nada se rellena.",
            ),
            table={
                "columns": [
                    {"id": "item", "label": bi("Item", "Elemento"), "type": "text"},
                    {"id": "status", "label": bi("Status", "Estado"), "type": "text"},
                    {"id": "reason", "label": bi("Reason", "Razon"), "type": "text"},
                ],
                "rows": rows,
            },
        )
    )
    return charts


def _summary(
    task_a: Sequence[Mapping[str, Any]], task_c: Sequence[Mapping[str, Any]], n_queries: int, prov: Mapping[str, Any]
) -> dict[str, Any]:
    note = (
        f"Qwen3-VL-2B-Instruct (revision {prov['revision'][:7]}, Q8_0, llama.cpp {prov['llamacpp_build']}), zero-shot, greedy decoding, "
        "scored against the frame-state ground truth of synthetic B2 frames; sim-to-real not measured; Cosmos Reason 2 not run (licence)"
    )
    head: list[dict[str, Any]] = [
        {"name": "Hazard questions answered", "value": n_queries, "unit": "queries", "note": note}
    ]
    for r in task_a:
        if r["status"] == "measured" and r["arm"] == "qwen-base":
            head.append(
                {
                    "name": f"Balanced accuracy, type {r['type']}: {TYPE_NAMES[r['type']][0]}",
                    "value": r["balanced_accuracy"]["value"],
                    "unit": "1",
                    "note": note,
                }
            )
    for r in task_c:
        if r["status"] == "measured" and r["arm"] == "qwen-base":
            head.append({"name": "Caption hallucination CHAIR_i", "value": r["chair_i"], "unit": "1", "note": note})
            head.append({"name": "Caption object recall", "value": r["recall"], "unit": "1", "note": note})
    rows = [
        {"arm": r["arm"], "type": r["type"], "n": r["n"], "balanced_accuracy": r["balanced_accuracy"]["value"]}
        for r in task_a
        if r["status"] == "measured"
    ]
    rows += [
        {"arm": r["arm"], "captions": r["n_captions"], "chair_i": r["chair_i"], "recall": r["recall"]}
        for r in task_c
        if r["status"] == "measured"
    ]
    return {
        "title": "B2 vision-language tasks: hazard questions and captions of an open 2B model on synthetic frames",
        "label": LABEL,
        "methods": ["M22"],
        "verdict": "ok",
        "sim_to_real": "not measured",
        "headline": head,
        "rows": rows,
        "extra": {
            "not_run": {"cosmos": COSMOS_REASON, "task_b": TASK_B_REASON, "detector_rule": DETECTOR_REASON},
            "notices": dict(records.NOTICES),
        },
    }


# ----------------------------------------------------------------------------------------------------- build
def build_run(
    *,
    vqa_dir: Path,
    captions_dir: Path,
    out: Path,
    repo_root: Path,
    git_sha: str,
    generated: str,
    per_cell: int = 30,
    seed: int = SEED,
    image_root: Path | None = None,
) -> list[Path]:
    """Write the published files of the VLM run below `out`; the paths written."""
    vqa_dir, captions_dir, out = Path(vqa_dir), Path(captions_dir), Path(out)
    summary = _read_json(vqa_dir / "summary.json")
    queries = _read_json(vqa_dir / "queries.json")
    answers = _read_jsonl(vqa_dir / "qwen-base" / "records.jsonl")
    constant = _read_json(vqa_dir / "constant-rows.json")
    cap_rows = _read_json(captions_dir / "task_c_rows.json")
    cap_lines = _read_jsonl(captions_dir / "captions.jsonl")
    prov = summary["provenance"]
    cap_summary = captions_dir / "summary.json"
    if cap_summary.is_file():
        other = _read_json(cap_summary)["provenance"]
        if {k: v for k, v in other.items() if k != "date"} != {k: v for k, v in prov.items() if k != "date"}:
            raise VlmRunError("the caption stage ran another model, build or GPU than the question stage")
    if summary.get("stage_failed"):
        raise VlmRunError("the question stage failed (error rate above 2 %)")
    _check_answers(answers, queries)
    qwen_rows = _score_rows(answers)
    types = sorted({r["question_type"] for r in answers})
    task_a = _task_a_rows(qwen_rows, constant, types)
    task_c = _caption_rows(cap_rows)
    run_id = f"{generated.replace('-', '')}T000000Z-b2-vlm"
    metrics = _metrics(run_id, git_sha, generated, task_a, task_c)
    bad = _schemas.errors(metrics, "vlm-metrics.schema.json")
    if bad:
        raise VlmRunError(
            "vlm-metrics refused: " + "; ".join(f"{_schemas.pointer(e)}: {e.message[:120]}" for e in bad[:4])
        )
    pins = runtime.load_pins(Path(repo_root) / "studio" / "reason" / "pins.json")
    prompts = config.load_prompts(pins, Path(repo_root))
    every = _answer_records(answers, prompts, prov) + _caption_records(cap_lines, prompts, prov)
    sampled = records.sample_records(every, seed=seed, per_cell=per_cell)
    doc = records.build_record_document(
        sampled, case=CASE, git_sha=git_sha, generated=generated, seed=seed, n_full=len(every)
    )
    bad = _schemas.errors(doc, "vlm-record.schema.json")
    if bad:
        raise VlmRunError(
            "vlm-records refused: " + "; ".join(f"{_schemas.pointer(e)}: {e.message[:120]}" for e in bad[:4])
        )
    records.check_text_budget(doc)
    written = [
        _write(out / "results-summary.json", _summary(task_a, task_c, len(answers), prov)),
        _write(out / "vlm-metrics.json", metrics),
        _write(out / "vlm-records.json", doc),
    ]
    written += [chartkit.write(c, out / "charts") for c in _charts(task_a, task_c, summary["shortfall_by_type"], prov)]
    if image_root is not None:
        paths = {}
        for r in cap_lines:
            state = json.loads((Path(image_root) / "frame_state" / f"{r['frame_id']}.json").read_text(encoding="utf-8"))
            paths[r["frame_id"]] = state["image"]["path"]
        index = caption_sheet(
            cap_lines, image_root=image_root, frames=paths, out=out, seed=seed, tile=(320, 180), band=96
        )
        index.update(
            {
                "label": LABEL,
                "model": prov["model"],
                "quantisation": prov["quantisation"],
                "frames": "synthetic renders of the B2 pit",
            }
        )
        written += [out / SHEET, _write(out / SHEET_INDEX, index)]
    return written


SHEET = "captions-sample.webp"
SHEET_INDEX = "captions-sample.json"
SHEET_TILES = 12


def caption_sheet(
    lines: Sequence[Mapping[str, Any]],
    *,
    image_root: Path,
    frames: Mapping[str, str],
    out: Path,
    seed: int,
    n: int = SHEET_TILES,
    tile: tuple[int, int] = (160, 90),
    band: int = 60,
    columns: int = 4,
) -> dict[str, Any]:
    """One sheet of a seeded sample of the control's captions on their own frames (FR-015-63) and its index.

    The sample is stratified over the condition and looks at the frame id and the condition only."""
    from PIL import Image, ImageDraw

    mine = [r for r in lines if r["arm"] == "qwen-base"]
    pool = [{"frame_id": r["frame_id"], "condition": r["condition"], "location": "haul_road"} for r in mine]
    chosen = {f["frame_id"] for f in captions.sample_frames(pool, n, seed)}
    picked = sorted((r for r in mine if r["frame_id"] in chosen), key=lambda r: r["frame_id"])
    rows = -(-len(picked) // columns)
    sheet = Image.new("RGB", (columns * tile[0], rows * (tile[1] + band)), (24, 24, 24))
    draw = ImageDraw.Draw(sheet)
    width_chars = max(12, tile[0] // 6)
    for k, r in enumerate(picked):
        try:
            with Image.open(Path(image_root) / frames[r["frame_id"]]) as im:
                thumb = im.convert("RGB").resize(tile)
        except (OSError, KeyError) as exc:
            raise VlmRunError(f"image of frame {r['frame_id']} cannot be read ({type(exc).__name__})") from None
        x, y = (k % columns) * tile[0], (k // columns) * (tile[1] + band)
        sheet.paste(thumb, (x, y))
        flag = ",".join(r["hallucinated_classes"]) or "none"
        text = [*textwrap.wrap(r["caption"], width_chars)[:4], f"{r['condition']} | not visible: {flag}"]
        for j, line in enumerate(text[: band // 11]):
            draw.text((x + 3, y + tile[1] + 2 + 11 * j), line, fill=(235, 235, 235))
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    sheet.save(out / SHEET, "WEBP", quality=88)
    tiles = [
        {
            k: r[k]
            for k in (
                "frame_id",
                "arm",
                "condition",
                "caption",
                "mentioned_classes",
                "visible_classes",
                "hallucinated_classes",
            )
        }
        for r in picked
    ]
    return {"sheet": SHEET, "tiles": tiles}


def _git_sha(repo: Path) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--vqa", type=Path, required=True)
    ap.add_argument("--captions", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--generated", required=True)
    ap.add_argument("--git-sha", default=None)
    ap.add_argument("--image-root", type=Path, default=None)
    a = ap.parse_args(argv)
    repo = Path(__file__).resolve().parents[4]
    sha = a.git_sha or _git_sha(repo)
    for path in build_run(
        vqa_dir=a.vqa,
        captions_dir=a.captions,
        out=a.out,
        repo_root=repo,
        git_sha=sha,
        generated=a.generated,
        image_root=a.image_root,
    ):
        print(path.relative_to(a.out).as_posix())
    return 0


if __name__ == "__main__":
    sys.exit(main())
