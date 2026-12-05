"""E1 KPIs, the routing hand-off and the assembly of the DC-017-03 document (FR-017-21, FR-017-22)."""

from __future__ import annotations

import base64
from collections.abc import Mapping, Sequence

SCHEMA_VERSION = "1.0"
ENCODING = "bitset-lsb0-base64"


def _schedule_periods(doc: Mapping) -> list[Mapping]:
    schedule = doc.get("schedule")
    return list(schedule["periods"]) if schedule else []


def e1_kpis(doc: Mapping) -> dict:
    """Pit value, NPV, strip ratios (pit and pushbacks, total and incremental) and tonnage per period."""
    schedule = doc.get("schedule")
    return {
        "pit_value_usd": doc["ultimate_pit"]["value_cents"] / 100,
        "npv_usd": schedule["npv_usd"] if schedule else None,
        "strip_ratio_pit": doc["ultimate_pit"]["strip_ratio"],
        "pushbacks": [
            {
                "shell": pb["shell"],
                "ore_t": pb["ore_t"],
                "waste_t": pb["waste_t"],
                "strip_ratio_incremental": pb["strip_ratio_incremental"],
                "strip_ratio_cumulative": pb["strip_ratio_cumulative"],
            }
            for pb in doc["pushbacks"]
        ],
        "tonnage_per_period": [
            {"t": p["t"], "mined_t": p["mined_t"], "ore_t": p["ore_t"]} for p in _schedule_periods(doc)
        ],
    }


def routing_handoff(doc: Mapping) -> list[dict]:
    """The mined units of each period with their pushback and bench, the input of the spec 007 routing."""
    by_id = {u["id"]: u for u in doc.get("units", [])}
    out = []
    for p in _schedule_periods(doc):
        members = []
        for uid in p["units"]:
            if uid not in by_id:
                raise ValueError(f"period {p['t']} names unit {uid}, which is not in the units of the document")
            u = by_id[uid]
            members.append(
                {
                    "id": u["id"],
                    "pushback": u["pushback"],
                    "bench": u["bench"],
                    "ore_t": u["ore_t"],
                    "waste_t": u["waste_t"],
                }
            )
        out.append({"t": p["t"], "units": members})
    return out


def _popcount(bitset: str) -> int:
    return sum(bin(b).count("1") for b in base64.b64decode(bitset, validate=True))


def assemble_pit_shells(
    *,
    block_model: Mapping,
    licence: Mapping,
    config: Mapping,
    shells: Sequence[Mapping],
    ultimate_pit: Mapping,
    pushbacks: Sequence[Mapping],
    units: Sequence[Mapping] | None = None,
    schedule: Mapping | None = None,
) -> dict:
    """The DC-017-03 document; ValueError for a part that disagrees with the others (see the checks below)."""
    n_shells = len(shells)
    n_blocks = block_model["n_blocks"]
    for i, shell in enumerate(shells):
        count = _popcount(shell["blocks"])
        if count != shell["block_count"]:
            raise ValueError(
                f"shell {i}: block_count {shell['block_count']} differs from the {count} set bits of blocks"
            )
        if shell["block_count"] > n_blocks:
            raise ValueError(
                f"shell {i}: block_count {shell['block_count']} exceeds the {n_blocks} blocks of the model"
            )
    named = [("ultimate pit", ultimate_pit["shell"])] + [
        (f"pushback {k}", pb["shell"]) for k, pb in enumerate(pushbacks)
    ]
    for what, shell_index in named:
        if not 0 <= shell_index < n_shells:
            raise ValueError(f"{what} names shell {shell_index}, the document has {n_shells} shells")
    if schedule is not None:
        if units is None:
            raise ValueError("a schedule needs its units")
        known = {u["id"] for u in units}
        for p in schedule["periods"]:
            for uid in p["units"]:
                if uid not in known:
                    raise ValueError(f"period {p['t']} names unit {uid}, which is not in the units of the document")
    doc: dict = {
        "schema_version": SCHEMA_VERSION,
        "block_model": dict(block_model),
        "licence": dict(licence),
        "block_set_encoding": ENCODING,
        "config": dict(config),
        "shells": [dict(s) for s in shells],
        "ultimate_pit": dict(ultimate_pit),
        "pushbacks": [dict(pb) for pb in pushbacks],
    }
    if units is not None:
        doc["units"] = [dict(u) for u in units]
    if schedule is not None:
        doc["schedule"] = dict(schedule)
    return doc
