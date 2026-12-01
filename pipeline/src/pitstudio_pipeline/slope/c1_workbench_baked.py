"""The baked probability of failure that the C1 workbench shows next to its live one (FR-010-04).

The workbench opens on a Mohr-Coulomb section whose strength is the illustrative, UNVERIFIED one of the published run
(26 kN/m3, c' 150 kPa, phi' 38 degrees, r_u 0.2). FR-010-04 asks for the baked PoF (N 20,000, K 1,024, 200 slices, the
settings of the baked mode of FR-010-01 and FR-010-03) next to the live one (N 2,000, K 64, 50 slices) for the same
section,
with its Wilson interval, where one exists. This module computes it with the Python reference
(``pitstudio.slope.pof``) on
the CPU, for the published wall sections, and turns the rows into the table chart ``c1-workbench-baked-pof``::

    python -m pitstudio_pipeline.slope.c1_workbench_baked run --walls DIR --out baked-pof.json [--sections 2] [--n
    N] [--k K]
    python -m pitstudio_pipeline.slope.c1_workbench_baked assemble --baked baked-pof.json --dem-json J --out DIR
    --specs DIR --schema F

Nothing is typed in: the section documents come from ``c1_workbench_parity`` (the same builder as the parity
fixture), the
distributions are the ones the workbench uses for the same inputs (c' lognormal CV 0.3, phi' normal sd 3 degrees
truncated
to [0, 60], illustrative and UNVERIFIED). A section that was not run has no row: the workbench then shows "not run for
these inputs", never a number.
"""

# ruff: noqa: E501  (bilingual chart text lines)

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from pitstudio.slope import pof
from pitstudio_pipeline.slope import c1_charts
from pitstudio_pipeline.slope import c1_workbench_parity as parity

BAKED_SAMPLES = 20_000
BAKED_CANDIDATES = 1_024
BAKED_SLICES = 200
SLUG = "c1-workbench-baked"
CHART_ID = "c1-workbench-baked-pof"
LABEL = "illustrative strength inputs, UNVERIFIED; 3DEP 2018 DEM section; educational, not design software"
# (id, English, Spanish, type, unit): the ids are the ones the web reads (``readBaked`` in
# web/src/cases/c1/Workbench.tsx)
COLUMNS = (
    ("section", "Section", "Sección", "text", None),
    ("model", "Strength model", "Modelo de resistencia", "text", None),
    ("cohesion-kpa", "Cohesion c'", "Cohesión c'", "number", "kPa"),
    ("friction-deg", "Friction angle phi'", "Ángulo de fricción phi'", "number", "deg"),
    ("unit-weight", "Unit weight", "Peso unitario", "number", "kN/m3"),
    ("ru", "Pore-pressure ratio r_u", "Razón de presión de poros r_u", "number", "1"),
    ("slices", "Slices", "Dovelas", "number", "1"),
    ("samples", "Samples N", "Muestras N", "number", "1"),
    ("candidates", "Candidate surfaces K", "Superficies candidatas K", "number", "1"),
    ("seed", "Seed", "Semilla", "number", "1"),
    ("failures", "Failing samples", "Muestras que fallan", "number", "1"),
    ("pof-percent", "Probability of failure", "Probabilidad de falla", "number", "%"),
    ("wilson-lower-percent", "Wilson 95 % lower", "Wilson 95 % inferior", "number", "%"),
    ("wilson-upper-percent", "Wilson 95 % upper", "Wilson 95 % superior", "number", "%"),
)


def baked_row(wall: dict[str, Any], *, n: int, k: int, slices: int) -> dict[str, Any]:
    doc = parity._document(wall, "mohr-coulomb")
    doc["section_id"] = wall["section"]["section_id"]  # the id of the published section, as the workbench names it
    doc["analysis"]["mode"] = "baked"
    doc["analysis"]["slices"] = slices
    doc["analysis"]["pof"].update({"samples": n, "candidates": k, "seed": parity.PRNG_SEED})
    t0 = time.monotonic()
    r = pof.probability_of_failure(doc, n=n, candidates=k, seed=parity.PRNG_SEED)
    seconds = time.monotonic() - t0
    material = parity.MC_MATERIAL
    return {
        "section": doc["section_id"],
        "model": "mohr-coulomb",
        "cohesion_kpa": material["cohesion_kpa"],
        "friction_deg": material["friction_angle_deg"],
        "unit_weight": material["unit_weight_kn_per_m3"],
        "ru": doc["pore_pressure_ratio"],
        "slices": slices,
        "samples": r["samples"],
        "candidates": r["candidates"],
        "seed": r["seed"],
        "failures": r["failures"],
        "pof_percent": 100.0 * r["pof"],
        "wilson_lower_percent": 100.0 * r["wilson_95"]["lower"],
        "wilson_upper_percent": 100.0 * r["wilson_95"]["upper"],
        "seconds": round(seconds, 1),
    }


def baked_chart(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """The table chart the workbench reads its baked PoF from."""
    prod = c1_charts.producer(
        "Candidate-set Monte-Carlo PoF with Bishop's method, N 20,000, K 1,024, 200 slices, Wilson 95 % interval", LABEL
    )
    chart = c1_charts._base(
        CHART_ID,
        "table",
        c1_charts._t(
            "Baked probability of failure of the workbench section",
            "Probabilidad de falla precalculada de la sección del taller",
        ),
        prod,
        ["FR-010-03", "FR-010-04"],
    )
    chart["caption"] = c1_charts._t(
        "Baked values (N 20,000, K 1,024, 200 slices) for the Mohr-Coulomb inputs the workbench opens with, to set beside its live PoF.",
        "Valores precalculados (N 20,000, K 1,024, 200 dovelas) para los insumos Mohr-Coulomb con que abre el taller, junto a su PoF en vivo.",
    )
    chart["table"] = {
        "columns": [
            {"id": i, "label": c1_charts._t(en, es), "type": t, **({"unit": u} if u else {})}
            for i, en, es, t, u in COLUMNS
        ],
        "rows": [[r[i.replace("-", "_")] for i, *_ in COLUMNS] for r in rows],
    }
    return chart


def _write(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(obj, indent=1, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8", newline="\n"
    )


def assemble(baked_json: Path, dem_json: Path, out_dir: Path, specs_dir: Path, schema: Path) -> list[str]:
    """The run folder ``out_dir/c1-workbench-baked`` (the table chart and the summary) and its import spec."""
    rows = json.loads(baked_json.read_text(encoding="utf-8"))["rows"]
    dem = json.loads(dem_json.read_text(encoding="utf-8"))
    chart = baked_chart(rows)
    validator = Draft202012Validator(json.loads(schema.read_text(encoding="utf-8")))
    problems = [e.message[:160] for e in validator.iter_errors(chart)]
    if problems:
        raise ValueError(f"{chart['id']}: {problems[:2]}")
    run = out_dir / SLUG
    _write(run / "charts" / f"{CHART_ID}.json", chart)
    _write(run / "baked-pof.json", {"rows": rows})
    first = rows[0]
    _write(
        run / "results-summary.json",
        {
            "methods": ["M13"],
            "title": "C1 workbench: baked probability of failure of the section it opens on",
            "label": LABEL,
            "verdict": "ok",
            "headline": [
                {
                    "name": "Baked probability of failure (N 20,000, K 1,024)",
                    "value": round(first["pof_percent"], 4),
                    "unit": "%",
                    "note": f"section {first['section']}, Mohr-Coulomb inputs of the workbench, "
                    f"{first['failures']} of {first['samples']} samples",
                }
            ],
            "rows": [
                {"section": r["section"], "pof_percent": round(r["pof_percent"], 4), "failures": r["failures"]}
                for r in rows
            ],
        },
    )
    inputs = [
        {"id": "usgs-3dep-bingham", "sha256": dem["source_sha256"], "kind": "source"},
        {"id": "usgs-3dep-bingham-window", "sha256": dem["window_sha256"], "kind": "source"},
    ]
    common = {"budget_class": "studio-showcase", "licence_class": "own", "spdx": "CC-BY-4.0"}
    outputs = [
        {
            "name": f"charts/{CHART_ID}.json",
            "from": f"charts/{CHART_ID}.json",
            "kind": "chart-series",
            "publish": True,
            "id": CHART_ID,
            "media_type": "application/json",
            "inputs": inputs,
            **common,
        },
        {"name": "baked-pof.json", "from": "baked-pof.json", "kind": "table", "publish": False, **common},
        {
            "name": "results-summary.json",
            "from": "results-summary.json",
            "kind": "table",
            "publish": True,
            "id": f"{SLUG}-results",
            "media_type": "application/json",
            **common,
        },
    ]
    spec = {
        "job": SLUG,
        "kind": "cpu",
        "case": "C1",
        "recipe": "cases/c1.yaml",
        "slug": SLUG,
        "seed": parity.PRNG_SEED,
        "label": LABEL[:300],
        "producer_paths": [
            "pipeline/src/pitstudio_pipeline/slope",
            "src/pitstudio/slope",
            "studio/recipes/cases/c1.yaml",
        ],
        "notes": [
            "Produced on the CPU by pitstudio_pipeline.slope.c1_workbench_baked (not by the GPU queue); no GPU time is used.",
            "The section documents are the ones of the parity fixture of the workbench engine; the strength spread is illustrative.",
        ],
        "stages": [{"id": "s20_feature_extraction", "tool": "pitstudio", "outputs": outputs}],
    }
    _write(specs_dir / f"{SLUG}.json", spec)
    return [CHART_ID]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("run")
    p.add_argument("--walls", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--sections", nargs="+", type=int, default=[1, 2, 3])
    p.add_argument("--n", type=int, default=BAKED_SAMPLES)
    p.add_argument("--k", type=int, default=BAKED_CANDIDATES)
    p.add_argument("--slices", type=int, default=BAKED_SLICES)
    p = sub.add_parser("assemble")
    p.add_argument("--baked", required=True)
    p.add_argument("--dem-json", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--specs", required=True)
    p.add_argument("--schema", required=True)
    args = ap.parse_args(argv)
    if args.cmd == "assemble":
        ids = assemble(Path(args.baked), Path(args.dem_json), Path(args.out), Path(args.specs), Path(args.schema))
        print(SLUG, len(ids), "chart")
        return 0
    out = Path(args.out)
    rows: list[dict[str, Any]] = []
    for s in args.sections:
        wall = json.loads((Path(args.walls) / f"usgs-3dep-bingham-s{s}.json").read_text(encoding="utf-8"))
        rows.append(baked_row(wall, n=args.n, k=args.k, slices=args.slices))
        print(rows[-1], flush=True)
        _write(out, {"rows": rows})
    return 0


if __name__ == "__main__":
    sys.exit(main())
