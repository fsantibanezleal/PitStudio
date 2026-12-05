"""Pipeline-side steps of the `st55_sdg` queue job: the seed-grouped splits before rendering, the index check after it.

`python -m pitstudio_pipeline.perception.sdg_job splits --plan P --out O`
    reads the scenarios (seed, layout id) of the structured pit arm from the studio sampler's plan and writes the
    train / validation / test seeds (`splits.assign_splits`: whole layouts per split, 80 / 10 / 10 %).
`python -m pitstudio_pipeline.perception.sdg_job verify --root R [--plan P | --requested arm=N ...]`
    reads `R/index.jsonl` through the dataset loader, checks every frame file (`loader.filter_frames`: schema, files,
    SHA-256, mask sizes, class values), the arm volume (NFR-009-05) and the seed / layout leaks between splits
    (`splits.check_leaks`) and the perceptual-hash pairs between a test frame and a training or validation frame
    (FR-009-17). Exit 0 only when no record is rejected, every arm has at least 95 % of its requested images, no seed or
    layout is shared between splits and no near-duplicate pair remains.
`python -m pitstudio_pipeline.perception.sdg_job resplit --root R --table-dir T`
    repairs the splits of a rendered table without drawing a frame again (FR-009-61): every layout goes to one split
    (`splits.repair_splits`), the table rows and the frame sidecars follow, and the unstructured frames of a seed that
    is not a training seed are listed in `R/exclusions.json` with their reason.
`python -m pitstudio_pipeline.perception.sdg_job dedup --root R [--workers N]`
    finds the test / training-or-validation pairs within Hamming distance 4 in `R/index.jsonl` and adds the training or
    validation frame of each pair to `R/exclusions.json` (FR-009-62); the hashes are cached by image SHA-256.
The closing chain is: resplit, finalize (it leaves the excluded frames out of the index), dedup, finalize, verify.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from collections.abc import Mapping, Sequence
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

from pitstudio_pipeline.perception import loader, splits

EXCLUSIONS = "exclusions.json"
PHASH_CACHE = "qa/phash-cache.json"
REASON_SEED = "seed-not-training"
REASON_PHASH = "phash-near-duplicate"


def cmd_splits(args: argparse.Namespace) -> int:
    plan = json.loads(Path(args.plan).read_text(encoding="utf-8"))
    scenarios = [(int(s["seed"]), str(s["layout_id"])) for s in plan["scenarios"]]
    assignment = splits.assign_splits(scenarios, rng_seed=int(plan["recipe_seed"]))
    doc = {"train": list(assignment.train), "validation": list(assignment.validation), "test": list(assignment.test)}
    Path(args.out).write_text(json.dumps(doc), encoding="utf-8")
    print(f"[splits] train {len(doc['train'])}, validation {len(doc['validation'])}, test {len(doc['test'])}")
    return 0


def _write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def _dump_json(doc: Any) -> bytes:
    return (json.dumps(doc, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")


def _table_rows(table_dir: Path) -> tuple[dict[str, Any], dict[str, list[dict[str, Any]]]]:
    manifest = json.loads((table_dir / "table.manifest.json").read_text(encoding="utf-8"))
    rows = {
        arm: [
            json.loads(line)
            for line in (table_dir / entry["path"]).read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        for arm, entry in manifest["files"].items()
    }
    return manifest, rows


def resplit(root: Path, table_dir: Path) -> dict[str, Any]:
    """Give every layout of the table to one split and write the rows, manifest, sidecars and `exclusions.json`.

    No frame is drawn again: the split is a field of the table row and of the frame sidecar, never of an image. All
    inputs are checked before the first file is written.
    """
    root, table_dir = Path(root), Path(table_dir)
    manifest, rows = _table_rows(table_dir)
    structured = rows["structured"]
    new_split = splits.repair_splits([(r["scenario_seed"], r["layout_id"], r["split"]) for r in structured])
    unknown = sorted({r["scenario_seed"] for r in rows.get("unstructured", [])} - set(new_split))
    if unknown:
        raise splits.SplitError(
            "scenario-invalid", f"unstructured frames of seed(s) {unknown[:10]} have no structured frame of that seed"
        )
    moved = 0
    for r in structured:
        moved += r["split"] != new_split[r["scenario_seed"]]
        r["split"] = new_split[r["scenario_seed"]]
    excluded = []
    for r in rows.get("unstructured", []):
        r["split"] = "train"
        if new_split[r["scenario_seed"]] != "train":
            excluded.append({"record_id": r["record_id"], "reason": REASON_SEED, "scenario_seed": r["scenario_seed"]})
    excluded.sort(key=lambda e: e["record_id"])
    counts = {name: sum(1 for r in structured if r["split"] == name) for name in ("train", "validation", "test")}
    for arm, entry in manifest["files"].items():
        data = "".join(json.dumps(r, sort_keys=True, allow_nan=False) + "\n" for r in rows[arm]).encode("utf-8")
        path = table_dir / entry["path"]
        if path.read_bytes() != data:
            _write_atomic(path, data)
        entry["sha256"] = hashlib.sha256(data).hexdigest()
    manifest["splits"] = counts
    manifest["split_repair"] = "plurality split per layout (FR-009-61)"
    _write_atomic(table_dir / "table.manifest.json", _dump_json(manifest))
    for r in (row for arm_rows in rows.values() for row in arm_rows):
        sidecar = root / "frames" / r["record_id"] / "frame.json"
        if not sidecar.is_file():
            continue
        doc = json.loads(sidecar.read_text(encoding="utf-8"))
        if doc["record"].get("split") != r["split"]:
            doc["record"]["split"] = r["split"]
            _write_atomic(sidecar, json.dumps(doc, allow_nan=False).encode("utf-8"))
    # the near-duplicate pairs depend on the splits: dedup finds them again
    _write_atomic(root / EXCLUSIONS, _dump_json({"schema_version": "1.0", "excluded": excluded, "pairs": []}))
    return {
        "layouts": len({r["layout_id"] for r in structured}),
        "moved": int(moved),
        "excluded": len(excluded),
        "splits": counts,
    }


def _hash_one(path: str) -> int:
    return splits.phash64(Path(path))


def _hashes(root: Path, records: Sequence[Mapping[str, Any]], workers: int) -> dict[str, int]:
    """64-bit perceptual hash of every record's image, cached in `qa/phash-cache.json` by the image SHA-256."""
    cache_path = root / PHASH_CACHE
    cache: dict[str, int] = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.is_file() else {}
    todo = {r["image"]["sha256"]: r["image"]["path"] for r in records if r["image"]["sha256"] not in cache}
    if todo:
        keys = sorted(todo)
        paths = [str(root / todo[k]) for k in keys]
        if workers > 1:
            with ProcessPoolExecutor(max_workers=workers) as pool:
                values = list(pool.map(_hash_one, paths, chunksize=64))
        else:
            values = [_hash_one(p) for p in paths]
        cache.update(zip(keys, values, strict=True))
        _write_atomic(cache_path, json.dumps(cache, sort_keys=True).encode("utf-8"))
    return {r["record_id"]: int(cache[r["image"]["sha256"]]) for r in records}


def _index_records(root: Path) -> list[dict[str, Any]]:
    path = root / "index.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def verify_hashes(root: Path, *, workers: int = 1) -> dict[str, Any]:
    """Number of test / training-or-validation pairs within Hamming distance 4 among the records of the index."""
    records = _index_records(Path(root))
    pairs, _ = splits.phash_exclusions(records, _hashes(Path(root), records, workers))
    return {"phash_leak_pairs": len(pairs)}


def dedup(root: Path, *, workers: int = 1) -> dict[str, Any]:
    """Add the training or validation frame of every near-duplicate pair to `exclusions.json`; the counts of this run.

    Exclusions of an earlier run whose frames are already out of the index are kept; those of frames still in the
    index are found again, so the file always describes the splits of the index it was made from.
    """
    root = Path(root)
    records = _index_records(root)
    pairs, excluded = splits.phash_exclusions(records, _hashes(root, records, workers))
    path = root / EXCLUSIONS
    doc = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {"schema_version": "1.0"}
    present = {r["record_id"] for r in records}
    old = [e for e in doc.get("excluded", []) if e["reason"] != REASON_PHASH or e["record_id"] not in present]
    kept_ids = {e["record_id"] for e in old if e["reason"] == REASON_PHASH}
    partners: dict[str, list[str]] = {}
    for a, b, _ in pairs:
        partners.setdefault(a, []).append(b)
    new = [{"record_id": a, "reason": REASON_PHASH, "partners": sorted(set(b))} for a, b in sorted(partners.items())]
    old_pairs = [p for p in doc.get("pairs", []) if p["train_or_validation"] in kept_ids]
    new_pairs = [{"train_or_validation": a, "test": b, "hamming": d} for a, b, d in pairs]
    doc["excluded"] = sorted(old + new, key=lambda e: e["record_id"])
    doc["pairs"] = sorted(old_pairs + new_pairs, key=lambda p: (p["train_or_validation"], p["test"]))
    doc["hamming_limit"] = splits.HAMMING_LEAK
    _write_atomic(path, _dump_json(doc))
    return {"pairs": len(pairs), "excluded": len(excluded)}


def verify(root: Path, requested: dict[str, int], *, phash: bool = True, workers: int = 1) -> dict[str, Any]:
    """The checks of the `verify` command; returns the report (`ok` is the exit decision)."""
    result = loader.read_index(root / "index.jsonl")
    kept = loader.filter_frames(list(result.records), root)
    by_arm: dict[str, int] = {}
    for record in kept.accepted:
        by_arm[record["arm"]] = by_arm.get(record["arm"], 0) + 1
    volume = {arm: splits.arm_volume_ok(n, min(by_arm.get(arm, 0), n)) for arm, n in requested.items()}
    leaks: list[tuple[str, str, str]] = []
    try:
        splits.check_leaks(list(kept.accepted))
    except splits.SplitError as exc:
        leaks.extend(exc.pairs)
    phash_pairs = 0
    if phash and kept.accepted:
        accepted = list(kept.accepted)
        phash_pairs = len(splits.phash_exclusions(accepted, _hashes(root, accepted, workers))[0])
    report = {
        "records": len(result.records),
        "index_rejected": len(result.rejected),
        "frames_rejected": len(kept.rejected),
        "accepted_by_arm": by_arm,
        "volume_ok": volume,
        "seed_or_layout_leaks": len(leaks),
        "phash_leak_pairs": phash_pairs,
    }
    report["ok"] = (
        not result.rejected
        and not kept.rejected
        and all(volume.values())
        and not leaks
        and phash_pairs == 0
        and sum(by_arm.values()) > 0
    )
    return report


def cmd_verify(args: argparse.Namespace) -> int:
    requested: dict[str, int] = {}
    if args.plan:
        requested.update({arm: int(n) for arm, n in json.loads(Path(args.plan).read_text("utf-8"))["counts"].items()})
    for item in args.requested:
        arm, _, count = item.partition("=")
        requested[arm] = int(count)
    report = verify(Path(args.root), requested, phash=not args.no_phash, workers=args.workers)
    print("[verify] " + json.dumps(report, sort_keys=True))
    return 0 if report["ok"] else 1


def cmd_resplit(args: argparse.Namespace) -> int:
    report = resplit(Path(args.root), Path(args.table_dir))
    print("[resplit] " + json.dumps(report, sort_keys=True))
    return 0


def cmd_dedup(args: argparse.Namespace) -> int:
    report = dedup(Path(args.root), workers=args.workers)
    print("[dedup] " + json.dumps(report, sort_keys=True))
    return 0


def _workers() -> int:
    return max(1, min(8, os.cpu_count() or 1))


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    p = sub.add_parser("splits")
    p.add_argument("--plan", required=True)
    p.add_argument("--out", required=True)
    p.set_defaults(fn=cmd_splits)
    p = sub.add_parser("verify")
    p.add_argument("--root", required=True)
    p.add_argument("--plan", help="the plan file of the table step: its `counts` are the requested images per arm")
    p.add_argument("--requested", nargs="*", default=[], help="arm=count, e.g. structured=10000")
    p.add_argument("--no-phash", action="store_true")
    p.add_argument("--workers", type=int, default=_workers())
    p.set_defaults(fn=cmd_verify)
    p = sub.add_parser("resplit")
    p.add_argument("--root", required=True)
    p.add_argument("--table-dir", required=True)
    p.set_defaults(fn=cmd_resplit)
    p = sub.add_parser("dedup")
    p.add_argument("--root", required=True)
    p.add_argument("--workers", type=int, default=_workers())
    p.set_defaults(fn=cmd_dedup)
    args = ap.parse_args(argv)
    return int(args.fn(args))


if __name__ == "__main__":
    sys.exit(main())
