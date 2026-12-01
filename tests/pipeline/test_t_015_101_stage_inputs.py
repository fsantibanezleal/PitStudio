# ruff: noqa: E501
"""T-015-101: the VLM stages read the frame states of the verified B2 dataset and leave out its excluded frames.

Requirements: FR-015-51, FR-015-54, FR-015-55.

Spec: specs/015-vlm/spec.md FR-015-51 ("While the VLM stages `st59a_vqa`, `st59c_captions` and `st59_reason_bench` take the frame states of the spec 009 dataset,
they shall read them from `processed/perception/frame_state`, leave out every frame listed in `processed/perception/exclusions.json`, and report the folder or
the exclusions file as a missing input (exit 3) when it is absent or unreadable") and FR-015-54 ("Task C shall write every caption it scored with its frame id,
arm, condition, mentioned classes, visible classes and hallucinated classes to `captions.jsonl`").

Oracle: a hand-built dataset folder of five kit frame states (ids pit-s-00000 to pit-s-00004) and an exclusions file naming two of them, so the loaded set is
known by construction; the caption record is hand-computed from the committed vocabulary (the caption "A haul truck and a person on the road in the dust"
mentions {haul_truck, person} and the dust condition).

Expected API of the implementation (package `pitstudio_pipeline.reason.jobs`):
- `Paths.frame_states` is `<data>/processed/perception/frame_state`; `Paths.exclusions` is `<data>/processed/perception/exclusions.json`.
- `excluded_frame_ids(p) -> set[str]`: the `record_id` of every entry of `excluded`; ValueError naming "exclusions" when the file is not a JSON object with a
  list `excluded` of objects holding a string `record_id`.
- `load_frames(p) -> list[dict]`: the validated frame states of the folder without the excluded ones, ordered by frame id.
- `missing_inputs(stage, p, pins)` names the exclusions file for `st59a_vqa`, `st59c_captions` and `st59_reason_bench` when it is absent or unreadable.
- `caption_record(arm, caption, frame, vocab) -> dict`: the `captions.jsonl` row `{"frame_id", "arm", "condition", "caption", "mentioned_classes",
  "visible_classes", "hallucinated_classes", "mentioned_conditions"}` (class lists sorted).
- `provenance_block(pins, *, gguf_sha256, gpu_name, driver, date) -> dict`: the `provenance` object of `contracts/vlm-record.schema.json` of a Qwen
  answer on the Q8_0 path (FR-015-55): model and revision from the pins, quantisation `q8_0`, the GGUF digest given, `llamacpp_build` b11381, the
  binaries archive digest of the pins, `transformers_version` null, greedy sampling of `config.decoding_settings(False)`, the date and the GPU.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from pitstudio.reason import captions
from pitstudio_pipeline.reason import jobs

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "unit"))
import _p015_kit as kit

VOCAB = captions.Vocabulary.from_file(Path(__file__).resolve().parents[2] / "studio" / "reason" / "vocabulary.json")
PINS = {
    "models": {
        "qwen": {"repository": "Qwen/Qwen3-VL-2B-Instruct", "revision": "a" * 40},
        "cosmos": {"repository": "nvidia/Cosmos-Reason2-2B", "revision": "b" * 40},
    }
}


def _dataset(tmp_path: Path, excluded: list[str] | None = None) -> jobs.Paths:
    data = tmp_path / "data"
    root = data / "processed" / "perception"
    kit.write_frame_files(root)
    folder = root / "frame_state"
    folder.mkdir(parents=True)
    for i in range(5):
        fid = f"pit-s-{i:05d}"
        doc = kit.frame_state([kit.truck(10.0, 0.0)], frame_id=fid)
        (folder / f"{fid}.json").write_text(json.dumps(doc), encoding="utf-8")
    if excluded is not None:
        (root / "exclusions.json").write_text(
            json.dumps(
                {"excluded": [{"record_id": r, "reason": "phash-near-duplicate", "partners": []} for r in excluded]}
            ),
            encoding="utf-8",
        )
    return jobs.Paths(data, tmp_path / "models", tmp_path / "out")


@pytest.mark.req("FR-015-51")
def test_the_paths_are_those_the_dataset_writes(tmp_path: Path) -> None:
    p = _dataset(tmp_path, [])
    assert p.frame_states == p.data / "processed" / "perception" / "frame_state"
    assert p.exclusions == p.data / "processed" / "perception" / "exclusions.json"


@pytest.mark.req("FR-015-51")
def test_the_excluded_frames_are_left_out(tmp_path: Path) -> None:
    p = _dataset(tmp_path, ["pit-s-00001", "pit-s-00003", "pit-s-99999"])
    assert jobs.excluded_frame_ids(p) == {"pit-s-00001", "pit-s-00003", "pit-s-99999"}
    assert [f["frame_id"] for f in jobs.load_frames(p)] == ["pit-s-00000", "pit-s-00002", "pit-s-00004"]


@pytest.mark.req("FR-015-51")
def test_an_empty_exclusion_list_keeps_every_frame(tmp_path: Path) -> None:
    p = _dataset(tmp_path, [])
    assert len(jobs.load_frames(p)) == 5


@pytest.mark.req("FR-015-51")
@pytest.mark.parametrize("stage", ["st59a_vqa", "st59c_captions", "st59_reason_bench"])
def test_an_absent_exclusions_file_is_a_missing_input(tmp_path: Path, stage: str) -> None:
    p = _dataset(tmp_path, None)
    lines = [m for m in jobs.missing_inputs(stage, p, PINS) if "exclusions.json" in m]
    assert len(lines) == 1
    assert str(p.exclusions) in lines[0]


@pytest.mark.req("FR-015-51")
@pytest.mark.parametrize("stage", ["st59a_vqa", "st59c_captions"])
def test_present_frame_states_and_exclusions_are_not_missing(tmp_path: Path, stage: str) -> None:
    p = _dataset(tmp_path, ["pit-s-00001"])
    lines = jobs.missing_inputs(stage, p, PINS)
    assert not [m for m in lines if "exclusions.json" in m or "frame states" in m]


@pytest.mark.req("FR-015-51")
@pytest.mark.parametrize(
    "text",
    [
        "not json",
        "[]",
        "{}",
        '{"excluded": {}}',
        '{"excluded": [1]}',
        '{"excluded": [{"reason": "x"}]}',
        '{"excluded": [{"record_id": 3}]}',
    ],
)
def test_a_malformed_exclusions_file_is_refused(tmp_path: Path, text: str) -> None:
    p = _dataset(tmp_path, [])
    p.exclusions.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match="exclusions"):
        jobs.excluded_frame_ids(p)
    assert [m for m in jobs.missing_inputs("st59a_vqa", p, PINS) if "exclusions.json" in m]


@pytest.mark.req("FR-015-54")
def test_the_caption_record_holds_the_scored_sets() -> None:
    frame = kit.frame_state(
        [kit.truck(10.0, 0.0), kit.light_vehicle(30.0, 5.0, visible_px=50)], frame_id="pit-s-00007", condition="dust"
    )
    caption = "A haul truck and a person on the road in the dust."
    row = jobs.caption_record("qwen-base", caption, frame, VOCAB)
    assert row == {
        "frame_id": "pit-s-00007",
        "arm": "qwen-base",
        "condition": "dust",
        "caption": caption,
        "mentioned_classes": ["haul_truck", "person"],
        "visible_classes": ["haul_truck"],  # the light vehicle shows 50 px, below the 400 px of the scene-graph rule
        "hallucinated_classes": ["person"],
        "mentioned_conditions": ["dust"],
    }
    json.dumps(row)


@pytest.mark.req("FR-015-55")
def test_the_provenance_block_follows_the_record_contract_and_the_pins() -> None:
    from pitstudio.reason import _schemas

    pins = json.loads(
        (Path(__file__).resolve().parents[2] / "studio" / "reason" / "pins.json").read_text(encoding="utf-8")
    )
    block = jobs.provenance_block(pins, gguf_sha256="c" * 64, gpu_name="Test GPU", driver="581.15", date="2026-12-01")
    assert _schemas.errors(block, "vlm-record.schema.json", "#/$defs/provenance") == []
    assert block["model"] == "Qwen/Qwen3-VL-2B-Instruct"
    assert block["revision"] == pins["models"]["qwen"]["revision"]
    assert block["llamacpp_archive_sha256"] == pins["llamacpp"]["archives"]["binaries"]["sha256"]
    assert block["quantisation"] == "q8_0"
    assert block["gguf_sha256"] == "c" * 64
    assert block["sampling"]["reasoning"] is False
    assert block["sampling"]["max_new_tokens"] <= 64
    assert block["gpu"] == {"name": "Test GPU", "driver": "581.15"}
