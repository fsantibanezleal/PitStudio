"""T-012-093 - FR-012-48: a render or a fragment table whose SHA-256 differs from the index gives `input-stale`.

Oracles (independent of the code under test): a small render index written in this file (one record, four tiles) over
files whose SHA-256 is computed here with `hashlib`; one altered byte; hand-checked error text naming the record.

Expected public API (module `pitstudio_pipeline.fragmentation.synthetic`):

    verify_index(records, root) -> None
        recomputes the SHA-256 of every file a DC-012-04 record names (render, instance mask, depth, each tile's three
        files, the fragment table) below `root`; raises SyntheticError(code="input-stale") naming the record (pile
        seed, view) and the path of the first file that differs or is missing.
    build_tile_set(records, root, out_dir, *, fixture=False) -> dict
        verifies first (no tile is built from a stale record: `out_dir` is not created) then writes
        `out_dir/tiles.json` (the tile-set manifest) and returns it.
"""

from __future__ import annotations

import copy
import hashlib
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "pipeline" / "src"))

from pitstudio_pipeline.fragmentation import synthetic  # noqa: E402


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _record(root: Path, pile: int = 1042, view: int = 0) -> dict:
    base = f"renders/{pile}/v{view:02d}"

    def put(rel: str, data: bytes) -> dict:
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return {"path": rel, "sha256": _sha(data)}

    rec = {
        "synthetic": True,
        "stage": "st55_sdg",
        "pile_seed": pile,
        "view": view,
        "image": {"width_px": 1024, "height_px": 1024, "colour_space": "sRGB"},
        "render": put(f"{base}/rgb.png", b"rgb"),
        "instance_mask": {**put(f"{base}/instance.png", b"mask"), "dtype": "uint16"},
        "depth": {**put(f"{base}/depth.npy", b"depth"), "dtype": "float32", "unit": "m"},
        "intrinsics": {"focal_length_px": 1400.0, "cx_px": 511.5, "cy_px": 511.5},
        "tiles": [
            {
                "tile": k,
                "x0_px": 512 * (k % 2),
                "y0_px": 512 * (k // 2),
                "size_px": 512,
                "render": put(f"{base}/t{k}/rgb.png", f"rgb{k}".encode()),
                "instance_mask": put(f"{base}/t{k}/instance.png", f"mask{k}".encode()),
                "depth": put(f"{base}/t{k}/depth.npy", f"depth{k}".encode()),
            }
            for k in range(4)
        ],
        "instance_to_fragment": {"1": 17},
        "fragment_table": put(f"piles/{pile}/fragments.parquet", b"table"),
        "licence": {"spdx": "CC-BY-4.0", "licence_class": "own"},
    }
    return rec


@pytest.mark.req("FR-012-48")
def test_an_intact_index_verifies(tmp_path: Path) -> None:
    synthetic.verify_index([_record(tmp_path)], tmp_path)


@pytest.mark.req("FR-012-48")
@pytest.mark.parametrize(
    "rel", ["renders/1042/v00/rgb.png", "renders/1042/v00/t2/instance.png", "renders/1042/v00/depth.npy", "piles/1042/fragments.parquet"]
)
def test_one_altered_file_is_input_stale_and_names_the_record(tmp_path: Path, rel: str) -> None:
    rec = _record(tmp_path)
    (tmp_path / rel).write_bytes(b"altered")
    with pytest.raises(synthetic.SyntheticError, match="input-stale") as err:
        synthetic.verify_index([rec], tmp_path)
    assert err.value.code == "input-stale"
    assert "1042" in str(err.value) and rel in str(err.value)


@pytest.mark.req("FR-012-48")
def test_a_missing_file_is_input_stale(tmp_path: Path) -> None:
    rec = _record(tmp_path)
    (tmp_path / "renders/1042/v00/t0/rgb.png").unlink()
    with pytest.raises(synthetic.SyntheticError, match="input-stale"):
        synthetic.verify_index([rec], tmp_path)


@pytest.mark.req("FR-012-48")
def test_a_recorded_digest_that_differs_is_input_stale(tmp_path: Path) -> None:
    rec = copy.deepcopy(_record(tmp_path))
    rec["fragment_table"]["sha256"] = "0" * 64
    with pytest.raises(synthetic.SyntheticError, match="input-stale") as err:
        synthetic.verify_index([rec], tmp_path)
    assert "fragments.parquet" in str(err.value)


@pytest.mark.req("FR-012-48")
def test_no_tile_is_built_from_a_stale_record(tmp_path: Path) -> None:
    good, bad = _record(tmp_path, pile=1), _record(tmp_path, pile=2)
    (tmp_path / "renders/2/v00/t1/rgb.png").write_bytes(b"altered")
    out = tmp_path / "tiles"
    with pytest.raises(synthetic.SyntheticError, match="input-stale") as err:
        synthetic.build_tile_set([good, bad], tmp_path, out)
    assert "2" in str(err.value)
    assert not out.exists()  # the check runs before any tile is built, for every record


@pytest.mark.req("FR-012-48")
def test_an_intact_index_builds_the_tile_set(tmp_path: Path) -> None:
    records = [_record(tmp_path, pile=p) for p in (10, 11, 12)]
    out = tmp_path / "tiles"
    manifest = synthetic.build_tile_set(records, tmp_path, out)
    assert json.loads((out / "tiles.json").read_text(encoding="utf-8")) == manifest
    assert manifest["n_tiles"] == 12 and "fixture" not in manifest
    assert sorted(p for v in manifest["splits"].values() for p in v) == [10, 11, 12]
    marked = synthetic.build_tile_set(records, tmp_path, tmp_path / "tiles2", fixture=True)
    assert marked["fixture"] is True
