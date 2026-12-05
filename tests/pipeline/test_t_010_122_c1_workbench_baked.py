"""T-010-122: the baked probability of failure of the C1 workbench section and the chart the page reads it from.

Requirements: FR-010-03, FR-010-04, FR-020-55.
Spec: specs/010-slope/spec.md section 3.1 (FR-010-04: the baked K = 1,024 PoF next to the live one, with its
interval, where
one exists for the same section). Runs in the `pipeline/` environment.

Expected API (module `pitstudio_pipeline.slope.c1_workbench_baked`):
- `baked_row(wall, *, n, k, slices) -> dict`: the candidate-set PoF of the Mohr-Coulomb workbench inputs on the
section of a
  published wall (`wall["section"]` is its slope-section document), with N samples, K candidates and `slices`
  slices, the
  seed of the published run, and the Wilson 95 % interval in percent.
- `baked_chart(rows) -> dict`: the table chart `c1-workbench-baked-pof`, one row per section, valid against the
  chart-series contract, whose column ids are the ones the page reads.

Oracles (independent of the code under test): the failing count equals the one of `pitstudio.slope.pof` called with
the same
document and settings; the Wilson interval of k failures in N samples written out by hand for one case (k = 0: lower
0, upper
z^2 / (N + z^2)); every interval contains the point estimate.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from pitstudio.slope import pof
from pitstudio_pipeline.slope import c1_workbench_baked as baked

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "web/src/cases/c1/c1-section-parity.json"
SCHEMA = json.loads((ROOT / "specs/020-web-knowledge/contracts/chart-series.schema.json").read_text(encoding="utf-8"))
WEB_COLUMNS = (
    "section",
    "model",
    "cohesion-kpa",
    "friction-deg",
    "unit-weight",
    "ru",
    "slices",
    "samples",
    "candidates",
    "seed",
    "failures",
    "pof-percent",
    "wilson-lower-percent",
    "wilson-upper-percent",
)


def wall(section: str = "usgs-3dep-bingham-s2") -> dict:
    cases = json.loads(FIXTURE.read_text(encoding="utf-8"))["cases"]
    return {"section": next(c for c in cases if c["id"] == section)["document"]}


@pytest.fixture(scope="module")
def row() -> dict:
    return baked.baked_row(wall(), n=60, k=4, slices=20)


@pytest.mark.req("FR-010-03")
def test_the_baked_row_equals_the_reference_pof_on_the_same_document_and_settings(row: dict) -> None:
    from pitstudio_pipeline.slope import c1_workbench_parity as parity

    doc = parity._document(wall(), "mohr-coulomb")
    doc["section_id"] = "usgs-3dep-bingham-s2"
    doc["analysis"]["mode"] = "baked"
    doc["analysis"]["slices"] = 20
    ref = pof.probability_of_failure(doc, n=60, candidates=4, seed=20261007)
    assert row["failures"] == ref["failures"]
    assert row["samples"] == 60
    assert row["candidates"] == 4
    assert row["slices"] == 20
    assert row["seed"] == 20261007
    assert row["section"] == "usgs-3dep-bingham-s2"
    assert row["model"] == "mohr-coulomb"
    assert row["cohesion_kpa"] == 150.0
    assert row["friction_deg"] == 38.0
    assert row["unit_weight"] == 26.0
    assert row["pof_percent"] == pytest.approx(100.0 * ref["pof"])


@pytest.mark.req("FR-010-04")
def test_the_interval_contains_the_estimate_and_follows_wilson(row: dict) -> None:
    assert row["wilson_lower_percent"] <= row["pof_percent"] <= row["wilson_upper_percent"]
    none = baked.baked_row(wall("usgs-3dep-bingham-s1"), n=40, k=2, slices=20)
    if none["failures"] == 0:  # by hand: k = 0 gives [0, z^2 / (N + z^2)]
        assert none["wilson_lower_percent"] == 0.0
        assert none["wilson_upper_percent"] == pytest.approx(100.0 * 1.96**2 / (40 + 1.96**2))


@pytest.mark.req("FR-020-55")
def test_the_chart_is_valid_and_its_columns_are_the_ones_the_page_reads(row: dict) -> None:
    chart = baked.baked_chart([row])
    problems = [e.message[:140] for e in Draft202012Validator(SCHEMA).iter_errors(chart)]
    assert not problems, problems[:2]
    assert chart["id"] == "c1-workbench-baked-pof" == baked.CHART_ID
    assert tuple(c["id"] for c in chart["table"]["columns"]) == WEB_COLUMNS
    assert len(chart["table"]["rows"]) == 1
    assert len(chart["table"]["rows"][0]) == len(WEB_COLUMNS)
    assert "UNVERIFIED" in chart["producer"]["label"]
    assert "not design software" in chart["producer"]["label"]


@pytest.mark.req("FR-010-04")
def test_a_section_that_was_not_run_has_no_row(tmp_path: Path) -> None:
    out = tmp_path / "baked.json"
    out.write_text(json.dumps({"rows": []}), encoding="utf-8")
    dem = tmp_path / "dem.json"
    dem.write_text(json.dumps({"source_sha256": "0" * 64, "window_sha256": "1" * 64}), encoding="utf-8")
    schema = ROOT / "specs/020-web-knowledge/contracts/chart-series.schema.json"
    with pytest.raises((IndexError, ValueError)):  # no row: nothing is assembled, never a chart with an invented number
        baked.assemble(out, dem, tmp_path / "run", tmp_path / "specs", schema)
