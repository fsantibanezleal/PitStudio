# ruff: noqa: E501
"""T-015-106: the enriched truth reads a shared terrain grid once, not once per frame.

Requirements: FR-015-61.

Spec: specs/015-vlm/spec.md FR-015-61 ("The enriched truth shall read and verify a terrain grid file once per path and digest and reuse it for every frame that
references it, because the real dataset has one grid of 65 MB for 19,828 frames").

Oracle: a counter on the verified file reader; two frames that reference the same grid cost one read, a frame that references another file costs another.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from pitstudio.reason import queries
from pitstudio_pipeline.download.hashing import sha256_file
from pitstudio_pipeline.reason import enrich


def _grid(path: Path, level: float) -> dict[str, str]:
    path.parent.mkdir(parents=True, exist_ok=True)
    np.savez(path, **enrich.terrain_arrays(np.full((4, 4), level), x_min_m=0.0, y_max_m=6.0, cell_size_m=2.0))
    return {"path": path.relative_to(path.parents[1]).as_posix(), "sha256": sha256_file(path)}


@pytest.mark.req("FR-015-61")
def test_one_grid_is_read_once_for_many_frames(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ref_a = _grid(tmp_path / "terrain" / "a.npz", 1.0)
    ref_b = _grid(tmp_path / "terrain" / "b.npz", 2.0)
    calls: list[str] = []
    real = queries._read_verified

    def counting(root: Path, ref: dict) -> bytes:
        calls.append(ref["path"])
        return real(root, ref)

    monkeypatch.setattr(queries, "_read_verified", counting)
    truth = enrich.EnrichedTruth(tmp_path)
    first = truth._grid_terrain({"terrain": ref_a})
    second = truth._grid_terrain({"terrain": dict(ref_a)})
    other = truth._grid_terrain({"terrain": ref_b})
    assert first is second
    assert first(2.0, 2.0) == pytest.approx(1.0)
    assert other(2.0, 2.0) == pytest.approx(2.0)
    assert calls == [ref_a["path"], ref_b["path"]]


@pytest.mark.req("FR-015-61")
def test_the_cache_is_keyed_by_the_digest_and_a_wrong_digest_is_refused(tmp_path: Path) -> None:
    ref = _grid(tmp_path / "terrain" / "a.npz", 1.0)
    truth = enrich.EnrichedTruth(tmp_path)
    assert truth._grid_terrain({"terrain": ref})(2.0, 2.0) == pytest.approx(1.0)
    new = _grid(
        tmp_path / "terrain" / "a.npz", 5.0
    )  # another content under the same path has another digest and is read again
    assert new["sha256"] != ref["sha256"]
    assert truth._grid_terrain({"terrain": new})(2.0, 2.0) == pytest.approx(5.0)
    with pytest.raises(queries.TruthInputError):
        truth._grid_terrain({"terrain": {"path": ref["path"], "sha256": "0" * 64}})
