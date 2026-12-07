"""CPU stages of the D1 synthetic dataset: prepare piles, finalize renders, verify against the render index (spec 012).

    python -m pitstudio_pipeline.fragmentation.d1_dataset prepare  --root R --seeds A:B [--workers N]
    python -m pitstudio_pipeline.fragmentation.d1_dataset finalize --root R --seeds A:B [--workers N]
    python -m pitstudio_pipeline.fragmentation.d1_dataset verify   --root R --seeds A:B

`prepare` generates the exact fragment table of every pile seed and settles it (deterministic, resumable: a pile with its
files is skipped). The render step (Isaac Sim, `pitstudio_isaac.muck.run_job`) writes the full-size files. `finalize`
cuts the four 512 x 512 tiles, writes the visible pixels into the fragment table and the DC-012-04 records. `verify`
checks every record against its schema and every file against the SHA-256 of the index (FR-012-48), recounts the visible
pixels of each fragment table against its masks (FR-012-16) and writes `dataset-report.json` with the counts and the
size on disk; the split by pile seed (FR-012-14) is derived from the seeds and recorded there.
"""

from __future__ import annotations

import argparse
import json
import os
from collections.abc import Sequence
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

from pitstudio_pipeline.fragmentation import pileio, synthetic  # noqa: F401


def parse_seeds(text: str) -> list[int]:
    if ":" in text:
        a, b = text.split(":", 1)
        return list(range(int(a), int(b)))
    return [int(s) for s in text.split(",") if s]


def _prepared(root: Path, seed: int) -> bool:
    folder = pileio.pile_dir(root, seed)
    return all((folder / n).is_file() for n in ("fragments.npz", "placements.npy", "cameras.json", "params.json"))


def _finalized(root: Path, seed: int) -> bool:
    return (pileio.pile_dir(root, seed) / "records.json").is_file()


def _prepare_one(args: tuple[str, int]) -> int:
    root, seed = args
    if not _prepared(Path(root), seed):
        pileio.prepare_pile(Path(root), seed)
    return seed


def _finalize_one(args: tuple[str, int]) -> int:
    root, seed = args
    if not _finalized(Path(root), seed):
        pileio.finalize_pile(Path(root), seed)
    return seed


def _map(fn: Any, root: Path, seeds: Sequence[int], workers: int) -> None:
    jobs = [(str(root), s) for s in seeds]
    if workers <= 1:
        for j in jobs:
            fn(j)
        return
    with ProcessPoolExecutor(max_workers=workers) as pool:
        list(pool.map(fn, jobs, chunksize=4))


def prepare(root: Path, seeds: Sequence[int], workers: int = 1) -> None:
    _map(_prepare_one, root, seeds, workers)


def finalize(root: Path, seeds: Sequence[int], workers: int = 1) -> None:
    _map(_finalize_one, root, seeds, workers)


SATURATED_PIXEL = 250  # 8-bit grey level at or above which a pixel counts as blown out
SATURATED_FRACTION = 0.40  # a view with more blown-out pixels than this is an exposure failure, not a bright scene


def saturated_fraction(rgb: "np.ndarray") -> float:
    """Fraction of pixels whose grey level is at least 250 (a blown-out render: nearly white sky, ground and rocks)."""
    import numpy as np

    grey = np.asarray(rgb, dtype=np.float64) @ np.array([0.299, 0.587, 0.114])
    return float((grey >= SATURATED_PIXEL).mean())


def saturated_piles(root: Path, seeds: Sequence[int], threshold: float = SATURATED_FRACTION) -> list[int]:
    """Piles with a rendered view over the blown-out limit (the four views are read: the failure is per process, not per view)."""
    bad = []
    for seed in seeds:
        if any(saturated_fraction(pileio.read_full(root, seed, k)[0]) > threshold for k in range(pileio.VIEWS_PER_PILE)):
            bad.append(seed)
    return bad


def reset_piles(root: Path, seeds: Sequence[int]) -> None:
    """Delete the render, the tiles, the table and the records of `seeds` (a pile is prepared again by nobody: only rendered)."""
    import shutil

    for seed in seeds:
        shutil.rmtree(Path(root) / "renders" / str(seed), ignore_errors=True)
        for name in ("records.json", "fragments.parquet", "fragments.json"):
            (pileio.pile_dir(root, seed) / name).unlink(missing_ok=True)


def _size_on_disk(root: Path) -> int:
    return sum(p.stat().st_size for p in Path(root).rglob("*") if p.is_file())


def verify(root: Path, seeds: Sequence[int]) -> dict[str, Any]:
    """Verify every pile of `seeds`; raises `SyntheticError` (`input-stale`, `label-truth-mismatch`) or ValueError."""
    import jsonschema
    import numpy as np
    import pyarrow.parquet as pq

    from pitstudio_pipeline._contracts import schema_path

    root = Path(root)
    schema = json.loads(schema_path("muck-pile-render.schema.json").read_text(encoding="utf-8"))
    validator = jsonschema.Draft202012Validator(schema)
    records: list[dict[str, Any]] = []
    for seed in seeds:
        path = pileio.pile_dir(root, seed) / "records.json"
        if not path.is_file():
            raise FileNotFoundError(f"pile {seed} has no records.json: finalize it first")
        recs = json.loads(path.read_text(encoding="utf-8"))
        for r in recs:
            validator.validate(r)
        synthetic.verify_index(recs, root)
        table = pq.read_table(pileio.pile_dir(root, seed) / "fragments.parquet")
        fragment_ids = table.column("fragment_id").to_pylist()
        visible = table.column("visible_px").to_pylist()
        for k, r in enumerate(recs):
            _, ids, _ = pileio.read_full(root, seed, k)
            counts = synthetic.visible_pixels(ids, fragment_ids)  # label-truth-mismatch for an id without a row
            if [counts[f] for f in fragment_ids] != [v[k] for v in visible]:
                raise synthetic.SyntheticError("label-truth-mismatch", f"pile {seed} view {k}: visible pixels differ from the mask")
            if not np.isfinite(np.load(root / r["depth"]["path"])[ids > 0]).all():
                raise ValueError(f"pile {seed} view {k}: a labelled pixel has no finite depth")
        records.extend(recs)
    renderers = set()
    for seed in seeds:
        marker = root / "renders" / str(seed) / "render.done"
        renderers.add(json.loads(marker.read_text(encoding="utf-8")).get("renderer", "unknown") if marker.is_file() else "unknown")
    split = synthetic.split_piles(list(seeds))
    views = len(records) // max(1, len(seeds))
    report = {
        "piles": len(seeds),
        "views": len(records),
        "tiles": sum(len(r["tiles"]) for r in records),
        "split": {k: len(v) for k, v in split.items()},
        "size": synthetic.dataset_size_ok(split, views_per_pile=views),
        "disk_bytes": _size_on_disk(root),
        "records_verified": True,
        "renderer": renderers.pop() if len(renderers) == 1 else "mixed",
    }
    (root / "index.jsonl").write_text("\n".join(json.dumps(r, sort_keys=True) for r in records) + "\n", encoding="utf-8")
    (root / "dataset-report.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("prepare", "finalize", "verify", "saturated", "reset"))
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--seeds", type=parse_seeds, required=True)
    parser.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) // 2))
    args = parser.parse_args(argv)
    if args.stage == "prepare":
        prepare(args.root, args.seeds, args.workers)
        print(f"[d1-dataset] prepared {len(args.seeds)} piles below {args.root.name}")
    elif args.stage == "saturated":
        print(",".join(str(x) for x in saturated_piles(args.root, args.seeds)))
    elif args.stage == "reset":
        reset_piles(args.root, args.seeds)
        print(f"[d1-dataset] reset {len(args.seeds)} piles")
    elif args.stage == "finalize":
        finalize(args.root, args.seeds, args.workers)
        print(f"[d1-dataset] finalized {len(args.seeds)} piles")
    else:
        print(json.dumps(verify(args.root, args.seeds), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
