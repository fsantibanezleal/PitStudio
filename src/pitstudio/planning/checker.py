"""Independent schedule checker and NPV recomputation (FR-017-19, SC-017-04, P-017-07).

The checker shares no code with the scheduler: it reads the units, the precedence arcs and the periods of a schedule and
verifies that each unit is mined at most once, that each precedence holds in time (a required unit is mined in the same
or an earlier period), that each period's mining and processing tonnage are within capacity, and that the reported NPV
equals the discounted sum of the period cash flows recomputed with exactly rounded summation.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

CAPACITY_RTOL = 1e-9  # relative slack of a capacity test: float64 tonnage sums and the 1e-9 feasibility of the solver


@dataclass(frozen=True)
class CheckResult:
    ok: bool
    violations: list[str] = field(default_factory=list)
    npv_usd: float = 0.0
    cash_flows: list[float] = field(default_factory=list)


def _over(total: float, capacity: float) -> bool:
    return total > capacity + CAPACITY_RTOL * abs(capacity) + 1e-9


def check_schedule(
    units: Sequence[Mapping],
    arcs: Sequence[tuple[int, int]],
    periods: Sequence[Mapping],
    config: Mapping,
    *,
    reported_npv_usd: float | None = None,
    npv_rtol: float = 1e-12,
) -> CheckResult:
    """Check a schedule against every constraint and recompute its NPV; see the module docstring."""
    violations: list[str] = []
    by_id = {u["id"]: u for u in units}
    mining = list(config["mining_capacity_t"])
    processing = list(config["processing_capacity_t"])
    delta = float(config["discount_rate"])

    if len(periods) > min(len(mining), len(processing)):
        n_caps = min(len(mining), len(processing))
        violations.append(f"period count {len(periods)} exceeds the {n_caps} capacities of the configuration")
    for i, p in enumerate(periods):
        if p["t"] != i + 1:
            violations.append(
                f"period at position {i + 1} is numbered {p['t']}, periods must be numbered 1..n in order"
            )

    first_period: dict[int, int] = {}  # unit id -> first period (1-based) that mines it
    cash_flows: list[float] = []
    for i, p in enumerate(periods):
        t = i + 1
        members = list(p["units"])
        known = []
        for uid in members:
            if uid not in by_id:
                violations.append(f"unknown unit {uid} in period {t}")
                continue
            if uid in first_period:
                violations.append(f"unit {uid} is mined twice (periods {first_period[uid]} and {t})")
            else:
                first_period[uid] = t
            known.append(by_id[uid])
        mined_t = math.fsum(u["ore_t"] + u["waste_t"] for u in known)
        ore_t = math.fsum(u["ore_t"] for u in known)
        if i < len(mining) and _over(mined_t, mining[i]):
            violations.append(f"mining capacity exceeded in period {t}: {mined_t:g} t over {mining[i]:g} t")
        if i < len(processing) and _over(ore_t, processing[i]):
            violations.append(f"processing capacity exceeded in period {t}: {ore_t:g} t over {processing[i]:g} t")
        cash_flows.append(math.fsum(u["value_cents"] / 100.0 for u in known))

    for u, v in arcs:
        if u not in first_period:
            continue  # an unmined unit imposes nothing
        if v not in first_period:
            violations.append(
                f"precedence violated: unit {u} is mined in period {first_period[u]} but unit {v} never is"
            )
        elif first_period[v] > first_period[u]:
            violations.append(
                f"precedence violated: unit {u} (period {first_period[u]}) requires unit {v} (period {first_period[v]})"
            )

    npv = math.fsum(cf / (1.0 + delta) ** (t + 1) for t, cf in enumerate(cash_flows))
    if reported_npv_usd is not None and abs(reported_npv_usd - npv) > npv_rtol * max(abs(npv), abs(reported_npv_usd)):
        violations.append(f"npv reported {reported_npv_usd!r} differs from the recomputed {npv!r}")
    return CheckResult(ok=not violations, violations=violations, npv_usd=npv, cash_flows=cash_flows)
