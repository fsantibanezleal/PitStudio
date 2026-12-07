"""D11: the Warp DEM settles a subset of the D1 piles; how far does the visible surface differ from the height-field settle?

    python -m pitstudio_pipeline.fragmentation.d1_dem --run RUN --seeds A:B [--device cuda] [--profile dry] [--lock FILE]

The 520 piles of the dataset are settled by gravity deposition on a height field (`pileset.settle`, CPU, seconds). That is a
choice of this unit, not of the physics: a soft-sphere DEM (spec 005, `pitstudio_studio.physics.dem`) is the physical
reference. For a subset of piles (the same fragment tables) this stage lets the DEM settle a loose column of the same
spheres under gravity (a column collapse onto a plate, rest when the 99th percentile speed falls below 0.05 m/s), then
compares what a camera sees: the fragments with a pixel in the four views of each pile (z-buffer of the same sphere
renderer for both settles, the same cameras), their volume-weighted x50, x80 and passing curve. The exact PSD of the pile is
identical in both settles (same table); only the arrangement, and so the visible surface, differs. The result is the
measured size of the difference the height-field choice makes, never a claim about real muck piles. Run in the studio
environment (Warp); one JSON per pile (`dem/pile-<seed>.json`, resumable) and `dem-subset.json`.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np

from pitstudio_pipeline.fragmentation import pile, pilecam, pileset

PHI = 0.2  # solid fraction of the initial loose column
SETTLED_SPEED = 0.05  # m/s, 99th percentile particle speed at rest
T_MIN, T_MAX = 1.5, 8.0  # simulated seconds
WALL_BUDGET_S = 20 * 60
CHUNK = 500
GRID_POINTS = 64
VIEWS = pileset.VIEWS_PER_PILE


def visible_sizes(ids: np.ndarray, size_m: np.ndarray) -> np.ndarray:
    """Sizes of the fragments that have at least one pixel in a view (ids are fragment ids, 0 = no fragment)."""
    seen = np.unique(ids[ids > 0])
    return np.asarray(size_m)[seen.astype(np.int64) - 1]


def passing_on_grid(sizes: np.ndarray, grid: np.ndarray) -> np.ndarray:
    """Volume-weighted passing fraction of `sizes` (weights pi x^3 / 6) at every size of `grid`."""
    x = np.asarray(sizes, dtype=np.float64)
    if x.size == 0:
        raise ValueError("sizes: no visible fragment")
    w = x**3
    return np.array([w[x <= g].sum() for g in grid]) / w.sum()


def ks_distance(a: np.ndarray, b: np.ndarray) -> float:
    """Largest absolute difference between two passing curves on one grid."""
    if np.shape(a) != np.shape(b):
        raise ValueError("curves must share one grid")
    return float(np.max(np.abs(np.asarray(a) - np.asarray(b))))


def compare_views(sizes_hf: Sequence[np.ndarray], sizes_dem: Sequence[np.ndarray], grid: np.ndarray) -> dict[str, float]:
    """Difference of the visible surface of two settles, averaged over the views of one pile."""
    d50, d80, ks = [], [], []
    for a, b in zip(sizes_hf, sizes_dem, strict=True):
        d50.append(pile.volume_quantile(b, 0.5) - pile.volume_quantile(a, 0.5))
        d80.append(pile.volume_quantile(b, 0.8) - pile.volume_quantile(a, 0.8))
        ks.append(ks_distance(passing_on_grid(a, grid), passing_on_grid(b, grid)))
    return {"delta_x50_m": float(np.mean(d50)), "delta_x80_m": float(np.mean(d80)), "ks": float(np.mean(ks))}


def dem_settle(table: pile.PileTable, *, seed: int, device: str, guard: Any = None, t_max: float = T_MAX) -> tuple[np.ndarray, dict[str, Any]]:
    """Placements [N, 7] (identity quaternions: the DEM spheres do not rotate their rocks) and the run record."""
    from pitstudio_studio.physics.dem.benchmarks import SLOT_MATERIAL
    from pitstudio_studio.physics.dem.step import DemSimulation, Plane, rayleigh_time_step

    rng = np.random.default_rng([int(seed), 5151])
    radius = table.size_m / 2.0
    n = table.count
    r_col = 0.7 * (table.v_real / 0.6 / (math.pi / 3.0 * math.tan(math.radians(35.0)))) ** (1.0 / 3.0)
    h_col = table.v_real / (PHI * math.pi * r_col**2)
    rr = r_col * np.sqrt(rng.uniform(0.0, 1.0, n))
    th = rng.uniform(0.0, 2.0 * math.pi, n)
    pos = np.stack([rr * np.cos(th), rr * np.sin(th), radius + rng.uniform(0.0, h_col, n)], axis=1)
    dt = 0.2 * rayleigh_time_step(SLOT_MATERIAL, float(radius.min())) * 0.75
    sim = DemSimulation(pos, radius, SLOT_MATERIAL, dt, walls=(Plane(point=(0.0, 0.0, 0.0), normal=(0.0, 0.0, 1.0)),), contact_capacity=24, device=device)
    started, steps, status = time.perf_counter(), 0, "t-max"
    while True:
        sim.step(CHUNK)
        steps += CHUNK
        if guard is not None:
            guard.check()
        t = steps * dt
        p99 = float(np.percentile(np.linalg.norm(sim.velocities, axis=1), 99))
        if t >= T_MIN and p99 < SETTLED_SPEED:
            status = "settled"
            break
        if t >= t_max:
            break
        if time.perf_counter() - started > WALL_BUDGET_S:
            status = "wall-budget"
            break
    p = np.asarray(sim.positions, dtype=np.float64)
    weights = table.mass_kg
    p[:, 0] -= float(np.average(p[:, 0], weights=weights))
    p[:, 1] -= float(np.average(p[:, 1], weights=weights))
    placed = np.zeros((n, 7))
    placed[:, :3] = p
    placed[:, 3] = 1.0
    record = {"status": status, "steps": steps, "sim_time_s": steps * dt, "dt_s": dt, "wall_s": time.perf_counter() - started, "p99_speed": p99,
              "min_z_over_r": float((p[:, 2] / radius).min()), "finite": bool(np.isfinite(p).all()), "fragments": n}  # fmt: skip
    return placed, record


def one_pile(seed: int, device: str, guard: Any, scale: float, t_max: float) -> dict[str, Any]:
    p = pileset.draw_parameters(seed)
    table = pile.generate_pile(**{k: p[k] for k in ("x50", "x_max", "x_min", "b", "density")}, volume=p["volume"] * scale, seed=seed)
    hf = pileset.settle(table, seed=seed)
    dem, record = dem_settle(table, seed=seed, device=device, guard=guard, t_max=t_max)
    ext = pileset.extent(hf, table)
    grid = np.geomspace(p["x_min"], p["x_max"], GRID_POINTS)
    sizes_hf, sizes_dem = [], []
    for view in range(VIEWS):
        cam = pilecam.camera(seed, view, extent=ext, x50=table.params["x50"])
        for placed, out in ((hf, sizes_hf), (dem, sizes_dem)):
            _, ids, _ = pilecam.render_spheres(table.size_m, table.fragment_id, seed, placed, cam)
            out.append(visible_sizes(ids, table.size_m))
    diff = compare_views(sizes_hf, sizes_dem, grid)
    heap = lambda q: {"radius_p90_m": float(np.percentile(np.hypot(q[:, 0], q[:, 1]), 90)), "height_m": float(np.max(q[:, 2] + table.size_m / 2.0))}  # noqa: E731
    return {"pile_seed": seed, "fragments": table.count, "exact_x50_m": pile.volume_quantile(table.size_m, 0.5), **diff,
            "visible_x50_hf_m": float(np.mean([pile.volume_quantile(s, 0.5) for s in sizes_hf])),
            "visible_x50_dem_m": float(np.mean([pile.volume_quantile(s, 0.5) for s in sizes_dem])),
            "heap_hf": heap(hf[:, :3]), "heap_dem": heap(dem[:, :3]), "dem": record}  # fmt: skip


def stage(run: Path, seeds: Sequence[int], *, device: str, profile: str = "full", lock: str | None = None) -> dict[str, Any]:
    dry = profile == "dry"
    folder = Path(run) / "dem"
    folder.mkdir(parents=True, exist_ok=True)
    scale, t_max = (1 / 40.0, 1.0) if dry else (1.0, T_MAX)
    results = []
    session = _session(lock) if device != "cpu" and lock else _no_session()
    with session as guard:
        for seed in seeds:
            path = folder / f"pile-{seed}.json"
            if path.is_file() and json.loads(path.read_text(encoding="utf-8")).get("profile") == profile:
                results.append(json.loads(path.read_text(encoding="utf-8")))
                continue
            rec = {"profile": profile, **one_pile(seed, device, guard, scale, t_max)}
            path.write_text(json.dumps(rec, indent=1, sort_keys=True) + "\n", encoding="utf-8")
            results.append(rec)
            print(f"[d1-dem] pile {seed}: dx50 {rec['delta_x50_m']:+.4f} m, ks {rec['ks']:.3f}, {rec['dem']['status']} in {rec['dem']['wall_s']:.0f} s", flush=True)
    d50 = np.array([r["delta_x50_m"] / r["exact_x50_m"] for r in results])
    boot = np.random.default_rng(20261004).integers(0, len(d50), size=(2000, len(d50)))
    lo, hi = np.percentile(d50[boot].mean(axis=1), [2.5, 97.5])
    doc = {"profile": profile, "piles": results, "n": len(results), "settled": sum(r["dem"]["status"] == "settled" for r in results),
           "mean_relative_delta_x50": float(d50.mean()), "interval_relative_delta_x50": [float(lo), float(hi)],
           "mean_ks": float(np.mean([r["ks"] for r in results])), "material": "SLOT_MATERIAL of the spec 005 slot benchmark (reduced modulus)",
           "method": "soft-sphere DEM column collapse against height-field deposition, visible surface of four views"}  # fmt: skip
    (Path(run) / "dem-subset.json").write_text(json.dumps(doc, indent=1, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8")
    return doc


class _no_session:  # noqa: N801
    def __enter__(self) -> None:
        return None

    def __exit__(self, *exc: object) -> None:
        return None


def _session(lock: str):
    import contextlib

    bench = str(Path(__file__).resolve().parents[4] / "studio" / "bench")
    if bench not in sys.path:
        sys.path.insert(0, bench)
    import gpu_guard
    from filelock import FileLock

    @contextlib.contextmanager
    def session():
        guard = gpu_guard.Guard()
        if guard.read_temp() > gpu_guard.START_MAX_C:
            raise RuntimeError("GPU too hot to start")
        with FileLock(lock):
            yield guard

    return session()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--seeds", required=True)
    parser.add_argument("--device", default="cuda:0")
    parser.add_argument("--profile", choices=("full", "dry"), default="full")
    parser.add_argument("--lock", default=None)
    args = parser.parse_args(argv)
    from pitstudio_pipeline.fragmentation.d1_dataset import parse_seeds

    stage(args.run, parse_seeds(args.seeds), device=args.device, profile=args.profile, lock=args.lock)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
