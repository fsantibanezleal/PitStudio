# ruff: noqa: E501
"""The funnel pour of the Warp DEM with particle frames (FR-005-58): the repose protocol of FR-005-13 that the measured jobs 20 and 21 ran
(`dem_run_core.run` of the DEM GPU queue), with a frame recorded every `frame_every_chunks` chunks of steps.

Protocol (unchanged, so a run with frames reproduces the published configuration): a funnel of 5 diameters, spheres of diameter
d (1 +- 0.2) with d = 0.01 m (`SLOT_MATERIAL`), hexagonal layers fed 3 d above the resting heap top and only while the feed region is empty,
the step 0.75 of the Rayleigh limit at the smallest radius, settled when the 99th-percentile speed is under 0.01 m/s after t_min; the repose angle by
`physics.measure.repose_angle` (cone, axis at the centre of mass). The random generator is used in the same order as the job (layers, then radii).

A frame is the solver state after a chunk, never an interpolation. A particle that is not fed yet has `alive` = 0 and holds its feed position
(the position at which it is created); the channels of the replay are x, y, z in m of the pour frame (the plate at z = 0) and `alive`.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from pitstudio.export.replay_shards import MAX_SHARD_BYTES, Replay, build_item_replay

from ..measure import repose_angle
from .benchmarks import SLOT_DIAMETER, SLOT_MATERIAL
from .step import DemSimulation, Plane, rayleigh_time_step

D = SLOT_DIAMETER
POLY = 0.2
FUNNEL_R_D = 5.0
SETTLED_SPEED = 0.01
LAYERS_PER_BATCH = 2
BATCH_CHUNKS = 5
FEED_GAP_D = 3.0
DT = 0.2 * rayleigh_time_step(SLOT_MATERIAL, (1.0 - POLY) * SLOT_DIAMETER / 2.0) * 0.75
GPU_BUDGET_S = 40 * 60


@dataclass
class PourRun:
    record: dict[str, Any]
    positions: np.ndarray  # (frames, n, 3) float32
    alive: np.ndarray  # (frames, n) uint8
    frame_times_s: np.ndarray
    final_positions: np.ndarray
    dt_s: float
    chunk: int
    final_velocities: np.ndarray = field(default_factory=lambda: np.zeros((0, 3)))


def hex_layers(count: int, z0: float, rng, funnel_r: float) -> np.ndarray:
    """`count` points: jittered hexagonal layers 1.2 d apart inside the funnel disc, starting at height z0 (the job's feeder)."""
    a = (1.15 + 1.5 * POLY) * D
    pts, layer = [], 0
    while len(pts) < count:
        rng.uniform(0, a, 2)  # the job draws a shift per layer and does not use it; the draw keeps the stream identical
        for j in range(-40, 41):
            for i in range(-40, 41):
                x, y = (i + 0.5 * (j % 2)) * a, j * a * math.sqrt(3) / 2.0
                if x * x + y * y <= funnel_r**2:
                    pts.append(
                        (
                            x + rng.uniform(-0.03, 0.03) * D,
                            y + rng.uniform(-0.03, 0.03) * D,
                            z0 + (1.2 + 1.5 * POLY) * D * layer + rng.uniform(-0.03, 0.03) * D,
                        )
                    )
        layer += 1
    pts = np.array(pts)
    return pts[np.argsort(pts[:, 2])][:count]


def run_pour(
    n: int,
    device: str,
    *,
    seed: int,
    frame_every_chunks: int,
    chunk: int = 500,
    t_min: float = 1.0,
    t_max: float = 60.0,
    guard=None,
    funnel_r_d: float = FUNNEL_R_D,
    settled_speed: float = SETTLED_SPEED,
) -> PourRun:
    """Pour `n` spheres from a funnel in batches, settle, measure, and record a frame every `frame_every_chunks` chunks."""
    if not (isinstance(n, int) and n > 0):
        raise ValueError("n must be a positive integer")
    if not (isinstance(frame_every_chunks, int) and frame_every_chunks > 0):
        raise ValueError("frame_every_chunks must be a positive integer")
    if device not in ("cpu", "cuda"):
        raise ValueError("device is cpu or cuda")
    funnel_r = funnel_r_d * D
    rng = np.random.default_rng(seed)
    plate = Plane(point=(0.0, 0.0, 0.0), normal=(0.0, 0.0, 1.0))
    wdev = "cuda:0" if device == "cuda" else "cpu"
    rec: dict[str, Any] = {
        "protocol": "pour-batches",
        "funnel_r_d": funnel_r_d,
        "settled_speed": settled_speed,
        "t_max": t_max,
        "n": n,
        "device": device,
        "dt": DT,
        "material": "SLOT_MATERIAL (benchmarks.py)",
        "d_m": D,
        "guard_stop": None,
        "chunks": [],
        "batches": 0,
        "frame_every_chunks": frame_every_chunks,
        "chunk_steps": chunk,
        "seed": seed,
    }
    rad = np.zeros(0)
    pos = np.zeros((0, 3))
    vel = np.zeros((0, 3))
    ang = np.zeros((0, 3))
    birth = np.zeros((n, 3))  # feed position of every particle, in feed order
    frames_pos: list[np.ndarray] = []
    frames_alive: list[np.ndarray] = []
    frame_times: list[float] = []
    t_wall0 = time.perf_counter()
    steps, step_s, rebuild_s, status = 0, 0.0, 0.0, "ok"
    sim = None
    chunk_i, t_sim, pouring, next_batch = 0, 0.0, True, 0
    per_batch = int(
        round(LAYERS_PER_BATCH * math.pi * funnel_r**2 / (math.sqrt(3) / 2 * ((1.15 + 1.5 * POLY) * D) ** 2))
    )
    try:
        while True:
            if pouring and chunk_i >= next_batch:
                k = min(per_batch, n - len(pos))
                if k <= 0:
                    pouring = False
                else:
                    if sim is not None:
                        pos, vel, ang = sim.positions, sim.velocities, sim.angular_velocities
                    if len(pos):
                        speed = np.linalg.norm(vel, axis=1)
                        top_rest = float(pos[speed < 0.3, 2].max()) if (speed < 0.3).any() else 0.0
                        z0 = top_rest + FEED_GAP_D * D
                        inx = np.hypot(pos[:, 0], pos[:, 1]) < funnel_r + D
                        blocked = bool((inx & (pos[:, 2] > z0 - 1.0 * D)).any())
                    else:
                        z0, blocked = 3.0 * D, False
                    if not blocked:
                        new = hex_layers(k, z0, rng, funnel_r)
                        r0 = time.perf_counter()
                        rad = np.concatenate([rad, D / 2.0 * rng.uniform(1 - POLY, 1 + POLY, k)])
                        birth[len(pos) : len(pos) + k] = new
                        pos = np.vstack([pos, new])
                        vel = np.vstack([vel, np.zeros((k, 3))])
                        ang = np.vstack([ang, np.zeros((k, 3))])
                        sim = DemSimulation(
                            pos,
                            rad,
                            SLOT_MATERIAL,
                            DT,
                            velocities=vel,
                            angular_velocities=ang,
                            walls=(plate,),
                            contact_capacity=16,
                            device=wdev,
                        )
                        if steps == 0:
                            sim.step(1)
                            steps = 1
                        rebuild_s += time.perf_counter() - r0
                        rec["batches"] += 1
                        next_batch = chunk_i + BATCH_CHUNKS
                        if rec["batches"] == 1:
                            rec["first_step_incl_compile_s"] = time.perf_counter() - t_wall0
                    else:
                        rec["blocked_attempts"] = rec.get("blocked_attempts", 0) + 1
            if guard is not None and guard.check() == "cooldown":
                status = "gpu-block-limit"
                break
            t0 = time.perf_counter()
            sim.step(chunk)
            w = time.perf_counter() - t0
            step_s += w
            steps += chunk
            chunk_i += 1
            t_sim = steps * DT
            v = np.linalg.norm(sim.velocities, axis=1)
            p99 = float(np.percentile(v, 99))
            rec["chunks"].append(
                {
                    "steps": steps,
                    "n_now": len(pos),
                    "t_sim": t_sim,
                    "wall_s": w,
                    "p99_speed": p99,
                    "max_temp": getattr(guard, "max_temp", None),
                }
            )
            if chunk_i % frame_every_chunks == 0:
                now = sim.positions
                frame = birth.copy()
                alive = np.zeros(n, dtype=np.uint8)
                frame[: len(now)] = now
                alive[: len(now)] = 1
                frames_pos.append(frame.astype(np.float32))
                frames_alive.append(alive)
                frame_times.append(chunk_i * chunk * DT)
            if chunk_i % 20 == 1:
                print(
                    f"  [{device} N={n}] step {steps} n={len(pos)} t={t_sim:.3f}s {chunk / w:.0f} steps/s p99 v={p99:.3f}",
                    flush=True,
                )
            if not pouring and t_sim >= t_min and p99 < settled_speed:
                break
            if t_sim >= t_max:
                status = "t-max"
                break
            if step_s > GPU_BUDGET_S:
                status = "gpu-budget"
                break
    except Exception as exc:
        status = f"{type(exc).__name__}: {exc}"
        rec["guard_stop"] = getattr(exc, "reason", None)
        import traceback

        rec["traceback"] = traceback.format_exc()
    rec.update(
        status=status,
        steps=steps,
        sim_time_s=steps * DT,
        stepping_wall_s=step_s,
        rebuild_wall_s=rebuild_s,
        total_wall_s=time.perf_counter() - t_wall0,
    )
    rates = [chunk / c["wall_s"] for c in rec["chunks"]]
    rec["steps_per_s_mean"] = (steps - 1) / step_s if step_s else None
    rec["steps_per_s_median_chunk"] = float(np.median(rates)) if rates else None
    rec["steps_per_s_last_chunk"] = rates[-1] if rates else None
    rec["particle_steps_per_s_last_chunk"] = rates[-1] * len(pos) if rates else None
    p, vl, m = sim.positions, sim.velocities, sim.masses
    rec["n_placed"] = len(p)
    rec["finite"] = bool(np.isfinite(p).all() and np.isfinite(vl).all() and np.isfinite(sim.angular_velocities).all())
    rec["mass_expected_kg"] = float(
        (SLOT_MATERIAL.density * 4 / 3 * math.pi * rad**3).astype(np.float32).astype(np.float64).sum()
    )
    rec["mass_inside_kg"] = float(sim.mass_inside())
    rec["mass_exited_kg"] = float(sim.mass_exited())
    rec["count_inside"] = int(sim.count_inside())
    rec["mass_conserved"] = bool(
        abs(rec["mass_inside_kg"] + rec["mass_exited_kg"] - rec["mass_expected_kg"]) <= 1e-6 * rec["mass_expected_kg"]
        and rec["count_inside"] == len(p) == n
    )
    rec["min_z_over_r"] = float((p[:, 2] / rad).min())
    rec["poly"] = POLY
    rec["max_contacts"] = int(sim.contact_counts().max())
    rec["final_p99_speed"] = float(np.percentile(np.linalg.norm(vl, axis=1), 99))
    axis = (float(np.average(p[:, 0], weights=m)), float(np.average(p[:, 1], weights=m)))
    rec["axis_xy"] = axis
    rr = np.hypot(p[:, 0] - axis[0], p[:, 1] - axis[1])
    rec["heap_radius_p50_d"] = float(np.percentile(rr, 50) / D)
    rec["heap_radius_p99_d"] = float(np.percentile(rr, 99) / D)
    rec["heap_height_d"] = float(p[:, 2].max() / D + 0.5)
    try:
        rec["repose_deg"] = repose_angle(p, rad, geometry="cone", axis_xy=axis)
    except Exception as exc:
        rec["repose_deg"] = None
        rec["repose_error"] = f"{type(exc).__name__}: {exc}"
    positions = np.stack(frames_pos) if frames_pos else np.zeros((0, n, 3), dtype=np.float32)
    alive_all = np.stack(frames_alive) if frames_alive else np.zeros((0, n), dtype=np.uint8)
    unfed = alive_all == 0
    positions[unfed] = np.broadcast_to(birth.astype(np.float32), positions.shape)[
        unfed
    ]  # a particle not fed yet holds its feed position
    return PourRun(
        record=rec,
        positions=positions,
        alive=alive_all,
        frame_times_s=np.asarray(frame_times, dtype=float),
        final_positions=p,
        dt_s=DT,
        chunk=chunk,
        final_velocities=vl,
    )


def pour_replay(run: PourRun, *, seed: int, max_payload_bytes: int = MAX_SHARD_BYTES) -> Replay:
    """The particle replay of a pour: channels x, y, z (m, plate at z = 0) and alive; uniform frame times k x chunk time (FR-005-58)."""
    if run.positions.shape[0] == 0:
        raise ValueError("the run recorded no frame")
    gap = np.diff(np.concatenate([[0.0], run.frame_times_s]))
    step = float(gap[0])
    if not np.allclose(gap, step, rtol=1e-9):
        raise ValueError("the frame times are not uniform")
    block = np.concatenate([run.positions.astype(np.float64), run.alive[:, :, None].astype(np.float64)], axis=2)
    from importlib import metadata

    return build_item_replay(
        "particle",
        block,
        [("x", "m"), ("y", "m"), ("z", "m"), ("alive", "1")],
        fps=1.0 / step,
        seed=seed,
        solver={"name": "warp-dem", "version": metadata.version("warp-lang")},
        max_payload_bytes=max_payload_bytes,
    )


def _run_under_gpu_lock(a) -> PourRun:
    """The CUDA pour under the machine GPU lock, started at 80 C or cooler, with the in-run guard at every chunk (the pattern of the other GPU jobs)."""
    import sys
    import time

    sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "bench"))
    from filelock import FileLock, Timeout
    from gpu_guard import START_MAX_C, Guard, gpu_temp_reader, whea_count

    if a.lock is None:
        raise SystemExit("a CUDA run needs --lock (the machine GPU lock)")
    if (a.lock.parent / "gpu0.hold").exists():
        raise SystemExit("GPU hold file present")
    lock, t0 = FileLock(str(a.lock)), time.time()
    while True:
        try:
            lock.acquire(timeout=30)
            break
        except Timeout:
            if time.time() - t0 > 6 * 3600:
                raise SystemExit("GPU lock busy for too long") from None
            print("[lock] GPU busy; waiting", flush=True)
    try:
        read_t = gpu_temp_reader()
        for _ in range(120):
            if read_t() <= START_MAX_C:
                break
            time.sleep(10)
        else:
            raise SystemExit(f"GPU did not cool to {START_MAX_C} C in 20 min; not starting")
        guard = Guard()
        run = run_pour(a.n, "cuda", seed=a.seed, frame_every_chunks=a.every, t_min=a.t_min, t_max=a.t_max, guard=guard)
        run.record.update(
            gpu_max_temp_c=guard.max_temp, guard_paused_s=guard.paused_s, whea_new_during_run=whea_count(guard.since)
        )
        return run
    finally:
        lock.release()


def main(argv: list[str] | None = None) -> int:
    """`python -m pitstudio_studio.physics.dem.pour_frames`: the pour of the repose configuration with frames, shards and a record."""
    import argparse
    import json

    from pitstudio.export.replay_shards import check_replay, write_replay

    ap = argparse.ArgumentParser(description=main.__doc__)
    ap.add_argument("--n", type=int, default=20000)
    ap.add_argument("--seed", type=int, default=10)
    ap.add_argument("--device", default="cuda", choices=["cpu", "cuda"])
    ap.add_argument("--every", type=int, default=10, help="chunks of 500 steps between frames")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--t-min", type=float, default=1.0)
    ap.add_argument("--t-max", type=float, default=60.0)
    ap.add_argument(
        "--lock",
        type=Path,
        default=None,
        help="GPU lock file; with it the CUDA run waits for the lock and runs under the in-run guard",
    )
    ap.add_argument(
        "--dry-run", action="store_true", help="a small CPU pour that exercises the whole path (no lock, no CUDA)"
    )
    a = ap.parse_args(argv)
    a.out.mkdir(parents=True, exist_ok=True)
    if a.dry_run:
        a.device, a.n, a.every, a.t_min, a.t_max = "cpu", 300, 10, 0.0, 2.0
    if a.device == "cuda":
        run = _run_under_gpu_lock(a)
    else:
        run = run_pour(a.n, a.device, seed=a.seed, frame_every_chunks=a.every, t_min=a.t_min, t_max=a.t_max)
    rep = pour_replay(run, seed=a.seed)
    check_replay(rep.manifest, rep.shards)
    write_replay(rep, a.out)
    np.savez_compressed(
        a.out / f"final_seed{a.seed}_{a.device}_{a.n}.npz", pos=run.final_positions, vel=run.final_velocities
    )
    rec = {k: v for k, v in run.record.items() if k not in ("chunks", "traceback")}
    rec["frames"] = int(run.positions.shape[0])
    rec["fps"] = rep.manifest["fps"]
    rec["shard_bytes"] = [len(p) for _, p in rep.shards]
    (a.out / "record.json").write_text(json.dumps(rec, indent=1), encoding="utf-8")
    print(json.dumps(rec, indent=1))
    ok = run.record["status"] in ("ok", "t-max") and run.record["mass_conserved"] and run.record["finite"]
    if a.dry_run:
        print("[dry-run] OK: stopped before any CUDA run" if ok else "[dry-run] FAILED", flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
