"""Build the enrichment folder of the verified B2 dataset (spec 015, FR-015-57 to FR-015-60) and check it against the renders.

    python -m pitstudio_pipeline.reason.enrich_run --data <data root> [--sample 60] [--seed N]

Reads `processed/perception` (never writes there) and the carved design surface of `processed/scene/a1-bingham/st20_pit_design`;
writes `processed/perception_enriched`: `terrain/site-terrain.npz`, one `dust/<frame>.npz` and one `frame_state/<frame>.json`
per frame that is not excluded, a `frames` junction to the dataset's frames (so the images resolve under the new root) and
`enrichment-report.json` (counts, the fog cross-check against the scenario table, and the agreement of a seeded sample of frames
with their rendered depth, FR-015-59). The folder `frame_state` is renamed into place last, so a stage never sees a half-built
folder. A frame whose fog value is missing is left out and listed.
"""
# ruff: noqa: E501

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import subprocess
import sys
from pathlib import Path
from typing import Any

import numpy as np

from pitstudio.reason import queries
from pitstudio_pipeline.download.hashing import sha256_file
from pitstudio_pipeline.reason import enrich

# the carved design surface the sampler placed objects on (st20_pit_design of the scene the dataset was rendered from)
SCENE = ("processed", "scene", "a1-bingham", "st20_pit_design", "design", "carved-grid.zarr")


def _terrain(data: Path, out: Path) -> Path:
    import zarr

    folder = data.joinpath(*SCENE)
    attrs = json.loads((folder / "zarr.json").read_text(encoding="utf-8"))["attributes"]
    elevation = np.asarray(zarr.open_group(str(folder), mode="r")["elevation"][:], dtype=np.float32)
    digest = hashlib.sha256(np.ascontiguousarray(elevation, dtype="<f4").tobytes()).hexdigest()
    if digest != attrs["arrays"]["elevation"]["sha256"]:
        raise enrich.EnrichError("the carved grid differs from its recorded elevation digest")
    arrays = enrich.terrain_arrays(
        elevation, x_min_m=attrs["x_min_m"], y_max_m=attrs["y_max_m"], cell_size_m=attrs["cell_size_m"]
    )
    target = out / "terrain" / "site-terrain.npz"
    target.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(target, **arrays)
    return target


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--data", type=Path, required=True)
    ap.add_argument("--sample", type=int, default=60)
    ap.add_argument("--seed", type=int, default=20261015)
    a = ap.parse_args(argv)
    src = a.data / "processed" / "perception"
    out = a.data / "processed" / "perception_enriched"
    excluded = {e["record_id"] for e in json.loads((src / "exclusions.json").read_text(encoding="utf-8"))["excluded"]}
    terrain_file = _terrain(a.data, out)
    ref = {"path": "terrain/site-terrain.npz", "sha256": sha256_file(terrain_file)}
    junction = out / "frames"
    if not junction.exists():
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(junction), str(src / "frames")], check=True, capture_output=True
        )
    staging = out / "frame_state.building"
    staging.mkdir(parents=True, exist_ok=True)
    left_out: list[dict[str, str]] = []
    fog_mismatch = 0
    structured = 0
    done: list[str] = []
    index = {
        r["record_id"]: r
        for r in (json.loads(x) for x in (src / "index.jsonl").read_text(encoding="utf-8").splitlines())
    }
    for f in sorted((src / "frame_state").glob("*.json")):
        fid = f.stem
        if fid in excluded:
            continue
        frame = json.loads(f.read_text(encoding="utf-8"))
        measured = json.loads((src / "frames" / fid / "frame.json").read_text(encoding="utf-8"))["measured"]
        fog = (measured.get("render_settings") or {}).get("fog_density_per_km")
        try:
            doc = enrich.enrich_frame_state(
                frame, fog_per_km=fog, terrain_ref=ref, root=out, dust_relpath=f"dust/{fid}.npz"
            )
        except enrich.EnrichError as err:
            left_out.append({"frame_id": fid, "reason": str(err)})
            continue
        recorded = index[fid]["dr"].get("dust_extinction_per_km")
        if recorded is not None:
            structured += 1
            fog_mismatch += abs(recorded - fog) > 1e-9
        (staging / f"{fid}.json").write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")
        done.append(fid)
    rng = random.Random(f"pitstudio-015-enrich|{a.seed}")
    sample = sorted(rng.sample(done, min(a.sample, len(done))))
    grid = np.load(terrain_file, allow_pickle=False)
    terrain = queries.GridTerrain(float(grid["x0_m"]), float(grid["y0_m"]), float(grid["spacing_m"]), grid["z_m"])
    from PIL import Image

    scores: dict[str, float] = {}
    for fid in sample:
        doc = json.loads((staging / f"{fid}.json").read_text(encoding="utf-8"))
        depth = np.load(src / doc["depth"]["path"], allow_pickle=False)
        mask = np.asarray(Image.open(src / "frames" / fid / "semantic" / "000000.png"))
        scores[fid] = enrich.terrain_agreement(doc, depth, mask == 0, terrain)
    values = np.array(list(scores.values()))
    passed = int((values >= enrich.AGREEMENT_THRESHOLD).sum())
    report: dict[str, Any] = {
        "frames_enriched": len(done),
        "frames_left_out": left_out,
        "fog_cross_check": {"frames_with_scenario_value": structured, "differing": int(fog_mismatch)},
        "terrain_file_sha256": ref["sha256"],
        "agreement": {
            "measure": "share of background pixels (stride 16, finite plane depth, inside the grid) within 1.0 m of the DEM height",
            "threshold": enrich.AGREEMENT_THRESHOLD,
            "sample": len(sample),
            "passed": passed,
            "median": float(np.median(values)),
            "min": float(values.min()),
            "by_frame": scores,
        },
        "not_asked": {str(k): v for k, v in enrich.NOT_ASKED.items()},
    }
    (out / "enrichment-report.json").write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {k: v for k, v in report.items() if k != "not_asked"}
            | {"agreement": {k: v for k, v in report["agreement"].items() if k != "by_frame"}},
            indent=1,
        )
    )
    if passed < enrich.SAMPLE_PASS_SHARE * len(sample):
        print(
            f"agreement below {enrich.AGREEMENT_THRESHOLD} on {len(sample) - passed} of {len(sample)} sampled frames, more than the allowed share: frame_state is NOT put in place",
            file=sys.stderr,
        )
        return 1
    os.replace(staging, out / "frame_state")
    return 0


if __name__ == "__main__":
    sys.exit(main())
