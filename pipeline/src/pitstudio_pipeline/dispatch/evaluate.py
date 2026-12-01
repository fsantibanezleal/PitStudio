# ruff: noqa: E501
"""Paired evaluation of dispatchers in the reference engine (`s50_evaluate`; FR-007-28, FR-007-29, FR-007-30, FR-007-46, FR-007-47, FR-000-05).

Per seed and dispatcher a row of KPIs; per learned-versus-baseline pair the paired differences in t/h, the paired-t 95 % interval and the
verdict. A result is called better only when the interval of the difference excludes 0, otherwise no significant difference; fewer than 30
paired seeds, arms with different seed sets or a non-finite difference give `insufficient-evidence` and no output says better.
"""

from __future__ import annotations

import copy
import math
from collections.abc import Mapping, Sequence
from typing import Any

import numpy as np
from scipy import stats

from ..haulage.errors import SeedLeak  # noqa: F401  (raised through check_seed_leak)
from .seeds import check_seed_leak
from .seeds import test_seeds as preregistered_seeds

MIN_PAIRS = 30
LEARNED = ("ppo", "attention")
BASELINES = ("fixed", "nearest", "sptf", "sq", "lp")
DISPATCHERS = (*BASELINES, "ppo", "attention")
_REASONS = ("fewer-than-30-pairs", "seed-sets-differ", "non-finite-difference")


def _is_int(x: Any) -> bool:
    return isinstance(x, int) and not isinstance(x, bool)


def _fleet(fleet_size: Any) -> int:
    if not _is_int(fleet_size) or not 1 <= fleet_size <= 400:
        raise ValueError(f"fleet_size must be an integer in [1, 400], got {fleet_size!r}")
    return fleet_size


def _arm(arm: Mapping, name: str) -> dict[int, float]:
    if not isinstance(arm, Mapping) or not arm:
        raise ValueError(f"the {name} arm must be a non-empty mapping seed -> t/h")
    out: dict[int, float] = {}
    for seed, v in arm.items():
        if not _is_int(seed):
            raise TypeError(f"seeds are integers, got {seed!r} in the {name} arm")
        if not 0 <= seed < 2**63:
            raise ValueError(f"seed {seed} is outside [0, 2^63)")
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise TypeError(f"t/h must be a number, got {v!r} for seed {seed} in the {name} arm")
        if math.isfinite(v) and v < 0:
            raise ValueError(f"t/h cannot be negative: {v!r} for seed {seed} in the {name} arm")
        out[seed] = float(v)
    return out


def paired_comparison(
    learned_th: Mapping[int, float], baseline_th: Mapping[int, float], *, learned: str, baseline: str, fleet_size: int
) -> dict[str, Any]:
    """The `$defs/comparison` object of one learned-versus-baseline pair at one fleet size."""
    if not isinstance(learned, str) or learned not in LEARNED:
        raise ValueError(f"learned must be one of {LEARNED}")
    if not isinstance(baseline, str) or baseline not in (*BASELINES, "ppo") or baseline == learned:
        raise ValueError(f"baseline must be one of {(*BASELINES, 'ppo')} and differ from learned")
    fleet_size = _fleet(fleet_size)
    a, b = _arm(learned_th, "learned"), _arm(baseline_th, "baseline")
    common = sorted(set(a) & set(b))
    diffs = {s: a[s] - b[s] for s in common}
    finite = [s for s in common if math.isfinite(diffs[s])]
    n = len(finite)
    reason = None
    if not set(a) <= set(b):
        reason = "seed-sets-differ"  # the learned arm reports seeds the baseline was not run on
    elif len(finite) < len(common):
        reason = "non-finite-difference"
    elif n < MIN_PAIRS:
        reason = "fewer-than-30-pairs"
    out: dict[str, Any] = {
        "learned": learned,
        "baseline": baseline,
        "fleet_size": fleet_size,
        "n_pairs": n,
        "differences": [{"seed": s, "diff_t_per_h": diffs[s]} for s in finite],
        "status": "complete" if n >= MIN_PAIRS else "partial",
        "seeds_present": n,
        "seeds_missing": max(0, MIN_PAIRS - n),
    }
    if reason is not None:
        out.update(
            mean_diff_t_per_h=None,
            sd_diff_t_per_h=None,
            t_crit=None,
            ci95=None,
            verdict="insufficient-evidence",
            reason=reason,
        )
        return out
    d = np.array([diffs[s] for s in finite], dtype=np.float64)
    mean, sd = float(d.mean()), float(d.std(ddof=1))
    t_crit = float(stats.t.ppf(0.975, n - 1))
    half = t_crit * sd / math.sqrt(n)
    low, high = mean - half, mean + half
    verdict = "learned-better" if low > 0 else "baseline-better" if high < 0 else "no-significant-difference"
    out.update(
        mean_diff_t_per_h=mean,
        sd_diff_t_per_h=sd,
        t_crit=t_crit,
        ci95={"low_t_per_h": low, "high_t_per_h": high},
        verdict=verdict,
    )
    return out


def row_from_kpis(kpis: dict, *, seed: int, dispatcher: str, fleet_size: int) -> dict[str, Any]:
    """A `$defs/row` from a `compute_kpis` result; a run without production has no row."""
    if not isinstance(dispatcher, str) or dispatcher not in DISPATCHERS:
        raise ValueError(f"dispatcher must be one of {DISPATCHERS}, got {dispatcher!r}")
    if not _is_int(seed) or not 0 <= seed < 2**63:
        raise ValueError(f"seed must be an integer in [0, 2^63), got {seed!r}")
    fleet_size = _fleet(fleet_size)
    f = kpis["fleet"]
    values = {
        "production_t_per_h": f["production_tph"],
        "queue_time_mean_min": f["queue_loader_min"]["mean"],
        "loader_utilisation_frac": f["loader_utilisation"],
        "match_factor": f["match_factor"],
        "truck_hours_per_kt": f["truck_h_per_kt"],
        "loader_hours_per_kt": f["loader_h_per_kt"],
    }
    for k, v in values.items():
        if v is None or isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0:
            raise ValueError(f"{k} is {v!r}: a run without production or with a non-finite or negative KPI has no row")
    if values["loader_utilisation_frac"] > 1.0:
        raise ValueError(f"loader utilisation {values['loader_utilisation_frac']!r} is above 1")
    return {
        "seed": seed,
        "dispatcher": dispatcher,
        "fleet_size": fleet_size,
        **{k: float(v) for k, v in values.items()},
    }


def assemble_table(
    rows: Sequence[dict],
    *,
    id: str,
    recipe: str,
    engine: dict,
    scenarios: Sequence[dict],
    test_seeds: Sequence[int],
    honesty: dict,
    fixture: bool = False,
) -> dict[str, Any]:
    """The whole `dispatch-eval` document: the rows as given and every learned-versus-baseline comparison per fleet size."""
    rows = list(rows)
    if not rows:
        raise ValueError("an evaluation table needs at least one row")
    arms: dict[tuple[int, str], dict[int, float]] = {}
    for r in rows:
        key = (r["fleet_size"], r["dispatcher"])
        if r["seed"] in arms.setdefault(key, {}):
            raise ValueError(
                f"duplicate row for seed {r['seed']}, dispatcher {r['dispatcher']}, fleet size {r['fleet_size']}"
            )
        arms[key][r["seed"]] = r["production_t_per_h"]
    comparisons = []
    for fleet in sorted({k[0] for k in arms}):
        for learned in LEARNED:
            if (fleet, learned) not in arms:
                continue
            others = [*BASELINES, *(["ppo"] if learned == "attention" else [])]
            comparisons.extend(
                paired_comparison(arms[fleet, learned], arms[fleet, b], learned=learned, baseline=b, fleet_size=fleet)
                for b in others
                if (fleet, b) in arms
            )
    table = {
        "schema_version": "1.0",
        "id": id,
        "recipe": recipe,
        "engine": engine,
        "mode": "traffic",
        "variate_profile": "engine",
        "primary_metric": "production_t_per_h",
        "ci_method": "paired-t",
        "ci_level": 0.95,
        "min_pairs": MIN_PAIRS,
        "scenarios": list(scenarios),
        "test_seeds": list(test_seeds),
        "rows": rows,
        "comparisons": comparisons,
        "honesty": honesty,
    }
    if fixture:
        table["fixture"] = True
    return table


def guard_seeds(train_seeds: Sequence[int], val_seeds: Sequence[int], tests: Sequence[int] | None = None) -> None:
    """The guard of `s50_evaluate`: a training or validation seed in the pre-registered test set refuses the run (FR-007-28)."""
    check_seed_leak(train_seeds, val_seeds, list(tests) if tests is not None else preregistered_seeds(30))


def publish_table(table: dict, *, fixture: bool = False) -> dict:
    """The table as it may be published: a copy; for a fixture the copy says `fixture: true` and carries no comparison (FR-007-46)."""
    if not isinstance(fixture, bool):
        raise TypeError("fixture must be a bool")
    out = copy.deepcopy(table)
    if fixture:
        out["fixture"] = True
        out["comparisons"] = []
    return out
