# ruff: noqa: E501
"""T-017-101 (polish 3): the E1 runs name the minephys revision pinned in pyproject.toml, not a hard-coded older one.

Requirements: FR-017-16, ADR-0040 (honest labels).

Oracle: the minephys `rev` of pyproject.toml (first 7 characters of the 40-character hash, read by regular expression), which the producer
version and the run record must carry.
"""

from __future__ import annotations

import re
from pathlib import Path


from pitstudio_pipeline.planning import e1_run

ROOT = Path(__file__).resolve().parents[2]
PINNED = re.search(
    r'minephys = \{ git = "[^"]+", rev = "([0-9a-f]{40})" \}', (ROOT / "pyproject.toml").read_text(encoding="utf-8")
).group(1)[:7]
RUNS = ROOT / "web" / "public" / "assets"


def test_e1_pin_is_the_revision_of_pyproject() -> None:
    assert e1_run.minephys_pin() == PINNED


def test_e1_chart_producer_version_carries_the_pinned_revision() -> None:
    inst = type("Inst", (), {"version": "9.9.9"})()
    assert e1_run._producer(inst, "m")["version"] == f"minephys-{PINNED}-oreblocks-9.9.9"
