// Function `simulate` of the engine `traffic` (DC-018-02, FR-018-54, FR-018-55): runs the Rapier world for `steps` steps of 1/60 s, evaluates the
// constant-velocity time to collision (ttc.ts) of every vehicle pair before each step, and returns the SHA-256 of the Rapier snapshot after the last
// step, the encounters with their minimum TTC, the near-misses (minimum TTC below tau* = 3 s) and the exposure.
//
// An encounter is a maximal run of consecutive steps in which a pair is closing or already overlapping (a finite TTC); its minimum TTC is the smallest
// value of the run. Exposure is vehicle-seconds: vehicles x steps x step.
import { rangeError, schemaError, sizeError } from "../analytical/errors.ts";
import { ttc } from "./ttc.ts";
import {
  createTrafficWorld,
  loadRapier,
  type Rapier,
  type SimulateArgs,
  snapshotSha256,
  stepTraffic,
  type TrafficWorld,
} from "./world.ts";

export type { SimulateArgs, VehicleInit } from "./world.ts";

export interface Encounter {
  vehicles: [number, number];
  min_ttc_s: number;
}

export interface SimulateResult {
  steps: number;
  snapshot_sha256: string;
  exposure_s: number;
  encounters: Encounter[];
  near_misses: number;
  near_miss_rate_per_s: number;
}

export const STEP_S = 0.016666666666666666;
export const TTC_THRESHOLD_S = 3;
const MAX_VEHICLES = 40;
const MAX_STEPS = 36000;
const MAX_ENCOUNTERS = 10000;
const MAX_SEPARATION_M = 50_000; // plus 36 km of relative travel in 10 min stays inside the 100 km bound of the ttc function

const isRec = (v: unknown): v is Record<string, unknown> =>
  typeof v === "object" && v !== null && !Array.isArray(v);

function num(v: unknown, name: string): number {
  if (typeof v !== "number") throw schemaError(`${name} must be a number`);
  if (!Number.isFinite(v)) throw rangeError(`${name} must be finite`);
  return v;
}

/** The DC-018-02 `simulate_args` limits as typed errors: E_SCHEMA for a wrong shape, E_RANGE outside a range, E_SIZE above a size cap. */
export function validateSimulateArgs(args: unknown): asserts args is SimulateArgs {
  if (!isRec(args)) throw schemaError("args must be an object");
  const { vehicles } = args;
  if (!Array.isArray(vehicles) || vehicles.length < 1)
    throw schemaError("vehicles must be a non-empty array");
  if (vehicles.length > MAX_VEHICLES)
    throw sizeError(`at most ${MAX_VEHICLES} vehicles, got ${vehicles.length}`);
  const starts: Array<[number, number]> = [];
  vehicles.forEach((v, i) => {
    if (!isRec(v)) throw schemaError(`vehicles[${i}] must be an object`);
    if (v.vehicle_class !== "haul-truck" && v.vehicle_class !== "light-vehicle")
      throw schemaError(`vehicles[${i}].vehicle_class must be haul-truck or light-vehicle`);
    const p = v.position_m;
    if (!Array.isArray(p) || p.length !== 2) throw schemaError(`vehicles[${i}].position_m must be a pair`);
    const xy = p.map((c) => {
      const x = num(c, `vehicles[${i}].position_m`);
      if (Math.abs(x) > 100000)
        throw rangeError(`vehicles[${i}].position_m component ${x} is beyond +-100000 m`);
      return x;
    });
    starts.push([xy[0] as number, xy[1] as number]);
    const h = num(v.heading_rad, `vehicles[${i}].heading_rad`);
    if (Math.abs(h) > Math.PI) throw rangeError(`vehicles[${i}].heading_rad ${h} is outside [-pi, pi]`);
    const s = num(v.speed_m_per_s, `vehicles[${i}].speed_m_per_s`);
    if (s < 0 || s > 30) throw rangeError(`vehicles[${i}].speed_m_per_s ${s} is outside [0, 30]`);
  });
  const limit = num(args.speed_limit_m_per_s, "speed_limit_m_per_s");
  if (!(limit > 0 && limit <= 30)) throw rangeError(`speed_limit_m_per_s ${limit} is outside (0, 30]`);
  const radius = num(args.collision_radius_m, "collision_radius_m");
  if (!(radius > 0 && radius <= 50)) throw rangeError(`collision_radius_m ${radius} is outside (0, 50]`);
  const steps = num(args.steps, "steps");
  if (!Number.isInteger(steps) || steps < 1) throw rangeError("steps must be a positive integer");
  if (steps > MAX_STEPS) throw sizeError(`at most ${MAX_STEPS} steps (10 min at 60 Hz), got ${steps}`);
  if (num(args.step_s, "step_s") !== STEP_S) throw rangeError("step_s must be 1/60 s");
  if (num(args.ttc_threshold_s, "ttc_threshold_s") !== TTC_THRESHOLD_S)
    throw rangeError("ttc_threshold_s must be 3 s");
  for (let i = 0; i < starts.length; i++)
    for (let j = i + 1; j < starts.length; j++) {
      const a = starts[i] as [number, number];
      const b = starts[j] as [number, number];
      if (Math.abs(a[0] - b[0]) > MAX_SEPARATION_M || Math.abs(a[1] - b[1]) > MAX_SEPARATION_M)
        throw rangeError(`vehicles ${i} and ${j} start more than ${MAX_SEPARATION_M} m apart`);
    }
}

/** The per-step bookkeeping: opens, extends and closes the runs of finite TTC of every pair. */
class EncounterLog {
  private readonly open = new Map<number, number>();
  readonly done: Encounter[] = [];
  private readonly n: number;
  constructor(n: number) {
    this.n = n;
  }

  observe(tw: TrafficWorld, radius: number): void {
    const pos = tw.bodies.map((b) => b.translation());
    const vel = tw.bodies.map((b) => b.linvel());
    for (let i = 0; i < this.n; i++)
      for (let j = i + 1; j < this.n; j++) {
        const a = pos[i] as { x: number; y: number };
        const b = pos[j] as { x: number; y: number };
        const va = vel[i] as { x: number; y: number };
        const vb = vel[j] as { x: number; y: number };
        const r = ttc({
          relative_position_m: [b.x - a.x, b.y - a.y],
          relative_velocity_m_per_s: [vb.x - va.x, vb.y - va.y],
          radius_m: radius,
        });
        const key = i * this.n + j;
        if (r.status === "not-closing") this.close(key, i, j);
        else this.open.set(key, Math.min(this.open.get(key) ?? Number.POSITIVE_INFINITY, r.ttc_s));
      }
  }

  private close(key: number, i: number, j: number): void {
    const min = this.open.get(key);
    if (min === undefined) return;
    this.open.delete(key);
    this.push(i, j, min);
  }

  private push(i: number, j: number, min: number): void {
    if (this.done.length >= MAX_ENCOUNTERS) throw sizeError(`more than ${MAX_ENCOUNTERS} encounters`);
    this.done.push({ vehicles: [i, j], min_ttc_s: min });
  }

  finish(): Encounter[] {
    for (const [key, min] of [...this.open].sort((p, q) => p[0] - q[0]))
      this.push(Math.floor(key / this.n), key % this.n, min);
    this.open.clear();
    return this.done;
  }
}

/** Runs the world; `rapier` defaults to the dynamically imported build. */
export async function simulate(args: unknown, rapier?: Rapier): Promise<SimulateResult> {
  validateSimulateArgs(args);
  const tw = createTrafficWorld(rapier ?? (await loadRapier()), args);
  try {
    const log = new EncounterLog(args.vehicles.length);
    for (let s = 0; s < args.steps; s++) {
      log.observe(tw, args.collision_radius_m);
      stepTraffic(tw);
    }
    const encounters = log.finish();
    const nearMisses = encounters.filter((e) => e.min_ttc_s < args.ttc_threshold_s).length;
    const exposure = args.vehicles.length * args.steps * args.step_s;
    return {
      steps: args.steps,
      snapshot_sha256: await snapshotSha256(tw),
      exposure_s: exposure,
      encounters,
      near_misses: nearMisses,
      near_miss_rate_per_s: nearMisses / exposure,
    };
  } finally {
    tw.world.free();
  }
}

/** The parity value alone: the snapshot hash after the last step. */
export async function trafficHash(args: unknown, rapier?: Rapier): Promise<string> {
  return (await simulate(args, rapier)).snapshot_sha256;
}
