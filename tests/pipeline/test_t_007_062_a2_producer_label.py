# ruff: noqa: E501, PT018
"""T-007-062 (polish 3): the producer line of the A2 charts names the analytical energy model, not the DES cycle-time bias of A1.

Requirements: FR-007-41 (the A1 and A2 tables keep their honesty stamp), FR-018-16, ADR-0040 (honest labels).

Oracle: the haulage honesty label string of `pitstudio_pipeline.haulage.honesty` and the A1 bias vocabulary ("DES", "cycle-time"), which must
not appear in a chart producer label of a run that is an analytical sum over road segments; the minephys revision pinned in pyproject.toml.
"""

from __future__ import annotations

import re
from pathlib import Path


from pitstudio_pipeline.haulage import a2_run
from pitstudio_pipeline.haulage.honesty import LABEL as HAULAGE_LABEL

ROOT = Path(__file__).resolve().parents[2]
PINNED = re.search(
    r'minephys = \{ git = "[^"]+", rev = "([0-9a-f]{40})" \}', (ROOT / "pyproject.toml").read_text(encoding="utf-8")
).group(1)[:7]
RUNS = ROOT / "web" / "public" / "assets"


def test_the_a2_producer_label_keeps_the_haulage_label_and_names_no_des_bias() -> None:
    label = a2_run.producer_label()
    assert label.startswith(HAULAGE_LABEL)
    assert "DES" not in label and "cycle-time" not in label
    assert "analytical" in label and "not a simulation" in label
