"""Stages of the D1 TSTR evaluation (spec 012): folds, real baseline, U-Net on real, synthetic, C2ST, export.

    python -m pitstudio_pipeline.fragmentation.d1_eval <stage> --run DIR [options]

Each stage reads its inputs by path, writes one JSON document into the run folder `DIR` and can be run again (it
overwrites its own output). CPU stages (`folds`, `baseline-real`) never need the GPU queue; the stages that run a model
(`unet-real`, `synthetic`, `c2st`, `export`) take `--device` and are run by the queued jobs `a0-d1-*`. `d1_report` turns
whatever the run folder holds into the DC-012-03 report: an absent stage output is a "not run" section with its reason,
never an invented number (ADR-0040).

Data roots come from the environment: PITSTUDIO_DATA (data root of the product), PITSTUDIO_MODELS (model root). The real
arrays are the extraction of the Mendeley archive (`processed/mendeley-unet-targets`); only metrics leave this module.
"""

from __future__ import annotations

import argparse
import json
import os
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np

from pitstudio_pipeline import splits as split008
from pitstudio_pipeline.fragmentation import classical, compare, labels, psd, synthetic
from pitstudio_pipeline.fragmentation import splits as foldsmod

SPLIT_SEED = 20261004
N_FOLDS = 5
COMPARE_SEED = 20261004
REAL_TARGETS = "processed/mendeley-unet-targets"


class Roots:
    def __init__(self) -> None:
        self.data = Path(os.environ["PITSTUDIO_DATA"])
        self.models = Path(os.environ["PITSTUDIO_MODELS"])

    @property
    def real(self) -> Path:
        return self.data / REAL_TARGETS


def load_real(roots: Roots) -> dict[str, np.ndarray]:
    return {n: np.load(roots.real / f"{n}.npy", mmap_mode="r") for n in ("images", "labels", "targets", "weights")}


def _write(run: Path, name: str, doc: Mapping[str, Any]) -> Path:
    run.mkdir(parents=True, exist_ok=True)
    path = run / name
    path.write_text(json.dumps(doc, indent=1, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8")
    return path


def read_stage(run: Path, name: str) -> dict[str, Any] | None:
    path = Path(run) / name
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


# ---------------------------------------------------------------- folds (CPU)


def stage_folds(run: Path) -> dict[str, Any]:
    """The spec 008 split file (72 groups, 5 folds of 48 originals) and the D1 fold file carved from it."""
    split_path, fold_path = run / "split.json", run / "folds.json"
    split008.write_mendeley_split(split_path, seed=SPLIT_SEED)
    doc = foldsmod.build_fold_file(split_path, fold_path)
    sp = split008.load_split(split_path)
    info = {"split_id": sp["id"], "membership_sha256": sp["membership_sha256"], "groups": len(sp["groups"]), "folds": len(doc["folds"])}
    _write(run, "folds-info.json", info)
    return info


def _fold_inputs(run: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    split_path, fold_path = run / "split.json", run / "folds.json"
    return split008.load_split(split_path), foldsmod.read_fold_file(fold_path, split_path)


def _group_of_original(split_doc: Mapping[str, Any]) -> dict[int, int]:
    gid = {g["id"]: i for i, g in enumerate(sorted(split_doc["groups"], key=lambda g: g["id"]))}
    return {int(m): gid[g["id"]] for g in split_doc["groups"] for m in g["members"] if int(m) <= 240}


# ---------------------------------------------------------------- x50 on images


def x50_px(instances: np.ndarray) -> tuple[float | None, str]:
    """(x50 in px or None, status) of an instance image: the Swebrec fit of FR-012-24 and FR-012-26."""
    _, fit = psd.fit_instances(psd.instance_areas(instances))
    return (fit.x50, fit.status)


def _fit_error(inst: np.ndarray, ref_x50: float) -> tuple[float, bool]:
    _, fit = psd.fit_instances(psd.instance_areas(inst))
    return compare.x50_error(fit, ref_x50), fit.status != "ok"


# ---------------------------------------------------------------- baseline on the real originals (CPU)


def _baseline_fold(args: tuple[str, int, str]) -> dict[str, Any]:
    """One fold of the baseline (resumable: its result is kept in `baseline-real.fold<f>.json`)."""
    run_s, f, profile = args
    run = Path(run_s)
    cached = read_stage(run, f"baseline-real.fold{f}.json")
    if cached is not None and cached.get("profile") == profile:
        return cached
    roots = Roots()
    real = load_real(roots)
    split_doc, fold_doc = _fold_inputs(run)
    dry = profile == "dry"
    grid = classical.GRID[:2] if dry else classical.GRID
    files = foldsmod.fold_files(split_doc, fold_doc, f)
    train_o = sorted({(k - 1) % 240 + 1 for k in files["train"]})[: 6 if dry else None]
    started = time.monotonic()
    params, scores = classical.choose_parameters(
        [np.asarray(real["images"][k - 1]) for k in train_o], [np.asarray(real["labels"][k - 1]) for k in train_o], grid=grid
    )
    rows = []
    for k in files["test"][: 6 if dry else None]:
        img, truth = np.asarray(real["images"][k - 1]), np.asarray(real["labels"][k - 1]).astype(np.int32)
        inst = classical.watershed_instances(img, sigma_g=params["sigma_g_px"], min_distance=params["min_distance_px"], offset=params["offset"])
        ref_x50, ref_status = x50_px(truth)
        err, no_fit = (None, False) if ref_x50 is None else _fit_error(inst, ref_x50)
        rows.append({"file": k, "iou": classical.foreground_iou(inst > 0, truth > 0), "reference_x50_px": ref_x50, "reference_status": ref_status,
                     "error": err, "no_fit": no_fit, "x50_px": x50_px(inst)[0]})  # fmt: skip
    out = {"profile": profile, "fold": f, "parameters": params, "train_originals": len(train_o), "best_train_iou": max(scores), "test": rows,
           "fold_iou": float(np.mean([r["iou"] for r in rows])), "seconds": round(time.monotonic() - started, 1)}  # fmt: skip
    _write(run, f"baseline-real.fold{f}.json", out)
    return out


def stage_baseline_real(run: Path, *, profile: str = "full", workers: int = 1) -> dict[str, Any]:
    """Watershed + Swebrec per fold: parameters tuned on the fold's training originals, scored on its test originals."""
    from concurrent.futures import ProcessPoolExecutor

    split_doc, _ = _fold_inputs(run)
    jobs = [(str(run), f, profile) for f in range(N_FOLDS)]
    if workers <= 1:
        folds = [_baseline_fold(j) for j in jobs]
    else:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            folds = list(pool.map(_baseline_fold, jobs))
    doc = {"profile": profile, "grid_size": len(classical.GRID[:2] if profile == "dry" else classical.GRID), "folds": folds, "split_membership_sha256": split_doc["membership_sha256"]}
    _write(run, "baseline-real.json", doc)
    return doc


# ---------------------------------------------------------------- the U-Net on images


def load_model(path: Path, device: str):
    import torch

    from pitstudio_pipeline.fragmentation import unet

    model = unet.build_unet(None).to(device)
    ckpt = torch.load(path, map_location=device, weights_only=False)
    model.load_state_dict(ckpt["model"] if "model" in ckpt else ckpt)
    return model.eval()


def probs_of(model, images: np.ndarray, device: str, batch: int = 8) -> np.ndarray:
    """Class probabilities [N, 3, H, W] (float32) of uint8 images [N, H, W, 3] (H and W multiples of 32)."""
    import torch

    mean = torch.tensor((0.485, 0.456, 0.406), device=device).view(1, 3, 1, 1)
    std = torch.tensor((0.229, 0.224, 0.225), device=device).view(1, 3, 1, 1)
    out = []
    with torch.no_grad():
        for start in range(0, len(images), batch):
            x = torch.from_numpy(np.ascontiguousarray(images[start : start + batch])).to(device).permute(0, 3, 1, 2).float() / 255.0
            with torch.autocast(device_type=torch.device(device).type, dtype=torch.bfloat16, enabled=device != "cpu"):
                logits = model((x - mean) / std)
            out.append(torch.softmax(logits.float(), dim=1).cpu().numpy())
    return np.concatenate(out)


def stage_unet_real(run: Path, *, device: str, profile: str = "full") -> dict[str, Any]:
    """TSTR and TRTR (fold models) on each fold's test originals: foreground IoU and the TSTR x50 error per original."""
    roots = Roots()
    real = load_real(roots)
    split_doc, fold_doc = _fold_inputs(run)
    tstr_path = roots.models / "d1" / "tstr" / "best.pt"
    base = read_stage(run, "baseline-real.json")
    out: dict[str, Any] = {"profile": profile, "folds": []}
    tstr = load_model(tstr_path, device) if tstr_path.is_file() else None
    for f in range(N_FOLDS):
        files = foldsmod.fold_files(split_doc, fold_doc, f)
        tests = files["test"][: 6 if profile == "dry" else None]
        trtr_path = roots.models / "d1" / "trtr-spec008" / f"fold{f}" / "best.pt"
        trtr = load_model(trtr_path, device) if trtr_path.is_file() else None
        images = np.stack([np.asarray(real["images"][k - 1]) for k in tests])
        entry: dict[str, Any] = {"fold": f, "files": tests, "tstr": None, "trtr": None}
        for name, model in (("tstr", tstr), ("trtr", trtr)):
            if model is None:
                continue
            probs = probs_of(model, images, device)
            rows = []
            for i, k in enumerate(tests):
                inst, fg = labels.decode_instances(probs[i])
                truth = np.asarray(real["labels"][k - 1]).astype(np.int32)
                ref_x50, _ = x50_px(truth)
                err, no_fit = (None, False) if ref_x50 is None else _fit_error(inst, ref_x50)
                rows.append({"file": k, "iou": classical.foreground_iou(fg, truth > 0), "error": err, "no_fit": no_fit})
            entry[name] = {"fold_iou": float(np.mean([r["iou"] for r in rows])), "test": rows}
        out["folds"].append(entry)
    out["split_membership_sha256"] = split_doc["membership_sha256"]
    out["baseline_present"] = base is not None
    _write(run, "unet-real.json", out)
    return out


def real_comparison(unet: Mapping[str, Any], base: Mapping[str, Any], group_of: Mapping[int, int], *, resamples: int = 10000) -> dict[str, Any] | None:
    """The paired comparison on the real originals (TSTR U-Net against watershed): None when a part is missing."""
    e_u, e_w, groups = [], [], []
    for fu, fb in zip(unet["folds"], base["folds"], strict=True):
        if fu.get("tstr") is None:
            return None
        base_rows = {r["file"]: r for r in fb["test"]}
        for r in fu["tstr"]["test"]:
            b = base_rows.get(r["file"])
            if b is None or r["error"] is None or b["error"] is None:
                continue
            e_u.append(r["error"])
            e_w.append(b["error"])
            groups.append(group_of[r["file"]])
    if len(e_u) < 3 or len(set(groups)) < 2:
        return None
    out = compare.compare_real(e_u, e_w, groups, seed=COMPARE_SEED, resamples=resamples)
    no_unet = sum(r["no_fit"] for f in unet["folds"] for r in (f["tstr"] or {"test": []})["test"])
    no_ws = sum(r["no_fit"] for f in base["folds"] for r in f["test"])
    return {**out, "no_fit": {"unet": int(no_unet), "watershed": int(no_ws)}}


# ---------------------------------------------------------------- synthetic held-out views


def _view_arrays(root: Path, seed: int, view: int) -> tuple[np.ndarray, np.ndarray]:
    from pitstudio_pipeline.fragmentation import pileio

    rgb, _, depth = pileio.read_full(root, seed, view)
    return rgb, depth


def _quadrants(rgb: np.ndarray) -> np.ndarray:
    return np.stack([rgb[y : y + 512, x : x + 512] for y in (0, 512) for x in (0, 512)])


def _stitch(probs: np.ndarray) -> np.ndarray:
    top = np.concatenate([probs[0], probs[1]], axis=2)
    bottom = np.concatenate([probs[2], probs[3]], axis=2)
    return np.concatenate([top, bottom], axis=1)


def view_error(instances: np.ndarray, depth: np.ndarray, focal_px: float, x50_ref: float) -> tuple[float, bool]:
    # a predicted instance can cover pixels with no surface (infinite depth, sky or ground outside the pile): those pixels take
    # the median depth of the view's surfaces, so the metric size of the instance is its own, not an error of the depth map
    surface = np.isfinite(depth) & (depth > 0)
    depth = np.where(surface, depth, float(np.median(depth[surface])) if surface.any() else 1.0)
    sizes, areas = psd.metric_instances(instances, depth, focal_px)
    _, fit = psd.fit_weighted(sizes, areas)
    return compare.x50_error(fit, x50_ref), fit.status != "ok"


def stage_synthetic(run: Path, *, synthetic_root: Path, seeds: Sequence[int], device: str, profile: str = "full") -> dict[str, Any]:
    """TSTR U-Net and tuned watershed on the held-out views (four tiles stitched before decoding), against the exact x50."""
    roots = Roots()
    split = synthetic.split_piles(list(seeds))
    held = split["held_out"][: 3 if profile == "dry" else None]
    model = load_model(roots.models / "d1" / "tstr" / "best.pt", device)
    # watershed parameters on the synthetic validation tiles (FR-012-28)
    val_tiles = []
    for seed in split["validation"][: 2 if profile == "dry" else 8]:
        for view in range(2):
            rgb, _ = _view_arrays(synthetic_root, seed, view)
            from pitstudio_pipeline.fragmentation import pileio

            _, ids, _ = pileio.read_full(synthetic_root, seed, view)
            val_tiles.append((rgb[:512, :512], ids[:512, :512].astype(np.int32)))
    grid = classical.GRID[:2] if profile == "dry" else classical.GRID
    params, _ = classical.choose_parameters([v[0] for v in val_tiles], [v[1] for v in val_tiles], grid=grid)
    rows = []
    for seed in held:
        side = json.loads((synthetic_root / "piles" / str(seed) / "fragments.json").read_text(encoding="utf-8"))
        records = json.loads((synthetic_root / "piles" / str(seed) / "records.json").read_text(encoding="utf-8"))
        import pyarrow.parquet as pq

        table = pq.read_table(synthetic_root / "piles" / str(seed) / "fragments.parquet").to_pydict()
        for view, rec in enumerate(records):
            rgb, depth = _view_arrays(synthetic_root, seed, view)
            ref = side["realised"]["x50_m"]
            probs = _stitch(probs_of(model, _quadrants(rgb), device))
            inst_u, _ = labels.decode_instances(probs)
            inst_w = classical.watershed_instances(rgb, sigma_g=params["sigma_g_px"], min_distance=params["min_distance_px"], offset=params["offset"])
            e_u, nf_u = view_error(inst_u, depth, rec["intrinsics"]["focal_length_px"], ref)
            e_w, nf_w = view_error(inst_w, depth, rec["intrinsics"]["focal_length_px"], ref)
            truth = synthetic.pile_truth(table["size_m"], [v[view] for v in table["visible_px"]])
            rows.append({"pile": seed, "view": view, "e_unet": e_u, "e_watershed": e_w, "no_fit_unet": nf_u, "no_fit_watershed": nf_w,
                         "occlusion_bias": truth["occlusion_bias"], "reference_x50_m": ref})  # fmt: skip
    doc = {"profile": profile, "watershed_parameters": params, "held_out_piles": len(held), "views": rows}
    _write(run, "synthetic.json", doc)
    return doc


def synthetic_summary(doc: Mapping[str, Any], *, resamples: int = 10000) -> dict[str, Any]:
    rows = doc["views"]
    e_u = np.array([r["e_unet"] for r in rows])
    e_w = np.array([r["e_watershed"] for r in rows])
    piles = np.array([r["pile"] for r in rows])
    unique, inverse = np.unique(piles, return_inverse=True)
    per_pile_u = np.bincount(inverse, weights=e_u) / np.bincount(inverse)
    lo, hi = np.percentile(_pile_bootstrap(per_pile_u, resamples), [2.5, 97.5])
    cmp_ = compare.compare_synthetic(e_u, e_w, piles, seed=COMPARE_SEED, resamples=resamples)
    return {
        "held_out_piles": int(unique.size), "views": len(rows), "mre_unet": float(e_u.mean()), "mre_unet_interval": [float(lo), float(hi)],
        "mre_watershed": float(e_w.mean()), "occlusion_bias_mean": float(np.mean([r["occlusion_bias"] for r in rows])),
        "comparison": {**cmp_, "no_fit": {"unet": int(sum(r["no_fit_unet"] for r in rows)), "watershed": int(sum(r["no_fit_watershed"] for r in rows))}},
    }  # fmt: skip


def _pile_bootstrap(per_pile: np.ndarray, resamples: int) -> np.ndarray:
    rng = np.random.default_rng(COMPARE_SEED)
    return per_pile[rng.integers(0, per_pile.size, size=(resamples, per_pile.size))].mean(axis=1)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("folds", "baseline-real", "unet-real", "synthetic"))
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--profile", choices=("full", "dry"), default="full")
    parser.add_argument("--device", default="cuda")
    parser.add_argument("--synthetic-root", type=Path)
    parser.add_argument("--seeds")
    parser.add_argument("--workers", type=int, default=1)
    args = parser.parse_args(argv)
    if args.stage == "folds":
        print(json.dumps(stage_folds(args.run), sort_keys=True))
    elif args.stage == "baseline-real":
        stage_baseline_real(args.run, profile=args.profile, workers=args.workers)
    elif args.stage == "unet-real":
        stage_unet_real(args.run, device=args.device, profile=args.profile)
    else:
        from pitstudio_pipeline.fragmentation.d1_dataset import parse_seeds

        stage_synthetic(args.run, synthetic_root=args.synthetic_root, seeds=parse_seeds(args.seeds), device=args.device, profile=args.profile)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
