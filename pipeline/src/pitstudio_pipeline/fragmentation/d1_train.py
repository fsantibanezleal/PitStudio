"""Training stages of D1: the synthetic arrays of the TSTR arm and the arm trainer (spec 012, FR-012-14, FR-012-17, FR-012-22).

    python -m pitstudio_pipeline.fragmentation.d1_train arrays --root R --seeds A:B --out DIR [--workers N]
    python -m pitstudio_pipeline.fragmentation.d1_train train  --arm tstr --arrays DIR --out DIR [--steps N]
    python -m pitstudio_pipeline.fragmentation.d1_train train  --arm trtr --fold F --run RUN --out DIR [--steps N]

`arrays` turns the training and validation tiles of the synthetic dataset (split by pile seed, FR-012-14) into the three
arrays of `train_arm` and a manifest with the SHA-256 of every tile file; before a byte is written the manifest is checked
against the 1,920 Mendeley member hashes (`real-data-in-synthetic-arm`, FR-012-17). `train` trains one arm: the TSTR
model on those arrays, or the TRTR model of a fold of the spec 008 split on the real arrays with that fold's training and
validation lists (the test originals are never read here, FR-012-22).
"""

from __future__ import annotations

import argparse
import json
import os
from collections.abc import Sequence
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from pitstudio_pipeline import splits as split008
from pitstudio_pipeline.fragmentation import labels, loss, synthetic, train_arm
from pitstudio_pipeline.fragmentation import splits as foldsmod

TILE = 512


def tile_list(root: Path, seeds: Sequence[int], splits: Sequence[str] = ("train", "validation")) -> list[dict[str, Any]]:
    """The tiles of the given splits in a fixed order, from the verified records of every pile."""
    split = synthetic.split_piles(list(seeds))
    rows: list[dict[str, Any]] = []
    for name in splits:
        for seed in split[name]:
            recs = json.loads((root / "piles" / str(seed) / "records.json").read_text(encoding="utf-8"))
            for rec in recs:
                for t in rec["tiles"]:
                    rows.append({"pile": seed, "view": rec["view"], "tile": t["tile"], "split": name, "render": t["render"], "instance_mask": t["instance_mask"], "depth": t["depth"]})  # fmt: skip
    return rows


def _fill(args: tuple[str, str, list[tuple[int, dict[str, Any]]]]) -> int:
    root, out, items = args
    images = np.load(Path(out) / "images.npy", mmap_mode="r+")
    targets = np.load(Path(out) / "targets.npy", mmap_mode="r+")
    weights = np.load(Path(out) / "weights.npy", mmap_mode="r+")
    for i, row in items:
        images[i] = np.asarray(Image.open(Path(root) / row["render"]["path"]).convert("RGB"))
        inst = np.asarray(Image.open(Path(root) / row["instance_mask"]["path"])).astype(np.int32)
        targets[i] = labels.encode_three_class(inst)
        weights[i] = loss.weight_map(inst).astype(np.float16)
    images.flush()
    targets.flush()
    weights.flush()
    return len(items)


def build_arrays(root: Path, seeds: Sequence[int], out: Path, real_meta: Path, workers: int = 1) -> dict[str, Any]:
    """Write `images.npy`, `targets.npy`, `weights.npy` and `manifest.json` for the training and validation tiles."""
    root, out = Path(root), Path(out)
    rows = tile_list(root, seeds)
    hashes = [f["sha256"] for r in rows for f in (r["render"], r["instance_mask"], r["depth"])]
    synthetic.guard_training_manifest(hashes, synthetic.load_real_hashes(real_meta))  # before anything is written
    out.mkdir(parents=True, exist_ok=True)
    n = len(rows)
    np.lib.format.open_memmap(out / "images.npy", mode="w+", dtype=np.uint8, shape=(n, TILE, TILE, 3)).flush()
    np.lib.format.open_memmap(out / "targets.npy", mode="w+", dtype=np.uint8, shape=(n, TILE, TILE)).flush()
    np.lib.format.open_memmap(out / "weights.npy", mode="w+", dtype=np.float16, shape=(n, TILE, TILE)).flush()
    chunks = [list(enumerate(rows))[k : k + 64] for k in range(0, n, 64)]
    jobs = [(str(root), str(out), [(i, r) for i, r in chunk]) for chunk in chunks]
    if workers <= 1:
        for j in jobs:
            _fill(j)
    else:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            list(pool.map(_fill, jobs))
    manifest = {
        "synthetic": True,
        "tiles": [{k: r[k] for k in ("pile", "view", "tile", "split")} | {"render_sha256": r["render"]["sha256"]} for r in rows],
        "n_train": sum(r["split"] == "train" for r in rows),
        "n_validation": sum(r["split"] == "validation" for r in rows),
        "real_hashes_checked": 1920,
    }
    (out / "manifest.json").write_text(json.dumps(manifest, sort_keys=True) + "\n", encoding="utf-8")
    return {k: manifest[k] for k in ("n_train", "n_validation", "real_hashes_checked")}


def _load_arrays(path: Path) -> dict[str, np.ndarray]:
    return {n: np.load(Path(path) / f"{n}.npy", mmap_mode="r") for n in ("images", "targets", "weights")}


def train_arm_main(args: argparse.Namespace) -> dict[str, Any]:
    device = args.device
    if args.arm == "tstr":
        arrays = _load_arrays(args.arrays)
        manifest = json.loads((Path(args.arrays) / "manifest.json").read_text(encoding="utf-8"))
        train_idx = [i for i, t in enumerate(manifest["tiles"]) if t["split"] == "train"]
        val_idx = [i for i, t in enumerate(manifest["tiles"]) if t["split"] == "validation"]
        config = train_arm.arm_config("tstr", None, len(train_idx), steps=args.steps)
    else:
        run = Path(args.run)
        data = Path(os.environ["PITSTUDIO_DATA"]) / "processed" / "mendeley-unet-targets"
        arrays = {n: np.load(data / f"{n}.npy", mmap_mode="r") for n in ("images", "targets", "weights")}
        split_doc = split008.load_split(run / "split.json")
        files = foldsmod.fold_files(split_doc, foldsmod.read_fold_file(run / "folds.json", run / "split.json"), args.fold)
        train_idx, val_idx = [k - 1 for k in files["train"]], [k - 1 for k in files["validation"]]
        config = train_arm.arm_config("trtr", args.fold, len(train_idx), steps=args.steps)
    return train_arm.train(config, arrays, train_idx, val_idx, Path(args.out), device=device, max_seconds=args.max_seconds)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="stage", required=True)
    a = sub.add_parser("arrays")
    a.add_argument("--root", type=Path, required=True)
    a.add_argument("--seeds", required=True)
    a.add_argument("--out", type=Path, required=True)
    a.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) // 2))
    t = sub.add_parser("train")
    t.add_argument("--arm", choices=("tstr", "trtr"), required=True)
    t.add_argument("--fold", type=int, default=0)
    t.add_argument("--arrays", type=Path)
    t.add_argument("--run", type=Path)
    t.add_argument("--out", type=Path, required=True)
    t.add_argument("--steps", type=int, default=train_arm.STEPS)
    t.add_argument("--device", default="cuda")
    t.add_argument("--max-seconds", type=float, default=7.5 * 3600)  # NFR-012-03: a resume segment is at most 8 h
    args = parser.parse_args(argv)
    if args.stage == "arrays":
        from pitstudio_pipeline.fragmentation.d1_dataset import parse_seeds

        meta = Path(os.environ["PITSTUDIO_DATA"]) / "processed" / "mendeley-unet-targets" / "meta.json"
        print(json.dumps(build_arrays(args.root, parse_seeds(args.seeds), args.out, meta, args.workers), sort_keys=True))
        return 0
    result = train_arm_main(args)
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] == "complete" else train_arm.EXIT_SEGMENT_OVER


if __name__ == "__main__":
    raise SystemExit(main())
