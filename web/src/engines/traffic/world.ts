// The Rapier traffic world of the `traffic` engine (FR-018-54): vehicles are dynamic balls in the plane z = 0 with no gravity, one fixed step of 1/60 s,
// advanced by Rapier 0.21 and a speed-governor agent (agents.ts). A SHA-256 of the Rapier snapshot after the last step is the parity value: the browser
// run must equal the golden that Node produces with the same Rapier build and the same initial state, which the fixture writes as binary64.
//
// Rapier is loaded by dynamic import, only when a world is first needed (FR-018-33): the module holds its WASM inside the JavaScript (the
// `simd-compat` build), so a page that never simulates traffic never fetches it.
import type RapierNamespace from "@dimforge/rapier3d-simd-compat";
import { governedVelocity } from "./agents.ts";
import { sinCos } from "./trig.ts";

export type Rapier = typeof RapierNamespace;
export type VehicleClass = "haul-truck" | "light-vehicle";

export interface VehicleInit {
  vehicle_class: VehicleClass;
  position_m: [number, number];
  heading_rad: number;
  speed_m_per_s: number;
}

export interface SimulateArgs {
  vehicles: VehicleInit[];
  speed_limit_m_per_s: number;
  collision_radius_m: number;
  steps: number;
  step_s: number;
  ttc_threshold_s: number;
}

export interface TrafficWorld {
  rapier: Rapier;
  world: InstanceType<Rapier["World"]>;
  bodies: Array<InstanceType<Rapier["RigidBody"]>>;
  speedLimit: number;
}

let loading: Promise<Rapier> | undefined;

/** Loads and initialises Rapier once (dynamic import: the chunk is fetched on the first call, never with the page). */
export function loadRapier(): Promise<Rapier> {
  loading ??= import("@dimforge/rapier3d-simd-compat").then(async (m) => {
    await m.default.init();
    return m.default;
  });
  return loading;
}

/**
 * Vehicles in the order of the input, each a dynamic body with its translation locked to the plane and its rotation locked, a ball collider of
 * radius R / 2 (two vehicles touch when their centres are R apart, the envelope of the time to collision, FR-018-55), unit density, no friction and no bounce.
 */
export function createTrafficWorld(rapier: Rapier, args: SimulateArgs): TrafficWorld {
  const world = new rapier.World({ x: 0, y: 0, z: 0 });
  world.timestep = args.step_s;
  const bodies = args.vehicles.map((v) => {
    const [sin, cos] = sinCos(v.heading_rad);
    const [vx, vy] = governedVelocity(v.speed_m_per_s * cos, v.speed_m_per_s * sin, args.speed_limit_m_per_s);
    const desc = rapier.RigidBodyDesc.dynamic()
      .setTranslation(v.position_m[0], v.position_m[1], 0)
      .setLinvel(vx, vy, 0)
      .enabledTranslations(true, true, false)
      .enabledRotations(false, false, false);
    const body = world.createRigidBody(desc);
    world.createCollider(
      rapier.ColliderDesc.ball(args.collision_radius_m / 2)
        .setDensity(1)
        .setFriction(0)
        .setRestitution(0),
      body,
    );
    return body;
  });
  return { rapier, world, bodies, speedLimit: args.speed_limit_m_per_s };
}

/** One agent pass (the governor on every vehicle), then one Rapier step. */
export function stepTraffic(tw: TrafficWorld): void {
  for (const body of tw.bodies) {
    const v = body.linvel();
    const [gx, gy] = governedVelocity(v.x, v.y, tw.speedLimit);
    if (gx !== v.x || gy !== v.y) body.setLinvel({ x: gx, y: gy, z: 0 }, true);
  }
  tw.world.step();
}

/** SHA-256 (lower-case hex) of the Rapier snapshot of the world: WebCrypto, which Node 24 and the three browsers share. */
export async function snapshotSha256(tw: TrafficWorld): Promise<string> {
  const snapshot = tw.world.takeSnapshot();
  const digest = await globalThis.crypto.subtle.digest("SHA-256", snapshot as Uint8Array<ArrayBuffer>);
  return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, "0")).join("");
}
