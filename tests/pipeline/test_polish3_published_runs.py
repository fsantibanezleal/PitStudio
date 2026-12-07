"""Polish 3: the published A2 and E1 runs carry the corrected labels (the chart files under web/public/assets).

Requirements: FR-018-16, FR-017-16, ADR-0040.
Oracle: the minephys revision pinned in pyproject.toml; the A1 bias vocabulary must be absent from A2 producers.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PINNED = re.search(
    r'minephys = \{ git = "[^"]+", rev = "([0-9a-f]{40})" \}', (ROOT / "pyproject.toml").read_text(encoding="utf-8")
).group(1)[:7]
RUNS = ROOT / "web" / "public" / "assets"


def _latest(slug: str) -> Path:
    found = sorted(p for p in RUNS.iterdir() if p.is_dir() and p.name != "runs" and p.name.endswith(f"-{slug}"))
    assert found, slug
    return found[-1]


def _producers(run: Path) -> list[tuple[str, dict]]:
    out = []
    for f in sorted(run.rglob("*.json")):
        doc = json.loads(f.read_text(encoding="utf-8"))
        if (
            isinstance(doc, dict)
            and "schema_version" in doc
            and "producer" in doc
            and doc.get("kind") == "chart-series"
        ):
            out.append((f.name, doc["producer"]))
    assert out, run
    return out


def test_published_a2_charts_have_no_des_sentence() -> None:
    for name, prod in _producers(_latest("a2-route-energy")):
        assert "DES" not in prod["label"], name
        assert prod["version"].endswith(f"+g{PINNED}"), name


def test_published_e1_charts_name_the_pinned_revision() -> None:
    for name, prod in _producers(_latest("e1-shells")):
        assert f"minephys-{PINNED}-" in prod["version"], name
