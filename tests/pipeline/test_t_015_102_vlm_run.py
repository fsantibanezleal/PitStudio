# ruff: noqa: E501, PERF401
"""T-015-102: the VLM run of case B2, built from the outputs of the stages `st59a_vqa` and `st59c_captions` only.

Requirements: FR-015-53 (and FR-015-40, FR-015-42, FR-015-07 which it serves).

Spec: specs/015-vlm/spec.md FR-015-53 ("The VLM run builder shall write, from the stage outputs and nothing else, the `vlm-metrics` document (every row recomputed
from the answer records against the ground truth they carry, every arm that did not run as a `not_run` row with its reason), the sampled `vlm-record` document,
the chart-series documents and a results summary; every document carries its producer, method, version and label; it shall refuse a fixture input, a record whose
`truth` differs from the query set or an error rate above 2 %").

Oracle: a hand-built stage output. Question type 1 holds 10 queries whose truth is "yes" and 10 whose truth is "no"; the model answered 8 of the "yes" and 6 of
the "no" right, so the balanced accuracy is (8/10 + 6/10) / 2 = 0.7 and the constant arm ("no" for type 1) scores (0 + 1) / 2 = 0.5. Type 3 holds 6 queries (truth
"1"), 3 answered "1", so its accuracy over the labels present is by `stats.balanced_accuracy`. Captions: 4 qwen captions with 7 class mentions of which 3 name a class that is not
visible, so CHAIR_i = 3/7. The contract schemas of `specs/015-vlm/contracts/` and the chart-series contract are the format oracles.

Expected API of the implementation (package `pitstudio_pipeline.reason.vlm_run`):
- `build_run(*, vqa_dir, captions_dir, out, repo_root, git_sha, generated, per_cell=20, seed=20261015) -> list[Path]`: reads `vqa_dir/summary.json`,
  `vqa_dir/qwen-base/records.jsonl`, `vqa_dir/constant-rows.json`, `vqa_dir/queries.json` and `captions_dir/task_c_rows.json`, `captions_dir/captions.jsonl`; writes below
  `out`: `results-summary.json`, `vlm-metrics.json`, `vlm-records.json`, `charts/b2-vlm-task-a.json`, `charts/b2-vlm-task-a-conditions.json`,
  `charts/b2-vlm-captions.json`, `charts/b2-vlm-status.json`; returns the paths written.
- `vlm-metrics.json` follows `contracts/vlm-metrics.schema.json` (run id `<generated without dashes>T000000Z-b2-vlm`); `vlm-records.json` follows
  `contracts/vlm-record.schema.json`.
- `VlmRunError` (ValueError) is raised for the refusals above.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest
from pitstudio.reason import _schemas, captions, stats
from pitstudio_pipeline import chartkit
from pitstudio_pipeline.reason import vlm_run

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "unit"))
import _p015_kit as kit

ROOT = Path(__file__).resolve().parents[2]
PINS = json.loads((ROOT / "studio" / "reason" / "pins.json").read_text(encoding="utf-8"))
PROV = {
    "model": "Qwen/Qwen3-VL-2B-Instruct",
    "revision": PINS["models"]["qwen"]["revision"],
    "quantisation": "q8_0",
    "gguf_sha256": "d" * 64,
    "llamacpp_build": "b11381",
    "llamacpp_archive_sha256": PINS["llamacpp"]["archives"]["binaries"]["sha256"],
    "transformers_version": None,
    "sampling": {"temperature": 0, "top_k": 1, "seed": 20261015, "max_new_tokens": 32, "reasoning": False},
    "date": "2026-12-01",
    "gpu": {"name": "Test GPU", "driver": "581.15"},
}
VOCAB = captions.Vocabulary.from_file(ROOT / "studio" / "reason" / "vocabulary.json")


def _record(i: int, qtype: int, truth: str, parsed: str, condition: str = "day") -> dict:
    return {
        "query_id": f"pit-s-{i:05d}-t{qtype}",
        "arm": "qwen-base",
        "question_type": qtype,
        "condition": condition,
        "output": f"<answer>{parsed}</answer>",
        "parsed": parsed,
        "truth": truth,
        "correct": parsed == truth,
        "status": "ok",
        "attempts": 1,
    }


def _queries(records: list[dict]) -> dict:
    return {
        "schema_version": "1.0",
        "queries": [
            {
                "query_id": r["query_id"],
                "frame_id": r["query_id"].rsplit("-t", 1)[0],
                "type": r["question_type"],
                "condition": r["condition"],
                "truth": r["truth"],
            }
            for r in records
        ],
    }


def _stage_outputs(tmp_path: Path) -> tuple[Path, Path, list[dict]]:
    vqa_dir, cap_dir = tmp_path / "st59a_vqa", tmp_path / "st59c_captions"
    (vqa_dir / "qwen-base").mkdir(parents=True)
    cap_dir.mkdir()
    recs: list[dict] = []
    for k in range(10):  # truth yes: 8 right
        recs.append(_record(k, 1, "yes", "yes" if k < 8 else "no", "day" if k % 2 else "night"))
    for k in range(10, 20):  # truth no: 6 right
        recs.append(_record(k, 1, "no", "no" if k < 16 else "yes", "day" if k % 2 else "night"))
    for k in range(20, 26):  # type 3, truth "1": 3 right
        recs.append(_record(k, 3, "1", "1" if k < 23 else "2"))
    (vqa_dir / "qwen-base" / "records.jsonl").write_text("".join(json.dumps(r) + "\n" for r in recs), encoding="utf-8")
    (vqa_dir / "queries.json").write_text(json.dumps(_queries(recs)), encoding="utf-8")
    const = [
        {
            "truth": r["truth"],
            "parsed": "1" if r["question_type"] == 3 else "no",
            "condition": r["condition"],
            "type": r["question_type"],
        }
        for r in recs
    ]
    rows = [
        stats.score_row([c for c in const if c["type"] == t], arm="constant", qtype=t, seed=20261015) for t in (1, 3)
    ]
    (vqa_dir / "constant-rows.json").write_text(json.dumps(rows), encoding="utf-8")
    summary = {
        "n_queries": len(recs),
        "shortfall_by_type": {"1": 0, "2": 20, "3": 0, "4": 20, "5": 20, "6": 20},
        "rejected_frames": 0,
        "cosmos": {"status": "not_run", "reason": "weights not available: licence acceptance pending"},
        "detector-rule": "not_run: no detections in the data folder",
        "qwen_error_rate": 0.0,
        "stage_failed": False,
        "provenance": PROV,
    }
    (vqa_dir / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
    # captions: 4 qwen captions, 8 class mentions of which 2 are not visible; 4 template captions that mention exactly the visible classes
    frames = [
        kit.frame_state([kit.truck(10.0, 0.0)], frame_id=f"pit-s-{i:05d}", condition="dust" if i == 0 else "day")
        for i in range(4)
    ]
    said = [
        "A haul truck and a person.",
        "A haul truck and a person.",
        "A haul truck and a shovel in the dust.",
        "A truck.",
    ]
    cap_rows = [
        {"frame_id": f["frame_id"], "arm": "qwen-base", "condition": f["condition"], "caption": c, **_sets(c, f)}
        for f, c in zip(frames, said, strict=True)
    ]
    cap_rows += [
        {
            "frame_id": f["frame_id"],
            "arm": "template-caption",
            "condition": f["condition"],
            "caption": (t := captions.template_caption(f, VOCAB)),
            **_sets(t, f),
        }
        for f in frames
    ]
    (cap_dir / "captions.jsonl").write_text("".join(json.dumps(r) + "\n" for r in cap_rows), encoding="utf-8")
    scored = [
        captions.score_captions(
            [{"caption": c, "frame": f} for f, c in zip(frames, said, strict=True)], VOCAB, arm="qwen-base"
        ),
        captions.score_captions(
            [{"caption": captions.template_caption(f, VOCAB), "frame": f} for f in frames],
            VOCAB,
            arm="template-caption",
        ),
    ]
    (cap_dir / "task_c_rows.json").write_text(json.dumps(scored), encoding="utf-8")
    return vqa_dir, cap_dir, recs


def _sets(caption: str, frame: dict) -> dict:
    m = captions.extract_classes(caption, VOCAB)
    g = captions.visible_classes(frame)
    return {
        "mentioned_classes": sorted(m),
        "visible_classes": sorted(g),
        "hallucinated_classes": sorted(m - g),
        "mentioned_conditions": sorted(captions.extract_conditions(caption, VOCAB)),
    }


def _run(tmp_path: Path) -> tuple[Path, list[Path]]:
    vqa_dir, cap_dir, _ = _stage_outputs(tmp_path)
    out = tmp_path / "run"
    written = vlm_run.build_run(
        vqa_dir=vqa_dir,
        captions_dir=cap_dir,
        out=out,
        repo_root=ROOT,
        git_sha="e" * 40,
        generated="2026-12-01",
        per_cell=2,
    )
    return out, written


def _json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.req("FR-015-53")
def test_the_run_writes_its_files_and_both_contracts_hold(tmp_path: Path) -> None:
    out, written = _run(tmp_path)
    names = sorted(p.relative_to(out).as_posix() for p in written)
    assert names == [
        "charts/b2-vlm-captions.json",
        "charts/b2-vlm-status.json",
        "charts/b2-vlm-task-a-conditions.json",
        "charts/b2-vlm-task-a.json",
        "results-summary.json",
        "vlm-metrics.json",
        "vlm-records.json",
    ]
    assert _schemas.errors(_json(out / "vlm-metrics.json"), "vlm-metrics.schema.json") == []
    assert _schemas.errors(_json(out / "vlm-records.json"), "vlm-record.schema.json") == []
    assert _json(out / "vlm-metrics.json")["run_id"] == "20261201T000000Z-b2-vlm"
    for p in written:
        if p.parent.name == "charts":
            assert chartkit.problems(_json(p)) == [], p.name


@pytest.mark.req("FR-015-53")
def test_the_task_a_rows_are_recomputed_from_the_records(tmp_path: Path) -> None:
    out, _ = _run(tmp_path)
    rows = _json(out / "vlm-metrics.json")["task_a"]["rows"]
    qwen1 = next(r for r in rows if r["arm"] == "qwen-base" and r["type"] == 1)
    assert qwen1["status"] == "measured"
    assert qwen1["n"] == 20
    assert qwen1["balanced_accuracy"]["value"] == pytest.approx(0.7)
    assert qwen1["balanced_accuracy"]["lo"] <= 0.7 <= qwen1["balanced_accuracy"]["hi"]
    const1 = next(r for r in rows if r["arm"] == "constant" and r["type"] == 1)
    assert const1["balanced_accuracy"]["value"] == pytest.approx(0.5)
    assert {(r["arm"], r["type"]) for r in rows if r["status"] == "measured"} == {
        ("qwen-base", 1),
        ("qwen-base", 3),
        ("constant", 1),
        ("constant", 3),
    }
    chart = _json(out / "charts" / "b2-vlm-task-a.json")
    qwen_series = next(s for s in chart["series"] if s["id"] == "qwen-base")
    assert qwen_series["y"][
        chart["categories"].index(next(c for c in chart["categories"] if c["id"] == "type-1"))
    ] == pytest.approx(0.7)


@pytest.mark.req("FR-015-53")
def test_the_arms_that_did_not_run_are_rows_with_their_reason(tmp_path: Path) -> None:
    out, _ = _run(tmp_path)
    m = _json(out / "vlm-metrics.json")
    cosmos = [r for r in m["task_a"]["rows"] if r["arm"].startswith("cosmos")]
    assert cosmos
    assert all(r["status"] == "not_run" and "licence" in r["reason"] and r["balanced_accuracy"] is None for r in cosmos)
    det = [r for r in m["task_a"]["rows"] if r["arm"] == "detector-rule"]
    assert {r["status"] for r in det if r["type"] in (2, 4, 6)} == {"not_applicable"}
    assert {r["status"] for r in det if r["type"] in (1, 3, 5)} == {"not_run"}
    assert m["task_a"]["mcnemar"] == []
    assert m["task_b"]["status"] == "not_run"
    assert "plausibility" in m["task_b"]["reason"] or "pair" in m["task_b"]["reason"]
    assert m["gate"]["status"] == "not_run"
    assert m["bench"]["status"] == "not_run"
    assert m["real_probe"]["status"] == "not_measured"
    status = _json(out / "charts" / "b2-vlm-status.json")
    assert status["chart_type"] == "table"
    text = json.dumps(status)
    assert "Cosmos" in text
    assert "licence" in text


@pytest.mark.req("FR-015-53")
def test_the_caption_rows_hold_chair_and_recall(tmp_path: Path) -> None:
    out, _ = _run(tmp_path)
    rows = {r["arm"]: r for r in _json(out / "vlm-metrics.json")["task_c"]["rows"]}
    assert rows["qwen-base"]["status"] == "measured"
    assert rows["qwen-base"]["n_captions"] == 4
    # mentions: {truck, person} {truck, person} {truck, shovel} {truck} = 7; not visible: person, person, shovel = 3
    assert rows["qwen-base"]["chair_i"] == pytest.approx(3 / 7)
    assert rows["template-caption"]["chair_i"] == 0
    assert rows["template-caption"]["recall"] == 1
    assert rows["cosmos-q8_0"]["status"] == "not_run"
    assert rows["cosmos-bf16"]["status"] == "not_run"


@pytest.mark.req("FR-015-53")
def test_every_document_carries_producer_method_version_and_label_and_no_machine_path(tmp_path: Path) -> None:
    out, written = _run(tmp_path)
    for p in written:
        text = p.read_text(encoding="utf-8")
        assert not re.search(r"[A-Za-z]:[\\/]|\\\\Users|/Users/|/home/", text), p.name
        assert "fixture" not in text.replace("selection_uses_correctness", ""), p.name
    for p in written:
        if p.parent.name == "charts":
            prod = _json(p)["producer"]
            assert {"tool", "method", "version", "label"} <= set(prod)
            assert prod["version"]
            assert "Qwen3-VL" in prod["method"] or "Qwen3-VL" in prod["label"] or "pipeline" in prod["tool"]
    summary = _json(out / "results-summary.json")
    assert "not measured" in summary["label"]
    assert "Cosmos" in summary["label"]
    assert summary["methods"] == ["M22"]
    assert all("Qwen3-VL-2B-Instruct" in h["note"] for h in summary["headline"])


@pytest.mark.req("FR-015-53")
def test_the_records_are_a_stratified_sample_that_ignores_correctness(tmp_path: Path) -> None:
    out, _ = _run(tmp_path)
    doc = _json(out / "vlm-records.json")
    assert doc["sample"]["selection_uses_correctness"] is False
    assert doc["sample"]["n_full"] == 26 + 8  # 26 task A answers and 4 + 4 captions
    recs = doc["records"]
    assert len({r["record_id"] for r in recs}) == len(recs)
    a = [r for r in recs if r["task"] == "A"]
    # per_cell = 2, cells: (type 1, day), (type 1, night), (type 3, day)
    assert len(a) == 6
    assert all(
        r["licence_class"] == "own" and r["provenance"]["model"] == "Qwen/Qwen3-VL-2B-Instruct"
        for r in a
        if r["arm"] == "qwen-base"
    )
    assert {r["frames"][0] for r in a} <= {f"pit-s-{i:05d}" for i in range(26)}


@pytest.mark.req("FR-015-53")
def test_a_fixture_input_is_refused(tmp_path: Path) -> None:
    vqa_dir, cap_dir, recs = _stage_outputs(tmp_path)
    recs[0]["fixture"] = True
    (vqa_dir / "qwen-base" / "records.jsonl").write_text("".join(json.dumps(r) + "\n" for r in recs), encoding="utf-8")
    with pytest.raises(vlm_run.VlmRunError, match="fixture"):
        vlm_run.build_run(
            vqa_dir=vqa_dir,
            captions_dir=cap_dir,
            out=tmp_path / "run",
            repo_root=ROOT,
            git_sha="e" * 40,
            generated="2026-12-01",
        )


@pytest.mark.req("FR-015-53")
def test_a_truth_that_differs_from_the_query_set_is_refused(tmp_path: Path) -> None:
    vqa_dir, cap_dir, recs = _stage_outputs(tmp_path)
    recs[0]["truth"] = "no"  # the query set says "yes"
    (vqa_dir / "qwen-base" / "records.jsonl").write_text("".join(json.dumps(r) + "\n" for r in recs), encoding="utf-8")
    with pytest.raises(vlm_run.VlmRunError, match="truth"):
        vlm_run.build_run(
            vqa_dir=vqa_dir,
            captions_dir=cap_dir,
            out=tmp_path / "run",
            repo_root=ROOT,
            git_sha="e" * 40,
            generated="2026-12-01",
        )


@pytest.mark.req("FR-015-53")
def test_an_error_rate_above_two_percent_is_refused(tmp_path: Path) -> None:
    vqa_dir, cap_dir, recs = _stage_outputs(tmp_path)
    for r in recs[:2]:  # 2 of 26 = 7.7 percent
        r["status"] = "error"
        r["parsed"] = "unparseable"
        r["correct"] = False
    (vqa_dir / "qwen-base" / "records.jsonl").write_text("".join(json.dumps(r) + "\n" for r in recs), encoding="utf-8")
    with pytest.raises(vlm_run.VlmRunError, match="error"):
        vlm_run.build_run(
            vqa_dir=vqa_dir,
            captions_dir=cap_dir,
            out=tmp_path / "run",
            repo_root=ROOT,
            git_sha="e" * 40,
            generated="2026-12-01",
        )
