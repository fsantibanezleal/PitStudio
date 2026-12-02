# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: E501
"""IL-1 and IL-2 runs of the A2 and A3 cases: rollout outputs to episode tables, verdicts, ONNX export, chart series and summary (method M21).

``python -m pitstudio_pipeline.evaluate.il_run --task Pit-HaulTruck-Ramp --rollout DIR --train DIR --params il1.json --machine m.json
--out OUT --models MODELS`` reads what ``pitstudio_isaaclab.rollout`` wrote (the arms on the 100 evaluation seeds) and the training manifest, and writes
into OUT: the Parquet episode tables with their sidecars (DC-014-04), ``results-summary.json`` and ``charts/*.json`` (the chart-series contract). The
exported ONNX policy with its parity report goes under MODELS (it is not a published run output: the web twin that would use it is a separate task).

Nothing here guesses: a table that fails its checks gives "incomplete evaluation" and no verdict (FR-014-39); the sim-to-sim gap and the FEE to MPM gap
are charts with status ``not-run`` and the reason, because their producers (the TypeScript or Python twin runner, the coupled MPM smoke) were not run.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import shutil
from pathlib import Path
from typing import Any

import numpy as np

from pitstudio_pipeline import chartkit
from pitstudio_pipeline.evaluate import il as ev

bi = chartkit.bi
LABEL = "Simulation only, against a classical controller on the same simulator; no field claim; calibrated synthetic, not validated against real data"
LABEL_ES = "Solo simulacion, frente a un controlador clasico en el mismo simulador; sin afirmacion de campo; sintetico calibrado, no validado"
TOOL, METHOD = "isaaclab", "M21 robot learning: rsl_rl PPO against a classical controller on paired seeds, Isaac Lab on Newton (MuJoCo-Warp)"
SERVES_IL1 = ["FR-014-32", "FR-014-33", "FR-014-36", "SC-014-01", "SC-014-02", "SC-014-03", "SC-014-04"]
SERVES_IL2 = ["FR-014-32", "FR-014-35", "FR-014-36", "SC-014-06", "SC-014-07", "SC-014-09"]
REASONS = ("none", "success", "collision", "lateral_error", "time_limit", "invalid_value")
DIG_DT = 0.1
IL1, IL2 = "Pit-HaulTruck-Ramp", "Pit-Excavator-Dig-FEE"


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ------------------------------------------------------------------------------------------------------------ rows
def il1_rows(arm: Any, params: dict[str, Any], machine: dict[str, Any]) -> list[dict[str, Any]]:
    cols = [str(c) for c in arm["columns"]]
    rec, seeds, lv, payload = arm["record"], arm["seeds"], arm["light_vehicles"], arm["payload"]
    if not bool(np.all(arm["filled"])):
        raise ValueError(f"{int((~arm['filled']).sum())} environments finished no episode: the evaluation is incomplete")
    rows = []
    for i in range(rec.shape[0]):
        r = {c: float(rec[i, k]) for k, c in enumerate(cols)}
        steps = int(r["steps"])
        reason = REASONS[int(r["reason"])]
        gross_t = (float(machine["empty_mass_kg"]) + float(payload[i]) * float(machine["rated_payload_kg"])) / 1000.0
        km = max(r["arc"], 1.0) / 1000.0
        rows.append(
            {
                "seed": int(seeds[i]), "light_vehicles": int(lv[i]), "termination": reason, "success": reason == "success", "collision": reason == "collision",
                "steps": steps, "sum_sq_lateral_error_m2": r["sum_sq_lat"], "rms_lateral_error_m": math.sqrt(r["sum_sq_lat"] / max(steps, 1)),
                "max_lateral_error_m": r["max_lat"], "min_ttc_s": r["min_ttc"] if math.isfinite(r["min_ttc"]) else math.inf,
                "energy_kwh_per_t_km": min(r["energy_j"] / 3.6e6 / (gross_t * km), 100.0), "frac_within_v_lim": r["within_vlim"] / max(steps, 1),
            }
        )  # fmt: skip
    return rows


def il2_rows(arm: Any, dt: float = DIG_DT) -> list[dict[str, Any]]:
    rows = []
    if not bool(np.all(arm["filled"])):
        raise ValueError(f"{int((~arm['filled']).sum())} environments finished no episode: the evaluation is incomplete")
    for i in range(arm["fill"].shape[0]):
        k = int(arm["length"][i])
        m = ev.dig_episode_metrics(dt=dt, fill=arm["fill"][i, :k], lift_height=arm["lift"][i, :k], cutting=arm["cutting"][i, :k], torque=arm["torque"][i, :k], tau_max=arm["tau_max"])
        rows.append({"seed": int(arm["seeds"][i]), "termination": m["termination"], "fill_factor": m["fill_factor"], "cycle_time_s": m["cycle_time_s"], "productivity_per_s": m["productivity_per_s"], "stalled": m["stalled"], "lift_off": m["lift_off"]})
    return rows


def make_table(rows: list[dict[str, Any]], *, policy: str, arm: str, run_id: str, kind: str, controller_sha: str, column_set: str, out: Path, name: str) -> dict[str, Any]:
    import pyarrow as pa
    import pyarrow.parquet as pq

    folder = out / "tables"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}.parquet"
    pq.write_table(pa.Table.from_pylist(rows), path)
    meta = {
        "schema_version": "1.0", "policy": policy, "arm": arm, "run_id": run_id, "controller": {"kind": kind, "sha256": controller_sha}, "deterministic_actions": True,
        "seed_set_sha256": ev._seed_digest([r["seed"] for r in rows]), "column_set": column_set,
        "table": {"path": f"tables/{name}.parquet", "bytes": path.stat().st_size, "sha256": sha256_file(path), "rows": len(rows)},
    }  # fmt: skip
    (folder / f"{name}.json").write_text(json.dumps(meta, indent=1, sort_keys=True), encoding="utf-8")
    return {"meta": meta, "rows": rows}


# ---------------------------------------------------------------------------------------------------- export
def export_policy(*, task: str, checkpoint: Path, goldens: Path, params: dict[str, Any], run_id: str, out: Path, models: Path) -> dict[str, Any]:
    import torch

    from pitstudio.robots.config import config_hash
    from pitstudio_pipeline.export.il import export_il_policy

    state = torch.load(checkpoint, weights_only=True, map_location="cpu")
    norm = state["obs_normalizer"]
    root = out / "export"
    shutil.rmtree(root, ignore_errors=True)
    (root / "checkpoint").mkdir(parents=True)
    (root / "goldens").mkdir()
    ckpt = root / "checkpoint" / checkpoint.name
    shutil.copy2(checkpoint, ckpt)
    gold = np.load(goldens)["observations"].astype(np.float32)
    gpath = root / "goldens" / "goldens.npz"
    np.savez(gpath, observations=gold[: max(len(gold), 200)])
    layout = json.dumps(params["observation_layout"], sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    doc = {
        "schema_version": "1.0", "policy": params["policy"], "task": params["task"], "run_id": run_id,
        "checkpoint": {"id": f"{params['policy'].lower().replace('-', '')}-model-{int(state['iteration'])}", "path": f"checkpoint/{checkpoint.name}", "sha256": sha256_file(ckpt), "iteration": int(state["iteration"])},
        "observation_size": int(params["observation_size"]), "action_size": int(params["action_size"]), "observation_layout_sha256": hashlib.sha256(layout.encode("utf-8")).hexdigest(),
        "task_config_sha256": config_hash(params), "normaliser": {"mean": [float(v) for v in norm["mean"]], "var": [float(v) for v in norm["var"]]},
        "actor": {"hidden_units": [256, 256], "activation": "elu"}, "goldens": {"path": "goldens/goldens.npz", "sha256": sha256_file(gpath), "count": int(len(gold))},
    }  # fmt: skip
    result = export_il_policy(doc, root=root, out_dir=models)
    (root / "handoff.json").write_text(json.dumps(doc, indent=1), encoding="utf-8")
    return {"onnx": str(result.onnx_path), "sha256": result.sha256, "bytes": result.bytes, "parity": result.parity, "handoff_sha256": hashlib.sha256(json.dumps(doc, sort_keys=True).encode()).hexdigest()}


# ------------------------------------------------------------------------------------------------------- charts
def _tc(n: int) -> float:
    from scipy import stats

    return float(stats.t.ppf(0.975, n - 1))


def _mean_ci(x: np.ndarray) -> tuple[float, float, float]:
    m = float(np.mean(x))
    half = _tc(len(x)) * float(np.std(x, ddof=1)) / math.sqrt(len(x)) if len(x) > 1 else 0.0
    return m, m - half, m + half


def _verdict_table(cid: str, case: str, title: tuple[str, str], prod: dict, serves: list[str], report: dict[str, Any], metrics: list[tuple[str, str, str, str, str]]) -> dict[str, Any]:
    cols = [
        {"id": "metric", "label": bi("Metric", "Metrica"), "type": "text"},
        {"id": "policy", "label": bi("Policy (mean or rate)", "Politica (media o tasa)"), "type": "number", "unit": "-"},
        {"id": "baseline", "label": bi("Baseline (mean or rate)", "Referencia (media o tasa)"), "type": "number", "unit": "-"},
        {"id": "diff", "label": bi("Paired difference (policy better is positive)", "Diferencia pareada (positivo: mejor la politica)"), "type": "number", "unit": "-"},
        {"id": "lo", "label": bi("95 % lower", "95 % inferior"), "type": "number", "unit": "-"},
        {"id": "hi", "label": bi("95 % upper", "95 % superior"), "type": "number", "unit": "-"},
        {"id": "verdict", "label": bi("Verdict by the decision rule", "Veredicto por la regla de decision"), "type": "text"},
    ]
    rows = []
    for key, name, p_key, b_key, _unit in metrics:
        v = report["verdicts"][key]
        ci = v.get("ci") or (None, None)
        diff = v["mean_difference"] if v["kind"] == "continuous" else (v["b"] / (v["b"] + v["c"]) if v["b"] + v["c"] else None)
        rows.append([name, report["policy"].get(p_key), report["baseline"].get(b_key), diff, ci[0], ci[1], v["verdict"]])
    return chartkit.chart(
        cid, case, "table", bi(*title), prod, serves,
        caption=bi("One verdict per metric, no composite verdict.", "Un veredicto por metrica, sin veredicto compuesto."), table={"columns": cols, "rows": rows},
    )  # fmt: skip


def il1_charts(report: dict[str, Any], acc: dict[str, Any], pol: dict[str, Any], base: dict[str, Any], prod: dict[str, str]) -> list[dict[str, Any]]:
    cats = ["IL-1 policy", "pure pursuit + PID"]
    cats_es = ["Politica IL-1", "persecucion pura + PID"]
    ax = chartkit.axis
    charts: list[dict[str, Any]] = []
    rows = {"policy": pol["rows"], "baseline": base["rows"]}
    sp, sb = report["policy"], report["baseline"]
    lo_hi = [(sp["success_wilson"][0], sp["success_wilson"][1]), (sb["success_wilson"][0], sb["success_wilson"][1])]
    charts.append(
        chartkit.chart(
            "a2-il1-success", "A2", "bar", bi("IL-1 route success against pure pursuit + PID", "Exito de ruta de IL-1 frente a persecucion pura + PID"), prod, SERVES_IL1,
            caption=bi("100 paired evaluation seeds on one window of the Bingham ramp; Wilson 95 % interval. ", "100 semillas pareadas de evaluacion en un tramo de la rampa de Bingham; intervalo de Wilson 95 %. "),
            x_axis=ax("Controller", "Controlador", "-"), y_axis=ax("Route success without collision", "Exito de ruta sin colision", "%"),
            categories=[{"id": i, "label": bi(a, b)} for i, a, b in zip(("policy", "baseline"), cats, cats_es, strict=True)],
            series=[chartkit.series("success", bi("Success rate", "Tasa de exito"), None, [100 * sp["success_rate"], 100 * sb["success_rate"]], n=len(rows["policy"]), lo=[100 * a for a, _ in lo_hi], hi=[100 * b for _, b in lo_hi], band_label=bi("Wilson 95 %", "Wilson 95 %"))],
        )
    )  # fmt: skip
    charts.append(
        chartkit.chart(
            "a2-il1-rms-lateral", "A2", "bar", bi("IL-1 pooled RMS lateral error", "Error lateral RMS agrupado de IL-1"), prod, SERVES_IL1,
            caption=bi("Pooled over all control steps of the 100 episodes. ", "Agrupado sobre todos los pasos de control de los 100 episodios. "),
            x_axis=ax("Controller", "Controlador", "-"), y_axis=ax("Lateral error", "Error lateral", "m"),
            categories=[{"id": i, "label": bi(a, b)} for i, a, b in zip(("policy", "baseline"), cats, cats_es, strict=True)],
            series=[chartkit.series("rms", bi("RMS lateral error", "Error lateral RMS"), None, [sp["pooled_rms_lateral_error_m"], sb["pooled_rms_lateral_error_m"]], n=len(rows["policy"]))],
        )
    )  # fmt: skip
    ttc = {}
    for arm, rr in rows.items():
        v = np.sort(np.minimum([float(r["min_ttc_s"]) for r in rr], 30.0))
        ttc[arm] = (v, np.arange(1, len(v) + 1) / len(v))
    charts.append(
        chartkit.chart(
            "a2-il1-min-ttc", "A2", "ecdf", bi("IL-1 minimum time to collision per episode", "Tiempo minimo a colision de IL-1 por episodio"), prod, SERVES_IL1,
            caption=bi("Empirical distribution over the 100 paired episodes, clipped at 30 s (never closing = 30 s). ", "Distribucion empirica sobre los 100 episodios pareados, recortada a 30 s (sin acercamiento = 30 s). "),
            x_axis=ax("Minimum TTC", "TTC minimo", "s"), y_axis=ax("Fraction of episodes", "Fraccion de episodios", "-"),
            series=[chartkit.series(arm, bi(*lab), ttc[arm][0], ttc[arm][1], n=len(ttc[arm][0])) for arm, lab in (("policy", ("IL-1 policy", "Politica IL-1")), ("baseline", ("Pure pursuit + PID", "Persecucion pura + PID")))],
        )
    )  # fmt: skip
    en = {arm: _mean_ci(np.array([float(r["energy_kwh_per_t_km"]) for r in rr])) for arm, rr in rows.items()}
    charts.append(
        chartkit.chart(
            "a2-il1-energy", "A2", "bar", bi("IL-1 traction energy per gross tonne-kilometre", "Energia de traccion de IL-1 por tonelada bruta-kilometro"), prod, SERVES_IL1,
            caption=bi("Mean over the episodes with the Student-t 95 % interval of the mean; traction power only, no regeneration. ", "Media sobre los episodios con el intervalo t de Student 95 % de la media; solo potencia de traccion, sin regeneracion. "),
            x_axis=ax("Controller", "Controlador", "-"), y_axis=ax("Traction energy", "Energia de traccion", "kWh/(t.km)"),
            categories=[{"id": i, "label": bi(a, b)} for i, a, b in zip(("policy", "baseline"), cats, cats_es, strict=True)],
            series=[chartkit.series("energy", bi("Energy", "Energia"), None, [en["policy"][0], en["baseline"][0]], n=len(rows["policy"]), lo=[en["policy"][1], en["baseline"][1]], hi=[en["policy"][2], en["baseline"][2]], band_label=bi("95 % interval of the mean", "Intervalo 95 % de la media"))],
        )
    )  # fmt: skip
    charts.append(
        _verdict_table(
            "a2-il1-verdicts", "A2", ("IL-1 against pure pursuit + PID: one verdict per metric", "IL-1 frente a persecucion pura + PID: un veredicto por metrica"), prod, SERVES_IL1, report,
            [("success", "Route success", "success_rate", "success_rate", "-"), ("rms_lateral_error", "RMS lateral error (m)", "pooled_rms_lateral_error_m", "pooled_rms_lateral_error_m", "m"), ("min_ttc", "Minimum TTC (s)", "min_ttc_mean_clipped_s", "min_ttc_mean_clipped_s", "s"), ("energy", "Energy (kWh/(t km))", "energy_mean_kwh_per_t_km", "energy_mean_kwh_per_t_km", "kWh/(t.km)")],
        )
    )
    return charts


def acceptance_chart(cid: str, case: str, acc: dict[str, Any], prod: dict[str, str], serves: list[str]) -> dict[str, Any]:
    cols = [
        {"id": "criterion", "label": bi("Criterion", "Criterio"), "type": "text"},
        {"id": "observed", "label": bi("Observed", "Observado"), "type": "number", "unit": "-"},
        {"id": "threshold", "label": bi("Pre-registered threshold", "Umbral preregistrado"), "type": "number", "unit": "-"},
        {"id": "met", "label": bi("Met", "Cumplido"), "type": "text"},
        {"id": "lo", "label": bi("Interval low (reported alongside)", "Intervalo inferior (se informa aparte)"), "type": "number", "unit": "-"},
        {"id": "hi", "label": bi("Interval high", "Intervalo superior"), "type": "number", "unit": "-"},
    ]
    rows = []
    for r in acc["rows"]:
        ci = r.get("interval") if isinstance(r.get("interval"), (list, tuple)) else None
        lo, hi = (ci[0], ci[1]) if ci else (None, None)
        met = "not run" if r.get("reported") is False else ("yes" if r.get("met") else "no")
        rows.append([f"{r['id']} {r['metric']}", r.get("observed"), r.get("threshold"), met, lo, hi])
    return chartkit.chart(cid, case, "table", bi("Pre-registered acceptance criteria: observed against threshold", "Criterios de aceptacion preregistrados: observado frente al umbral"), prod, serves, caption=bi("Observed rates against the thresholds fixed before the run; the interval is reported alongside and decides nothing. ", "Tasas observadas frente a los umbrales fijados antes de la corrida; el intervalo se informa aparte y no decide nada. "), table={"columns": cols, "rows": rows})


def not_run_chart(cid: str, case: str, title: tuple[str, str], reason: tuple[str, str], prod: dict[str, str], serves: list[str]) -> dict[str, Any]:
    return chartkit.not_run(cid, case, "bar", bi(*title), prod, serves, bi(*reason))


def il2_charts(report: dict[str, Any], pol: dict[str, Any], base: dict[str, Any], prod: dict[str, str]) -> list[dict[str, Any]]:
    ax = chartkit.axis
    cats = ["IL-2 policy", "scripted dig"]
    cats_es = ["Politica IL-2", "excavacion con guion"]
    sp, sb = report["policy"], report["baseline"]
    rows = {"policy": pol["rows"], "baseline": base["rows"]}
    charts: list[dict[str, Any]] = []
    kf = {arm: _mean_ci(np.array([float(r["fill_factor"]) for r in rr])) for arm, rr in rows.items()}
    del sp, sb
    charts.append(
        chartkit.chart(
            "a3-il2-fill", "A3", "bar", bi("IL-2 bucket fill factor against the scripted dig", "Factor de llenado de balde de IL-2 frente a la excavacion con guion"), prod, SERVES_IL2,
            caption=bi("Fill factor at dig completion or at the 30 s limit, mean over the 100 paired seeds with the Student-t 95 % interval of the mean. ", "Factor de llenado al terminar la excavacion o a los 30 s, media sobre las 100 semillas pareadas con el intervalo t de Student 95 % de la media. "),
            x_axis=ax("Controller", "Controlador", "-"), y_axis=ax("Fill factor", "Factor de llenado", "-"),
            categories=[{"id": i, "label": bi(a, b)} for i, a, b in zip(("policy", "baseline"), cats, cats_es, strict=True)],
            series=[chartkit.series("fill", bi("Fill factor", "Factor de llenado"), None, [kf["policy"][0], kf["baseline"][0]], n=100, lo=[kf["policy"][1], kf["baseline"][1]], hi=[kf["policy"][2], kf["baseline"][2]], band_label=bi("95 % interval of the mean", "Intervalo 95 % de la media"))],
        )
    )  # fmt: skip
    ct = {arm: _mean_ci(np.array([float(r["cycle_time_s"]) for r in rr])) for arm, rr in rows.items()}
    charts.append(
        chartkit.chart(
            "a3-il2-cycle", "A3", "bar", bi("IL-2 dig cycle time against the scripted dig", "Tiempo de ciclo de excavacion de IL-2 frente a la excavacion con guion"), prod, SERVES_IL2,
            caption=bi("Time from the episode start to dig completion (30 s when not completed), mean with the Student-t 95 % interval. ", "Tiempo desde el inicio del episodio hasta terminar la excavacion (30 s si no termina), media con intervalo t de Student 95 %. "),
            x_axis=ax("Controller", "Controlador", "-"), y_axis=ax("Cycle time", "Tiempo de ciclo", "s"),
            categories=[{"id": i, "label": bi(a, b)} for i, a, b in zip(("policy", "baseline"), cats, cats_es, strict=True)],
            series=[chartkit.series("cycle", bi("Cycle time", "Tiempo de ciclo"), None, [ct["policy"][0], ct["baseline"][0]], n=100, lo=[ct["policy"][1], ct["baseline"][1]], hi=[ct["policy"][2], ct["baseline"][2]], band_label=bi("95 % interval of the mean", "Intervalo 95 % de la media"))],
        )
    )  # fmt: skip
    prods = {}
    for arm, rr in rows.items():
        v = np.sort([float(r["productivity_per_s"]) for r in rr])
        prods[arm] = (v, np.arange(1, len(v) + 1) / len(v))
    charts.append(
        chartkit.chart(
            "a3-il2-productivity", "A3", "ecdf", bi("IL-2 productivity per episode", "Productividad de IL-2 por episodio"), prod, SERVES_IL2,
            caption=bi("Productivity P = fill factor / cycle time per episode, empirical distribution over the 100 paired seeds. ", "Productividad P = factor de llenado / tiempo de ciclo por episodio, distribucion empirica sobre las 100 semillas pareadas. "),
            x_axis=ax("Productivity", "Productividad", "1/s"), y_axis=ax("Fraction of episodes", "Fraccion de episodios", "-"),
            series=[chartkit.series(arm, bi(*lab), prods[arm][0], prods[arm][1], n=100) for arm, lab in (("policy", ("IL-2 policy", "Politica IL-2")), ("baseline", ("Scripted dig", "Excavacion con guion")))],
        )
    )  # fmt: skip
    return charts


# ------------------------------------------------------------------------------------------------------ the run
def compute(args: argparse.Namespace) -> dict[str, Any]:
    from pitstudio.robots.config import validate_task_params

    params = json.loads(Path(args.params).read_text(encoding="utf-8"))
    validate_task_params(params)
    machine = json.loads(Path(args.machine).read_text(encoding="utf-8"))
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    ro = Path(args.rollout)
    meta = json.loads((ro / "policy_meta.json").read_text(encoding="utf-8"))
    train = json.loads((Path(args.train) / "manifest.json").read_text(encoding="utf-8"))
    run_id = args.run_id
    arms = {a: dict(np.load(ro / f"arm_{a}.npz", allow_pickle=False)) for a in ("policy", "baseline")}
    task = params["task"]
    il1 = task == IL1
    if il1:
        rows_p, rows_b = il1_rows(arms["policy"], params, machine), il1_rows(arms["baseline"], params, machine)
        base_sha = hashlib.sha256(json.dumps(meta["arms"]["gains"], sort_keys=True).encode()).hexdigest()
        kinds = ("policy", "pure-pursuit-pid", "il1-episode")
    else:
        rows_p, rows_b = il2_rows(arms["policy"]), il2_rows(arms["baseline"])
        base_sha = json.loads((ro / "scripted_dig.json").read_text(encoding="utf-8"))["sha256"]
        kinds = ("policy", "scripted-dig", "dig-episode")
    tp = make_table(rows_p, policy=params["policy"], arm="policy", run_id=run_id, kind=kinds[0], controller_sha=meta["checkpoint_sha256"], column_set=kinds[2], out=out, name=f"{params['policy'].lower().replace('-', '')}_policy")
    tb = make_table(rows_b, policy=params["policy"], arm="baseline", run_id=run_id, kind=kinds[1], controller_sha=base_sha, column_set=kinds[2], out=out, name=f"{params['policy'].lower().replace('-', '')}_baseline")
    report = (ev.evaluate_il1 if il1 else ev.evaluate_il2)(tp, tb, seeds=params["seeds"])
    if report["status"] != "complete":
        raise ValueError(f"incomplete evaluation: {report['failed_check']}")
    acc = (ev.acceptance_table_il1(tp) if il1 else ev.acceptance_table_il2(tp))
    export = export_policy(task=task, checkpoint=Path(args.train) / "checkpoints" / meta["checkpoint"], goldens=ro / "goldens.npz", params=params, run_id=run_id, out=out, models=Path(args.models))
    if not export["parity"]["ok"]:
        raise ValueError("the exported policy fails its parity check")
    version = str(meta["versions"]["isaaclab"])
    prod = chartkit.producer(TOOL, METHOD, version, LABEL)
    case = "A2" if il1 else "A3"
    if il1:
        charts = il1_charts(report, acc, tp, tb, prod)
        charts.append(acceptance_chart("a2-il1-acceptance", case, acc, prod, SERVES_IL1))
        charts.append(not_run_chart("a2-il1-sim-to-sim", case, ("IL-1 sim-to-sim gap against the dynamic bicycle twin", "Brecha sim-a-sim de IL-1 frente al gemelo de bicicleta dinamica"), ("The twin runner was not run: no sim-to-sim gap is published (SC-014-05).", "El ejecutor del gemelo no se corrio: no se publica brecha sim-a-sim (SC-014-05)."), prod, ["SC-014-05"]))
    else:
        charts = il2_charts(report, tp, tb, prod)
        charts.append(_verdict_table("a3-il2-verdicts", case, ("IL-2 against the scripted dig: one verdict per metric", "IL-2 frente a la excavacion con guion: un veredicto por metrica"), prod, SERVES_IL2, report, [("fill_ge_0_8", "Fill factor >= 0.8", "fraction_kf_ge_0_8", "fraction_kf_ge_0_8", "-"), ("productivity", "Productivity (1/s)", "productivity_mean_per_s", "productivity_mean_per_s", "1/s")]))
        charts.append(acceptance_chart("a3-il2-acceptance", case, acc, prod, SERVES_IL2))
        charts.append(not_run_chart("a3-il2-fee-mpm", case, ("IL-2 FEE to MPM fill gap", "Brecha de llenado FEE a MPM de IL-2"), ("The coupled rigid-MPM smoke (T-014-063) was not run: IL-2b is not run and no FEE to MPM gap is published (FR-014-23).", "El ensayo acoplado rigido-MPM (T-014-063) no se corrio: IL-2b no se corrio y no se publica brecha FEE a MPM (FR-014-23)."), prod, ["SC-014-08"]))
    for c in charts:
        chartkit.write(c, out / "charts")
    summary = {
        "title": ("IL-1 haul-truck driving policy on a ramp of the Bingham pit design against pure pursuit + PID" if il1 else "IL-2 excavator dig policy in an FEE soil against a scripted dig"),
        "label": LABEL, "methods": ["M21"], "verdict": "ok", "headline": [], "rows": acc["rows"],
        "extra": {
            "report": report, "acceptance": acc, "training": {k: train.get(k) for k in ("num_envs", "gpu_hours", "state", "telemetry", "oom_fallback", "stopped_by_budget", "versions", "task_config_sha256", "approximations", "performance")},
            "evaluation": {"episodes": 100, "paired_seeds": True, "deterministic_actions": True, "checkpoint": meta["checkpoint"], "checkpoint_sha256": meta["checkpoint_sha256"], "baseline_sha256": base_sha, "rollout_gpu_hours": meta["gpu_hours"]},
            "export": export, "machine": machine["id"], "machine_note": "class-representative magnitudes, not a measured machine (provenance class derived)",
            "not_run": ["sim-to-sim gap against the twin (SC-014-05)"] if il1 else ["FEE to MPM gap (SC-014-08, FR-014-23)"],
        },
    }  # fmt: skip
    (out / "results-summary.json").write_text(json.dumps(summary, indent=1, sort_keys=True, default=str, allow_nan=False) + "\n", encoding="utf-8")
    return {"summary": str(out / "results-summary.json"), "charts": [c["id"] for c in charts], "verdicts": report["verdicts"], "export": export}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--task", required=True, choices=[IL1, IL2])
    ap.add_argument("--rollout", type=Path, required=True)
    ap.add_argument("--train", type=Path, required=True)
    ap.add_argument("--params", type=Path, required=True)
    ap.add_argument("--machine", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--models", type=Path, required=True)
    ap.add_argument("--run-id", required=True)
    args = ap.parse_args(argv)
    result = compute(args)
    print(json.dumps({k: v for k, v in result.items() if k != "verdicts"}, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
