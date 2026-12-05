"""E1 life-of-mine schedule: bench-phase units from the pushbacks, the HiGHS schedule, its independent check and the
haul distance per period on the road network of the A1 pit design (FR-017-18..22, M18).

The schedule is a scenario, not a forecast: the capacities and the discount rate are declared in the recipe. The
deposit is a seeded synthetic `oreblocks` deposit. The haul distance is the in-pit one-way distance from the bench to
the pit exit along the road of the A1 pit design (a design-code network of the Bingham pit, not a simulation): each
bench of the synthetic pit is placed on that road at the same depth below the rim.
"""

from __future__ import annotations

import hashlib
import heapq
import json
import math
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from pitstudio.planning.checker import CheckResult, check_schedule
from pitstudio.planning.outputs import routing_handoff
from pitstudio_pipeline.planning.schedule import Schedule, UnitSet, build_units, solve_schedule

MILLION = 1e6

SCHEDULE_LABEL = (
    "calibrated synthetic: a scenario schedule (declared capacities and discount rate) on a seeded oreblocks deposit, "
    "not a forecast and not validated against a real mine"
)
HAUL_LABEL = (
    "in-pit one-way haul along the road of the A1 pit design (Bingham, design-code network), the benches of the "
    "synthetic pit placed on it at the same depth below the rim; a design distance, not a simulation"
)


@dataclass(frozen=True)
class HaulProfile:
    """One-way road distance to the pit exit as a function of the depth below the rim."""

    depth_m: np.ndarray  # increasing
    distance_m: np.ndarray  # non-decreasing
    nodes: int
    edges: int

    def distance_at(self, depth_m: np.ndarray) -> np.ndarray:
        d = np.asarray(depth_m, dtype=np.float64)
        if d.size and (d.min() < self.depth_m[0] - 1e-9 or d.max() > self.depth_m[-1] + 1e-9):
            raise ValueError(
                f"a bench depth in [{d.min():g}, {d.max():g}] m lies outside the road ({self.depth_m[-1]:g} m deep)"
            )
        return np.interp(d, self.depth_m, self.distance_m)


def haul_profile(geo: Mapping) -> HaulProfile:
    """Dijkstra from the exit node over the edge lengths, then the shortest distance at each node depth."""
    feats = geo["features"]
    nodes = {f["id"]: f["geometry"]["coordinates"] for f in feats if f["properties"]["kind"] == "node"}
    edges = [f["properties"] for f in feats if f["properties"]["kind"] == "edge"]
    adj: dict[str, list[tuple[str, float]]] = {}
    for e in edges:
        adj.setdefault(e["from"], []).append((e["to"], float(e["length_m"])))
        adj.setdefault(e["to"], []).append((e["from"], float(e["length_m"])))
    exit_node = geo["exit_node"]
    dist = {exit_node: 0.0}
    heap = [(0.0, exit_node)]
    while heap:
        d, u = heapq.heappop(heap)
        if d > dist[u]:
            continue
        for v, w in adj.get(u, []):
            if d + w < dist.get(v, math.inf):
                dist[v] = d + w
                heapq.heappush(heap, (d + w, v))
    z0 = nodes[exit_node][2]
    best: dict[float, float] = {}
    for nid, d in dist.items():
        depth = round(z0 - nodes[nid][2], 6)
        best[depth] = min(best.get(depth, math.inf), d)
    depths = np.array(sorted(best))
    distances = np.array([best[k] for k in sorted(best)])
    if (np.diff(distances) < 0).any():
        raise ValueError("the road distance to the exit does not grow with depth: the profile is not a ramp")
    return HaulProfile(depths, distances, len(nodes), len(edges))


def unreached_precedence(units: UnitSet, pb: np.ndarray, lv: np.ndarray, block_arcs: np.ndarray) -> int:
    """Unit pairs implied by the block precedence that the unit arcs do not imply, even transitively."""
    n = len(units.units)
    reach = np.eye(n, dtype=bool)
    for u, v in units.arcs:
        reach[u, v] = True
    for k in range(n):  # Warshall closure of "u requires v"
        reach |= reach[:, [k]] & reach[[k], :]
    unit_of = np.full(pb.size, -1, dtype=np.int64)
    for u in units.units:
        unit_of[(pb == u["pushback"]) & (lv == u["bench"])] = u["id"]
    ui, uj = unit_of[block_arcs[:, 0]], unit_of[block_arcs[:, 1]]
    both = (ui >= 0) & (uj >= 0)
    pairs = np.unique(np.stack([ui[both], uj[both]], axis=1), axis=0)
    return int(sum(1 for u, v in pairs if not reach[u, v]))


def plan_schedule(
    *,
    tonnage: np.ndarray,
    grade: np.ndarray,
    block_arcs: np.ndarray,
    dims: Sequence[int],
    block_size_m: Sequence[float],
    pushback_masks: Sequence[np.ndarray],
    ore_final: np.ndarray,
    value_cents: np.ndarray,
    config: Mapping,
    haul: HaulProfile | None,
    clock: Any = time,
) -> dict:
    """Units, schedule, independent check and the per-period figures; raises when the checker refuses the schedule."""
    nx, ny, nz = dims
    dz = float(block_size_m[2])
    pb = np.full(tonnage.size, -1, dtype=np.int64)
    for k, mask in enumerate(pushback_masks):
        pb[np.asarray(mask, dtype=bool)] = k
    lv = np.arange(tonnage.size, dtype=np.int64) // (nx * ny)  # block index = (iz * ny + iy) * nx + ix
    units = build_units(pb, lv, tonnage, ore_final, value_cents)
    uncovered = unreached_precedence(units, pb, lv, block_arcs)
    if uncovered:  # the spec rule is not enough for this deposit: add the arcs the block precedence implies
        units = build_units(pb, lv, tonnage, ore_final, value_cents, block_arcs=block_arcs)
    t0 = clock.perf_counter()
    schedule = solve_schedule(units, config)
    wall_s = clock.perf_counter() - t0
    if schedule.npv_usd is None:
        raise RuntimeError(f"the scheduler returned status {schedule.status!r} and no schedule")
    check = check_schedule(
        units.units, units.arcs, schedule.periods, config, reported_npv_usd=schedule.npv_usd, npv_rtol=1e-9
    )
    if not check.ok:
        raise RuntimeError(f"the independent checker refuses the schedule: {check.violations}")
    detail = _period_detail(units, schedule, config, pb, lv, tonnage, grade, ore_final, nz, dz, haul)
    return {
        "units": units,
        "schedule": schedule,
        "check": check,
        "detail": detail,
        "wall_s": wall_s,
        "unit_arcs_added_for_block_precedence": bool(uncovered),
        "block_precedence_pairs_not_implied_by_the_spec_rule": uncovered,
    }


def _period_detail(
    units: UnitSet,
    schedule: Schedule,
    config: Mapping,
    pb: np.ndarray,
    lv: np.ndarray,
    tonnage: np.ndarray,
    grade: np.ndarray,
    ore_final: np.ndarray,
    nz: int,
    dz: float,
    haul: HaulProfile | None,
) -> list[dict]:
    rate = float(config["discount_rate"])
    hand = {p["t"]: p["units"] for p in routing_handoff({"units": units.units, "schedule": schedule.as_document()})}
    cumulative = 0.0
    out = []
    for p in schedule.periods:
        members = hand[p["t"]]
        mined = p["mined_t"]
        metal_t = ore_t = depth_t = dist_t = 0.0
        for m in members:
            sel = (pb == m["pushback"]) & (lv == m["bench"])
            ore_sel = sel & ore_final
            metal_t += float((tonnage[ore_sel] * grade[ore_sel]).sum())
            ore_t += float(tonnage[ore_sel].sum())
            depth = (nz - m["bench"] - 0.5) * dz  # depth of the bench centre below the rim
            tonnes = m["ore_t"] + m["waste_t"]
            depth_t += depth * tonnes
            if haul is not None:
                d_m = float(haul.distance_at(np.array([depth]))[0])
                dist_t += d_m * tonnes
        discounted = p["cash_flow_usd"] / (1.0 + rate) ** p["t"]
        cumulative += discounted
        out.append(
            {
                "t": p["t"],
                "units": len(members),
                "ore_t": p["ore_t"],
                "waste_t": mined - p["ore_t"],
                "mined_t": mined,
                "strip_ratio": p["strip_ratio"],
                "head_grade": metal_t / ore_t if ore_t > 0 else None,
                "cash_flow_usd": p["cash_flow_usd"],
                "discounted_cash_flow_usd": discounted,
                "cumulative_npv_usd": cumulative,
                "lift_m": depth_t / mined if mined > 0 else None,
                "haul_km": dist_t / mined / 1000.0 if (haul is not None and mined > 0) else None,
                "tonne_km": dist_t / 1000.0 if haul is not None else None,
                "pushbacks": _by_pushback(members),
            }
        )
    return out


def _by_pushback(members: Sequence[Mapping]) -> dict[int, float]:
    out: dict[int, float] = {}
    for m in members:
        out[m["pushback"]] = out.get(m["pushback"], 0.0) + m["ore_t"] + m["waste_t"]
    return out


def load_road(path: Path) -> tuple[HaulProfile, dict]:
    """The road network of the A1 pit design and the facts a reader needs to find it again."""
    raw = Path(path).read_bytes()
    geo = json.loads(raw)
    profile = haul_profile(geo)
    return profile, {
        "file": Path(path).name,
        "sha256": hashlib.sha256(raw).hexdigest(),
        "provenance": geo.get("provenance"),
        "fixture": geo.get("fixture"),
        "nodes": profile.nodes,
        "edges": profile.edges,
        "road_depth_m": float(profile.depth_m[-1]),
        "road_length_to_deepest_m": float(profile.distance_m[-1]),
    }


def schedule_config(shell_config: Mapping, sched: Mapping) -> dict:
    """The DC-017-03 `config` with the scheduler fields; capacities are declared as one number for every period."""
    periods = int(sched["periods"])
    return {
        **shell_config,
        "periods": periods,
        "mining_capacity_t": [float(sched["mining_capacity_t"])] * periods,
        "processing_capacity_t": [float(sched["processing_capacity_t"])] * periods,
        "discount_rate": float(sched["discount_rate"]),
        "time_limit_s": float(sched["time_limit_s"]),
        "mip_rel_gap": float(sched["mip_rel_gap"]),
    }


def check_summary(check: CheckResult) -> dict:
    return {
        "ok": check.ok,
        "violations": list(check.violations),
        "npv_recomputed_usd": check.npv_usd,
    }


def _en_es(en: str, es: str) -> dict:
    return {"en": en, "es": es}


def schedule_charts(make: Any, detail: Sequence[Mapping], schedule: Schedule, config: Mapping) -> list[dict]:
    """The chart-series of the schedule. `make(id, chart_type, title, method, serves, **body)` builds the document."""
    method = "HiGHS time-indexed MILP over the bench-phase units of the pushbacks"
    serves = ["FR-018-16", "FR-017-18"]
    t = [float(d["t"]) for d in detail]
    period_axis = {"label": _en_es("Period", "Período"), "unit": "1"}
    categories = [{"id": f"period-{d['t']}", "label": _en_es(f"Period {d['t']}", f"Período {d['t']}")} for d in detail]
    npv = schedule.npv_usd or 0.0
    gap_text = "optimal" if schedule.status == "optimal" else f"{schedule.status}, gap {schedule.gap}"
    rate = float(config["discount_rate"])
    mining_cap, processing_cap = config["mining_capacity_t"][0] / MILLION, config["processing_capacity_t"][0] / MILLION
    haul_ok = any(d["haul_km"] is not None for d in detail)
    solver = f"{schedule.solver['name']} {schedule.solver['version']}"
    graded = [d for d in detail if d["head_grade"] is not None]
    charts = [
        make(
            "e1-schedule-npv",
            "line",
            _en_es("Cumulative discounted cash flow", "Flujo de caja descontado acumulado"),
            method,
            serves,
            x_axis=period_axis,
            y_axis={"label": _en_es("Cumulative NPV", "VAN acumulado"), "unit": "MUSD"},
            series=[
                {
                    "id": "cumulative-npv",
                    "label": _en_es("Cumulative NPV", "VAN acumulado"),
                    "x": t,
                    "y": [d["cumulative_npv_usd"] / MILLION for d in detail],
                    "n": len(detail),
                }
            ],
            markers=[
                {
                    "id": "npv",
                    "label": _en_es("NPV of the schedule", "VAN del programa"),
                    "value_text": f"{npv / MILLION:,.1f} MUSD",
                    "orientation": "point",
                    "x": t[-1],
                    "y": npv / MILLION,
                }
            ],
            caption=_en_es(
                f"Discount rate {rate:g} per period; {solver}, {schedule.binaries} binary variables, {gap_text}.",
                f"Tasa de descuento {rate:g} por período; {solver}, {schedule.binaries} binarias, {gap_text}.",
            ),
        ),
        make(
            "e1-schedule-cash-flow",
            "bar",
            _en_es("Cash flow per period", "Flujo de caja por período"),
            method,
            serves,
            y_axis={"label": _en_es("Cash flow", "Flujo de caja"), "unit": "MUSD"},
            categories=categories,
            series=[
                {
                    "id": "cash-flow",
                    "label": _en_es("Undiscounted", "Sin descontar"),
                    "y": [d["cash_flow_usd"] / MILLION for d in detail],
                },
                {
                    "id": "discounted-cash-flow",
                    "label": _en_es("Discounted", "Descontado"),
                    "y": [d["discounted_cash_flow_usd"] / MILLION for d in detail],
                },
            ],
        ),
        make(
            "e1-schedule-tonnage",
            "bar",
            _en_es("Ore and waste mined per period", "Mineral y estéril extraídos por período"),
            method,
            serves,
            y_axis={"label": _en_es("Mined tonnage", "Tonelaje extraído"), "unit": "Mt"},
            categories=categories,
            series=[
                {"id": "ore", "label": _en_es("Ore", "Mineral"), "y": [d["ore_t"] / MILLION for d in detail]},
                {"id": "waste", "label": _en_es("Waste", "Estéril"), "y": [d["waste_t"] / MILLION for d in detail]},
            ],
            caption=_en_es(
                f"Mining capacity {mining_cap:g} Mt and processing capacity {processing_cap:g} Mt per period.",
                f"Capacidad de mina {mining_cap:g} Mt y de planta {processing_cap:g} Mt por período.",
            ),
        ),
        make(
            "e1-schedule-grade",
            "line",
            _en_es("Head grade per period", "Ley de cabeza por período"),
            method,
            serves,
            x_axis=period_axis,
            y_axis={"label": _en_es("Head grade", "Ley de cabeza"), "unit": "%"},
            series=[
                {
                    "id": "head-grade",
                    "label": _en_es("Tonnage-weighted grade of the mined ore", "Ley del mineral extraído, ponderada"),
                    "x": [float(d["t"]) for d in graded],
                    "y": [d["head_grade"] * 100.0 for d in graded],
                    "n": len(graded),
                }
            ],
        ),
        make(
            "e1-schedule-pushbacks",
            "bar",
            _en_es("Pushback sequence", "Secuencia de pushbacks"),
            method,
            serves,
            y_axis={"label": _en_es("Mined tonnage", "Tonelaje extraído"), "unit": "Mt"},
            categories=categories,
            series=[
                {
                    "id": f"pushback-{k + 1}",
                    "label": _en_es(f"Pushback {k + 1}", f"Pushback {k + 1}"),
                    "y": [d["pushbacks"].get(k, 0.0) / MILLION for d in detail],
                }
                for k in sorted({k for d in detail for k in d["pushbacks"]})
            ],
            caption=_en_es(
                "A pushback is mined only after the unit above it and the same bench of the previous pushback.",
                "Un pushback se explota solo después de la unidad superior y del mismo banco del pushback previo.",
            ),
        ),
    ]
    if haul_ok:
        haul_method = "shortest road distance to the exit on the A1 pit-design network, bench depth matched"
        hand_serves = ["FR-018-16", "FR-017-21"]
        charts += [
            make(
                "e1-schedule-haul-distance",
                "line",
                _en_es("In-pit haul distance per period", "Distancia de acarreo en el pit por período"),
                haul_method,
                hand_serves,
                x_axis=period_axis,
                y_axis={
                    "label": _en_es("One-way distance to the pit exit", "Distancia de ida a la salida"),
                    "unit": "km",
                },
                series=[
                    {
                        "id": "haul-distance",
                        "label": _en_es("Tonnage-weighted mean", "Media ponderada por tonelaje"),
                        "x": t,
                        "y": [d["haul_km"] for d in detail],
                        "n": len(detail),
                    }
                ],
                caption=_en_es(
                    "Road distance to the pit exit of the A1 pit design at each bench depth: a design distance for a "
                    "synthetic pit placed on the Bingham road, not a simulation.",
                    "Distancia por camino a la salida del pit del diseño A1 a la profundidad de cada banco: distancia "
                    "de diseño de un pit sintético puesto en el camino de Bingham, no una simulación.",
                ),
            ),
            make(
                "e1-schedule-lift",
                "line",
                _en_es("Lift per period", "Altura de elevación por período"),
                haul_method,
                hand_serves,
                x_axis=period_axis,
                y_axis={
                    "label": _en_es("Mean depth of the mined benches", "Profundidad media de los bancos"),
                    "unit": "m",
                },
                series=[
                    {
                        "id": "lift",
                        "label": _en_es("Tonnage-weighted mean", "Media ponderada por tonelaje"),
                        "x": t,
                        "y": [d["lift_m"] for d in detail],
                        "n": len(detail),
                    }
                ],
            ),
        ]
    columns = [
        ("period", "Period", "Período", "1"),
        ("ore", "Ore", "Mineral", "Mt"),
        ("waste", "Waste", "Estéril", "Mt"),
        ("grade", "Head grade", "Ley de cabeza", "%"),
        ("cash", "Cash flow", "Flujo de caja", "MUSD"),
        ("dcf", "Discounted cash flow", "Flujo descontado", "MUSD"),
        ("npv", "Cumulative NPV", "VAN acumulado", "MUSD"),
    ]
    if haul_ok:
        columns += [("haul", "Haul distance", "Distancia de acarreo", "km"), ("lift", "Lift", "Elevación", "m")]

    def row(d: Mapping) -> list:
        base = [
            d["t"],
            d["ore_t"] / MILLION,
            d["waste_t"] / MILLION,
            None if d["head_grade"] is None else d["head_grade"] * 100.0,
            d["cash_flow_usd"] / MILLION,
            d["discounted_cash_flow_usd"] / MILLION,
            d["cumulative_npv_usd"] / MILLION,
        ]
        return base + ([d["haul_km"], d["lift_m"]] if haul_ok else [])

    charts.append(
        make(
            "e1-schedule-table",
            "table",
            _en_es("Life-of-mine schedule", "Programa de producción"),
            method,
            serves,
            table={
                "columns": [
                    {"id": cid, "label": _en_es(en, es), "type": "number", "unit": unit}
                    for cid, en, es, unit in columns
                ],
                "rows": [row(d) for d in detail],
            },
        )
    )
    return charts
