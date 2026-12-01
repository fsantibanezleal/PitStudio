# ruff: noqa: E501
"""T-002-105: `studio publish` publishes the replay shards of an imported run (FR-002-75, FR-016-19).

Requirements: FR-002-75, FR-016-19.

Spec: specs/002-runner/spec.md FR-002-75 (an imported output of kind `shard` of at most 10 x 10^6 bytes is published as a small static file in the REPLAY lane, like a video; a shard is binary and is not scanned for machine paths).

Oracle: the kind list of the artefact contract (`contracts/manifest.schema.json`, `artefact_kind` holds `shard`), the 10 x 10^6 byte limit of FR-016-19 and the rule that only stills are static.
"""

from __future__ import annotations

import json
from pathlib import Path

from pitstudio.runner import publish

ROOT = Path(__file__).resolve().parents[2]


def test_the_shard_kind_is_in_the_artefact_contract_and_publishable():
    kinds = json.loads((ROOT / "contracts" / "manifest.schema.json").read_text(encoding="utf-8"))["$defs"]["artefact_kind"]["enum"]
    assert "shard" in kinds
    assert "shard" in publish.PUBLISHABLE_KINDS


def test_a_shard_is_a_replay_artefact_and_binary_media_is_not_scanned():
    assert publish._lane("shard", None) == "replay"
    assert "shard" not in publish.STILL_KINDS
    assert "shard" not in publish.TEXT_KINDS
