"""D11: the comparison of two settles by their visible surface (pure parts; the DEM itself is exercised by the job dry run).

Oracles (independent of the code under test): hand-built size sets (volume weights x^3), identical settles give a zero
difference, a settle that hides the largest fragments gives a smaller visible x50, the Kolmogorov distance of two curves.

Expected API of `pitstudio_pipeline.fragmentation.d1_dem`: visible_sizes(ids, size_m), passing_on_grid(sizes, grid),
ks_distance(a, b), compare_views(sizes_hf, sizes_dem, grid).
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "pipeline" / "src"))

from pitstudio_pipeline.fragmentation import d1_dem  # noqa: E402

SIZES = np.array([0.1, 0.2, 0.3, 0.4])


def test_visible_sizes_are_the_fragments_with_a_pixel() -> None:
    ids = np.zeros((4, 4), dtype=np.uint32)
    ids[0, 0], ids[1, 1], ids[2, 2] = 2, 4, 2
    assert d1_dem.visible_sizes(ids, SIZES).tolist() == [0.2, 0.4]


def test_passing_on_the_grid_is_volume_weighted_by_hand() -> None:
    grid = np.array([0.05, 0.1, 0.25, 0.4])
    # volumes proportional to 1, 8, 27, 64 (sum 100)
    assert d1_dem.passing_on_grid(SIZES, grid).tolist() == pytest.approx([0.0, 0.01, 0.09, 1.0])
    with pytest.raises(ValueError, match="sizes"):
        d1_dem.passing_on_grid(np.array([]), grid)


def test_ks_distance_and_identical_settles() -> None:
    grid = np.geomspace(0.1, 0.4, 16)
    out = d1_dem.compare_views([SIZES, SIZES[:3]], [SIZES, SIZES[:3]], grid)
    assert out == {"delta_x50_m": 0.0, "delta_x80_m": 0.0, "ks": 0.0}
    assert d1_dem.ks_distance(np.array([0.0, 0.5, 1.0]), np.array([0.1, 0.9, 1.0])) == pytest.approx(0.4)
    with pytest.raises(ValueError, match="grid"):
        d1_dem.ks_distance(np.zeros(3), np.zeros(4))


def test_a_settle_that_hides_the_large_fragments_has_a_smaller_visible_x50() -> None:
    grid = np.geomspace(0.1, 0.4, 16)
    out = d1_dem.compare_views([SIZES], [SIZES[:3]], grid)  # the DEM view lacks the 0.4 m fragment
    assert out["delta_x50_m"] < 0 and out["delta_x80_m"] < 0 and out["ks"] > 0.3
