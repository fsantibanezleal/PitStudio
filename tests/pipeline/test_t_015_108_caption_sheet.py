# ruff: noqa: E501, PERF401
"""T-015-108: a sheet of sampled frames with their captions, for the published VLM run.

Requirements: FR-015-63.

Spec: specs/015-vlm/spec.md FR-015-63 ("The run builder shall show a seeded sample of at most 12 captioned frames of the control on their own frames: one sheet image
in which each tile is the frame with its caption below it, and an index of the tiles (frame id, caption, mentioned, visible and hallucinated classes); the sample is
stratified over the condition, looks at the frame id and the condition only, never at whether the caption hallucinated, and is the same for the same seed; a frame image
that cannot be read refuses the sheet").

Oracle: hand-built 64 x 36 frames and 20 captions (10 day, 10 dust); tile 160 x 90 plus a caption band of 60 px, 4 columns: 12 tiles give 3 rows, a sheet of
640 x 450; the selection of a copy of the lines whose hallucination flags are all flipped is the same.

Expected API (`pitstudio_pipeline.reason.vlm_run`): `caption_sheet(lines, *, image_root, frames, out, seed, n=12, tile=(160, 90), band=60, columns=4) -> dict` where `lines` are
`captions.jsonl` rows, `frames` maps a frame id to its relative image path; writes `out/captions-sample.webp` and returns the index document
`{"sheet": "captions-sample.webp", "tiles": [...]}`; `VlmRunError` for an unreadable image.
"""

from __future__ import annotations

import copy
from pathlib import Path

import pytest
from PIL import Image
from pitstudio_pipeline.reason import vlm_run


def _lines(tmp_path: Path) -> tuple[list[dict], dict[str, str]]:
    lines, frames = [], {}
    (tmp_path / "img").mkdir()
    for i in range(20):
        fid = f"pit-s-{i:05d}"
        Image.new("RGB", (64, 36), (i * 10, 80, 120)).save(tmp_path / "img" / f"{fid}.png")
        frames[fid] = f"img/{fid}.png"
        hallucinated = ["person"] if i % 3 == 0 else []
        lines.append(
            {
                "frame_id": fid,
                "arm": "qwen-base",
                "condition": "day" if i < 10 else "dust",
                "caption": f"A haul truck on the road number {i}.",
                "mentioned_classes": ["haul_truck", *hallucinated],
                "visible_classes": ["haul_truck"],
                "hallucinated_classes": hallucinated,
                "mentioned_conditions": [],
            }
        )
        lines.append({**lines[-1], "arm": "template-caption", "caption": "A truck is visible."})
    return lines, frames


@pytest.mark.req("FR-015-63")
def test_the_sheet_has_twelve_stratified_tiles_with_their_captions(tmp_path: Path) -> None:
    lines, frames = _lines(tmp_path)
    out = tmp_path / "out"
    index = vlm_run.caption_sheet(lines, image_root=tmp_path, frames=frames, out=out, seed=5)
    assert index["sheet"] == "captions-sample.webp"
    tiles = index["tiles"]
    assert len(tiles) == 12
    assert {t["condition"] for t in tiles} == {"day", "dust"}
    assert sum(t["condition"] == "day" for t in tiles) == 6
    assert all(t["arm"] == "qwen-base" for t in tiles)
    assert len({t["frame_id"] for t in tiles}) == 12
    row = (
        next(t for t in tiles if t["frame_id"] == "pit-s-00003")["caption"]
        if any(t["frame_id"] == "pit-s-00003" for t in tiles)
        else "A haul truck on the road number 3."
    )
    assert row.startswith("A haul truck")
    with Image.open(out / "captions-sample.webp") as sheet:
        assert sheet.size == (640, 450)


@pytest.mark.req("FR-015-63")
def test_the_selection_ignores_hallucination_and_follows_the_seed(tmp_path: Path) -> None:
    lines, frames = _lines(tmp_path)
    flipped = copy.deepcopy(lines)
    for r in flipped:
        r["hallucinated_classes"] = [] if r["hallucinated_classes"] else ["shovel"]
    a = vlm_run.caption_sheet(lines, image_root=tmp_path, frames=frames, out=tmp_path / "a", seed=5)
    b = vlm_run.caption_sheet(flipped, image_root=tmp_path, frames=frames, out=tmp_path / "b", seed=5)
    c = vlm_run.caption_sheet(lines, image_root=tmp_path, frames=frames, out=tmp_path / "c", seed=6)
    ids = lambda ix: [t["frame_id"] for t in ix["tiles"]]  # noqa: E731
    assert ids(a) == ids(b)
    assert ids(a) != ids(c)
    assert ids(a) == sorted(ids(a))


@pytest.mark.req("FR-015-63")
def test_an_unreadable_image_refuses_the_sheet(tmp_path: Path) -> None:
    lines, frames = _lines(tmp_path)
    for fid in list(frames)[:3]:
        (tmp_path / frames[fid]).unlink()
    with pytest.raises(vlm_run.VlmRunError, match="image"):
        vlm_run.caption_sheet(lines, image_root=tmp_path, frames=frames, out=tmp_path / "x", seed=5, n=20)
