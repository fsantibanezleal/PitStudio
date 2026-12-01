# ruff: noqa: E501
"""T-002-105: `studio publish` publishes the replay shards of an imported run (FR-002-75, FR-016-19).

Requirements: FR-002-75, FR-016-19.

Spec: specs/002-runner/spec.md FR-002-75 (an imported output of kind `shard` of at most 10 x 10^6 bytes is published as a small static file (a precomputed data file read by the views of the page); a shard is binary and is not scanned for machine paths).

Oracle: the kind list of the artefact contract (`contracts/manifest.schema.json`, `artefact_kind` holds `shard`), the 10 x 10^6 byte limit of FR-016-19 and the contract rule that a static record needs no lane measurements.
"""

from __future__ import annotations

import json
from pathlib import Path

from pitstudio.runner import publish

ROOT = Path(__file__).resolve().parents[2]


def test_the_shard_kind_is_in_the_artefact_contract_and_publishable():
    kinds = json.loads((ROOT / "contracts" / "manifest.schema.json").read_text(encoding="utf-8"))["$defs"][
        "artefact_kind"
    ]["enum"]
    assert "shard" in kinds
    assert "shard" in publish.PUBLISHABLE_KINDS


def test_a_shard_is_a_static_data_file_and_binary_media_is_not_scanned():
    assert publish._lane("shard", None) == "static"
    assert "shard" in publish.STILL_KINDS
    assert "shard" not in publish.TEXT_KINDS


def test_the_published_manifest_accepts_a_static_shard_record():
    from jsonschema import Draft202012Validator
    from referencing import Registry, Resource

    schema = json.loads((ROOT / "contracts" / "manifest.schema.json").read_text(encoding="utf-8"))
    validator = Draft202012Validator(
        {"$ref": f"{schema['$id']}#/$defs/artefact"},
        registry=Registry().with_resource(schema["$id"], Resource.from_contents(schema)),
    )
    record = {
        "id": "a1-replay-shard-000", "run_id": "20261201T155919Z-a1-fleet-replay", "git_sha": "a" * 40,
        "path": "assets/20261201T155919Z-a1-fleet-replay/shards/shard-000.bin", "bytes": 345696, "sha256": "1" * 64,
        "kind": "shard", "producer": {"tool": "minehaulsim", "stage": {"id": "s05_synthesize"}}, "inputs": [], "lane": "static",
        "licence_class": "own", "spdx": "CC-BY-4.0", "asset_host": "git", "cases": ["A1"], "media_type": "application/octet-stream",
        "budget_class": "studio-showcase",
    }  # fmt: skip
    assert not list(validator.iter_errors(record))
