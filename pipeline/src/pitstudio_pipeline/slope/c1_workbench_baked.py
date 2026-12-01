"""The baked probability of failure that the C1 workbench shows next to its live one (FR-010-04).

The workbench opens on a Mohr-Coulomb section whose strength is the illustrative, UNVERIFIED one of the published run
(26 kN/m3, c' 150 kPa, phi' 38 degrees, r_u 0.2). FR-010-04 asks for the baked PoF (N 20,000, K 1,024, 200 slices, the
settings of the baked mode of FR-010-01 and FR-010-03) next to the live one (N 2,000, K 64, 50 slices) for the same section,
with its Wilson interval, where one exists. This module computes it with the Python reference (``pitstudio.slope.pof``) on
the CPU, for the published wall sections, and writes the table rows that ``c1_workbench_assemble`` turns into the chart
``c1-workbench-baked-pof``::

    python -m pitstudio_pipeline.slope.c1_workbench_baked --walls DIR --out baked-pof.json [--sections 3] [--n N] [--k K]

Nothing is typed in: the section documents come from ``c1_workbench_parity`` (the same builder as the parity fixture), the
distributions are the ones the workbench uses for the same inputs (c' lognormal CV 0.3, phi' normal sd 3 degrees truncated
to [0, 60], illustrative and UNVERIFIED).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

from pitstudio.slope import pof
from pitstudio_pipeline.slope import c1_workbench_parity as parity

BAKED_SAMPLES = 20_000
BAKED_CANDIDATES = 1_024
BAKED_SLICES = 200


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


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--walls", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--sections", nargs="+", type=int, default=[1, 2, 3])
    ap.add_argument("--n", type=int, default=BAKED_SAMPLES)
    ap.add_argument("--k", type=int, default=BAKED_CANDIDATES)
    ap.add_argument("--slices", type=int, default=BAKED_SLICES)
    args = ap.parse_args(argv)
    out = Path(args.out)
    rows: list[dict[str, Any]] = []
    for s in args.sections:
        wall = json.loads((Path(args.walls) / f"usgs-3dep-bingham-s{s}.json").read_text(encoding="utf-8"))
        rows.append(baked_row(wall, n=args.n, k=args.k, slices=args.slices))
        print(rows[-1], flush=True)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps({"rows": rows}, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
