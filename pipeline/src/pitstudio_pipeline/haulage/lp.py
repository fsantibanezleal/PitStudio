# ruff: noqa: E501
"""The two-stage LP dispatcher (M3; FR-007-19, FR-007-21, FR-007-22).

Upper stage: `solve_dispatch_lp` maximises sum(m * f_p) over the declared loader to destination paths with the loader and dump
capacities, the fleet constraint (Little's law, sum f_p * T_p <= N_T) and optional blend floors, with HiGHS (`highspy`). It returns the
status, the optimum, the flows and the dual value of every constraint, and never raises on hostile numbers.
Lower stage: `LpDispatcher` assigns a free truck to the feasible path with the largest need, need_p = f_p (t - t0) / 3600 - loads_sent_p.
`ManagedLpDispatcher` is what the adapter runs: it solves once at the start, re-solves only when the set of broken trucks or loaders
changes, and falls back to the shortest-processing-time rule when a solve is not optimal.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from .dispatchers import make_dispatcher
from .errors import NoServiceableLoader

INF = float("inf")
_ZERO = 1e-12


@dataclass(frozen=True)
class LpResult:
    status: str
    optimum: float | None = None
    x: list[float] | None = None
    duals: list[float] | None = None


@dataclass(frozen=True)
class DispatchLpResult:
    status: str
    optimum: float | None = None
    flows: dict[int, float] | None = None
    duals: dict[str, float] | None = None


def _finite(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _clean(v: float) -> float:
    return 0.0 if abs(v) < _ZERO else float(v)


def solve_lp(c: Sequence[float], a_ub: Sequence[Sequence[float]], b_ub: Sequence[float]) -> LpResult:
    """Maximise c.x subject to a_ub x <= b_ub and x >= 0 with HiGHS. `duals[i] >= 0` is the shadow price of row i."""
    try:
        n, m = len(c), len(b_ub)
        if n == 0 or len(a_ub) != m or any(len(r) != n for r in a_ub):
            return LpResult("invalid-input")
        if (
            not all(_finite(v) for v in c)
            or not all(_finite(v) for v in b_ub)
            or not all(_finite(v) for r in a_ub for v in r)
        ):
            return LpResult("invalid-input")
    except TypeError:
        return LpResult("invalid-input")
    if m == 0:
        if any(v > 0 for v in c):
            return LpResult("unbounded")
        return LpResult("optimal", 0.0, [0.0] * n, [])

    import highspy

    def build(presolve: str) -> Any:
        h = highspy.Highs()
        h.setOptionValue("output_flag", False)
        h.setOptionValue("presolve", presolve)
        lp = highspy.HighsLp()
        lp.num_col_, lp.num_row_ = n, m
        lp.col_cost_ = [-float(v) for v in c]  # HiGHS minimises
        lp.col_lower_ = [0.0] * n
        lp.col_upper_ = [highspy.kHighsInf] * n
        lp.row_lower_ = [-highspy.kHighsInf] * m
        lp.row_upper_ = [float(v) for v in b_ub]
        start, index, value = [0], [], []
        for row in a_ub:
            for j, v in enumerate(row):
                if v != 0.0:
                    index.append(j)
                    value.append(float(v))
            start.append(len(index))
        lp.a_matrix_.format_ = highspy.MatrixFormat.kRowwise
        lp.a_matrix_.start_, lp.a_matrix_.index_, lp.a_matrix_.value_ = start, index, value
        h.passModel(lp)
        h.run()
        return h

    h = build("choose")
    status = h.getModelStatus()
    if status == highspy.HighsModelStatus.kUnboundedOrInfeasible:
        h = build("off")  # presolve cannot tell the two apart; the plain simplex can
        status = h.getModelStatus()
    if status == highspy.HighsModelStatus.kInfeasible:
        return LpResult("infeasible")
    if status == highspy.HighsModelStatus.kUnbounded:
        return LpResult("unbounded")
    if status != highspy.HighsModelStatus.kOptimal:
        return LpResult("invalid-input")
    sol = h.getSolution()
    x = [max(0.0, _clean(v)) for v in sol.col_value]
    duals = [max(0.0, _clean(-v)) for v in sol.row_dual]
    return LpResult("optimal", _clean(-h.getInfo().objective_function_value), x, duals)


def solve_dispatch_lp(
    paths: Sequence[Mapping[str, Any]],
    loader_caps: Mapping[int, float],
    dump_caps: Mapping[int, float],
    n_trucks: float,
    blend_floors: Sequence[Mapping[str, Any]] = (),
) -> DispatchLpResult:
    """The upper stage in the dispatch form of FR-007-19; the duals are keyed loader:<node>, dump:<node>, fleet, blend:<index>."""
    bad = DispatchLpResult("invalid-input")
    try:
        if not paths or not _finite(n_trucks) or n_trucks < 0:
            return bad
        if any(not _finite(v) or v < 0 for v in loader_caps.values()) or any(
            not _finite(v) or v < 0 for v in dump_caps.values()
        ):
            return bad
        ids = [p["id"] for p in paths]
        if len(set(ids)) != len(ids):
            return bad
        for p in paths:
            if not _finite(p["margin"]) or not _finite(p["trip_time_h"]) or p["trip_time_h"] <= 0:
                return bad
            if p["loader"] not in loader_caps or p["dump"] not in dump_caps:
                return bad
        floors = list(blend_floors)
        for b in floors:
            if not _finite(b["min"]) or not b["terms"]:
                return bad
            if any(not _finite(t["coef"]) or t["loader"] not in loader_caps for t in b["terms"]):
                return bad
    except KeyError, TypeError:
        return bad
    rows: list[list[float]] = []
    rhs: list[float] = []
    names: list[str] = []
    for ld, cap in loader_caps.items():
        rows.append([1.0 if p["loader"] == ld else 0.0 for p in paths])
        rhs.append(float(cap))
        names.append(f"loader:{ld}")
    for dp, cap in dump_caps.items():
        rows.append([1.0 if p["dump"] == dp else 0.0 for p in paths])
        rhs.append(float(cap))
        names.append(f"dump:{dp}")
    rows.append([float(p["trip_time_h"]) for p in paths])
    rhs.append(float(n_trucks))
    names.append("fleet")
    for k, b in enumerate(floors):
        coef: dict[int, float] = {}
        for t in b["terms"]:
            coef[t["loader"]] = coef.get(t["loader"], 0.0) + float(t["coef"])
        rows.append([-coef.get(p["loader"], 0.0) for p in paths])
        rhs.append(-float(b["min"]))
        names.append(f"blend:{k}")
    r = solve_lp([float(p["margin"]) for p in paths], rows, rhs)
    if r.status != "optimal":
        return DispatchLpResult(r.status)
    if r.x is None or r.duals is None or r.optimum is None:
        return DispatchLpResult("invalid-input")
    return DispatchLpResult(
        "optimal", r.optimum, dict(zip(ids, r.x, strict=True)), dict(zip(names, r.duals, strict=True))
    )


class LpDispatcher:
    """The lower stage (FR-007-22): the feasible path with the largest need, ties by the lowest ETA then the lowest path id."""

    name = "lp"

    def __init__(self, paths: Sequence[Mapping[str, Any]], flows: Mapping[int, float], *, t0: float = 0.0) -> None:
        self._paths = sorted(
            ({"id": p["id"], "loader": p["loader"], "dump": p["dump"]} for p in paths), key=lambda p: p["id"]
        )
        self.reset(flows, t0=t0)

    def reset(self, flows: Mapping[int, float], *, t0: float) -> None:
        """Take new flows (loads/h) and count the loads sent from `t0` on."""
        for p in self._paths:
            f = flows.get(p["id"])
            if f is None or not _finite(f) or f < 0:
                raise ValueError(f"the flow of path {p['id']} is missing, negative or not finite: {f!r}")
        self._flows = {p["id"]: float(flows[p["id"]]) for p in self._paths}
        self.t0 = float(t0)
        self.loads_sent: dict[int, int] = {p["id"]: 0 for p in self._paths}

    def next_loader(self, truck: Any, mine: Any) -> int:
        digging = {lv.node_id: lv.diggable for lv in mine.loaders}
        best: tuple[float, float, int] | None = None
        chosen: dict[str, Any] | None = None
        for p in self._paths:
            eta = mine.eta_s.get((truck.truck_id, p["loader"]), INF)
            if not digging.get(p["loader"], False) or not math.isfinite(eta):
                continue
            need = self._flows[p["id"]] * (mine.now - self.t0) / 3600.0 - self.loads_sent[p["id"]]
            key = (-need, eta, p["id"])
            if best is None or key < best:
                best, chosen = key, p
        if chosen is None:
            raise NoServiceableLoader("every loader is masked for this truck")
        self.loads_sent[chosen["id"]] += 1
        return chosen["loader"]

    def next_dump(self, truck: Any, mine: Any, *, from_loader: int | None = None) -> int:
        if from_loader is not None:
            for p in self._paths:
                if p["loader"] == from_loader:
                    return p["dump"]
        return mine.dumps[0]


class ManagedLpDispatcher:
    """The LP dispatcher of a run: one solve at the start, a re-solve only when a truck or a loader changes availability, SPTF fallback.

    `plan` holds paths (id, loader, dump, margin, trip_time_h), loader_caps, dump_caps, n_trucks, blend_floors and `destinations`
    (loader to declared dump). `lp_status` is the record of the trace header: the status of the first solve that was not optimal, else "optimal".
    """

    name = "lp"

    def __init__(self, plan: Mapping[str, Any]) -> None:
        self._plan = plan
        self._sptf = make_dispatcher("sptf", destinations=plan["destinations"])
        self._down_trucks: dict[int, float] = {}
        self._down_loaders: dict[int, float] = {}
        self._state: tuple[frozenset[int], frozenset[int]] | None = None
        self._lp: LpDispatcher | None = None
        self._last: DispatchLpResult | None = None
        self.status = "optimal"
        self.fallback = "none"
        self.solves = 0
        self._solve(0.0, frozenset(), frozenset())

    @property
    def lp_status(self) -> dict[str, str]:
        return {"status": self.status, "fallback": self.fallback}

    def note_down(self, kind: str, ident: int, until_s: float) -> None:
        """A truck or loader is broken until `until_s` (called when a breakdown starts)."""
        (self._down_trucks if kind == "truck" else self._down_loaders)[ident] = until_s

    def _solve(self, now: float, trucks: frozenset[int], loaders: frozenset[int]) -> None:
        plan = self._plan
        self.solves += 1
        self._state = (trucks, loaders)
        res = solve_dispatch_lp(
            plan["paths"],
            {n: (0.0 if n in loaders else c) for n, c in plan["loader_caps"].items()},
            plan["dump_caps"],
            float(max(0, plan["n_trucks"] - len(trucks))),
            plan["blend_floors"],
        )
        if res.status != "optimal":
            if self.fallback == "none":
                self.status, self.fallback = res.status, "sptf"
            return
        self._last = res
        if self._lp is None:
            self._lp = LpDispatcher(plan["paths"], res.flows, t0=now)
        else:
            self._lp.reset(res.flows, t0=now)

    def _refresh(self, now: float) -> None:
        if self.fallback != "none":
            return
        trucks = frozenset(k for k, u in self._down_trucks.items() if u > now)
        loaders = frozenset(k for k, u in self._down_loaders.items() if u > now)
        if (trucks, loaders) == self._state:
            return
        if self._flows_stay_optimal(trucks, loaders):
            self._state = (trucks, loaders)  # exactly optimal still: no solve needed
            return
        self._solve(now, trucks, loaders)

    def _flows_stay_optimal(self, trucks: frozenset[int], loaders: frozenset[int]) -> bool:
        """True when only the fleet size changed and the last optimum is still optimal: a smaller fleet that still carries the flows
        (the feasible set shrank but kept the optimum), or a larger one while the fleet row had a zero dual (strong duality)."""
        last = self._last
        if last is None or self._state is None or loaders != self._state[1]:
            return False
        plan = self._plan
        n_new = max(0, plan["n_trucks"] - len(trucks))
        n_old = max(0, plan["n_trucks"] - len(self._state[0]))
        used = sum(p["trip_time_h"] * last.flows[p["id"]] for p in plan["paths"])
        if n_new <= n_old:
            return used <= n_new + 1e-9
        return last.duals["fleet"] <= 1e-12

    def next_loader(self, truck: Any, mine: Any) -> int:
        self._refresh(mine.now)
        if self.fallback != "none" or self._lp is None:
            return self._sptf.next_loader(truck, mine)
        return self._lp.next_loader(truck, mine)

    def next_dump(self, truck: Any, mine: Any, *, from_loader: int | None = None) -> int:
        return self._sptf.next_dump(truck, mine, from_loader=from_loader)
