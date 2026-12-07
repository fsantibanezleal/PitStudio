"""D1 render quality: a blown-out render is detected, listed and reset (found on 2026-12-07 in the first Isaac Sim render:
the 102 piles of the first full-render block, seeds 200008 to 200109, have 48 to 77 percent of their pixels at 250 or above,
every other pile none).

Oracles: hand-built images (all white, half white, dark) and a hand-built dataset folder.
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "pipeline" / "src"))

from pitstudio_pipeline.fragmentation import d1_dataset, pileio  # noqa: E402


def test_saturated_fraction_by_hand() -> None:
    white = np.full((10, 10, 3), 255, np.uint8)
    half = white.copy()
    half[:, :5] = 40
    assert d1_dataset.saturated_fraction(white) == 1.0 and d1_dataset.saturated_fraction(half) == 0.5
    assert d1_dataset.saturated_fraction(np.full((4, 4, 3), 249, np.uint8)) == 0.0  # 249 is not blown out


def _pile(root: Path, seed: int, level: int) -> None:
    for view in range(4):
        rgb = np.full((8, 8, 3), level, np.uint8)
        pileio.write_full(root, seed, view, rgb, np.zeros((8, 8), np.uint32), np.full((8, 8), np.inf, np.float32))


def test_saturated_piles_are_listed_and_reset(tmp_path: Path) -> None:
    _pile(tmp_path, 1, 120)
    _pile(tmp_path, 2, 255)
    _pile(tmp_path, 3, 120)
    (tmp_path / "piles" / "2").mkdir(parents=True, exist_ok=True)
    (tmp_path / "piles" / "2" / "records.json").write_text("[]", encoding="utf-8")
    assert d1_dataset.saturated_piles(tmp_path, [1, 2, 3]) == [2]
    d1_dataset.reset_piles(tmp_path, [2])
    assert not (tmp_path / "renders" / "2").exists() and not (tmp_path / "piles" / "2" / "records.json").exists()
    assert (tmp_path / "renders" / "1").exists()  # the others are untouched
    assert d1_dataset.saturated_piles(tmp_path, [1, 3]) == []


def test_the_isaac_side_rule_is_the_same(tmp_path: Path) -> None:
    sys.path.insert(0, str(ROOT / "studio" / "isaac" / "src"))
    import importlib.util

    spec = importlib.util.spec_from_file_location("muck_run_job", ROOT / "studio" / "isaac" / "src" / "pitstudio_isaac" / "muck" / "run_job.py")
    source = (ROOT / "studio" / "isaac" / "src" / "pitstudio_isaac" / "muck" / "run_job.py").read_text(encoding="utf-8")
    ns: dict = {"np": np}
    exec(source[source.index("SATURATED_PIXEL"): source.index("def parse_seeds")], ns)  # the two constants and the function
    img = np.random.default_rng(0).integers(0, 256, (16, 16, 3), dtype=np.uint8)
    assert ns["saturated_fraction"](img) == pytest.approx(d1_dataset.saturated_fraction(img)) and ns["SATURATED_FRACTION"] == d1_dataset.SATURATED_FRACTION
    assert spec is not None
