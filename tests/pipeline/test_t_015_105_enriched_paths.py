# ruff: noqa: E501
"""T-015-105: the VLM stages read the enriched frame states when the enrichment folder exists, with the enriched truth.

Requirements: FR-015-60.

Spec: specs/015-vlm/spec.md FR-015-60 ("While `processed/perception_enriched/frame_state` exists, the VLM stages shall read their frame states and the files they
reference from `processed/perception_enriched` and compute the ground truth with the enriched truth (ray-distance depth, types 2 and 5 not asked); the exclusions
file stays the one of the verified dataset; without the folder they read the verified dataset and its default truth").

Expected API (`pitstudio_pipeline.reason.jobs`): `Paths.frame_states`, `Paths.image_root` follow the folder; `Paths.exclusions` does not; `truth_fn(p)` returns an
`enrich.EnrichedTruth` rooted at `p.image_root` when the folder exists and a `queries.SceneTruth` otherwise.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from pitstudio.reason import queries
from pitstudio_pipeline.reason import enrich, jobs


def _paths(tmp_path: Path) -> jobs.Paths:
    return jobs.Paths(tmp_path / "data", tmp_path / "models", tmp_path / "out")


@pytest.mark.req("FR-015-60")
def test_without_the_enrichment_folder_the_verified_dataset_is_read(tmp_path: Path) -> None:
    p = _paths(tmp_path)
    base = p.data / "processed" / "perception"
    assert p.frame_states == base / "frame_state"
    assert p.image_root == base
    truth = jobs.truth_fn(p)
    assert type(truth) is queries.SceneTruth
    assert truth.root == base


@pytest.mark.req("FR-015-60")
def test_with_the_enrichment_folder_the_enriched_states_and_truth_are_used(tmp_path: Path) -> None:
    p = _paths(tmp_path)
    enriched = p.data / "processed" / "perception_enriched"
    (enriched / "frame_state").mkdir(parents=True)
    assert p.frame_states == enriched / "frame_state"
    assert p.image_root == enriched
    assert p.exclusions == p.data / "processed" / "perception" / "exclusions.json"
    truth = jobs.truth_fn(p)
    assert isinstance(truth, enrich.EnrichedTruth)
    assert truth.root == enriched
