# ruff: noqa: E501
"""T-015-107: the summary step of the question stage reads saved answers (rows with a status), and can be redone from the saved outputs without the model.

Requirements: FR-015-62.

Spec: specs/015-vlm/spec.md FR-015-62 ("The error rate and the stage-failure test shall accept the answers as the stage reads them back from its append-only
cache (mappings with a `status`) as well as result objects; and the summary of a finished question stage (summary.json, constant-rows.json) shall be written by one
function from the saved query set and the saved answers, so that it can be rebuilt on the CPU when only that step failed").
Cause: the real job a2-vlm-1-vqa-qwen answered all 2,972 queries and then failed with `AttributeError: 'dict' object has no attribute 'status'` in the error rate.

Oracle: hand counts. 100 answers with 2 errors: rate 0.02 and the stage passes (2 * 50 = 100, not above 100); 3 errors: 0.03 and it fails. A query set of type 1 with
10 "yes" and 10 "no" and type 3 with 4 queries of truth "1": the constant arm ("no", "1") scores a balanced accuracy of 0.5 on type 1 and 1.0 on type 3 (one label).

Expected API (`pitstudio_pipeline.reason`): `server.error_rate(rows)` and `server.stage_failed(rows)` accept mappings with `status`; `jobs.finish_vqa(out, *, provenance,
cosmos, detections_present) -> int` reads `out/queries.json` and `out/qwen.answers.jsonl`, writes `out/constant-rows.json` and `out/summary.json` (`n_queries`,
`shortfall_by_type` against 1,080 per type, `cosmos`, `provenance`, `qwen_error_rate`, `stage_failed`, `detector-rule`) and returns 6 when the stage failed, else 0.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from pitstudio_pipeline.reason import jobs, server


@pytest.mark.req("FR-015-62")
@pytest.mark.parametrize(
    "make", [lambda s: {"status": s}, lambda s: SimpleNamespace(status=s)], ids=["mapping", "object"]
)
def test_the_error_rate_and_the_failure_test_accept_mappings_and_objects(make) -> None:
    ok98 = [make("ok")] * 98
    assert server.error_rate([*ok98, make("error"), make("error")]) == pytest.approx(0.02)
    assert server.stage_failed([*ok98, make("error"), make("error")]) is False
    assert server.error_rate([*ok98[:97], *[make("error")] * 3]) == pytest.approx(0.03)
    assert server.stage_failed([*ok98[:97], *[make("error")] * 3]) is True


def _stage(tmp_path: Path, errors: int) -> Path:
    out = tmp_path / "st59a_vqa"
    out.mkdir()
    qs = [
        {"query_id": f"f{i}-t1", "frame_id": f"f{i}", "type": 1, "condition": "day", "truth": "yes" if i < 10 else "no"}
        for i in range(20)
    ]
    qs += [{"query_id": f"g{i}-t3", "frame_id": f"g{i}", "type": 3, "condition": "day", "truth": "1"} for i in range(4)]
    (out / "queries.json").write_text(
        json.dumps({"schema_version": "1.0", "seed": 1, "source_run_id": "x", "queries": qs}), encoding="utf-8"
    )
    rows = [
        {
            "key": str(i),
            "status": "error" if i < errors else "ok",
            "text": "no",
            "top_logprobs": None,
            "attempts": 1,
            "error": None,
        }
        for i in range(100)
    ]
    (out / "qwen.answers.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return out


@pytest.mark.req("FR-015-62")
def test_the_summary_is_written_from_the_saved_outputs(tmp_path: Path) -> None:
    out = _stage(tmp_path, errors=0)
    prov = {"model": "m"}
    cosmos = {"status": "not_run", "reason": "r"}
    assert jobs.finish_vqa(out, provenance=prov, cosmos=cosmos, detections_present=False) == 0
    s = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    assert s["n_queries"] == 24
    assert s["shortfall_by_type"] == {"1": 1060, "2": 1080, "3": 1076, "4": 1080, "5": 1080, "6": 1080}
    assert s["qwen_error_rate"] == 0
    assert s["stage_failed"] is False
    assert s["provenance"] == prov
    assert s["cosmos"] == cosmos
    assert s["detector-rule"].startswith("not_run")
    rows = json.loads((out / "constant-rows.json").read_text(encoding="utf-8"))
    by_type = {r["type"]: r for r in rows}
    assert by_type[1]["balanced_accuracy"]["value"] == pytest.approx(0.5)
    assert by_type[3]["n"] == 4


@pytest.mark.req("FR-015-62")
def test_a_stage_with_too_many_errors_returns_six(tmp_path: Path) -> None:
    out = _stage(tmp_path, errors=3)
    assert (
        jobs.finish_vqa(out, provenance={}, cosmos={"status": "not_run", "reason": "r"}, detections_present=True) == 6
    )
    s = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    assert s["stage_failed"] is True
    assert not s["detector-rule"].startswith("not_run")
