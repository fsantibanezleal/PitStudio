"""T-012-092 - FR-012-47: a contract fixture propagates through the fragmentation stages as `fixture: true`.

Oracles (independent of the code under test): hand-written fixture and real index folders; the DC-012-03 schema of the
report (amended by this task with the optional constant `fixture: true`, ADR-0039 protocol); the statement of FR-012-47.

Expected public API (module `pitstudio_pipeline.fragmentation.synthetic`):

    is_contract_fixture(path) -> bool
        True iff the path has the segments `contracts` then `examples`, or a segment named `fixtures` (a contract
        example or a test fixture folder); False for a real data path.
    FIXTURE_STATEMENT = "fixture, no measured result"
    mark_fixture(document, fixture) -> dict
        a copy of `document` with `"fixture": True` when `fixture`, unchanged (no key) otherwise.
    fixture_stage(*paths) -> bool                  True iff any input path is a contract fixture
    tile_set_manifest(records, split, *, fixture) -> dict
        {"kind": "d1-synthetic-tile-set", "tiles": [...one entry per tile...], "n_tiles", "splits", ["fixture": true]}
    checkpoint_metadata(config, *, fixture) -> dict       the arm configuration with the fixture mark
    d1_baked_statement(*, fixture) -> str | None          FIXTURE_STATEMENT for a fixture, None for a real run
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import jsonschema
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "pipeline" / "src"))

from pitstudio_pipeline.fragmentation import synthetic  # noqa: E402

EXAMPLES = ROOT / "specs" / "012-fragmentation" / "contracts" / "examples"
SCHEMA = json.loads((ROOT / "contracts" / "fragmentation-eval.schema.json").read_text(encoding="utf-8"))
RECORD = json.loads((EXAMPLES / "muck-pile-render.valid.json").read_text(encoding="utf-8"))


@pytest.mark.req("FR-012-47")
@pytest.mark.parametrize(
    ("path", "expected"),
    [
        (EXAMPLES / "muck-pile-render.valid.json", True),
        (Path("specs/012-fragmentation/contracts/examples/fragment-table.valid.json"), True),
        (Path("tests/fixtures/d1/index.json"), True),
        (Path("data/synthetic/d1/renders/index.jsonl"), False),
        (Path("processed/d1/piles/1042/fragments.parquet"), False),
        (Path("my_contracts/examples_real/x.json"), False),
    ],
)
def test_contract_fixture_paths(path: Path, expected: bool) -> None:
    assert synthetic.is_contract_fixture(path) is expected


@pytest.mark.req("FR-012-47")
def test_any_fixture_input_makes_the_stage_a_fixture() -> None:
    real = Path("data/synthetic/d1/renders/index.jsonl")
    assert synthetic.fixture_stage(real, EXAMPLES / "fragment-table.valid.json") is True
    assert synthetic.fixture_stage(real, Path("data/folds.json")) is False


@pytest.mark.req("FR-012-47")
def test_mark_fixture_copies_and_marks() -> None:
    doc = {"a": 1}
    marked = synthetic.mark_fixture(doc, True)
    assert marked == {"a": 1, "fixture": True} and doc == {"a": 1}
    assert synthetic.mark_fixture(doc, False) == {"a": 1}


@pytest.mark.req("FR-012-47")
def test_tile_set_checkpoint_and_report_carry_the_mark_for_a_fixture_index() -> None:
    split = {"train": [1042], "validation": [], "held_out": []}
    manifest = synthetic.tile_set_manifest([RECORD], split, fixture=True)
    assert manifest["fixture"] is True and manifest["kind"] == "d1-synthetic-tile-set"
    assert manifest["n_tiles"] == len(manifest["tiles"]) == 4
    assert {t["tile"] for t in manifest["tiles"]} == {0, 1, 2, 3} and {t["split"] for t in manifest["tiles"]} == {"train"}
    assert synthetic.checkpoint_metadata({"arm": "tstr", "steps": 10}, fixture=True)["fixture"] is True
    assert synthetic.d1_baked_statement(fixture=True) == synthetic.FIXTURE_STATEMENT == "fixture, no measured result"
    report = synthetic.mark_fixture(json.loads((EXAMPLES / "fragmentation-eval.valid.json").read_text(encoding="utf-8")), True)
    jsonschema.Draft202012Validator(SCHEMA).validate(report)  # the amended contract accepts the mark


@pytest.mark.req("FR-012-47")
def test_a_real_index_gets_no_mark_and_no_statement() -> None:
    manifest = synthetic.tile_set_manifest([RECORD], {"train": [1042], "validation": [], "held_out": []}, fixture=False)
    assert "fixture" not in manifest
    assert "fixture" not in synthetic.checkpoint_metadata({"arm": "tstr"}, fixture=False)
    assert synthetic.d1_baked_statement(fixture=False) is None
    assert SCHEMA["properties"]["fixture"] == {"const": True, "description": SCHEMA["properties"]["fixture"]["description"]}


@pytest.mark.req("FR-012-47")
def test_the_mark_is_only_ever_true() -> None:
    bad = json.loads((EXAMPLES / "fragmentation-eval.valid.json").read_text(encoding="utf-8"))
    bad["fixture"] = False
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.Draft202012Validator(SCHEMA).validate(bad)
