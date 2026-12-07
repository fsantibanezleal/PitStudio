"""T-012-024 - FR-012-39, FR-012-40: Isaac Sim not passing, or the archive unavailable, give honest "not run" sections.

Oracles (independent of the code under test): hand-written capability fixtures in the shape of
`contracts/capabilities.schema.json` (probe id `isaacsim`, status pass / fail / skip), the section statuses and labels
that the DC-012-03 schema itself requires (its `allOf` conditionals), and the validator of that schema.

Expected public API (module `pitstudio_pipeline.fragmentation.synthetic`):

    isaac_status(capabilities) -> "passing" | "not-passing"     passing iff probe `isaacsim` exists with status pass;
                                                                ValueError (message contains "capabilities") otherwise
    evaluation_statuses(*, isaac_sim, archive_status) -> dict
        the report keys the two availability rules force: `isaac_sim`, `archive_status`, and for every section that must
        read "not run" {"status": "not_run", "reason": ...}, plus `label` (FR-012-39) and `d1_statement` (FR-012-40)
        when they apply. Sections that stay free are absent (the evaluation fills them).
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

SCHEMA = json.loads((ROOT / "contracts" / "fragmentation-eval.schema.json").read_text(encoding="utf-8"))
LABEL = SCHEMA["properties"]["label"]["const"]
STATEMENT = SCHEMA["properties"]["d1_statement"]["const"]
ATTRIBUTION = SCHEMA["properties"]["attribution"]["const"]
FOLD = [0.8, 0.8, 0.8, 0.8, 0.8]


def _caps(status: str | None) -> dict:
    probes = {} if status is None else {"isaacsim": {"status": status, "versions": {}}}
    return {"generated": "2026-12-01", "gpu": "gpu", "driver": "582.78", "probes": probes}


def _document(extra: dict) -> dict:
    """A complete report: the forced sections from `extra`, every other section a valid succeeded or not_run block."""
    reason = {"status": "not_run", "reason": "fixture"}
    doc = {
        "run_id": "20261201T000000Z-d1-fragmentation",
        "attribution": ATTRIBUTION,
        "trtr": {"status": "succeeded", "fold_iou": FOLD},
        "tstr": reason,
        "watershed": {"status": "not_run", "reason": "fixture"},
        "synthetic_x50": reason,
        "real_comparison": reason,
        "synthetic_comparison": reason,
        "c2st": reason,
        "duplicates": reason,
    }
    doc.update(extra)
    return doc


# ---------------------------------------------------------------- the capability report


@pytest.mark.req("FR-012-39")
@pytest.mark.parametrize(("caps", "expected"), [(_caps("pass"), "passing"), (_caps("fail"), "not-passing"),
                                                (_caps("skip"), "not-passing"), (_caps(None), "not-passing")])
def test_isaac_status_reads_the_isaacsim_probe(caps: dict, expected: str) -> None:
    assert synthetic.isaac_status(caps) == expected


@pytest.mark.req("FR-012-39")
@pytest.mark.parametrize("bad", [None, [], "x", {"gpu": "g"}, {"probes": []}])
def test_a_non_capability_report_is_rejected(bad: object) -> None:
    with pytest.raises(ValueError, match="capabilities"):
        synthetic.isaac_status(bad)


# ---------------------------------------------------------------- FR-012-39 Isaac Sim not passing


@pytest.mark.req("FR-012-39")
def test_isaac_not_passing_marks_the_synthetic_sections_not_run_and_labels_the_report() -> None:
    forced = synthetic.evaluation_statuses(isaac_sim="not-passing", archive_status="verified")
    assert forced["isaac_sim"] == "not-passing" and forced["archive_status"] == "verified"
    for name in ("tstr", "synthetic_x50", "real_comparison", "synthetic_comparison", "c2st"):
        assert forced[name]["status"] == "not_run" and forced[name]["reason"]
    assert forced["real_comparison"]["reason"].startswith("involves the TSTR model")
    assert forced["label"] == LABEL and "d1_statement" not in forced
    assert "trtr" not in forced and "watershed" not in forced  # TRTR and watershed results are still published
    jsonschema.Draft202012Validator(SCHEMA).validate(_document(forced))


@pytest.mark.req("FR-012-39")
def test_isaac_passing_forces_nothing_and_has_no_label() -> None:
    forced = synthetic.evaluation_statuses(isaac_sim="passing", archive_status="verified")
    assert forced == {"isaac_sim": "passing", "archive_status": "verified"}


# ---------------------------------------------------------------- FR-012-40 archive unavailable


@pytest.mark.req("FR-012-40")
@pytest.mark.parametrize("archive_status", ["unavailable", "sha256-mismatch"])
def test_an_unavailable_archive_marks_the_real_sections_not_run_and_states_the_d1_claim(archive_status: str) -> None:
    forced = synthetic.evaluation_statuses(isaac_sim="passing", archive_status=archive_status)
    for name in ("trtr", "tstr", "real_comparison", "c2st"):
        assert forced[name]["status"] == "not_run" and forced[name]["reason"]
    assert forced["d1_statement"] == STATEMENT and "label" not in forced
    doc = _document(forced)
    doc["watershed"] = {"status": "not_run", "reason": "fixture"}
    jsonschema.Draft202012Validator(SCHEMA).validate(doc)


@pytest.mark.req("FR-012-40")
def test_both_rules_together_keep_the_label_and_the_statement() -> None:
    forced = synthetic.evaluation_statuses(isaac_sim="not-passing", archive_status="sha256-mismatch")
    assert forced["label"] == LABEL and forced["d1_statement"] == STATEMENT
    for name in ("trtr", "tstr", "synthetic_x50", "real_comparison", "synthetic_comparison", "c2st"):
        assert forced[name]["status"] == "not_run"
    jsonschema.Draft202012Validator(SCHEMA).validate(_document(forced))


@pytest.mark.req("FR-012-40")
def test_unknown_statuses_are_rejected() -> None:
    with pytest.raises(ValueError, match="isaac_sim"):
        synthetic.evaluation_statuses(isaac_sim="maybe", archive_status="verified")
    with pytest.raises(ValueError, match="archive_status"):
        synthetic.evaluation_statuses(isaac_sim="passing", archive_status="gone")
