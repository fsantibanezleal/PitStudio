"""T-012-042 - FR-012-38: metrics only from the Mendeley images, and the verbatim attribution.

Oracles (independent of the code under test): a fixture folder holding one file whose SHA-256 is on the list (the guard
must fail), the dataset card's attribution text read from the card file in this test, and a hand count of the committed
blocklist (1,920 member hashes: the image and the label of 960 files).

Expected public API (module `pitstudio_pipeline.fragmentation.guard`):

    BLOCKLIST = Path under data/blocklists/mendeley-78ht3pjsr4-member-hashes.txt     (one SHA-256 per line, committed)
    load_blocklist(path=BLOCKLIST) -> frozenset[str]        ValueError if a line is not 64 lowercase hex digits or the
                                                            list does not hold 1,920 distinct hashes
    scan_tree(root, blocklist) -> list[str]                 relative POSIX paths of the files below `root` whose SHA-256
                                                            is on the list (sorted)
    check_tree(root, blocklist) -> None                     raises GuardFailure naming every offending file
    ATTRIBUTION                                             the attribution text, equal to the dataset card's string and to
                                                            the `attribution` constant of DC-012-03
    main(argv) -> int                                       `python -m pitstudio_pipeline.fragmentation.guard ROOT...`,
                                                            exit 0 clean, 1 on a listed file
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "pipeline" / "src"))

from pitstudio_pipeline.fragmentation import guard  # noqa: E402

CARD = ROOT / "docs" / "data-contract" / "dataset-cards" / "mendeley-rock-fragments.md"
SCHEMA = json.loads((ROOT / "contracts" / "fragmentation-eval.schema.json").read_text(encoding="utf-8"))


def _card_attribution() -> str:
    text = CARD.read_text(encoding="utf-8")
    after = text.split("Attribution text", 1)[1]
    quoted = re.search(r'"(Si, Zhu[^"]+)"', after)
    assert quoted, "the card must quote its attribution text"
    return " ".join(quoted.group(1).split())  # the card wraps the line


@pytest.mark.req("FR-012-38")
def test_the_attribution_is_the_cards_text_and_the_schema_constant() -> None:
    assert guard.ATTRIBUTION == _card_attribution() == SCHEMA["properties"]["attribution"]["const"]


@pytest.mark.req("FR-012-38")
def test_the_committed_blocklist_holds_1920_distinct_member_hashes() -> None:
    hashes = guard.load_blocklist()
    assert len(hashes) == 1920 and all(re.fullmatch(r"[0-9a-f]{64}", h) for h in hashes)


@pytest.mark.req("FR-012-38")
def test_a_listed_file_fails_the_guard_and_a_clean_tree_passes(tmp_path: Path) -> None:
    payload = b"a stand-in for a real archive member"
    blocklist = frozenset({hashlib.sha256(payload).hexdigest()})
    (tmp_path / "web" / "assets").mkdir(parents=True)
    (tmp_path / "web" / "assets" / "report.json").write_text('{"iou": 0.89}', encoding="utf-8")
    guard.check_tree(tmp_path, blocklist)  # clean
    (tmp_path / "web" / "assets" / "thumb.bin").write_bytes(payload)
    assert guard.scan_tree(tmp_path, blocklist) == ["web/assets/thumb.bin"]
    with pytest.raises(guard.GuardFailure, match="thumb.bin"):
        guard.check_tree(tmp_path, blocklist)


@pytest.mark.req("FR-012-38")
def test_the_cli_exit_codes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    payload = b"member"
    listfile = tmp_path / "list.txt"
    listfile.write_text("\n".join([hashlib.sha256(payload).hexdigest()] + [f"{i:064x}" for i in range(1919)]) + "\n", encoding="utf-8")
    monkeypatch.setattr(guard, "BLOCKLIST", listfile)
    clean, dirty = tmp_path / "clean", tmp_path / "dirty"
    clean.mkdir()
    dirty.mkdir()
    (clean / "a.txt").write_text("metrics only", encoding="utf-8")
    (dirty / "b.bin").write_bytes(payload)
    assert guard.main([str(clean)]) == 0
    assert guard.main([str(clean), str(dirty)]) == 1


@pytest.mark.req("FR-012-38")
@pytest.mark.parametrize("lines", [["xyz"], ["a" * 63], ["A" * 64], ["a" * 64, "a" * 64]])
def test_a_malformed_blocklist_is_rejected(tmp_path: Path, lines: list[str]) -> None:
    path = tmp_path / "list.txt"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="blocklist"):
        guard.load_blocklist(path)


@pytest.mark.req("FR-012-38")
def test_the_repository_holds_no_listed_file_in_the_published_assets() -> None:
    blocklist = guard.load_blocklist()
    for sub in ("web/public/assets/runs", "docs/assets"):
        folder = ROOT / sub
        if folder.is_dir():
            assert guard.scan_tree(folder, blocklist) == []
