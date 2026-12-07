# SPDX-License-Identifier: Apache-2.0
"""Joint ids of a loaded articulation resolved by joint name (T-014-071, FR-014-15).

The IL-2 task reads and commands four joints. Their ids are looked up by name in the joint list of the asset that was actually loaded
and returned in the order the task asks for (swing, boom, stick, bucket), never assumed from a position. A name the asset lacks, or a name
that is ambiguous, fails when the task is built, with the name in the message, before any CUDA work.
"""

from __future__ import annotations

from collections.abc import Sequence


def resolve_joint_ids(asset_names: Sequence[str], wanted: Sequence[str]) -> list[int]:
    """The index in ``asset_names`` of each name of ``wanted``, in the order of ``wanted``; ValueError naming every offending joint."""
    names = list(asset_names)
    problems: list[str] = []
    ids: list[int] = []
    seen: set[str] = set()
    for name in wanted:
        if name in seen:
            problems.append(f"joint {name!r} is requested twice")
            continue
        seen.add(name)
        hits = [i for i, n in enumerate(names) if n == name]
        if not hits:
            problems.append(f"joint {name!r} is not in the asset (it has {names})")
        elif len(hits) > 1:
            problems.append(f"joint {name!r} appears {len(hits)} times in the asset")
        else:
            ids.append(hits[0])
    if problems:
        raise ValueError("; ".join(problems))
    return ids
