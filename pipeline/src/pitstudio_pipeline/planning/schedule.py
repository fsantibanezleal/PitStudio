"""Bench-phase units and the HiGHS time-indexed schedule (FR-017-18, FR-017-28, M18).

A unit is the set of blocks of one pushback on one bench. With binary x[u, t] (unit u mined in period t = 1 .. T),
mining capacity M_t, processing capacity P_t and discount rate delta the program is

    max   sum_t sum_u cf_u x[u, t] / (1 + delta)^t
    s.t.  sum_t x[u, t] <= 1                                   (a unit is mined at most once)
          x[u, t] <= sum_{tau <= t} x[v, tau]   for u requires v   (v is mined in the same or an earlier period)
          sum_u (ore_u + waste_u) x[u, t] <= M_t,   sum_u ore_u x[u, t] <= P_t

with cf_u = value_cents / 100 USD. The reported NPV is recomputed from the returned schedule (exactly rounded
summation), not read from the solver objective.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

import numpy as np

MAX_PERIODS = 50
MAX_BINARIES = 200_000
MAX_GAP = 1e-4
LAMBDA_MAX = 2.0
CAPACITY_MARGIN = (
    1e-6  # relative capacity margin of the retry when a solution overshoots a capacity by solver tolerance
)


class PlanConfigError(ValueError):
    """A shell or schedule configuration that is rejected before solving; the message names the offending key."""

    def __init__(self, key: str, reason: str) -> None:
        self.key = key
        self.reason = reason
        super().__init__(f"{key}: {reason}")


def _finite(x: object) -> bool:
    return isinstance(x, (int, float, np.integer, np.floating)) and not isinstance(x, bool) and math.isfinite(x)


def _capacities(config: Mapping, key: str, periods: int) -> None:
    if key not in config:
        raise PlanConfigError(key, "is missing")
    caps = config[key]
    if not isinstance(caps, (list, tuple)) or len(caps) != periods:
        raise PlanConfigError(key, f"needs one capacity per period ({periods})")
    for c in caps:
        if not _finite(c) or c <= 0:
            raise PlanConfigError(key, f"every capacity must be a finite number > 0, got {c!r}")


def validate_plan_config(config: Mapping, *, n_units: int | None = None) -> None:
    """Reject a shell or schedule configuration before solving (FR-017-28); returns None for a valid one."""
    for key in ("lambdas", "t_min_t", "periods", "discount_rate", "time_limit_s", "mip_rel_gap"):
        if key not in config:
            raise PlanConfigError(key, "is missing")
    lambdas = config["lambdas"]
    if not isinstance(lambdas, (list, tuple)) or not lambdas:
        raise PlanConfigError("lambdas", "the revenue-factor grid is empty")
    if any(not _finite(x) or not 0 < x <= LAMBDA_MAX for x in lambdas):
        raise PlanConfigError("lambdas", f"every revenue factor must be a finite number in (0, {LAMBDA_MAX:g}]")
    if any(b <= a for a, b in itertools.pairwise(lambdas)):
        raise PlanConfigError("lambdas", "the revenue-factor grid must be strictly increasing")
    if not _finite(config["t_min_t"]) or config["t_min_t"] <= 0:
        raise PlanConfigError("t_min_t", f"must be a finite number > 0, got {config['t_min_t']!r}")
    periods = config["periods"]
    if isinstance(periods, bool) or not isinstance(periods, (int, np.integer)) or not 1 <= periods <= MAX_PERIODS:
        raise PlanConfigError("periods", f"must be an integer in [1, {MAX_PERIODS}], got {periods!r}")
    _capacities(config, "mining_capacity_t", int(periods))
    _capacities(config, "processing_capacity_t", int(periods))
    rate = config["discount_rate"]
    if not _finite(rate) or not 0 <= rate < 1:
        raise PlanConfigError("discount_rate", f"must be a finite number in [0, 1), got {rate!r}")
    limit = config["time_limit_s"]
    if not _finite(limit) or limit <= 0:
        raise PlanConfigError("time_limit_s", f"must be a finite number > 0, got {limit!r}")
    gap = config["mip_rel_gap"]
    if not _finite(gap) or not 0 <= gap <= MAX_GAP:
        raise PlanConfigError("mip_rel_gap", f"must be a finite number in [0, {MAX_GAP:g}], got {gap!r}")
    if n_units is not None and n_units * int(periods) > MAX_BINARIES:
        raise PlanConfigError("binaries", f"{n_units} units x {periods} periods exceed {MAX_BINARIES} binary variables")


# ----------------------------------------------------------------------------------------------------------------------
# Units
# ----------------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class UnitSet:
    units: list[dict]
    arcs: list[tuple[int, int]]  # (u, v): unit u requires unit v


def build_units(
    pushback: np.ndarray,
    level: np.ndarray,
    tonnage: np.ndarray,
    is_ore: np.ndarray,
    value_cents: np.ndarray,
    *,
    block_arcs: np.ndarray | None = None,
) -> UnitSet:
    """Group the blocks of the pit by (pushback, bench) into units and derive the precedence between them.

    `pushback` is the pushback index of each block (-1 outside the pit) and `level` its bench. Units are ordered by
    pushback, then bench from the top (highest level first). A unit requires the unit above it in the same pushback and
    the same bench in the previous pushback (FR-017-18); where the pushback has no unit on the next bench up, or the
    previous pushback none on this bench, the nearest existing one is used. `block_arcs` (rows "block i requires block
    j") adds the arcs between units that the block precedence implies, which makes the unit precedence a superset of
    the block precedence.
    """
    pb = np.asarray(pushback, dtype=np.int64)
    lv = np.asarray(level, dtype=np.int64)
    t = np.asarray(tonnage, dtype=np.float64)
    ore = np.asarray(is_ore, dtype=bool)
    cents = np.asarray(value_cents, dtype=np.int64)
    inside = pb >= 0
    keys = sorted({(int(p), int(b)) for p, b in zip(pb[inside], lv[inside], strict=True)}, key=lambda k: (k[0], -k[1]))
    index = {k: i for i, k in enumerate(keys)}
    units: list[dict] = []
    for p, b in keys:
        sel = inside & (pb == p) & (lv == b)
        units.append(
            {
                "id": index[(p, b)],
                "pushback": p,
                "bench": b,
                "ore_t": float(t[sel & ore].sum()),
                "waste_t": float(t[sel & ~ore].sum()),
                "value_cents": int(cents[sel].sum()),
            }
        )
    arcs: set[tuple[int, int]] = set()
    for p, b in keys:
        u = index[(p, b)]
        above = [bb for (pp, bb) in keys if pp == p and bb > b]
        if above:
            arcs.add((u, index[(p, min(above))]))
        for q in range(p - 1, -1, -1):  # the nearest previous pushback that has this bench
            if (q, b) in index:
                arcs.add((u, index[(q, b)]))
                break
    if block_arcs is not None and len(block_arcs):
        arr = np.asarray(block_arcs, dtype=np.int64).reshape(-1, 2)
        unit_of = np.full(pb.size, -1, dtype=np.int64)
        for (p, b), i in index.items():
            unit_of[inside & (pb == p) & (lv == b)] = i
        pairs = np.unique(np.stack([unit_of[arr[:, 0]], unit_of[arr[:, 1]]], axis=1), axis=0)
        arcs.update((int(u), int(v)) for u, v in pairs if u >= 0 and v >= 0 and u != v)
    return UnitSet(units=units, arcs=sorted(arcs))


# ----------------------------------------------------------------------------------------------------------------------
# The program and its solver
# ----------------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class MilpProblem:
    """min c x subject to row_lower <= A x <= row_upper, x binary; A is row-wise CSR (start, index, value)."""

    c: np.ndarray
    start: np.ndarray
    index: np.ndarray
    value: np.ndarray
    row_lower: np.ndarray
    row_upper: np.ndarray


@dataclass(frozen=True)
class MilpOutcome:
    status: str  # optimal | time-limit | infeasible | unbounded | error
    x: np.ndarray | None
    gap: float | None
    solver: dict


Backend = Callable[[MilpProblem, float, float], MilpOutcome]  # (problem, time_limit_s, mip_rel_gap)


@dataclass
class Schedule:
    status: str
    npv_usd: float | None
    gap: float | None
    binaries: int
    time_limit_s: float
    solver: dict
    periods: list[dict] = field(default_factory=list)

    def as_document(self) -> dict:
        """The `schedule` object of DC-017-03."""
        return {
            "solver": dict(self.solver),
            "status": self.status,
            "binaries": self.binaries,
            "gap": self.gap,
            "npv_usd": self.npv_usd,
            "periods": self.periods,
        }


def build_problem(
    units: Sequence[Mapping], arcs: Sequence[tuple[int, int]], config: Mapping, *, margin: float = 0.0
) -> MilpProblem:
    """The time-indexed program, with each capacity row divided by its capacity (a right-hand side of 1 - margin)."""
    n, periods = len(units), int(config["periods"])
    rate = float(config["discount_rate"])
    mining, processing = config["mining_capacity_t"], config["processing_capacity_t"]
    cols = n * periods
    cf = np.array([u["value_cents"] / 100.0 for u in units], dtype=np.float64)
    disc = np.array([(1.0 + rate) ** -(t + 1) for t in range(periods)])
    c = -(cf[:, None] * disc[None, :]).reshape(cols)  # minimise the negated NPV
    rows: list[tuple[list[int], list[float]]] = []
    lower: list[float] = []
    upper: list[float] = []

    def add(idx: list[int], val: list[float], lo: float, hi: float) -> None:
        rows.append((idx, val))
        lower.append(lo)
        upper.append(hi)

    var = lambda u, t: u * periods + t  # noqa: E731
    for u in range(n):
        add([var(u, t) for t in range(periods)], [1.0] * periods, -math.inf, 1.0)
    for u, v in arcs:
        for t in range(periods):
            # cumulative form: mined(u) by t implies mined(v) by t; the same integer points as x[u, t] <= sum x[v, tau]
            # (the per-period rows summed over tau <= t give it) and a tighter relaxation
            add(
                [var(u, tau) for tau in range(t + 1)] + [var(v, tau) for tau in range(t + 1)],
                [1.0] * (t + 1) + [-1.0] * (t + 1),
                -math.inf,
                0.0,
            )
    for t in range(periods):
        add(
            [var(u, t) for u in range(n)],
            [(units[u]["ore_t"] + units[u]["waste_t"]) / mining[t] for u in range(n)],
            -math.inf,
            1.0 - margin,
        )
        add(
            [var(u, t) for u in range(n)],
            [units[u]["ore_t"] / processing[t] for u in range(n)],
            -math.inf,
            1.0 - margin,
        )
    start = np.zeros(len(rows) + 1, dtype=np.int32)
    index: list[int] = []
    value: list[float] = []
    for r, (idx, val) in enumerate(rows):
        index.extend(idx)
        value.extend(val)
        start[r + 1] = len(index)
    return MilpProblem(
        c=c,
        start=start,
        index=np.asarray(index, dtype=np.int32),
        value=np.asarray(value, dtype=np.float64),
        row_lower=np.asarray(lower, dtype=np.float64),
        row_upper=np.asarray(upper, dtype=np.float64),
    )


def highs_backend(problem: MilpProblem, time_limit_s: float, mip_rel_gap: float) -> MilpOutcome:
    """Solve with HiGHS (highspy), one thread, all-zero start (the empty schedule is always feasible)."""
    import highspy

    h = highspy.Highs()
    h.setOptionValue("output_flag", False)
    h.setOptionValue("threads", 1)
    h.setOptionValue("random_seed", 0)
    h.setOptionValue("time_limit", float(time_limit_s))
    h.setOptionValue("mip_rel_gap", float(mip_rel_gap))
    h.setOptionValue("mip_abs_gap", 0.0)
    n_cols = problem.c.size
    lp = highspy.HighsLp()
    lp.num_col_, lp.num_row_ = n_cols, problem.row_lower.size
    lp.col_cost_ = problem.c
    lp.col_lower_, lp.col_upper_ = np.zeros(n_cols), np.ones(n_cols)
    inf = highspy.kHighsInf
    lp.row_lower_ = np.where(np.isinf(problem.row_lower), -inf, problem.row_lower)
    lp.row_upper_ = np.where(np.isinf(problem.row_upper), inf, problem.row_upper)
    lp.a_matrix_.format_ = highspy.MatrixFormat.kRowwise
    lp.a_matrix_.start_, lp.a_matrix_.index_, lp.a_matrix_.value_ = problem.start, problem.index, problem.value
    lp.integrality_ = [highspy.HighsVarType.kInteger] * n_cols
    h.passModel(lp)
    zero = highspy.HighsSolution()
    zero.col_value = [0.0] * n_cols
    h.setSolution(zero)
    h.run()
    solver = {"name": "highs", "version": h.version()}
    model = h.getModelStatus()
    info = h.getInfo()
    if model in (highspy.HighsModelStatus.kOptimal, highspy.HighsModelStatus.kTimeLimit):
        gap = float(info.mip_gap)
        gap = 1.0 if not math.isfinite(gap) else min(max(gap, 0.0), 1.0)
        x = np.asarray(h.getSolution().col_value, dtype=np.float64)
        status = "optimal" if model == highspy.HighsModelStatus.kOptimal else "time-limit"
        return MilpOutcome(status, x, gap, solver)
    if model == highspy.HighsModelStatus.kInfeasible:
        return MilpOutcome("infeasible", None, None, solver)
    if model in (highspy.HighsModelStatus.kUnbounded, highspy.HighsModelStatus.kUnboundedOrInfeasible):
        return MilpOutcome("unbounded", None, None, solver)
    return MilpOutcome("error", None, None, solver)


def _periods(units: Sequence[Mapping], x: np.ndarray, periods: int) -> list[dict]:
    grid = (x.reshape(len(units), periods) > 0.5) if len(units) else np.zeros((0, periods), dtype=bool)
    out = []
    for t in range(periods):
        members = [units[u] for u in np.flatnonzero(grid[:, t])]
        ids = [int(u["id"]) for u in members]
        ore = math.fsum(u["ore_t"] for u in members)
        waste = math.fsum(u["waste_t"] for u in members)
        out.append(
            {
                "t": t + 1,
                "units": ids,
                "mined_t": ore + waste,
                "ore_t": ore,
                "cash_flow_usd": math.fsum(u["value_cents"] / 100.0 for u in members),
                "strip_ratio": waste / ore if ore > 0 else None,
            }
        )
    return out


def _overshoots(plan: Sequence[Mapping], config: Mapping) -> bool:
    """A period over its mining or processing capacity by more than float64 summation error."""
    for p, m_cap, p_cap in zip(plan, config["mining_capacity_t"], config["processing_capacity_t"], strict=True):
        if p["mined_t"] > m_cap * (1 + 1e-12) or p["ore_t"] > p_cap * (1 + 1e-12):
            return True
    return False


def solve_schedule(units: object, config: Mapping, *, solver: Backend | None = None) -> Schedule:
    """Validate the configuration, solve the program and return the schedule with its recomputed NPV.

    `units` is anything with `.units` and `.arcs` (a `UnitSet`). A rejected configuration raises `PlanConfigError`
    before the backend is called.
    """
    unit_list: list[dict] = list(units.units)  # type: ignore[attr-defined]
    arcs: list[tuple[int, int]] = list(units.arcs)  # type: ignore[attr-defined]
    validate_plan_config(config, n_units=len(unit_list))
    periods = int(config["periods"])
    binaries = len(unit_list) * periods
    limit = float(config["time_limit_s"])
    backend = solver or highs_backend
    outcome = backend(build_problem(unit_list, arcs, config), limit, float(config["mip_rel_gap"]))
    if outcome.x is None:
        return Schedule(outcome.status, None, None, binaries, limit, outcome.solver, [])
    plan = _periods(unit_list, outcome.x, periods)
    if _overshoots(plan, config):  # a solution within the solver's feasibility tolerance but over a capacity: retry
        outcome = backend(
            build_problem(unit_list, arcs, config, margin=CAPACITY_MARGIN), limit, float(config["mip_rel_gap"])
        )
        if outcome.x is None:
            return Schedule(outcome.status, None, None, binaries, limit, outcome.solver, [])
        plan = _periods(unit_list, outcome.x, periods)
    npv = math.fsum(p["cash_flow_usd"] / (1.0 + float(config["discount_rate"])) ** p["t"] for p in plan)
    return Schedule(outcome.status, npv, outcome.gap, binaries, limit, outcome.solver, plan)
