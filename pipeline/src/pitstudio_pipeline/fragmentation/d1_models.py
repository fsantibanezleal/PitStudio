"""Model stages of the D1 evaluation that need the GPU: the C2ST with the duplicate scan, and the int8 export (spec 012).

    python -m pitstudio_pipeline.fragmentation.d1_models c2st  --run RUN --synthetic-root R --seeds A:B [--profile dry]
    python -m pitstudio_pipeline.fragmentation.d1_models export --run RUN --synthetic-root R --seeds A:B [--profile dry]

`c2st` embeds with the frozen DINOv2 ViT-B/14 (FR-012-33): 240 seeded synthetic tiles (at most 2 per pile) and the 240 real
originals, the dust-shifted originals (spec 009, severity 3, constant depth 100 m, FR-012-34), the held-out synthetic tiles
(train-versus-test, FR-012-35) and, for the duplicate scan (FR-012-36), every synthetic tile and all 960 real files.
`export` writes the TSTR-only ONNX (opset 17), quantises it to int8 QDQ on 500 seeded synthetic training tiles disjoint
from every evaluation tile, and measures fp32 against int8 on the real test originals and the synthetic held-out views
(FR-012-42, FR-012-43). Both write one JSON document into the run folder; the report stage reads them.
"""

from __future__ import annotations

import argparse
import json
import os
import random
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from pitstudio_pipeline.fragmentation import (
    c2st, classical, d1_eval, d1_train, duplicates, export_int8, labels, synthetic,
)  # fmt: skip
from pitstudio_pipeline.perception import corruptions


def _tile_image(root: Path, row: dict[str, Any]) -> np.ndarray:
    return np.asarray(Image.open(root / row["render"]["path"]).convert("RGB"))


def _seeded_tiles(rows: list[dict[str, Any]], n: int, seed: int, per_pile: int = 2) -> list[dict[str, Any]]:
    """`n` seeded tiles with at most `per_pile` from one pile."""
    rng = random.Random(seed)
    by_pile: dict[int, list[dict[str, Any]]] = {}
    for r in rows:
        by_pile.setdefault(r["pile"], []).append(r)
    chosen: list[dict[str, Any]] = []
    piles = sorted(by_pile)
    rng.shuffle(piles)
    for pile in piles:
        chosen.extend(rng.sample(by_pile[pile], min(per_pile, len(by_pile[pile]))))
    rng.shuffle(chosen)
    return chosen[:n]


def stage_c2st(run: Path, *, synthetic_root: Path, seeds: Sequence[int], device: str, profile: str = "full") -> dict[str, Any]:
    roots = d1_eval.Roots()
    real = d1_eval.load_real(roots)
    split_doc, _ = d1_eval._fold_inputs(run)
    group_of = d1_eval._group_of_original(split_doc)
    dry = profile == "dry"
    model, weights_sha = c2st.load_dinov2(device)
    originals = list(range(1, 241))
    real_imgs = np.stack([np.asarray(real["images"][k - 1]) for k in originals])
    groups_real = np.array([group_of[k] for k in originals])
    emb_real = c2st.embed_tiles(real_imgs, model, device=device)
    emb_shift = c2st.embed_tiles(np.stack([corruptions.dust(im, None, 3).image for im in real_imgs]), model, device=device)
    train_rows = d1_train.tile_list(synthetic_root, seeds, ("train",))
    held_rows = d1_train.tile_list(synthetic_root, seeds, ("held_out",))
    syn = _seeded_tiles(train_rows, 240, c2st.SEED)
    held = _seeded_tiles(held_rows, 240, c2st.SEED + 1, per_pile=8)
    emb_syn = c2st.embed_tiles(np.stack([_tile_image(synthetic_root, r) for r in syn]), model, device=device)
    emb_held = c2st.embed_tiles(np.stack([_tile_image(synthetic_root, r) for r in held]), model, device=device)
    # the duplicate scan: every synthetic tile and all 960 real files
    all_rows = d1_train.tile_list(synthetic_root, seeds, ("train", "validation", "held_out"))
    if dry:
        all_rows = all_rows[:128]
    records, imgs = [], []
    for r in all_rows:
        img = _tile_image(synthetic_root, r)
        imgs.append(img)
        records.append({"id": f"s{r['pile']}-{r['view']}-{r['tile']}", "sha256": r["render"]["sha256"], "phash": duplicates.phash64(img),
                        "origin": "synthetic", "role": "held_out" if r["split"] == "held_out" else "train", "group": r["pile"]})  # fmt: skip
    syn_emb = c2st.embed_tiles(np.stack(imgs), model, device=device)
    real_all = np.asarray(real["images"])
    real_hashes = json.loads((roots.real / "meta.json").read_text(encoding="utf-8"))["files"]
    for k in range(1, 961):
        records.append({"id": f"r{k}", "sha256": real_hashes[str(k)]["sha256_image"], "phash": duplicates.phash64(real_all[k - 1]),
                        "origin": "real", "role": "train", "group": group_of[(k - 1) % 240 + 1]})  # fmt: skip
    emb_real_all = c2st.embed_tiles(real_all, model, device=device)
    dup = duplicates.scan_duplicates(records, embeddings=np.vstack([syn_emb, emb_real_all]))  # real roles are all "train": no stop here
    fold_of_group = {group_of[int(r)]: f["index"] for f in split_doc["folds"] for r in f["test"]}
    real_pairs = [(p["a"], p["b"]) for p in dup["pairs"] if p["a"].startswith("r") and p["b"].startswith("r")]
    file_group = {f"r{k}": group_of[(k - 1) % 240 + 1] for k in range(1, 961)}
    cross = [(a, b) for a, b in real_pairs if file_group[a] != file_group[b]]
    # FR-012-36: a flag links a real TEST original to a training or validation file of another group when the two groups
    # sit in different folds and one of the files is an original (the test lists hold originals only)
    leaking = [(a, b) for a, b in cross if fold_of_group[file_group[a]] != fold_of_group[file_group[b]] and (int(a[1:]) <= 240 or int(b[1:]) <= 240)]
    resamples = 20 if dry else 1000
    try:
        section = c2st.run_c2st(emb_syn, [r["pile"] for r in syn], emb_held, [r["pile"] for r in held], emb_real, groups_real, emb_shift,
                                resamples=resamples, seed=c2st.SEED, synthetic_real_flags=dup["synthetic_real_flags"])  # fmt: skip
        section["embedding"] = {"model": "dinov2-vitb14", "weights_sha256": weights_sha, "input_px": 224, "token": "cls"}
    except c2st.C2stError as exc:
        section = {"status": "not_run", "reason": str(exc)}
    doc = {"profile": profile, "c2st": section, "weights_sha256": weights_sha,
           "duplicates": {"synthetic_tiles": len(all_rows), "synthetic_real_flags": dup["synthetic_real_flags"], "train_test_flags": dup["train_test_flags"], "cross_group_leaks": len(leaking), "real_cross_group_pairs": len(cross), "real_leaking_examples": [list(p) for p in leaking[:10]], "pairs": len(dup["pairs"])},
           "interval_method": "group bootstrap that repeats the cross-validation in every resample (refit; the MLP family with 100 resamples, the logistic family with 1,000)"}  # fmt: skip
    d1_eval._write(run, "c2st.json", doc)
    return doc


def stage_export(run: Path, *, synthetic_root: Path, seeds: Sequence[int], device: str, profile: str = "full") -> dict[str, Any]:
    import onnxruntime as ort

    roots = d1_eval.Roots()
    dry = profile == "dry"
    out_dir = run / "export"
    model = d1_eval.load_model(roots.models / "d1" / "tstr" / "best.pt", "cpu")
    fp32 = export_int8.export_fp32(model, out_dir / "d1-unet-tstr-fp32.onnx")
    train_rows = d1_train.tile_list(synthetic_root, seeds, ("train",))
    eval_ids = [(r["pile"], r["view"], r["tile"]) for r in d1_train.tile_list(synthetic_root, seeds, ("validation", "held_out"))]
    ids = export_int8.choose_calibration([(r["pile"], r["view"], r["tile"]) for r in train_rows], eval_ids, n=8 if dry else export_int8.CALIBRATION_TILES, seed=c2st.SEED)
    by_id = {(r["pile"], r["view"], r["tile"]): r for r in train_rows}
    mean, std = np.array((0.485, 0.456, 0.406))[:, None, None], np.array((0.229, 0.224, 0.225))[:, None, None]
    calib = (((np.transpose(_tile_image(synthetic_root, by_id[i]), (2, 0, 1)) / 255.0 - mean) / std).astype(np.float32) for i in ids)
    int8 = export_int8.quantize_qdq(fp32, out_dir / "d1-unet-tstr-int8.onnx", calib)
    sessions = {n: ort.InferenceSession(str(p), providers=["CPUExecutionProvider"]) for n, p in (("fp32", fp32), ("int8", int8))}

    def run_probs(name: str, images: np.ndarray) -> np.ndarray:
        x = ((np.transpose(images, (0, 3, 1, 2)) / 255.0 - mean) / std).astype(np.float32)
        logits = np.concatenate([sessions[name].run(None, {"image": x[i : i + 1]})[0] for i in range(len(x))])
        e = np.exp(logits - logits.max(axis=1, keepdims=True))
        return e / e.sum(axis=1, keepdims=True)

    real = d1_eval.load_real(roots)
    split_doc, fold_doc = d1_eval._fold_inputs(run)
    tests = sorted({k for f in range(d1_eval.N_FOLDS) for k in d1_eval.foldsmod.fold_files(split_doc, fold_doc, f)["test"]})[: 6 if dry else None]
    ious: dict[str, list[float]] = {"fp32": [], "int8": []}
    mask_iou = []
    for k in tests:
        img = np.asarray(real["images"][k - 1])[None]
        truth = np.asarray(real["labels"][k - 1]) > 0
        masks = {}
        for name in ("fp32", "int8"):
            _, fg = labels.decode_instances(run_probs(name, img)[0])
            masks[name] = fg
            ious[name].append(classical.foreground_iou(fg, truth))
        mask_iou.append(classical.foreground_iou(masks["int8"], masks["fp32"]))
    split = synthetic.split_piles(list(seeds))
    mre: dict[str, list[float]] = {"fp32": [], "int8": []}
    for seed in split["held_out"][: 2 if dry else None]:
        side = json.loads((synthetic_root / "piles" / str(seed) / "fragments.json").read_text(encoding="utf-8"))
        recs = json.loads((synthetic_root / "piles" / str(seed) / "records.json").read_text(encoding="utf-8"))
        for view, rec in enumerate(recs):
            rgb, depth = d1_eval._view_arrays(synthetic_root, seed, view)
            for name in ("fp32", "int8"):
                inst, _ = labels.decode_instances(d1_eval._stitch(run_probs(name, d1_eval._quadrants(rgb))))
                mre[name].append(d1_eval.view_error(inst, depth, rec["intrinsics"]["focal_length_px"], side["realised"]["x50_m"])[0])
    accept = export_int8.accept_int8(fp32_iou=float(np.mean(ious["fp32"])), int8_iou=float(np.mean(ious["int8"])), fp32_mre=float(np.mean(mre["fp32"])),
                                     int8_mre=float(np.mean(mre["int8"])), mask_iou=float(np.mean(mask_iou)), size_bytes=int8.stat().st_size)  # fmt: skip
    doc = {"profile": profile, "acceptance": accept, "qdq": export_int8.inspect_qdq(int8), "calibration_tiles": len(ids), "evaluation_originals": len(tests)}
    d1_eval._write(run, "export.json", doc)
    return doc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("c2st", "export"))
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--synthetic-root", type=Path, required=True)
    parser.add_argument("--seeds", required=True)
    parser.add_argument("--profile", choices=("full", "dry"), default="full")
    parser.add_argument("--device", default="cuda")
    args = parser.parse_args(argv)
    from pitstudio_pipeline.fragmentation.d1_dataset import parse_seeds

    fn = stage_c2st if args.stage == "c2st" else stage_export
    fn(args.run, synthetic_root=args.synthetic_root, seeds=parse_seeds(args.seeds), device=args.device, profile=args.profile)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
