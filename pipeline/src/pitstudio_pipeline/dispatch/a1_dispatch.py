# ruff: noqa: E501, PERF401, RUF028
"""Case A1 learned dispatch (spec 007, plan A1-U7; M3, M4, M5): the environment fidelity pre-check, the training stages `s30_train`
(PPO for the shared MLP and the dense-attention policy, on the GPU through the queue) and the paired comparison `s50_evaluate` on the
reference DES.

Subcommands (all read the A1 recipe `studio/recipes/cases/a1.yaml` and the pit design road network):
  fidelity   the SC-007-04 gate: the environment against the reference DES (fast mode, gated; traffic mode, reported) for the four rules
  train      `s30_train` for one architecture: refuses to start without an accepted fidelity report, trains under the GPU lock, exports the
             ONNX policy with its parity report against ONNX Runtime
  evaluate   `s50_evaluate`: the seven dispatchers on the same 30 pre-registered test seeds in the reference DES (traffic mode, engine
             profile), the paired tables and chart-series files

Every number is the pinned engine's or the learned policy's on calibrated synthetic haulage; the policies are trained on the vectorised
environment (no traffic layer) and judged on the reference DES, whose traffic and decision timing differ; nothing is validated against real
haul data. Dispatch verdicts follow FR-000-05: better only where the paired 95 % interval excludes 0.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import shutil
import statistics
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

import numpy as np
import torch
from scipy import stats

from .. import chartkit
from ..haulage.a1_run import NAMES as CLASSICAL_NAMES
from ..haulage.a1_run import design_bundle, sig
from ..haulage.adapter import run_shift
from ..haulage.honesty import BIAS_NOTE, LABEL
from ..haulage.honesty import stamp as honesty_stamp
from ..haulage.pin import load_pin, pin_sha256
from . import env as env_module
from .evaluate import assemble_table, row_from_kpis
from .export import export_policy, parity_report
from .fidelity import BASELINES, EnvFidelityError, fidelity_report, require_fidelity
from .policies import AttentionPolicy, MlpPolicy
from .seeds import test_seeds as preregistered_seeds
from .train import TrainConfig, train

bi = chartkit.bi
TOOL = "minehaulsim-pytorch"
METHOD = "paired comparison of seven dispatchers on the same pre-registered seeds in the reference discrete-event haulage simulation (traffic mode, engine profile)"
SERVES = ["FR-018-16", "FR-007-29", "SC-007-01", "SC-007-02"]
NAMES = {
    **{k: v for k, v in CLASSICAL_NAMES.items() if k in BASELINES},
    "lp": ("Two-stage LP", "LP de dos etapas"),
    "ppo": ("PPO, shared MLP (M4)", "PPO, MLP compartida (M4)"),
    "attention": ("Attention policy (M5)", "Politica de atencion (M5)"),
}
ORDER = ("fixed", "nearest", "sptf", "sq", "lp", "ppo", "attention")
VERDICT_TEXT = {
    "learned-better": "better (the paired 95 % interval excludes 0)",
    "baseline-better": "worse (the paired 95 % interval excludes 0)",
    "no-significant-difference": "no significant difference",
    "insufficient-evidence": "insufficient evidence",
}


def _stage(recipe: Path, stage_id: str, variant: str | None = None) -> dict:
    import yaml

    doc = yaml.safe_load(recipe.read_text(encoding="utf-8"))
    for s in doc["stages"]:
        if s["id"] == stage_id and (variant is None or s.get("variant") == variant):
            return s
    raise SystemExit(f"recipe {recipe} has no stage {stage_id} {variant or ''}")


def _bundles(data_root: Path, p: dict, fleets: list[int], dispatcher: str = "fixed") -> list[dict]:
    geo = json.loads((data_root / p["inputs"]["road_network"]).read_text(encoding="utf-8"))
    return [design_bundle(geo, p["scenario"], n, dispatcher) for n in fleets]


def _write_json(path: Path, doc: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=1, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8", newline="\n")
    return path


def _summ(values: list[float]) -> dict[str, float | None]:
    xs = [v for v in values if v is not None]
    if len(xs) < 2:
        return {"mean": xs[0] if xs else None, "lo": None, "hi": None, "n": len(xs)}
    m, s = statistics.fmean(xs), statistics.stdev(xs)
    h = float(stats.t.ppf(0.975, len(xs) - 1)) * s / math.sqrt(len(xs))
    return {"mean": m, "lo": m - h, "hi": m + h, "n": len(xs)}


def _version() -> str:
    import minehaulsim

    from pitstudio.cases.d1.design_grid import minephys_identity

    return f"{minehaulsim.__version__}+mp{minephys_identity()}+torch{torch.__version__.split('+')[0]}"


# --------------------------------------------------------------------------------------------------------------------------
# fidelity
# --------------------------------------------------------------------------------------------------------------------------
def _des_th(args: tuple[str, int]) -> float:
    path, seed = args
    return float(run_shift(Path(path), seed=seed).trace["results"]["tonnes_t"])


def fidelity_stage(params: dict, data_root: Path, out: Path, work: Path, workers: int) -> Path:
    fid = params["fidelity"]
    seeds = [fid["first_seed"] + i for i in range(fid["seeds"])]
    bundles = _bundles(data_root, params, fid["fleets"])
    work.mkdir(parents=True, exist_ok=True)
    jobs, index = [], []
    for b in bundles:
        for d in BASELINES:
            for mode in ("fast", "traffic"):
                path = work / f"{b['id']}-{d}-{mode}.json"
                path.write_text(json.dumps({**b, "dispatcher": {"id": d}, "mode": mode}), encoding="utf-8")
                for s in seeds:
                    jobs.append((str(path), s))
                    index.append((b["id"], d, mode, s))
    with ProcessPoolExecutor(max_workers=workers) as pool:
        tonnes = list(pool.map(_des_th, jobs, chunksize=4))
    cache = {k: t for k, t in zip(index, tonnes, strict=True)}
    reports = {}
    for b in bundles:
        hours = b["horizon_s"] / 3600.0
        reports[b["id"]] = fidelity_report(
            b,
            seeds=seeds,
            tolerance=fid["tolerance"],
            dt_s=params["ppo"]["dt_s"],
            des_runner=lambda bb, d, m, s, h=hours: cache[(bb["id"], d, m, s)] / h,
        )
    doc = {
        "kind": "env-fidelity",
        "seeds": seeds,
        "fleets": fid["fleets"],
        "tolerance": fid["tolerance"],
        "accepted": all(r["accepted"] for r in reports.values()),
        "bundles": {b["id"]: hashlib.sha256(json.dumps(b, sort_keys=True).encode()).hexdigest() for b in bundles},
        "reports": reports,
        "label": LABEL,
    }
    shutil.rmtree(work, ignore_errors=True)
    return _write_json(out / "env-fidelity.json", doc)


def _check_fidelity(path: Path, bundles: list[dict]) -> dict:
    doc = json.loads(path.read_text(encoding="utf-8"))
    for b in bundles:
        if (
            b["id"] in doc["bundles"]
            and doc["bundles"][b["id"]] != hashlib.sha256(json.dumps(b, sort_keys=True).encode()).hexdigest()
        ):
            raise EnvFidelityError(f"the fidelity report {path.name} was made for another scenario than {b['id']}")
    for rep in doc["reports"].values():
        require_fidelity(rep)
    return doc


# --------------------------------------------------------------------------------------------------------------------------
# training
# --------------------------------------------------------------------------------------------------------------------------
class _GuardBackend:
    """The GPU session of the queue job: the machine lock is held by `gpu_session`; the guard is polled every iteration and during rollouts."""

    device = "cuda"

    def __init__(self, guard: Any) -> None:
        self._guard = guard

    def lock(self):
        import contextlib

        return contextlib.nullcontext()

    def check(self, iteration: int, batch: int) -> None:
        self._guard.check()

    def heartbeat(self) -> None:
        self._guard.check()


class _CpuBackend:
    device = "cpu"

    def lock(self):
        import contextlib

        return contextlib.nullcontext()

    def check(self, iteration: int, batch: int) -> None:
        return None


def golden_states(bundles: list[dict], n: int, seed: int, dt_s: float) -> list[dict]:
    """`n` real decision states (batch 1, DC-007-04 layout) sampled from environment rollouts with random valid actions."""
    out: list[dict] = []
    gen = torch.Generator().manual_seed(seed)
    cfgs = [env_module.EnvConfig.from_bundle(b, dt_s=dt_s) for b in bundles]
    k = 0
    while len(out) < n:
        env = env_module.VectorEnv(cfgs[k % len(cfgs)], batch=4, seeds=[seed + 100 * k + i for i in range(4)])
        res = env.reset()
        step = 0
        while not bool(res.done.all()) and len(out) < n:
            for b in range(4):
                if not bool(res.done[b]) and step % 7 == b and int(res.obs["target_mask"][b].sum()) >= 2:
                    out.append(
                        {
                            key: res.obs[key][b : b + 1].numpy().copy()
                            for key in ("truck", "target", "truck_mask", "target_mask")
                        }
                    )
            probs = res.obs["target_mask"].float() + 1e-6 * (~res.obs["target_mask"]).float()
            probs[res.done] = 0.0
            probs[res.done, 0] = 1.0
            res = env.step(torch.multinomial(probs, 1, generator=gen).squeeze(1))
            step += 1
        k += 1
    return out[:n]


def _rel(path: Path, root: Path) -> str:
    return path.relative_to(root).as_posix()


def train_stage(
    params: dict, data_root: Path, out: Path, models: Path, fidelity: Path, dry_run: bool, oom_fallbacks: int
) -> list[Path]:
    arch, ppo = params["arch"], params["ppo"]
    fleets = params["training_fleets"]
    bundles = _bundles(data_root, params, fleets)
    seeds_n = params["train_seeds"]
    pool = [params["first_train_seed"] + i for i in range(seeds_n)]
    val = [params["first_train_seed"] + seeds_n + i for i in range(params["val_seeds"])]
    if dry_run:
        from ..perception.gpujob import assert_cuda

        assert_cuda()
        print(
            f"[a1-train {arch}] dry run: CUDA {torch.cuda.get_device_name(0)}; toy training on the CPU, export and parity"
        )
        bundles = bundles[:2]
        ppo = {**ppo, "iterations": 2, "block_iters": 1, "decisions_per_iter": 6}
        params = {**params, "batch": 2}
        pool, val = pool[:8], val[:2]
        models = out / "dry-models"
    else:
        _check_fidelity(fidelity, bundles)
    cfg = TrainConfig(
        arch=arch, bundle=bundles[0], extra_bundles=bundles[1:], iterations=ppo["iterations"], block_iters=ppo["block_iters"], batch=params["batch"],
        seed_pool=pool, val_seed_pool=val, decisions_per_iter=ppo["decisions_per_iter"], epochs=ppo["epochs"], lr=ppo["lr"], gamma=ppo["gamma"],
        lam=ppo["lam"], clip=ppo["clip"], seed=params["seed"], dt_s=ppo["dt_s"], device="cpu" if dry_run else "cuda", ent_coef=ppo["ent_coef"],
        minibatch=ppo["minibatch"], oom_fallbacks=oom_fallbacks,
    )  # fmt: skip
    if dry_run:
        result = train(cfg, out_dir=models / arch, backend=_CpuBackend())
    else:
        from ..perception.gpujob import gpu_session

        with gpu_session() as guard:
            os.environ["PITSTUDIO_HELD_LOCKS"] = (
                "gpu0.compute"  # as the runner sets it after taking the lock (spec 002, FR-002-63)
            )
            result = train(cfg, out_dir=models / arch, backend=_GuardBackend(guard), resume=True)
    policy = (MlpPolicy if arch == "m4" else AttentionPolicy)(seed=cfg.seed, **cfg.policy_kwargs)
    policy.load_state_dict(result.model_state)
    pid = "ppo" if arch == "m4" else "attention"
    doc = export_policy(policy, out_dir=out / "policy", artefact_id=f"a1-dispatch-{pid}-onnx")
    states = golden_states(bundles, 200, params["seed"], ppo["dt_s"])
    parity = parity_report(policy, out / "policy", states)
    paths = [
        _write_json(out / "parity-report.json", parity),
        out / "policy" / "policy.onnx",
        out / "policy" / "policy-io.json",
    ]
    paths.append(
        _write_json(
            out / "train-manifest.json",
            {
                **result.manifest,
                "metrics": result.metrics,
                "label": LABEL,
                "onnx_sha256": doc["policy"]["onnx"]["sha256"],
            },
        )
    )
    print(
        f"[a1-train {arch}] iterations {len(result.metrics)}, fallbacks {result.manifest['fallbacks']}, parity {parity['status']} (max abs {parity['max_abs_diff']:.2e})"
    )
    if not parity["passed"] and not dry_run:
        raise SystemExit(f"the exported {pid} policy was rejected by the parity gate (SC-007-03)")
    return paths


# --------------------------------------------------------------------------------------------------------------------------
# evaluation
# --------------------------------------------------------------------------------------------------------------------------
def _eval_one(args: tuple[str, int, str, int, tuple[str, str] | None]) -> dict:
    path, seed, dispatcher, fleet, policy_files = args
    res = run_shift(
        Path(path), seed=seed, policy_files=(Path(policy_files[0]), Path(policy_files[1])) if policy_files else None
    )
    return row_from_kpis(res.kpis, seed=seed, dispatcher=dispatcher, fleet_size=fleet)


def evaluate_stage(
    params: dict,
    data_root: Path,
    out: Path,
    policies: dict[str, Path],
    trains: dict[str, Path],
    fidelity: Path,
    work: Path,
    workers: int,
    reuse: bool = False,
) -> list[Path]:
    fleets, seeds = params["fleets"], list(params["test_seeds"])
    if seeds != preregistered_seeds(len(seeds)) or len(seeds) < 30:
        raise SystemExit("the recipe's test seeds are not the pre-registered ones (FR-007-28)")
    work.mkdir(parents=True, exist_ok=True)
    jobs: list[tuple] = []
    sha = {}
    available = [d for d in ORDER if d in BASELINES or d == "lp" or d in policies]
    base = _bundles(data_root, params, fleets)
    for b in base:
        n = len(b["fleet"])
        sha[n] = hashlib.sha256(json.dumps(b, sort_keys=True).encode()).hexdigest()
        for d in available:
            bd = {**b, "dispatcher": {"id": d}}
            files = None
            if d == "lp":
                bd["dispatcher"] = {"id": "lp", "lp": {"blend_floors": []}}
            elif d in policies:
                io = json.loads((policies[d] / "policy-io.json").read_text(encoding="utf-8"))
                bd["dispatcher"] = {
                    "id": d,
                    "policy": {
                        "artefact_id": io["policy"]["artefact_id"],
                        "onnx_sha256": io["policy"]["onnx"]["sha256"],
                        "layout_version": 1,
                    },
                }
                files = (str(policies[d] / "policy.onnx"), str(policies[d] / "policy-io.json"))
            path = work / f"{d}-{n}.json"
            path.write_text(json.dumps(bd), encoding="utf-8")
            jobs += [(str(path), s, d, n, files) for s in seeds]
    cached = out / "dispatch-eval.json"
    if reuse and cached.exists():  # the rows of an earlier run of this folder: only the tables and charts are rebuilt
        rows = json.loads(cached.read_text(encoding="utf-8"))["rows"]
    else:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            rows = list(pool.map(_eval_one, jobs, chunksize=2))
    shutil.rmtree(work, ignore_errors=True)
    pin = load_pin()
    table = assemble_table(
        rows, id="a1-dispatch-eval", recipe="a1-dispatch-evaluate", engine={"package": pin["package"], "version": pin["version"], "pin_sha256": pin_sha256(None)},
        scenarios=[{"fleet_size": n, "bundle_sha256": h} for n, h in sorted(sha.items())], test_seeds=seeds, honesty=honesty_stamp(),
    )  # fmt: skip
    return _outputs(params, table, trains, fidelity, out)


def _pair_row(rows: list[dict], n: int, a_id: str, b_id: str) -> list:
    """A row of the paired table for two dispatchers that are not learned policies: mean difference in t/h and its paired-t 95 % interval."""
    a = {r["seed"]: r["production_t_per_h"] for r in rows if r["dispatcher"] == a_id and r["fleet_size"] == n}
    b = {r["seed"]: r["production_t_per_h"] for r in rows if r["dispatcher"] == b_id and r["fleet_size"] == n}
    common = sorted(set(a) & set(b))
    d = np.array([a[s] - b[s] for s in common], dtype=np.float64)
    if len(common) < 30:
        return [n, NAMES[a_id][0], NAMES[b_id][0], None, None, None, len(common), VERDICT_TEXT["insufficient-evidence"]]
    half = float(stats.t.ppf(0.975, len(d) - 1)) * float(d.std(ddof=1)) / math.sqrt(len(d))
    lo, hi = float(d.mean()) - half, float(d.mean()) + half
    verdict = "learned-better" if lo > 0 else "baseline-better" if hi < 0 else "no-significant-difference"
    text = VERDICT_TEXT[verdict] if a_id != b_id else ""
    return [n, NAMES[a_id][0], NAMES[b_id][0], sig(float(d.mean()), 5), sig(lo, 5), sig(hi, 5), len(d), text]


def _agg(rows: list[dict], key: str, d: str, n: int) -> dict:
    return _summ([r[key] for r in rows if r["dispatcher"] == d and r["fleet_size"] == n])


def _outputs(params: dict, table: dict, trains: dict[str, Path], fidelity: Path, out: Path) -> list[Path]:
    rows, fleets = table["rows"], sorted({r["fleet_size"] for r in table["rows"]})
    present = [d for d in ORDER if any(r["dispatcher"] == d for r in rows)]
    n_seeds = len(table["test_seeds"])
    prod = chartkit.producer(TOOL, METHOD, _version(), f"{LABEL}; known DES cycle-time bias, see the run summary")
    charts: list[dict] = []

    def lines(cid, title_en, title_es, key, y_en, y_es, unit, kpi):
        ser = []
        for d in present:
            a = [_agg(rows, key, d, n) for n in fleets]
            ser.append(
                chartkit.series(
                    d, bi(*NAMES[d]), fleets, [sig(x["mean"]) for x in a], n=n_seeds, lo=[sig(x["lo"]) for x in a], hi=[sig(x["hi"]) for x in a],
                    band_label=bi(f"95 % interval over {n_seeds} paired seeds (Student t)", f"Intervalo de 95 % sobre {n_seeds} semillas pareadas (t de Student)"),
                )
            )  # fmt: skip
        return chartkit.chart(
            cid, "A1", "line", bi(title_en, title_es), prod, SERVES, kpi=kpi,
            caption=bi(
                f"Calibrated synthetic DES, 8 h shift (first hour discarded), three loader faces on the pit road network, traffic mode, {n_seeds} pre-registered test seeds shared by every dispatcher.",
                f"DES sintetico calibrado, turno de 8 h (primera hora descartada), tres frentes en la red del pit, modo trafico, {n_seeds} semillas de prueba preinscritas comunes a todos los despachos.",
            ),
            x_axis=chartkit.axis("Trucks in the fleet", "Camiones en la flota", "1"), y_axis=chartkit.axis(y_en, y_es, unit), series=ser,
        )  # fmt: skip

    charts.append(
        lines(
            "a1-compare-throughput",
            "Throughput of seven dispatchers against fleet size",
            "Rendimiento de siete despachos segun el tamano de la flota",
            "production_t_per_h",
            "Throughput",
            "Rendimiento",
            "t/h",
            "throughput",
        )
    )
    charts.append(
        lines(
            "a1-compare-queue",
            "Queue time at the loaders of seven dispatchers",
            "Tiempo en cola en las palas de siete despachos",
            "queue_time_mean_min",
            "Mean queue time at the loaders",
            "Tiempo medio en cola en las palas",
            "min",
            "queue_time",
        )
    )
    charts.append(
        lines(
            "a1-compare-hours-per-kt",
            "Truck-hours per kilotonne of seven dispatchers",
            "Horas-camion por kilotonelada de siete despachos",
            "truck_hours_per_kt",
            "Truck-hours per kt",
            "Horas-camion por kt",
            "h/kt",
            "cost_per_tonne",
        )
    )
    cols = [
        {"id": "fleet", "label": bi("Trucks", "Camiones"), "type": "number", "unit": "1"},
        {"id": "learned", "label": bi("Dispatcher", "Despacho"), "type": "text"},
        {"id": "baseline", "label": bi("Against", "Contra"), "type": "text"},
        {"id": "diff", "label": bi("Mean difference", "Diferencia media"), "type": "number", "unit": "t/h"},
        {
            "id": "low",
            "label": bi("95 % interval, low", "Intervalo de 95 %, inferior"),
            "type": "number",
            "unit": "t/h",
        },
        {
            "id": "high",
            "label": bi("95 % interval, high", "Intervalo de 95 %, superior"),
            "type": "number",
            "unit": "t/h",
        },
        {"id": "pairs", "label": bi("Paired seeds", "Semillas pareadas"), "type": "number", "unit": "1"},
        {"id": "verdict", "label": bi("Verdict", "Veredicto"), "type": "text"},
    ]
    trows = []
    for n in fleets:  # the LP and the other classical rules against SPTF, by the same paired-t rule
        for a_id in ("lp", "nearest", "sq", "fixed"):
            if a_id in present:
                trows.append(_pair_row(rows, n, a_id, "sptf"))
    for c in table["comparisons"]:
        ci = c["ci95"]
        trows.append(
            [
                c["fleet_size"],
                NAMES[c["learned"]][0],
                NAMES[c["baseline"]][0],
                sig(c["mean_diff_t_per_h"], 5) if ci else None,
                sig(ci["low_t_per_h"], 5) if ci else None,
                sig(ci["high_t_per_h"], 5) if ci else None,
                c["n_pairs"],
                VERDICT_TEXT[c["verdict"]],
            ]
        )
    charts.append(
        chartkit.chart(
            "a1-compare-paired-table", "A1", "table", bi("Dispatchers against SPTF and learned dispatch against the baselines, paired by seed", "Despachos contra SPTF y despacho aprendido contra las bases, pareado por semilla"), prod, SERVES,
            caption=bi(
                f"Throughput difference, dispatcher minus baseline, on the same {n_seeds} test seeds with the paired-t 95 % interval; better only where it excludes 0 (FR-000-05).",
                f"Diferencia de rendimiento, despacho menos base, en las mismas {n_seeds} semillas de prueba, intervalo t pareado de 95 %; mejor solo si excluye 0 (FR-000-05).",
            ),
            table={"columns": cols, "rows": trows},
        )
    )  # fmt: skip
    fid_doc = json.loads(fidelity.read_text(encoding="utf-8")) if fidelity.exists() else None
    if fid_doc:
        fcols = [
            {"id": "fleet", "label": bi("Trucks", "Camiones"), "type": "number", "unit": "1"},
            {"id": "rule", "label": bi("Rule", "Regla"), "type": "text"},
            {"id": "mode", "label": bi("DES mode", "Modo del DES"), "type": "text"},
            {"id": "des", "label": bi("DES throughput", "Rendimiento del DES"), "type": "number", "unit": "t/h"},
            {
                "id": "env",
                "label": bi("Environment throughput", "Rendimiento del entorno"),
                "type": "number",
                "unit": "t/h",
            },
            {"id": "gap", "label": bi("Relative gap", "Brecha relativa"), "type": "number", "unit": "%"},
            {"id": "gate", "label": bi("Gate (3 %)", "Puerta (3 %)"), "type": "text"},
        ]
        frows = []
        for bid, rep in fid_doc["reports"].items():
            fleet = int(bid.rsplit("-n", 1)[1])
            for mode in ("fast", "traffic"):
                for name, v in rep[mode].items():
                    frows.append(
                        [
                            fleet,
                            NAMES[name][0],
                            mode,
                            sig(v["des_mean_th"], 5),
                            sig(v["env_mean_th"], 5),
                            sig(100 * v["rel_gap"], 3),
                            ("passed" if v["passed"] else "failed") if mode == "fast" else "reported, not gated",
                        ]
                    )
        charts.append(
            chartkit.chart(
                "a1-env-fidelity", "A1", "table", bi("Training environment against the reference DES", "Entorno de entrenamiento contra el DES de referencia"), prod, ["SC-007-04"],
                caption=bi(
                    f"Mean throughput of the four classical rules over {len(fid_doc['seeds'])} seeds: environment against the reference DES, fast mode gated at 3 %, traffic mode reported only.",
                    f"Rendimiento medio de las cuatro reglas clasicas en {len(fid_doc['seeds'])} semillas: entorno contra el DES de referencia, modo rapido con puerta de 3 %, modo trafico solo informado.",
                ),
                table={"columns": fcols, "rows": frows},
            )
        )  # fmt: skip
    curve = []
    for arch, tdir in sorted(trains.items()):
        m = json.loads((tdir / "train-manifest.json").read_text(encoding="utf-8"))["metrics"]
        fl = params["training_fleets"]
        for f_i, f in enumerate(fl):
            pts = [x for x in m if (x["iteration"] - 1) % len(fl) == f_i]
            curve.append(
                chartkit.series(
                    f"{arch}-{f}",
                    bi(
                        f"{NAMES['ppo' if arch == 'ppo' else 'attention'][0]}, {f} trucks",
                        f"{NAMES['ppo' if arch == 'ppo' else 'attention'][1]}, {f} camiones",
                    ),
                    [x["iteration"] for x in pts],
                    [sig(x["tonnes_mean"]) for x in pts],
                )
            )
    if curve:
        charts.append(
            chartkit.chart(
                "a1-train-curves", "A1", "line", bi("Training curves of the two policies", "Curvas de entrenamiento de las dos politicas"), prod, ["FR-007-26"],
                caption=bi("Mean tonnes dumped per 8 h training episode of the vectorised environment, by training iteration and fleet size (the iteration cycles through the training fleet sizes).", "Toneladas medias descargadas por episodio de entrenamiento de 8 h del entorno vectorizado, por iteracion y tamano de flota (la iteracion recorre los tamanos de flota de entrenamiento)."),
                x_axis=chartkit.axis("PPO iteration", "Iteracion de PPO", "1"), y_axis=chartkit.axis("Tonnes dumped per episode (training environment)", "Toneladas por episodio (entorno de entrenamiento)", "t"), series=curve,
            )
        )  # fmt: skip
    # headline and summary
    big = fleets[-1]
    best = max(present, key=lambda d: _agg(rows, "production_t_per_h", d, big)["mean"])
    a = _agg(rows, "production_t_per_h", best, big)
    q = _agg(rows, "queue_time_mean_min", best, big)
    mf = _agg(rows, "match_factor", best, big)
    where = f"{NAMES[best][0]}, {big} trucks, {n_seeds} paired seeds, 8 h shift"
    sptf = {(c["fleet_size"], c["learned"]): c for c in table["comparisons"] if c["baseline"] == "sptf"}
    verdicts = "; ".join(
        f"{NAMES[c['learned']][0]} against SPTF at {c['fleet_size']} trucks: {VERDICT_TEXT[c['verdict']]}"
        + (
            f" ({c['mean_diff_t_per_h']:+.0f} t/h, 95 % [{c['ci95']['low_t_per_h']:+.0f}, {c['ci95']['high_t_per_h']:+.0f}])"
            if c["ci95"]
            else ""
        )
        for (_, _), c in sorted(sptf.items())
    )
    lp_rows = [_pair_row(rows, n, "lp", "sptf") for n in fleets if "lp" in present]
    verdicts = "; ".join(
        filter(
            None,
            [
                verdicts,
                *(
                    f"Two-stage LP against SPTF at {r[0]} trucks: {r[7]} ({r[3]:+.0f} t/h, 95 % [{r[4]:+.0f}, {r[5]:+.0f}])"
                    for r in lp_rows
                    if r[3] is not None
                ),
            ],
        )
    )
    headline = [
        {"kpi": "throughput", "name": f"Highest mean throughput of the {len(present)} dispatchers at {big} trucks", "unit": "t/h", "value": sig(a["mean"], 5), "note": f"{where}; 95 % half-width {(a['hi'] - a['lo']) / 2:.0f} t/h; {verdicts or 'no learned policy was evaluated'}; calibrated synthetic, not validated against real data"},
        {"kpi": "queue_time", "name": f"Mean queue time at the loaders of that dispatcher at {big} trucks", "unit": "min", "value": sig(q["mean"], 4), "note": where},
        {"kpi": "match_factor", "name": f"Match factor of that dispatcher at {big} trucks", "unit": "1", "value": sig(mf["mean"], 4), "note": f"{where}; 1 means balanced"},
    ]  # fmt: skip
    summary = {
        "title": "Learned dispatch against classical rules and the two-stage LP on the Bingham pit haulage simulation, paired on the same seeds",
        "label": f"{LABEL}. {BIAS_NOTE}",
        "methods": ["M3", "M4", "M5"],
        "verdict": "ok",
        "headline": headline,
        "rows": [
            {
                "dispatcher": d,
                "trucks": n,
                "throughput_tph": sig(_agg(rows, "production_t_per_h", d, n)["mean"], 6),
                "queue_min": sig(_agg(rows, "queue_time_mean_min", d, n)["mean"], 5),
                "match_factor": sig(_agg(rows, "match_factor", d, n)["mean"], 5),
                "seeds": n_seeds,
            }
            for d in present
            for n in fleets
        ],  # fmt: skip
        "extra": {
            "engine": f"minehaulsim {load_pin()['version']}",
            "variate_profile": "engine",
            "mode": "traffic",
            "seeds": n_seeds,
            "test_seeds": "the first 8 bytes of SHA-256('pitstudio/a1/test/' + i) shifted right by one bit, i = 0 to 29, committed in studio/recipes/cases/a1.yaml before any training run",
            "fleet_sizes": fleets,
            "dispatchers": present,
            "comparisons": [
                {
                    "fleet_size": c["fleet_size"],
                    "learned": c["learned"],
                    "baseline": c["baseline"],
                    "n_pairs": c["n_pairs"],
                    "status": c["status"],
                    "verdict": c["verdict"],
                    "mean_diff_t_per_h": c["mean_diff_t_per_h"],
                    "ci95": c["ci95"],
                }
                for c in table["comparisons"]
            ],
            "cost_per_tonne": "not computed: no truck or loader hourly rate was supplied and none has a source (FR-007-08); truck-hours per kilotonne is shown instead",
            "assumptions": [
                "the policies were trained on a vectorised environment with free-flow legs, FCFS queues and decisions at a 10 s tick, with no traffic layer; they are judged on the reference DES in traffic mode, where decisions are immediate and trucks queue on the road: the gap between the two is reported in the fidelity table, not corrected",
                "the DES observation of a learned policy estimates what the engine does not expose: a truck's remaining travel time is its free-flow ETA at departure, a loading truck's time left is the loader's time to free, a dumping truck's time left is the nominal dump time minus the time since arrival",
                "the two-stage LP uses queue-free round trips of the reference router, loader and dump rates of the engine's nominal service times and re-solves only when a truck or a loader breaks or is repaired (none do here)",
                "the engine's truck and loader classes are class-representative public-specification magnitudes, not OEM-exact; speed limits and rolling resistance are illustrative and UNVERIFIED",
                BIAS_NOTE,
            ],
        },
    }
    paths = [_write_json(out / "dispatch-eval.json", table), _write_json(out / "results-summary.json", summary)]
    paths += [chartkit.write(c, out / "charts") for c in charts]
    for arch, tdir in trains.items():
        for name in ("parity-report.json", "train-manifest.json"):
            dst = out / f"{arch}-{name}"
            shutil.copyfile(tdir / name, dst)
            paths.append(dst)
        for name in ("policy.onnx", "policy-io.json"):
            dst = out / "policies" / arch / name
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(tdir / "policy" / name, dst)
            paths.append(dst)
    if fid_doc:
        dst = out / "env-fidelity.json"
        shutil.copyfile(fidelity, dst)
        paths.append(dst)
    return paths


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("fidelity", "train", "evaluate"):
        p = sub.add_parser(name)
        p.add_argument("--recipe", type=Path, required=True)
        p.add_argument("--data-root", type=Path, required=True)
        p.add_argument("--out", type=Path, required=True)
        p.add_argument("--work", type=Path, help="scratch folder (removed afterwards)")
        p.add_argument("--workers", type=int, default=min(8, os.cpu_count() or 1))
        if name == "train":
            p.add_argument("--variant", required=True, choices=("ppo-mlp", "ppo-attention"))
            p.add_argument("--models", type=Path, required=True)
            p.add_argument("--fidelity", type=Path, required=True)
            p.add_argument("--dry-run", action="store_true")
        if name == "evaluate":
            p.add_argument(
                "--train-dir", action="append", default=[], help="arch=DIR of a finished train stage (ppo, attention)"
            )
            p.add_argument("--fidelity", type=Path, required=True)
            p.add_argument(
                "--reuse-rows",
                action="store_true",
                help="rebuild tables and charts from the dispatch-eval.json already in --out",
            )
    a = ap.parse_args(argv)
    if a.cmd == "fidelity":
        path = fidelity_stage(_stage(a.recipe, "s30_train", "ppo-mlp")["params"], a.data_root, a.out, a.work, a.workers)
        print(path)
        return 0
    if a.cmd == "train":
        stage = _stage(a.recipe, "s30_train", a.variant)
        paths = train_stage(
            stage["params"], a.data_root, a.out, a.models, a.fidelity, a.dry_run, len(stage["retry"]["oom_fallback"])
        )
        for p in paths:
            print(_rel(p, a.out))
        return 0
    trains = {kv.split("=", 1)[0]: Path(kv.split("=", 1)[1]) for kv in a.train_dir}
    pol = {k: v / "policy" for k, v in trains.items()}
    s30 = _stage(a.recipe, "s30_train", "ppo-mlp")["params"]
    params = {
        **_stage(a.recipe, "s50_evaluate", "dispatch-compare")["params"],
        "inputs": s30["inputs"],
        "scenario": s30["scenario"],
        "training_fleets": s30["training_fleets"],
    }
    paths = evaluate_stage(params, a.data_root, a.out, pol, trains, a.fidelity, a.work, a.workers, a.reuse_rows)
    for p in paths:
        print(_rel(p, a.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
