"""T-017-104: the E1 run solves the life-of-mine schedule over the pushbacks, checks it independently and writes the
schedule charts with the haul distance per period (pipeline environment).

Requirements: FR-017-18, FR-017-19, FR-017-20, FR-017-21, FR-017-22, FR-017-28, SC-017-04.

Spec: specs/017-planning-survey/spec.md section 3.2; the schedule is one result of DC-017-03 with the shells, so the
schedule run writes the same `e1-shells.json` with `units`, `schedule` and the scheduler fields of `config`.

Oracles (none of them is the code under test):
- exhaustive enumeration, written in the test, of every assignment of the units to "not mined" or a period on a
  8 x 8 x 6 `oreblocks` deposit: units grouped from the written pushback bitsets and the deposit's own block cents,
  precedence taken from the block arcs of the deposit (not from the unit rule), capacities per period; the optimum
  equals the NPV of the written schedule;
- the written schedule re-read at block level: every block arc of the pit respected in time, every period within the
  capacities with tonnage read from the deposit, NPV recomputed with `math.fsum` from the block cents;
- a synthetic road whose distance to the exit is 10 m per metre of depth, so the haul distance per period must equal
  10 x lift / 1000 km by hand, and a spur node deeper than the road: the shortest distance at a depth is kept;
- the pit-shells JSON Schema and the chart-series JSON Schema (`jsonschema`), and the table of the schedule recomputed
  from the periods of `e1-run.json`.

Expected API (module `pitstudio_pipeline.planning.e1_run`): `run_e1(..., schedule=<mapping>, road_network=<path>)`
where `schedule` has `periods`, `mining_capacity_t`, `processing_capacity_t` (one number for every period),
`discount_rate`, `time_limit_s` and `mip_rel_gap`; and `pitstudio_pipeline.planning.e1_schedule.haul_profile(geo)`.
"""

from __future__ import annotations

import itertools
import json
import math
import time
from pathlib import Path

import numpy as np
import pytest
from jsonschema import Draft202012Validator
from pitstudio.planning.bev import block_values, to_cents
from pitstudio.planning.shells import decode_bitset
from pitstudio_pipeline.planning.e1_run import run_e1
from pitstudio_pipeline.planning.e1_schedule import haul_profile
from pitstudio_pipeline.planning.oreblocks_io import twin_instance
from pitstudio_pipeline.planning.schedule import PlanConfigError

ROOT = Path(__file__).resolve().parents[2]
CHART_SCHEMA = json.loads((ROOT / "contracts" / "chart-series.schema.json").read_text("utf-8"))
SHELLS_SCHEMA = json.loads((ROOT / "contracts" / "pit-shells.schema.json").read_text("utf-8"))
DIMS = (8, 8, 6)
SCHEDULE = {
    "periods": 8,
    "mining_capacity_t": 400_000.0,
    "processing_capacity_t": 150_000.0,
    "discount_rate": 0.1,
    "time_limit_s": 60.0,
    "mip_rel_gap": 0.0,
}
SCHEDULE_CHARTS = {
    "e1-schedule-npv",
    "e1-schedule-cash-flow",
    "e1-schedule-tonnage",
    "e1-schedule-grade",
    "e1-schedule-pushbacks",
    "e1-schedule-table",
}
HAUL_CHARTS = {"e1-schedule-haul-distance", "e1-schedule-lift"}


def _road(path: Path, *, depth_m: float = 60.0) -> Path:
    """A ramp with 10 m of road per metre of depth and a spur node at the depth of the middle node, 50 m off it."""
    nodes = [("n0", 0.0), ("n1", -depth_m / 2), ("n2", -depth_m), ("n3", -depth_m / 2)]
    feats = [
        {
            "type": "Feature",
            "id": nid,
            "properties": {"kind": "node"},
            "geometry": {"type": "Point", "coordinates": [0, 0, z]},
        }
        for nid, z in nodes
    ]
    for a, b, length in [("n0", "n1", 10 * depth_m / 2), ("n1", "n2", 10 * depth_m / 2), ("n1", "n3", 50.0)]:
        feats.append({"type": "Feature", "properties": {"kind": "edge", "from": a, "to": b, "length_m": length}})
    path.write_text(
        json.dumps({"exit_node": "n0", "provenance": "test-fixture", "fixture": True, "features": feats}), "utf-8"
    )
    return path


def _run(out: Path, *, road: Path | None, schedule: dict | None = None) -> dict:
    return run_e1(
        out,
        archetype="porphyry",
        dims=DIMS,
        seed=3,
        t_min_t=300_000.0,
        section_lambdas=[1.0],
        schedule=SCHEDULE if schedule is None else schedule,
        road_network=road,
        clock=time,
    )


@pytest.fixture(scope="module")
def run(tmp_path_factory) -> tuple[Path, dict]:
    out = tmp_path_factory.mktemp("e1-schedule")
    road = _road(tmp_path_factory.mktemp("road") / "road-network.geojson")
    return out, _run(out, road=road)


def _doc(out: Path) -> dict:
    return json.loads((out / "e1-shells.json").read_text("utf-8"))


def _units_by_blocks(doc: dict):
    """The blocks of each unit by an independent grouping: block index to (pushback, bench) from the bitsets."""
    inst = twin_instance("porphyry", DIMS, 3)
    nx, ny, _ = DIMS
    level = np.arange(inst.n_blocks) // (nx * ny)
    pushback = np.full(inst.n_blocks, -1)
    for k, pb in enumerate(doc["pushbacks"]):
        pushback[decode_bitset(pb["blocks"], inst.n_blocks)] = k
    return inst, level, pushback


# ----------------------------------------------------------------------------------------------------------------------
# the schedule against its oracles
# ----------------------------------------------------------------------------------------------------------------------


@pytest.mark.req("FR-017-18")
@pytest.mark.req("FR-017-20")
def test_the_schedule_npv_equals_the_exhaustive_optimum_with_block_level_precedence(run) -> None:
    out, _ = run
    doc = _doc(out)
    inst, level, pushback = _units_by_blocks(doc)
    econ = inst.econ
    cents = to_cents(
        block_values(
            inst.tonnage,
            inst.grade,
            lam=1.0,
            recovery=econ["recovery"],
            net_price=econ["price"],
            processing_cost=econ["processing_cost"],
            mining_cost=econ["mining_cost"],
        )
    )
    is_ore = (inst.grade * econ["recovery"] * econ["price"] - econ["processing_cost"]) > 0
    keys = sorted({(int(p), int(b)) for p, b in zip(pushback, level, strict=True) if p >= 0})
    owner = {i: (int(pushback[i]), int(level[i])) for i in range(inst.n_blocks) if pushback[i] >= 0}
    tonnes = {k: 0.0 for k in keys}
    ore = {k: 0.0 for k in keys}
    value = {k: 0 for k in keys}
    for i, k in owner.items():
        tonnes[k] += float(inst.tonnage[i])
        ore[k] += float(inst.tonnage[i]) if is_ore[i] else 0.0
        value[k] += int(cents[i])
    need = {(owner[i], owner[j]) for i, j in inst.arcs if i in owner and j in owner and owner[i] != owner[j]}
    cfg = doc["config"]
    periods = cfg["periods"]
    assert len(keys) <= 6  # (periods + 1) ** units assignments stay below 10^6
    best = 0.0
    for assign in itertools.product(range(periods + 1), repeat=len(keys)):
        when = dict(zip(keys, assign, strict=True))
        if any(when[a] > 0 and not 0 < when[b] <= when[a] for a, b in need):
            continue
        ok = all(
            sum(tonnes[k] for k in keys if when[k] == t) <= cfg["mining_capacity_t"][t - 1]
            and sum(ore[k] for k in keys if when[k] == t) <= cfg["processing_capacity_t"][t - 1]
            for t in range(1, periods + 1)
        )
        if ok:
            npv = math.fsum(
                math.fsum(value[k] / 100.0 for k in keys if when[k] == t) / (1 + cfg["discount_rate"]) ** t
                for t in range(1, periods + 1)
            )
            best = max(best, npv)
    assert doc["schedule"]["status"] == "optimal"
    assert doc["schedule"]["npv_usd"] == pytest.approx(best, rel=1e-9)
    assert best > 0


@pytest.mark.req("FR-017-19")
@pytest.mark.req("SC-017-04")
def test_the_written_schedule_respects_every_block_arc_and_capacity_and_its_npv_is_recomputed_from_block_cents(
    run,
) -> None:
    out, _ = run
    doc = _doc(out)
    inst, level, pushback = _units_by_blocks(doc)
    econ = inst.econ
    cents = to_cents(
        block_values(
            inst.tonnage,
            inst.grade,
            lam=1.0,
            recovery=econ["recovery"],
            net_price=econ["price"],
            processing_cost=econ["processing_cost"],
            mining_cost=econ["mining_cost"],
        )
    )
    is_ore = (inst.grade * econ["recovery"] * econ["price"] - econ["processing_cost"]) > 0
    units = {u["id"]: u for u in doc["units"]}
    period_of = {}
    for p in doc["schedule"]["periods"]:
        for uid in p["units"]:
            assert uid not in period_of
            period_of[uid] = p["t"]
    block_period = np.zeros(inst.n_blocks, dtype=int)
    for uid, t in period_of.items():
        u = units[uid]
        block_period[(pushback == u["pushback"]) & (level == u["bench"])] = t
    for i, j in inst.arcs:
        if block_period[i] > 0:
            assert 0 < block_period[j] <= block_period[i], (int(i), int(j))
    cfg = doc["config"]
    cash = []
    for t in range(1, cfg["periods"] + 1):
        sel = block_period == t
        assert inst.tonnage[sel].sum() <= cfg["mining_capacity_t"][t - 1] + 1e-6
        assert inst.tonnage[sel & is_ore].sum() <= cfg["processing_capacity_t"][t - 1] + 1e-6
        cash.append(math.fsum(int(c) / 100.0 for c in cents[sel]))
    npv = math.fsum(cf / (1 + cfg["discount_rate"]) ** (t + 1) for t, cf in enumerate(cash))
    assert doc["schedule"]["npv_usd"] == pytest.approx(npv, rel=1e-9)
    assert [p["cash_flow_usd"] for p in doc["schedule"]["periods"]] == pytest.approx(cash, rel=1e-9, abs=1e-6)


@pytest.mark.req("FR-017-22")
def test_the_document_with_units_and_schedule_is_valid_dc_017_03(run) -> None:
    out, summary = run
    doc = _doc(out)
    assert list(Draft202012Validator(SHELLS_SCHEMA).iter_errors(doc)) == []
    assert doc["schedule"]["solver"]["name"] == "highs"
    assert doc["schedule"]["binaries"] == len(doc["units"]) * doc["config"]["periods"]
    assert summary["scheduler"]["checker"] == {
        "ok": True,
        "violations": [],
        "npv_recomputed_usd": pytest.approx(doc["schedule"]["npv_usd"], rel=1e-9),
    }


# ----------------------------------------------------------------------------------------------------------------------
# haul distance and the charts
# ----------------------------------------------------------------------------------------------------------------------


@pytest.mark.req("FR-017-21")
def test_the_road_profile_keeps_the_shortest_distance_at_a_depth(tmp_path: Path) -> None:
    geo = json.loads(_road(tmp_path / "r.geojson").read_text("utf-8"))
    profile = haul_profile(geo)
    assert profile.depth_m.tolist() == [0.0, 30.0, 60.0]  # the spur at 30 m is 50 m longer and is dropped
    assert profile.distance_at(np.array([0.0, 15.0, 30.0, 45.0, 60.0])).tolist() == [0.0, 150.0, 300.0, 450.0, 600.0]
    with pytest.raises(ValueError, match="outside the road"):
        profile.distance_at(np.array([61.0]))


@pytest.mark.req("FR-017-21")
def test_the_haul_distance_per_period_follows_the_road_by_hand(run) -> None:
    out, summary = run
    periods = summary["scheduler"]["periods"]
    mined = [p for p in periods if p["mined_t"] > 0]
    assert len(mined) >= 3  # the capacities spread the pit over several periods
    for p in periods:
        if p["mined_t"] == 0:
            assert p["haul_km"] is None
            assert p["lift_m"] is None
            continue
        assert p["haul_km"] == pytest.approx(10 * p["lift_m"] / 1000, rel=1e-9)  # 10 m of road per metre of depth
        assert p["tonne_km"] == pytest.approx(p["haul_km"] * p["mined_t"], rel=1e-9)
    doc = _doc(out)
    handoff_lift = {}
    units = {u["id"]: u for u in doc["units"]}
    for p in doc["schedule"]["periods"]:
        if p["units"]:
            depth = sum(
                (DIMS[2] - units[u]["bench"] - 0.5) * 10.0 * (units[u]["ore_t"] + units[u]["waste_t"])
                for u in p["units"]
            )
            handoff_lift[p["t"]] = depth / p["mined_t"]
    for p in mined:
        assert p["lift_m"] == pytest.approx(handoff_lift[p["t"]], rel=1e-9)


@pytest.mark.req("FR-017-22")
def test_every_schedule_chart_is_a_valid_chart_series_with_the_numbers_of_the_periods(run) -> None:
    out, summary = run
    validator = Draft202012Validator(CHART_SCHEMA)
    charts = {}
    for cid in SCHEDULE_CHARTS | HAUL_CHARTS:
        chart = json.loads((out / "charts" / f"{cid}.json").read_text("utf-8"))
        assert list(validator.iter_errors(chart)) == [], cid
        assert (chart["status"], chart["case"], chart["id"]) == ("ok", "E1", cid)
        assert all(chart["producer"][k] for k in ("label", "method", "version"))
        charts[cid] = chart
    periods = summary["scheduler"]["periods"]
    table = charts["e1-schedule-table"]["table"]
    assert len(table["rows"]) == len(periods)
    cols = [c["id"] for c in table["columns"]]
    ore_col, npv_col = cols.index("ore"), cols.index("npv")
    assert [r[ore_col] for r in table["rows"]] == pytest.approx([p["ore_t"] / 1e6 for p in periods])
    assert table["rows"][-1][npv_col] * 1e6 == pytest.approx(_doc(out)["schedule"]["npv_usd"], rel=1e-9)
    dcf = [p["discounted_cash_flow_usd"] for p in periods]
    assert math.fsum(dcf) == pytest.approx(_doc(out)["schedule"]["npv_usd"], rel=1e-9)
    haul = charts["e1-schedule-haul-distance"]["series"][0]
    assert [y is None for y in haul["y"]] == [p["haul_km"] is None for p in periods]  # an idle period has no haul
    assert [y for y in haul["y"] if y is not None] == pytest.approx([p["haul_km"] for p in periods if p["haul_km"]])
    assert "design" in charts["e1-schedule-haul-distance"]["caption"]["en"]  # the label says it is a design distance
    # one pushback series per pushback, summing to the mined tonnage of the period
    pb = charts["e1-schedule-pushbacks"]["series"]
    for k, p in enumerate(periods):
        assert sum(s["y"][k] for s in pb) * 1e6 == pytest.approx(p["mined_t"], rel=1e-9, abs=1e-6)


@pytest.mark.req("FR-017-21")
def test_without_a_road_network_no_haul_distance_is_invented(tmp_path: Path) -> None:
    summary = _run(tmp_path, road=None)
    assert not (tmp_path / "charts" / "e1-schedule-haul-distance.json").exists()
    assert not (tmp_path / "charts" / "e1-schedule-lift.json").exists()
    assert (tmp_path / "charts" / "e1-schedule-npv.json").exists()
    assert summary["scheduler"]["road_network"]["status"] == "not-run"
    assert all(p["haul_km"] is None and p["tonne_km"] is None for p in summary["scheduler"]["periods"])
    table = json.loads((tmp_path / "charts" / "e1-schedule-table.json").read_text("utf-8"))["table"]
    assert [c["id"] for c in table["columns"]][-1] == "npv"


@pytest.mark.req("FR-017-21")
def test_a_road_shallower_than_the_pit_is_refused(tmp_path: Path) -> None:
    road = _road(tmp_path / "road.geojson", depth_m=20.0)  # the pit is 30 m deep
    with pytest.raises(ValueError, match="outside the road"):
        _run(tmp_path / "out", road=road)


# ----------------------------------------------------------------------------------------------------------------------
# hostile configuration, determinism, files
# ----------------------------------------------------------------------------------------------------------------------


@pytest.mark.req("FR-017-28")
def test_a_hostile_schedule_configuration_is_refused_before_anything_is_solved_or_written(tmp_path: Path) -> None:
    with pytest.raises(PlanConfigError, match="mining_capacity_t"):
        _run(tmp_path, road=None, schedule={**SCHEDULE, "mining_capacity_t": 0.0})
    with pytest.raises(PlanConfigError, match="periods"):
        _run(tmp_path, road=None, schedule={**SCHEDULE, "periods": 51})
    with pytest.raises(PlanConfigError, match="mip_rel_gap"):
        _run(tmp_path, road=None, schedule={**SCHEDULE, "mip_rel_gap": 0.01})
    assert not (tmp_path / "e1-shells.json").exists()


@pytest.mark.req("FR-017-18")
def test_the_run_is_deterministic_and_writes_lf_files(tmp_path: Path) -> None:
    road = _road(tmp_path / "road.geojson")
    _run(tmp_path / "a", road=road)
    _run(tmp_path / "b", road=road)
    for name in ["e1-shells.json", *[f"charts/{c}.json" for c in sorted(SCHEDULE_CHARTS | HAUL_CHARTS)]]:
        a, b = (tmp_path / "a" / name).read_bytes(), (tmp_path / "b" / name).read_bytes()
        assert a == b, name
        assert b"\r\n" not in a, name


@pytest.mark.req("FR-017-22")
def test_a_run_without_a_schedule_stays_a_shells_only_document(tmp_path: Path) -> None:
    summary = run_e1(
        tmp_path, archetype="porphyry", dims=(6, 6, 4), seed=3, t_min_t=2.0e6, section_lambdas=[1.0], clock=time
    )
    doc = _doc(tmp_path)
    assert "schedule" not in doc
    assert "units" not in doc
    assert summary["scheduler"]["status"] == "not-run"
