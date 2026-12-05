"""The D1 U-Net as a browser model (track M1): choice of the fold model, export, int8 variant and the held-out predictions.

The TRTR run `fragmentation-unet/trtr-v2-scene-groups` holds five fold models, each trained on the real Mendeley photos of the
other scene groups. The model that ships is the fold with the best *validation* score (never the test score), and it is shown
only on the photos of its own held-out scene group (its `test_fg_iou_per_file` files): a mask on a photo the checkpoint
trained on would be a training-set result. The fp32 graph (57 MB) is over the lane gate of FR-018-65, so the shipped file is an int8 variant,
accepted only within 1 pp of fp32 on the held-out photos with a mask IoU of at least 0.99 (spec 016, layer 2). The static QDQ
variant of spec 012 failed that gate (`STATIC_QDQ_MEASURED`); the weight-only int8 of `quantize_weights_int8` passes it.

CPU only. `export` writes the ONNX files, the golden bundle for the browser parity run and `d1-browser-export.json` under
`--out` (a folder of the data root); `predictions` writes the per-photo masks, the instance labels and the x50 and x80 of
the model and of the manual reference. No image leaves the data root through this module (FR-012-38); publishing derived
images is a separate, explicit step.

    python -m pitstudio_pipeline.fragmentation.d1_browser export --run-dir RUN --data DATA --out OUT
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np

REAL_TARGETS = "processed/mendeley-unet-targets"
CALIBRATION_N = 200  # calibration reads photos of the other scene groups (`calibration_files`); the shipped variant needs none
# The static QDQ int8 of FR-012-42 (per-channel weights, per-tensor activations, MinMax calibration on photos of the other scene groups) on fold 4,
# measured on its 45 held-out photos against the fp32 model: the mean mask IoU the layer-2 gate asks to be at least 0.99.
STATIC_QDQ_MEASURED = [
    {"calibration_photos": 200, "mean_mask_iou_vs_fp32": 0.9857, "verdict": "rejected"},
    {"calibration_photos": 500, "mean_mask_iou_vs_fp32": 0.9875, "verdict": "rejected"},
    {"calibration_photos": 200, "last_decoder_block_and_head_kept_fp32": True, "mean_mask_iou_vs_fp32": 0.9874, "verdict": "rejected"},
]
GOLDEN_N = 200
SEED = 20261004


def choose_fold(run_dir: Path) -> int:
    """The fold with the best validation foreground IoU (ties: the lowest fold number)."""
    best: tuple[float, int] | None = None
    k = 0
    while (Path(run_dir) / f"fold{k}" / "result.json").is_file():
        doc = json.loads((Path(run_dir) / f"fold{k}" / "result.json").read_text(encoding="utf-8"))
        val = float(doc["best_val_fg_iou"])
        if best is None or val > best[0]:
            best = (val, k)
        k += 1
    if best is None:
        raise ValueError(f"{run_dir} holds no fold result")
    return best[1]


def held_out_files(run_dir: Path, fold: int) -> list[int]:
    """Sorted 1-based file numbers of the test originals of `fold` (the photos its model never trained on)."""
    path = Path(run_dir) / f"fold{fold}" / "result.json"
    if not path.is_file():
        raise ValueError(f"fold {fold} has no result.json under {run_dir}")
    return sorted(int(k) for k in json.loads(path.read_text(encoding="utf-8"))["test_fg_iou_per_file"])


def dihedral(tile: np.ndarray, k: int) -> np.ndarray:
    """Map `k` of the eight symmetries of the square: `k // 4` mirrors the columns, then a rotation by `k % 4` quarter turns."""
    if not isinstance(k, int) or isinstance(k, bool) or not 0 <= k < 8:
        raise ValueError("k must be an integer in 0..7")
    out = tile[:, ::-1] if k >= 4 else tile
    return np.ascontiguousarray(np.rot90(out, k % 4))


def golden_inputs(images: np.ndarray, files: Sequence[int], *, n: int = GOLDEN_N) -> list[np.ndarray]:
    """The first `n` inputs of the held-out originals under the eight dihedral maps, ordered by map then file."""
    available = len(files) * 8
    if available < n:
        raise ValueError(f"{len(files)} held-out originals give {available} inputs, a golden set needs {n}")
    out = [np.ascontiguousarray(dihedral(np.asarray(images[f - 1]), k)) for k in range(8) for f in files]
    return out[:n]


def calibration_files(total: int, held_out: Sequence[int], *, n: int = CALIBRATION_N, seed: int = SEED) -> list[int]:
    """`n` seeded file numbers, none of them a held-out original (calibration reads photos of the other scene groups)."""
    banned = set(held_out)
    pool = [f for f in range(1, total + 1) if f not in banned]
    if len(pool) < n:
        raise ValueError(f"calibration needs {n} originals outside the held-out set, {len(pool)} are available")
    picks = np.random.default_rng(seed).choice(len(pool), size=n, replace=False)
    return sorted(pool[int(i)] for i in picks)


def x80_of(fit: Any) -> float | None:
    """x80 from a Swebrec fit by the inverse of the curve (FR-012-26); None when the fit failed."""
    if fit.status != "ok" or fit.x50 is None or fit.b is None or fit.x_max is None:
        return None
    return float(fit.x_max * (fit.x50 / fit.x_max) ** (((1.0 - 0.8) / 0.8) ** (1.0 / fit.b)))


# ---------------------------------------------------------------------------------------------------------------------
# the stages (they read the data root)
# ---------------------------------------------------------------------------------------------------------------------
def _load_real(data: Path) -> tuple[np.ndarray, np.ndarray]:
    root = Path(data) / REAL_TARGETS
    return np.load(root / "images.npy", mmap_mode="r"), np.load(root / "labels.npy", mmap_mode="r")


def _scores(session: Any, tiles: Sequence[np.ndarray], *, batch: int = 4) -> np.ndarray:
    from pitstudio_pipeline.export.browser_models import tile_to_input

    out = []
    for s in range(0, len(tiles), batch):
        x = np.stack([tile_to_input(t) for t in tiles[s : s + batch]])
        out.append(session.run(["scores"], {"image": x})[0])
    return np.concatenate(out)


def _session(path: Path) -> Any:
    import onnxruntime as ort

    return ort.InferenceSession(str(path), providers=["CPUExecutionProvider"])


def export_stage(run_dir: Path, data: Path, out: Path) -> dict[str, Any]:
    """Export the chosen fold model (fp32 and int8), check parity, write the golden bundle and the export record."""
    import torch

    from pitstudio_pipeline.export import browser_models as bm
    from pitstudio_pipeline.fragmentation import psd
    from pitstudio_pipeline.fragmentation.fold_report import load_fold_model
    from pitstudio_pipeline.fragmentation.labels import decode_instances
    from pitstudio_pipeline.fragmentation.metrics import foreground_iou

    run_dir, data, out = Path(run_dir), Path(data), Path(out)
    out.mkdir(parents=True, exist_ok=True)
    fold = choose_fold(run_dir)
    files = held_out_files(run_dir, fold)
    images, labels = _load_real(data)
    print(f"[d1-browser] fold {fold}, {len(files)} held-out originals", flush=True)
    model = load_fold_model(run_dir / f"fold{fold}" / "best.pt")
    fp32 = out / f"unet-trtr-fold{fold}-fp32.onnx"
    fp32_record = bm.export_unet(model, fp32)

    golden = golden_inputs(images, files, n=GOLDEN_N)
    with torch.no_grad():
        want = np.concatenate(
            [
                torch.softmax(model(torch.from_numpy(np.stack([bm.tile_to_input(t) for t in golden[s : s + 4]]))), dim=1).numpy()
                for s in range(0, len(golden), 4)
            ]
        )
    fp32_session = _session(fp32)
    fp32_scores = _scores(fp32_session, golden)
    export_parity = bm.parity_scores(fp32_scores, want, max_abs=1e-4, agreement_min=0.995)
    print(f"[d1-browser] fp32 ONNX Runtime against PyTorch on {len(golden)} inputs: {export_parity['verdict']} (max abs {export_parity['max_abs']:.2e})", flush=True)
    del want, fp32_scores

    int8 = out / f"unet-trtr-fold{fold}-int8w.onnx"
    int8_record = bm.quantize_weights_int8(fp32, int8)
    int8_session = _session(int8)

    held = [np.asarray(images[f - 1]) for f in files]
    truth = [np.asarray(labels[f - 1]).astype(np.int32) for f in files]
    s32, s8 = _scores(fp32_session, held), _scores(int8_session, held)
    rows = []
    for k, f in enumerate(files):
        i32, fg32 = decode_instances(s32[k])
        i8, fg8 = decode_instances(s8[k])
        rows.append(
            {
                "file": f,
                "iou_fp32": foreground_iou(fg32, truth[k] > 0),
                "iou_int8": foreground_iou(fg8, truth[k] > 0),
                "mask_iou_int8_vs_fp32": foreground_iou(fg8, fg32),
                "instances_fp32": int(i32.max()),
                "instances_int8": int(i8.max()),
            }
        )
    iou32 = float(np.mean([r["iou_fp32"] for r in rows]))
    iou8 = float(np.mean([r["iou_int8"] for r in rows]))
    mask_iou = float(np.mean([r["mask_iou_int8_vs_fp32"] for r in rows]))
    from pitstudio_pipeline.export.precision import layer2_gate

    gate = layer2_gate(metric_fp32=100.0 * iou32, metric_variant=100.0 * iou8, mask_iou=mask_iou, requires_mask_iou=True)
    print(f"[d1-browser] int8 against fp32 on held-out photos: IoU {iou32:.4f} -> {iou8:.4f}, mask IoU {mask_iou:.4f}: {gate.verdict}", flush=True)

    reference = _scores(int8_session, golden)
    manifest = bm.write_golden_bundle(
        out / "golden",
        f"unet-trtr-fold{fold}-int8",
        {"inputs_u8": np.stack(golden), "scores_ort_cpu": reference},
        {"model_sha256": int8_record["sha256"], "n": len(golden), "reference": "ONNX Runtime CPU", "tables_sha256": bm.normalisation_tables_sha256()},
    )
    del reference
    record = {
        "fold": fold,
        "chosen_by": "best validation foreground IoU",
        "held_out_files": files,
        "fp32": fp32_record,
        "int8": int8_record,
        "export_parity_fp32_vs_pytorch": export_parity,
        "layer2": {
            "fp32_fg_iou": iou32,
            "int8_fg_iou": iou8,
            "delta_pp": gate.delta_pp,
            "mask_iou": mask_iou,
            "verdict": gate.verdict,
            "reason": gate.reason,
            "files": rows,
        },
        "static_qdq_measured_and_rejected": STATIC_QDQ_MEASURED,
        "golden": {"n": len(golden), "source": "held-out originals under the eight dihedral maps", "manifest": manifest["name"]},
        "psd_fit_module": psd.__name__,
    }
    (out / "d1-browser-export.json").write_text(json.dumps(record, indent=1, sort_keys=True, default=str), encoding="utf-8")
    return record


def build_photo_bundle(
    out: Path,
    images: np.ndarray,
    labels: np.ndarray,
    scores: np.ndarray,
    *,
    files: Sequence[int],
    meta: dict[str, Any],
) -> dict[str, Any]:
    """Stage the files of the D1 browser run for the held-out photos: lossless photos, the instance label maps of the model and of the manual
    reference (16-bit PNG, 0 = none), and the per-photo table (foreground IoU, instance counts, x50 and x80 of both in pixels of the tile).

    This writes derived images of the Mendeley photos: it is a staging step, and nothing here publishes them (FR-012-38 says the repository
    and the web build hold metrics only; the owner decides whether the photos and masks are published, with their attribution).
    """
    from PIL import Image

    from pitstudio_pipeline.fragmentation import psd
    from pitstudio_pipeline.fragmentation.fold_report import SIZE_BASIS
    from pitstudio_pipeline.fragmentation.guard import ATTRIBUTION  # the dataset card's text, verbatim
    from pitstudio_pipeline.fragmentation.labels import decode_instances
    from pitstudio_pipeline.fragmentation.metrics import foreground_iou

    n = len(files)
    if images.shape[0] != n or labels.shape[0] != n or scores.shape[0] != n:
        raise ValueError(f"{n} files but {images.shape[0]} photos, {labels.shape[0]} label maps and {scores.shape[0]} score maps")
    if labels.shape[1:] != images.shape[1:3] or scores.shape != (n, 3, *images.shape[1:3]):
        raise ValueError(f"shape mismatch: photos {images.shape}, labels {labels.shape}, scores {scores.shape}")
    out = Path(out)
    (out / "photos").mkdir(parents=True, exist_ok=True)
    (out / "masks").mkdir(parents=True, exist_ok=True)
    rows = []
    for k, f in enumerate(files, start=1):
        Image.fromarray(np.ascontiguousarray(images[k - 1])).save(out / f"photos/photo-{k:02d}.webp", "WEBP", lossless=True)
        instances, foreground = decode_instances(scores[k - 1])
        truth = np.asarray(labels[k - 1]).astype(np.int32)
        Image.fromarray(instances.astype(np.uint16)).save(out / f"masks/pred-{k:02d}.png")
        Image.fromarray(truth.astype(np.uint16)).save(out / f"masks/gt-{k:02d}.png")
        _, fit_pred = psd.fit_instances(psd.instance_areas(instances.astype(np.int64)))
        _, fit_gt = psd.fit_instances(psd.instance_areas(truth.astype(np.int64)))
        x50, x80, g50, g80 = fit_pred.x50, x80_of(fit_pred), fit_gt.x50, x80_of(fit_gt)
        rows.append(
            {
                "id": k,
                "file": int(f),
                "photo": f"photos/photo-{k:02d}.webp",
                "mask_pred": f"masks/pred-{k:02d}.png",
                "mask_gt": f"masks/gt-{k:02d}.png",
                "fg_iou": float(foreground_iou(foreground, truth > 0)),
                "instances": int(instances.max()),
                "gt_instances": int(truth.max()),
                "x50_px": x50,
                "x80_px": x80,
                "gt_x50_px": g50,
                "gt_x80_px": g80,
                "x50_rel_error": None if x50 is None or g50 is None else abs(x50 - g50) / g50,
            }
        )
    mean_iou = float(np.mean([r["fg_iou"] for r in rows]))
    errors = [r["x50_rel_error"] for r in rows if r["x50_rel_error"] is not None]
    index = {
        **meta,
        "kind": "d1-held-out-photos",
        "attribution": ATTRIBUTION,
        "size_basis": SIZE_BASIS,
        "split": "held-out scene group of the checkpoint: photos its model never trained on (not even for validation)",
        "mean_fg_iou": mean_iou,
        "photos": rows,
    }
    (out / "photos-index.json").write_text(json.dumps(index, indent=1, sort_keys=True), encoding="utf-8")
    summary = {
        "headline": [
            {
                "name": "Foreground IoU on the held-out photos",
                "value": mean_iou,
                "unit": "foreground IoU",
                "note": f"{n} held-out photos of the scene group the checkpoint never trained on; Mendeley Data 78ht3pjsr4, CC BY 4.0",
            },
            {
                "name": "Relative error of x50 against the manual reference",
                "value": float(np.mean(errors)) if errors else None,
                "unit": "relative error",
                "note": f"mean over the {len(errors)} photos with a fragment-size fit on both; pixels of the 512 x 512 tile, the pixel scale is not recorded",
            },
        ],
        "extra": {"photos": n, "model": meta.get("model"), "fold": meta.get("fold")},
    }
    (out / "results-summary.json").write_text(json.dumps(summary, indent=1, sort_keys=True), encoding="utf-8")
    return {"photos": n, "mean_fg_iou": mean_iou}


def photos_stage(run_dir: Path, data: Path, export_dir: Path, out: Path) -> dict[str, Any]:
    """Run the shipped (weight-only int8) model on the held-out photos of its fold, by ONNX Runtime CPU, and stage the photo bundle."""
    run_dir, export_dir = Path(run_dir), Path(export_dir)
    record = json.loads((export_dir / "d1-browser-export.json").read_text(encoding="utf-8"))
    if record["layer2"]["verdict"] != "pass":
        raise ValueError(f"the int8 file was rejected by the layer-2 gate: {record['layer2']['reason']}")
    files = record["held_out_files"]
    images, labels = _load_real(Path(data))
    held = [np.asarray(images[f - 1]) for f in files]
    scores = _scores(_session(Path(record["int8"]["path"])), held)
    meta = {
        "fold": record["fold"],
        "chosen_by": record["chosen_by"],
        "model": Path(record["int8"]["path"]).name,
        "model_sha256": record["int8"]["sha256"],
        "model_bytes": record["int8"]["bytes"],
        "precision": "int8 weights (per output channel), fp32 activations",
        "fp32_fg_iou": record["layer2"]["fp32_fg_iou"],
        "int8_fg_iou": record["layer2"]["int8_fg_iou"],
        "mask_iou_vs_fp32": record["layer2"]["mask_iou"],
    }
    return build_photo_bundle(out, np.stack(held), np.stack([np.asarray(labels[f - 1]) for f in files]), scores, files=files, meta=meta)


def publish_subset(bundle: Path, out: Path, *, n: int = 12, seed: int = SEED) -> dict[str, Any]:
    """The files to publish from a staged photo bundle: the whole per-photo table (every held-out photo's numbers) but the photos and masks of
    `n` seeded photos only, so the run stays inside the size class of the showcase; the other rows keep their numbers and lose their file names."""
    import shutil

    bundle, out = Path(bundle), Path(out)
    index = json.loads((bundle / "photos-index.json").read_text(encoding="utf-8"))
    rows = index["photos"]
    if not 1 <= n <= len(rows):
        raise ValueError(f"n must lie in 1..{len(rows)}, got {n}")
    shown = sorted(int(i) for i in np.random.default_rng(seed).choice(len(rows), size=n, replace=False))
    (out / "photos").mkdir(parents=True, exist_ok=True)
    (out / "masks").mkdir(parents=True, exist_ok=True)
    kept = set(shown)
    for i, row in enumerate(rows):
        if i in kept:
            for key in ("photo", "mask_pred", "mask_gt"):
                shutil.copyfile(bundle / row[key], out / row[key])
        else:
            for key in ("photo", "mask_pred", "mask_gt"):
                row[key] = None
    index["photos_shipped"] = n
    index["photos_total"] = len(rows)
    (out / "photos-index.json").write_text(json.dumps(index, indent=1, sort_keys=True), encoding="utf-8")
    shutil.copyfile(bundle / "results-summary.json", out / "results-summary.json")
    return {"shipped": [rows[i]["file"] for i in shown], "n": n}


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("export")
    e.add_argument("--run-dir", required=True)
    e.add_argument("--data", required=True)
    e.add_argument("--out", required=True)
    ph = sub.add_parser("photos", help="stage the held-out photos, label maps and per-photo table (derived images: staging only)")
    ph.add_argument("--run-dir", required=True)
    ph.add_argument("--data", required=True)
    ph.add_argument("--export", required=True)
    ph.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    if args.cmd == "export":
        record = export_stage(Path(args.run_dir), Path(args.data), Path(args.out))
        print(json.dumps({k: record[k] for k in ("fold", "chosen_by")}))
    elif args.cmd == "photos":
        print(json.dumps(photos_stage(Path(args.run_dir), Path(args.data), Path(args.export), Path(args.out))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
