"""Reference values of the C1 browser workbench engine: the Python limit-equilibrium solver on the published sections.

The TypeScript section engine (``web/src/engines/analytical/geotech/section*.ts``) must equal ``pitstudio.slope`` (the
Python reference of spec 010) on the three published wall sections of the run ``c1-wall-sections``, for the published
Hoek-Brown inputs and for the Mohr-Coulomb inputs the workbench opens with (FR-018-63, FR-018-51). This module writes the
fixture that the web parity runner reads::

    python -m pitstudio_pipeline.slope.c1_workbench_parity --walls DIR --out web/src/cases/c1/c1-section-parity.json

``DIR`` holds the ``usgs-3dep-bingham-s{1,2,3}.json`` files of ``c1_results walls``. Every value is computed by the Python
reference at the live settings (50 slices, Spencer on the 64 lowest-Bishop circles) except where a field says otherwise;
nothing is typed in. The fixture is deterministic for its seeds (CPU only).

Mohr-Coulomb inputs: unit weight 26 kN/m3, c' 150 kPa, phi' 38 degrees, the strength of the pySlope planar comparison of
the published run (illustrative, UNVERIFIED). PoF spread of that material: c' lognormal with coefficient of variation 0.3
and phi' normal with sd 3 degrees truncated to the physical range [0, 60], also illustrative and UNVERIFIED.
"""

from __future__ import annotations

import argparse
import copy
import json
import math
import sys
from pathlib import Path
from typing import Any

import numpy as np

from pitstudio.slope import hoekbrown, lem, pof
from pitstudio.slope import section as _section

SCHEMA = "c1-section-parity/1"
MC_MATERIAL = {
    "id": "rock",
    "model": "mohr-coulomb",
    "unit_weight_kn_per_m3": 26.0,
    "cohesion_kpa": 150.0,
    "friction_angle_deg": 38.0,
}
MC_DISTRIBUTIONS = [
    {"material_id": "rock", "parameter": "cohesion_kpa", "distribution": "lognormal", "mean": 150.0, "cv": 0.3},
    {
        "material_id": "rock",
        "parameter": "friction_angle_deg",
        "distribution": "normal",
        "mean": 38.0,
        "sd": 3.0,
        "truncate_lower": 0.0,
        "truncate_upper": 60.0,
    },
]
PROBE_SAMPLES = 80  # the sample-matrix check: a small N, the exact failing count of the reference is compared
PROBE_CANDIDATES = 6
PROBE_SEED = 20261125
PRNG_SAMPLES = 2000
PRNG_CANDIDATES = 64
PRNG_SEED = 20261007


def _document(wall: dict[str, Any], model: str) -> dict[str, Any]:
    doc = copy.deepcopy(wall["section"])
    if model == "mohr-coulomb":
        doc["materials"] = [dict(MC_MATERIAL)]
        doc["analysis"]["pof"]["distributions"] = copy.deepcopy(MC_DISTRIBUTIONS)
        doc["section_id"] = doc["section_id"] + "-mc"
    return doc


def _sample_indices(total: int, count: int) -> list[int]:
    return sorted({round(i * (total - 1) / (count - 1)) for i in range(count)})


def _circle(c: lem.Circle) -> dict[str, float]:
    return {k: float(v) for k, v in c._asdict().items()}


def _per_circle(doc: dict[str, Any], grid: list[lem.Circle], indices: list[int]) -> list[dict[str, Any]]:
    out = []
    for i in indices:
        c = grid[i]
        row: dict[str, Any] = {"index": i, "circle": _circle(c)}
        try:
            r = lem.bishop_fos(doc, c)
            row["bishop"] = {"fos": r.fos, "iterations": r.iterations}
        except lem.CircleRejected as exc:
            row["bishop"] = {"rejected": exc.reason}
        try:
            s = lem.spencer_fos(doc, c)
            row["spencer"] = {"fos": s.fos, "theta_deg": s.theta_deg, "iterations": s.iterations}
        except lem.CircleRejected as exc:
            row["spencer"] = {"rejected": exc.reason}
        out.append(row)
    return out


def _analysis(doc: dict[str, Any]) -> dict[str, Any]:
    rows = lem.analyse_section(doc)["fos"]
    return {r["method"]: r for r in rows}


def _probe_pof(doc: dict[str, Any]) -> dict[str, Any]:
    """A small PoF with the matrix and the per-sample minima, so that the browser is fed the reference's own samples."""
    prep = _section.parse_section(doc)
    dists = list(prep.pof["distributions"])
    samples = pof.draw_samples(dists, PROBE_SAMPLES, PROBE_SEED)
    chosen, _ = pof.candidate_circles(prep, PROBE_CANDIDATES)
    minimum = pof._minimum_over(prep, chosen, samples, PROBE_SAMPLES, None)
    failures = int(np.sum((minimum < 1.0) | np.isinf(minimum)))
    lower, upper = pof.wilson_interval(failures, PROBE_SAMPLES)
    return {
        "n": PROBE_SAMPLES,
        "candidates": PROBE_CANDIDATES,
        "seed": PROBE_SEED,
        "distributions": dists,
        "samples": {k: [float(x) for x in v] for k, v in samples.items()},
        "candidate_circles": [_circle(c) for c in chosen],
        "min_factors": [None if not math.isfinite(float(x)) else float(x) for x in minimum],
        "failures": failures,
        "pof": failures / PROBE_SAMPLES,
        "wilson_95": [lower, upper],
    }


def _prng_pof(doc: dict[str, Any], published: dict[str, Any] | None) -> dict[str, Any]:
    """The PoF at the published live settings; the published value is reused for the Hoek-Brown sections."""
    if published is not None:
        r = published
    else:
        r = pof.probability_of_failure(doc, n=PRNG_SAMPLES, candidates=PRNG_CANDIDATES, seed=PRNG_SEED)
    return {
        "n": r["samples"],
        "candidates": r["candidates"],
        "seed": r["seed"],
        "failures": r["failures"],
        "pof": r["pof"],
        "wilson_95": [r["wilson_95"]["lower"], r["wilson_95"]["upper"]],
        "source": "published run c1-wall-sections" if published is not None else "pitstudio.slope.pof (this run)",
    }


def hb_vectors() -> list[dict[str, float]]:
    """At least 200 (GSI, m_i, sigma_ci, D, sigma_n) vectors with both ends of every validity range included."""
    rng = np.random.default_rng(20261125)
    ends = {
        "gsi": (0.0, 100.0),
        "m_i": (1e-3, 100.0),
        "sigma_ci": (1e-3, 1000.0),
        "d": (0.0, 1.0),
        "sn": (0.0, 1e5),
    }
    rows: list[tuple[float, ...]] = []
    for mask in range(32):  # every corner of the box
        rows.append(tuple(ends[k][(mask >> j) & 1] for j, k in enumerate(("gsi", "m_i", "sigma_ci", "d", "sn"))))
    while len(rows) < 240:
        rows.append(
            (
                float(rng.uniform(0, 100)),
                float(np.exp(rng.uniform(math.log(1.0), math.log(100.0)))),
                float(np.exp(rng.uniform(math.log(1.0), math.log(1000.0)))),
                float(rng.uniform(0, 1)),
                float(np.exp(rng.uniform(math.log(1.0), math.log(1e5)))),
            )
        )
    out = []
    for gsi, m_i, sci, d, sn in rows:
        c, phi = hoekbrown.hoek_brown_to_mohr_coulomb(gsi, m_i, sci, d, sn)
        out.append(
            {"gsi": gsi, "m_i": m_i, "sigma_ci_mpa": sci, "d": d, "sigma_n_kpa": sn, "c_kpa": c, "phi_deg": phi}
        )
    return out


def build(walls_dir: Path) -> dict[str, Any]:
    cases = []
    for path in sorted(walls_dir.glob("usgs-3dep-bingham-s*.json")):
        wall = json.loads(path.read_text(encoding="utf-8"))
        for model in ("hoek-brown", "mohr-coulomb"):
            doc = _document(wall, model)
            grid = lem.circle_grid(doc)
            analysis = _analysis(doc)
            indices = _sample_indices(len(grid), 14)
            crit = analysis["bishop"]["critical_circle"]
            critical_index = min(
                range(len(grid)),
                key=lambda i: abs(grid[i].centre_x_m - crit["centre_x_m"]) + abs(grid[i].radius_m - crit["radius_m"]),
            )
            if critical_index not in indices:
                indices = sorted([*indices, critical_index])
            cases.append(
                {
                    "id": doc["section_id"],
                    "wall": wall["section"]["section_id"],
                    "model": model,
                    "document": doc,
                    "grid_circles": len(grid),
                    "analysis": {
                        m: {
                            k: v
                            for k, v in r.items()
                            if k in ("fos", "critical_circle", "iterations", "rejected_circles", "theta_deg", "status")
                        }
                        for m, r in analysis.items()
                    },
                    "circles": _per_circle(doc, grid, indices),
                    "probe_pof": _probe_pof(doc),
                    "prng_pof": _prng_pof(doc, wall["pof"] if model == "hoek-brown" else None),
                }
            )
            print(doc["section_id"], "done", flush=True)
    return {
        "schema": SCHEMA,
        "reference": "pitstudio.slope (lem, pof, hoekbrown), Python, numpy",
        "material_mohr_coulomb": {**MC_MATERIAL, "label": "illustrative, UNVERIFIED"},
        "hoek_brown_conversion": hb_vectors(),
        "cases": cases,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--walls", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    fixture = build(Path(args.walls))
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(fixture, indent=1, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8", newline="\n")
    print("wrote", out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
