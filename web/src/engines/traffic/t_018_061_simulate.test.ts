// @vitest-environment node
//
// T-018-061 (Rapier half, polish 3) · FR-018-54, FR-018-55: the `traffic` engine function `simulate` runs the Rapier 0.21 world, evaluates the time to
// collision of every pair and returns the SHA-256 of the snapshot after the last step. Browser half (the same hash in the browser): web/e2e/parity/t_018_061_rapier_hash.spec.ts.
//
// Oracles (none is the code under test):
//   - closed-form kinematics: a body without forces moves p0 + v t u; the time to collision of two vehicles that approach head-on is
//     (separation - R) / closing speed - t, the worked case of docs M20 (spec 018, FR-018-55);
//   - conservation of momentum of two equal bodies that meet head-on with no restitution (both stop);
//   - the speed limit written in the input: the governor leaves nothing faster;
//   - `Math.sin` and `Math.cos` of the platform as the independent reference of the engine-independent sine and cosine (to 3e-16);
//   - the golden hashes of the fixture web/tests/fixtures/parity/traffic, produced once by `web/scripts/make-traffic-goldens.mjs` in Node with Rapier 0.21.0;
//   - the typed errors of FR-018-38 for hostile inputs.
import { describe, expect, it } from "vitest";
import { loadParityFixtures } from "~/test-support/parity-fixtures";
import { governedVelocity } from "./agents";
import { STEP_S, simulate, type validateSimulateArgs } from "./simulate";
import { sinCos } from "./trig";
import { createTrafficWorld, loadRapier, stepTraffic } from "./world";

type Args = Parameters<typeof validateSimulateArgs>[0] & Record<string, unknown>;
const base = (vehicles: unknown[], extra: Record<string, unknown> = {}): Args =>
  ({
    vehicles,
    speed_limit_m_per_s: 11,
    collision_radius_m: 4,
    steps: 600,
    step_s: STEP_S,
    ttc_threshold_s: 3,
    ...extra,
  }) as Args;
const truck = (x: number, y: number, heading: number, speed: number) => ({
  vehicle_class: "haul-truck",
  position_m: [x, y],
  heading_rad: heading,
  speed_m_per_s: speed,
});
const code = async (f: () => unknown) => {
  try {
    await f();
  } catch (e) {
    return (e as { code?: string }).code;
  }
  return "no error";
};

describe("sinCos", () => {
  it("FR-018-54 · equals the platform sine and cosine to 3e-16 over [-pi, pi] and exactly at the quadrant points up to rounding", () => {
    for (let i = -3141; i <= 3141; i++) {
      const x = i / 1000;
      const [s, c] = sinCos(x);
      expect(Math.abs(s - Math.sin(x))).toBeLessThan(3e-16);
      expect(Math.abs(c - Math.cos(x))).toBeLessThan(3e-16);
    }
    expect(sinCos(0)).toEqual([0, 1]);
    const [s, c] = sinCos(Math.PI / 2);
    expect(s).toBe(1);
    expect(Math.abs(c)).toBeLessThan(1e-16);
  });

  it("FR-018-54 · sin^2 + cos^2 = 1 to 4e-16 at the ends of the heading range", () => {
    for (const x of [-Math.PI, -3.1, 3.1, Math.PI, 1e-9]) {
      const [s, c] = sinCos(x);
      expect(Math.abs(s * s + c * c - 1)).toBeLessThan(4e-16);
    }
  });
});

describe("governedVelocity", () => {
  it("FR-018-54 · leaves a velocity under the limit alone and scales a faster one to the limit along its direction", () => {
    expect(governedVelocity(3, 4, 6)).toEqual([3, 4]);
    const [vx, vy] = governedVelocity(12, 16, 10);
    expect(Math.abs(Math.sqrt(vx * vx + vy * vy) - 10)).toBeLessThan(1e-14);
    expect(vx / vy).toBeCloseTo(0.75, 14);
    expect(governedVelocity(0, 0, 5)).toEqual([0, 0]);
  });
});

describe("the Rapier world", () => {
  it("FR-018-54 · a lone vehicle moves p0 + v t u within the 32-bit rounding bound of 600 steps and the governor caps a faster one at the limit", async () => {
    const rapier = await loadRapier();
    // Rapier keeps 32-bit state: one step adds at most half an ulp of the position (2^-17 m between 64 and 128 m), so 600 steps stay within 600 x 2^-17 m
    const bound = 600 * 2 ** -17;
    const free = createTrafficWorld(rapier, base([truck(10, -20, 0.5, 8)]));
    for (let s = 0; s < 600; s++) stepTraffic(free);
    const p = (free.bodies[0] as { translation(): { x: number; y: number; z: number } }).translation();
    expect(Math.abs(p.x - (10 + 80 * Math.cos(0.5)))).toBeLessThan(bound);
    expect(Math.abs(p.y - (-20 + 80 * Math.sin(0.5)))).toBeLessThan(bound);
    expect(p.z).toBe(0);
    free.world.free();

    const fast = createTrafficWorld(rapier, base([truck(0, 0, 0, 20)]));
    for (let s = 0; s < 60; s++) stepTraffic(fast);
    const q = (fast.bodies[0] as { translation(): { x: number } }).translation();
    expect(Math.abs(q.x - 11)).toBeLessThan(60 * 2 ** -20);
    fast.world.free();
  });

  it("FR-018-54 · two equal vehicles that meet head-on stop, and the total momentum stays zero", async () => {
    const rapier = await loadRapier();
    const tw = createTrafficWorld(
      rapier,
      base([truck(-100, 0, 0, 10), truck(100, 0, Math.PI, 10)], { steps: 1500 }),
    );
    for (let s = 0; s < 1500; s++) stepTraffic(tw);
    const [a, b] = tw.bodies.map((body) => body.linvel()) as Array<{ x: number; y: number }>;
    expect(Math.abs((a as { x: number }).x + (b as { x: number }).x)).toBeLessThan(1e-3);
    expect(Math.abs((a as { x: number }).x)).toBeLessThan(0.05);
    tw.world.free();
  });
});

describe("simulate", () => {
  it("FR-018-55 · two vehicles closing head-on: one encounter with the minimum TTC of the closed form, no near-miss, exposure = vehicles x steps x step", async () => {
    const r = await simulate(base([truck(-200, 0, 0, 10), truck(200, 0, Math.PI, 10)]));
    expect(r.steps).toBe(600);
    expect(r.snapshot_sha256).toMatch(/^[0-9a-f]{64}$/);
    expect(r.encounters).toHaveLength(1);
    expect(r.encounters[0]?.vehicles).toEqual([0, 1]);
    // before step 599 the time elapsed is 599 / 60 s: (400 - 4) / 20 - 599 / 60
    expect(Math.abs((r.encounters[0]?.min_ttc_s ?? 0) - (396 / 20 - 599 / 60))).toBeLessThan(1e-3);
    expect(r.near_misses).toBe(0);
    expect(r.near_miss_rate_per_s).toBe(0);
    expect(r.exposure_s).toBeCloseTo(2 * 600 * STEP_S, 9);
  });

  it("FR-018-55 · a pair that runs into each other has a near-miss: one encounter below 3 s, and the rate is near-misses per second of exposure", async () => {
    const r = await simulate(base([truck(-200, 0, 0, 10), truck(200, 0, Math.PI, 10)], { steps: 1500 }));
    expect(r.encounters).toHaveLength(1);
    expect(r.encounters[0]?.min_ttc_s).toBeLessThan(0.1);
    expect(r.near_misses).toBe(1);
    expect(r.near_miss_rate_per_s).toBeCloseTo(1 / (2 * 1500 * STEP_S), 12);
  });

  it("FR-018-55 · vehicles that diverge or run side by side at the same speed have no encounter", async () => {
    const r = await simulate(base([truck(0, 0, 0, 5), truck(0, 50, 0, 5), truck(-50, 0, Math.PI, 5)]));
    expect(r.encounters).toEqual([]);
    expect(r.near_misses).toBe(0);
  });

  it("FR-018-54 · the hash is deterministic and a one-unit change of an initial speed in the last place of the 32-bit float changes it", async () => {
    const mk = (speed: number) => base([truck(0, 0, 0, speed), truck(100, 0, Math.PI, 5)]);
    const [h1, h2, h3] = await Promise.all([simulate(mk(10)), simulate(mk(10)), simulate(mk(10 + 2 ** -20))]);
    expect(h1.snapshot_sha256).toBe(h2.snapshot_sha256);
    expect(h1.snapshot_sha256).not.toBe(h3.snapshot_sha256);
  });

  it("FR-018-38 · hostile arguments give typed errors", async () => {
    const ok = [truck(0, 0, 0, 5)];
    expect(await code(() => simulate("x"))).toBe("E_SCHEMA");
    expect(await code(() => simulate(base([])))).toBe("E_SCHEMA");
    expect(
      await code(() => simulate(base(Array.from({ length: 41 }, (_, i) => truck(i * 10, 0, 0, 1))))),
    ).toBe("E_SIZE");
    expect(await code(() => simulate(base(ok, { steps: 36001 })))).toBe("E_SIZE");
    expect(await code(() => simulate(base(ok, { steps: 0 })))).toBe("E_RANGE");
    expect(await code(() => simulate(base(ok, { steps: 1.5 })))).toBe("E_RANGE");
    expect(await code(() => simulate(base(ok, { step_s: 0.02 })))).toBe("E_RANGE");
    expect(await code(() => simulate(base(ok, { ttc_threshold_s: 2 })))).toBe("E_RANGE");
    expect(await code(() => simulate(base(ok, { speed_limit_m_per_s: 0 })))).toBe("E_RANGE");
    expect(await code(() => simulate(base(ok, { collision_radius_m: 51 })))).toBe("E_RANGE");
    expect(await code(() => simulate(base([truck(0, 0, 4, 5)])))).toBe("E_RANGE");
    expect(await code(() => simulate(base([truck(0, 0, 0, 31)])))).toBe("E_RANGE");
    expect(await code(() => simulate(base([truck(0, 0, 0, Number.NaN)])))).toBe("E_RANGE");
    expect(await code(() => simulate(base([truck(1e5 + 1, 0, 0, 5)])))).toBe("E_RANGE");
    expect(await code(() => simulate(base([truck(-60000, 0, 0, 5), truck(60000, 0, 0, 5)])))).toBe("E_RANGE");
    expect(await code(() => simulate(base([{ ...truck(0, 0, 0, 5), vehicle_class: "tank" }])))).toBe(
      "E_SCHEMA",
    );
    expect(await code(() => simulate(base([{ ...truck(0, 0, 0, 5), position_m: [1] }])))).toBe("E_SCHEMA");
    expect(await code(() => simulate(base([{ ...truck(0, 0, 0, 5), speed_m_per_s: "5" }])))).toBe("E_SCHEMA");
  });
});

describe("the traffic goldens of the parity fixture (FR-018-54)", () => {
  const fixtures = loadParityFixtures("traffic").filter((f) => f.function === "simulate");

  it("FR-018-54 · the fixture is the Rapier 0.21.0 rigid-body-hash class with at least eight vectors of 600 steps or more and at most 40 vehicles", async () => {
    expect(fixtures.length).toBeGreaterThan(0);
    const rapier = await loadRapier();
    for (const fx of fixtures) {
      expect(fx.reference.version).toBe(rapier.version());
      expect(fx.tolerance.class).toBe("rigid-body-hash");
      expect(fx.cases.length).toBeGreaterThanOrEqual(8);
      for (const v of fx.cases) {
        const input = v.input as { vehicles: unknown[]; steps: number };
        expect(input.vehicles.length).toBeLessThanOrEqual(40);
        expect(input.steps).toBeGreaterThanOrEqual(600);
      }
      expect(Math.max(...fx.cases.map((v) => (v.input as { vehicles: unknown[] }).vehicles.length))).toBe(40);
    }
  });

  it("FR-018-54 · Node reproduces every golden: hash, steps, exposure, encounters and near-misses", async () => {
    expect(fixtures.length).toBeGreaterThan(0);
    for (const fx of fixtures)
      for (const [i, v] of fx.cases.entries()) {
        const r = await simulate(v.input);
        expect(r, `${fx.file} #${i}`).toEqual(v.output);
      }
  }, 120_000);

  it("FR-018-54 · the vectors differ from each other: no two goldens share a hash, and the set holds a collision and a near-miss", () => {
    for (const fx of fixtures) {
      const hashes = fx.cases.map((v) => v.output.snapshot_sha256 as string);
      expect(new Set(hashes).size).toBe(hashes.length);
      expect(fx.cases.some((v) => (v.output.near_misses as number) > 0)).toBe(true);
      expect(fx.cases.some((v) => (v.output.near_misses as number) === 0)).toBe(true);
    }
  });
});
