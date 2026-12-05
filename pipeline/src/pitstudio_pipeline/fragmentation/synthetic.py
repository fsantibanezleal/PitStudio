"""Synthetic dataset builder of D1 (spec 012): splits by pile seed, exact truth, guards, availability and fixtures.

FR-012-14 (80 / 10 / 10 split by pile seed), FR-012-15 (exact truth of a pile), FR-012-16 (label-truth consistency),
FR-012-17 (no real hash in the synthetic arm), FR-012-39 and FR-012-40 (honest "not run" sections), FR-012-47 (fixture
propagation) and FR-012-48 (stale renders stop the build, `input-stale`).
"""

from __future__ import annotations

import hashlib
import json
import math
import random
from collections.abc import Collection, Iterable, Mapping, Sequence
from functools import cache
from pathlib import Path, PurePosixPath
from typing import Any

import numpy as np

from pitstudio_pipeline._contracts import schema_path
from pitstudio_pipeline.fragmentation.pile import volume_quantile

SPLIT_SEED = 20261004
TILES_PER_VIEW = 4
TILE_SIZE_PX = 512
MIN_TRAIN_TILES, MIN_HELD_OUT_PILES = 5000, 50  # FR-012-14
FIXTURE_STATEMENT = "fixture, no measured result"  # FR-012-47
ISAAC_REASON = "Isaac Sim not passing in the capability report (no synthetic renders)"
ARCHIVE_REASONS = {
    "unavailable": "the Mendeley archive is unavailable",
    "sha256-mismatch": "the Mendeley archive failed its SHA-256 check",
}


class SyntheticError(Exception):
    """`label-truth-mismatch`, `real-data-in-synthetic-arm` or `input-stale` (FR-002-69); `record` names the culprit."""

    def __init__(self, code: str, message: str, record: str | None = None) -> None:
        self.code = code
        self.record = record
        super().__init__(f"{code}: {message}")


def _round_half_up(x: float) -> int:
    return math.floor(x + 0.5)


# ---------------------------------------------------------------- FR-012-14 splits by pile seed


def split_piles(seeds: Iterable[int], *, seed: int = SPLIT_SEED) -> dict[str, list[int]]:
    """Seeded 80 / 10 / 10 % split of the pile seeds into train, validation and held-out (ascending, disjoint)."""
    listed = list(seeds)
    if any(isinstance(s, bool) or not isinstance(s, int | np.integer) for s in listed):
        raise ValueError("seeds must be integers")
    if len(set(listed)) != len(listed):
        raise ValueError("seeds must be distinct")
    if len(listed) < 3:
        raise ValueError("seeds: at least 3 piles are needed to fill train, validation and held-out")
    order = sorted(int(s) for s in listed)
    random.Random(int(seed)).shuffle(order)
    n = max(1, _round_half_up(0.1 * len(order)))
    held, validation, train = order[:n], order[n : 2 * n], order[2 * n :]
    return {"train": sorted(train), "validation": sorted(validation), "held_out": sorted(held)}


def dataset_size_ok(split: Mapping[str, Sequence[int]], *, views_per_pile: int, tiles_per_view: int = TILES_PER_VIEW) -> dict:
    """FR-012-14: at least 5,000 training tiles and 50 held-out piles."""
    train_tiles = len(split["train"]) * views_per_pile * tiles_per_view
    held = len(split["held_out"])
    return {"train_tiles": train_tiles, "held_out_piles": held, "ok": train_tiles >= MIN_TRAIN_TILES and held >= MIN_HELD_OUT_PILES}


# ---------------------------------------------------------------- FR-012-15, FR-012-16 truth and consistency


def visible_pixels(instance_ids: np.ndarray, fragment_ids: Sequence[int]) -> dict[int, int]:
    """Pixels per fragment id in a view's instance mask; `label-truth-mismatch` for an id without a row or a duplicate."""
    listed = [int(i) for i in fragment_ids]
    duplicates = sorted({i for i in listed if listed.count(i) > 1}) if len(set(listed)) != len(listed) else []
    if duplicates:
        raise SyntheticError("label-truth-mismatch", f"fragment id {duplicates[0]} is duplicated in the table", str(duplicates[0]))
    ids, counts = np.unique(np.asarray(instance_ids), return_counts=True)
    known = set(listed)
    for i in ids.tolist():
        if i != 0 and i not in known:
            raise SyntheticError("label-truth-mismatch", f"instance id {i} has no row in the fragment table", str(i))
    seen = {int(i): int(c) for i, c in zip(ids, counts, strict=True) if i != 0}
    return {i: seen.get(i, 0) for i in listed}


def pile_truth(sizes_m: Sequence[float], visible_px: Sequence[int]) -> dict[str, float]:
    """FR-012-15: exact x50 and x80 (Q-1 over volumes), the visible x50 over fragments with a pixel, the occlusion bias."""
    sizes = np.asarray(sizes_m, dtype=np.float64)
    px = np.asarray(visible_px)
    if px.shape != sizes.shape:
        raise ValueError(f"visible_px must have one entry per fragment, got {px.shape} for {sizes.shape}")
    if np.any(px < 0):
        raise ValueError("visible_px must not be negative")
    seen = px >= 1
    if not seen.any():
        raise ValueError("visible_px: no fragment is visible, the visible x50 is undefined")
    full = volume_quantile(sizes, 0.5)
    visible = volume_quantile(sizes[seen], 0.5)
    return {
        "x50_m": full,
        "x80_m": volume_quantile(sizes, 0.8),
        "visible_x50_m": visible,
        "occlusion_bias": visible / full - 1.0,
    }


# ---------------------------------------------------------------- FR-012-17 real-data guard


def load_real_hashes(meta_path: Path) -> frozenset[str]:
    """The Mendeley member hashes (image and label of every file) recorded at extraction."""
    files = json.loads(Path(meta_path).read_text(encoding="utf-8"))["files"]
    return frozenset(h for f in files.values() for h in (f["sha256_image"], f["sha256_label"]))


def guard_training_manifest(sha256s: Iterable[str], real_hashes: Collection[str]) -> None:
    """FR-012-17: `real-data-in-synthetic-arm` when a file of the TSTR manifest has a real archive member hash."""
    for digest in sha256s:
        if digest in real_hashes:
            raise SyntheticError("real-data-in-synthetic-arm", f"the manifest lists the real archive member {digest}", digest)


# ---------------------------------------------------------------- FR-012-39, FR-012-40 availability


@cache
def _eval_constants() -> dict[str, Any]:
    props = json.loads(schema_path("fragmentation-eval.schema.json").read_text(encoding="utf-8"))["properties"]
    return {"label": props["label"]["const"], "d1_statement": props["d1_statement"]["const"]}


def isaac_status(capabilities: Any) -> str:
    """"passing" iff the capability report has probe `isaacsim` with status `pass`."""
    if not isinstance(capabilities, Mapping) or not isinstance(capabilities.get("probes"), Mapping):
        raise ValueError("capabilities must be a capability report with a `probes` mapping")
    probe = capabilities["probes"].get("isaacsim")
    return "passing" if isinstance(probe, Mapping) and probe.get("status") == "pass" else "not-passing"


def evaluation_statuses(*, isaac_sim: str, archive_status: str) -> dict[str, Any]:
    """The report keys that FR-012-39 and FR-012-40 force; the other sections stay free."""
    if isaac_sim not in ("passing", "not-passing"):
        raise ValueError(f"isaac_sim must be passing or not-passing, got {isaac_sim!r}")
    if archive_status not in ("verified", *ARCHIVE_REASONS):
        raise ValueError(f"archive_status must be verified, unavailable or sha256-mismatch, got {archive_status!r}")
    out: dict[str, Any] = {"isaac_sim": isaac_sim, "archive_status": archive_status}
    forced: dict[str, list[str]] = {}
    if isaac_sim == "not-passing":
        for name in ("tstr", "synthetic_x50", "real_comparison", "synthetic_comparison", "c2st"):
            forced.setdefault(name, []).append(ISAAC_REASON)
        out["label"] = _eval_constants()["label"]
    if archive_status != "verified":
        for name in ("trtr", "tstr", "real_comparison", "c2st"):
            forced.setdefault(name, []).insert(0, ARCHIVE_REASONS[archive_status])
        out["d1_statement"] = _eval_constants()["d1_statement"]
    for name, reasons in forced.items():
        reason = "; ".join(reasons)
        if name == "real_comparison":
            reason = "involves the TSTR model; " + reason
        out[name] = {"status": "not_run", "reason": reason[:300]}
    return out


# ---------------------------------------------------------------- FR-012-47 fixtures


def is_contract_fixture(path: Path | str) -> bool:
    """A contract example (`contracts/examples`) or a test fixture folder (`fixtures`)."""
    parts = PurePosixPath(Path(path).as_posix()).parts
    return "fixtures" in parts or any(a == "contracts" and b == "examples" for a, b in zip(parts, parts[1:], strict=False))


def fixture_stage(*paths: Path | str) -> bool:
    return any(is_contract_fixture(p) for p in paths)


def mark_fixture(document: Mapping[str, Any], fixture: bool) -> dict[str, Any]:
    out = dict(document)
    if fixture:
        out["fixture"] = True
    return out


def d1_baked_statement(*, fixture: bool) -> str | None:
    return FIXTURE_STATEMENT if fixture else None


def checkpoint_metadata(config: Mapping[str, Any], *, fixture: bool) -> dict[str, Any]:
    return mark_fixture(config, fixture)


# ---------------------------------------------------------------- FR-012-48 stale renders, the tile set


def _record_files(record: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    files = [record["render"], record["instance_mask"], record["depth"], record["fragment_table"]]
    for tile in record["tiles"]:
        files += [tile["render"], tile["instance_mask"], tile["depth"]]
    return files


def verify_index(records: Sequence[Mapping[str, Any]], root: Path) -> None:
    """FR-012-48: every file of every record must still have the SHA-256 the index recorded, else `input-stale`."""
    for record in records:
        name = f"pile {record['pile_seed']} view {record['view']}"
        for entry in _record_files(record):
            path = Path(root) / entry["path"]
            try:
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
            except OSError:
                raise SyntheticError("input-stale", f"{name}: {entry['path']} is missing", name) from None
            if digest != entry["sha256"]:
                raise SyntheticError("input-stale", f"{name}: {entry['path']} differs from the recorded SHA-256", name)


def tile_set_manifest(records: Sequence[Mapping[str, Any]], split: Mapping[str, Sequence[int]], *, fixture: bool) -> dict[str, Any]:
    """The tile set: one entry per 512 x 512 tile of every view, with its split by pile seed."""
    split_of = {int(p): name for name, piles in split.items() for p in piles}
    tiles = []
    for record in records:
        for tile in record["tiles"]:
            tiles.append(
                {
                    "pile_seed": record["pile_seed"],
                    "view": record["view"],
                    "tile": tile["tile"],
                    "split": split_of[int(record["pile_seed"])],
                    "render": dict(tile["render"]),
                    "instance_mask": dict(tile["instance_mask"]),
                    "depth": dict(tile["depth"]),
                }
            )
    manifest = {
        "kind": "d1-synthetic-tile-set",
        "tiles": tiles,
        "n_tiles": len(tiles),
        "splits": {k: sorted(int(p) for p in v) for k, v in split.items()},
    }
    return mark_fixture(manifest, fixture)


def build_tile_set(records: Sequence[Mapping[str, Any]], root: Path, out_dir: Path, *, fixture: bool = False) -> dict[str, Any]:
    """Verify every record first (nothing is built from a stale one), then write `out_dir/tiles.json`."""
    verify_index(records, root)
    piles = sorted({int(r["pile_seed"]) for r in records})
    manifest = tile_set_manifest(records, split_piles(piles), fixture=fixture)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "tiles.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return manifest
