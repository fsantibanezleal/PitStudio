// Writes the traffic goldens of the parity fixture (DC-018-04, FR-018-54) in Node with Rapier 0.21.0:
//
//   node scripts/make-traffic-goldens.mjs [--root web/tests/fixtures/parity]
//
// Every vector holds the `simulate` arguments (initial states as binary64 written in the file, never recomputed in the browser) and the result of the engine run in
// Node, whose `snapshot_sha256` the browser run must equal. The initial states come from fixed tables and a fixed 32-bit linear congruential generator; headings
// are values written here (the ring takes its coordinates from Math.cos and Math.atan2 once, at generation; the file freezes them). The file is `traffic/simulate.json` (compact JSON, LF) and its SHA-256 is pinned
// in `SHA256SUMS` (sha256sum format, sorted by path). Run it again after a Rapier upgrade and review the hash changes.
// Node 24 strips the TypeScript types of the engine modules on import.
import { createHash } from "node:crypto";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { STEP_S, simulate } from "../src/engines/traffic/simulate.ts";
import { loadRapier } from "../src/engines/traffic/world.ts";

const HERE = dirname(fileURLToPath(import.meta.url));
const argRoot = process.argv.indexOf("--root");
const ROOT = resolve(
  argRoot > 0 ? (process.argv[argRoot + 1] ?? "") : resolve(HERE, "../tests/fixtures/parity"),
);
const PI = Math.PI;

const truck = (x, y, heading, speed) => ({
  vehicle_class: "haul-truck",
  position_m: [x, y],
  heading_rad: heading,
  speed_m_per_s: speed,
});
const light = (x, y, heading, speed) => ({ ...truck(x, y, heading, speed), vehicle_class: "light-vehicle" });
const args = (vehicles, steps, limit = 11, radius = 4) => ({
  vehicles,
  speed_limit_m_per_s: limit,
  collision_radius_m: radius,
  steps,
  step_s: STEP_S,
  ttc_threshold_s: 3,
});

// a fixed 32-bit LCG (Numerical Recipes constants): deterministic on every platform, integer arithmetic only
function lcg(seed) {
  let s = seed >>> 0;
  return () => {
    s = (Math.imul(s, 1664525) + 1013904223) >>> 0;
    return s / 4294967296;
  };
}
const round3 = (v) => Math.round(v * 1000) / 1000;

function grid40() {
  const headings = [0, PI / 2, PI, -PI / 2];
  const out = [];
  for (let k = 0; k < 40; k++) {
    const col = k % 8;
    const row = Math.floor(k / 8);
    const speed = 3 + (k % 7);
    const make = k % 5 === 0 ? light : truck;
    out.push(make(col * 30 - 105, row * 30 - 60, headings[(col + row) % 4], speed));
  }
  return out;
}

function scatter40(seed) {
  const r = lcg(seed);
  return Array.from({ length: 40 }, (_, k) => {
    const make = k % 6 === 0 ? light : truck;
    return make(
      round3(r() * 1000 - 500),
      round3(r() * 1000 - 500),
      round3((r() * 2 - 1) * 3.14),
      round3(r() * 12),
    );
  });
}

function ring(n, radius, speed) {
  return Array.from({ length: n }, (_, k) => {
    const a = (2 * PI * k) / n;
    const x = radius * Math.cos(a);
    const y = radius * Math.sin(a);
    return truck(x, y, Math.atan2(-y, -x), speed);
  });
}

const vectors = [
  ["head-on-no-contact", args([truck(-200, 0, 0, 10), truck(200, 0, PI, 10)], 600)],
  ["head-on-collision", args([truck(-100, 0, 0, 10), truck(100, 0, PI, 10)], 900)],
  ["crossing-near-miss", args([truck(-48, 0, 0, 10), light(0, -36, PI / 2, 8)], 700, 11, 6)],
  ["rear-end-capped-by-limit", args([truck(0, 0, 0, 20), truck(90, 0, 0, 4)], 1200)],
  ["diverging-pair", args([truck(0, 0, 0.5, 6), truck(10, 0, -0.5, 6)], 600)],
  [
    "stationary-pile",
    args([truck(0, 0, 0, 0), truck(14, 0, 0, 0), light(-120, 0, 0, 12), truck(30, 0, PI, 0)], 1500),
  ],
  ["grid-40", args(grid40(), 900, 9, 5)],
  ["scatter-40-a", args(scatter40(20261125), 1200, 9, 5)],
  ["scatter-40-b", args(scatter40(7), 1800, 12, 8)],
  ["ring-24-converging", args(ring(24, 180, 9), 1500, 11, 6)],
  ["wide-envelope", args([truck(-60, 0, 0, 5), light(60, 4, PI, 5), truck(0, -80, PI / 2, 5)], 1000, 11, 20)],
  ["fast-pair-capped", args([truck(0, 0, 0.3, 30), truck(0, 15, 0.1, 25)], 800, 11, 4)],
];

await loadRapier();
const cases = [];
for (const [name, input] of vectors) {
  const output = await simulate(input);
  cases.push({ name, input, output });
  console.log(
    `${name}: ${input.vehicles.length} vehicles, ${input.steps} steps, ${output.encounters.length} encounters, ${output.near_misses} near-misses, ${output.snapshot_sha256.slice(0, 12)}`,
  );
}
const { default: RAPIER } = await import("@dimforge/rapier3d-simd-compat");

const doc = {
  schema_version: "1.0",
  engine: "traffic",
  fixture: "simulate",
  function: "simulate",
  reference: { name: "@dimforge/rapier3d-simd-compat", version: RAPIER.version() },
  tolerance: { class: "rigid-body-hash" },
  cases,
};
const bytes = Buffer.from(`${JSON.stringify(doc)}\n`, "utf8");
const file = resolve(ROOT, "traffic", "simulate.json");
mkdirSync(dirname(file), { recursive: true });
writeFileSync(file, bytes);

const pins = resolve(ROOT, "SHA256SUMS");
let lines = [];
try {
  lines = readFileSync(pins, "utf8")
    .split("\n")
    .filter((l) => l.trim() !== "");
} catch {}
lines = lines.filter((l) => !l.endsWith("  traffic/simulate.json"));
lines.push(`${createHash("sha256").update(bytes).digest("hex")}  traffic/simulate.json`);
lines.sort((a, b) => (a.slice(66) < b.slice(66) ? -1 : a.slice(66) > b.slice(66) ? 1 : 0));
writeFileSync(pins, `${lines.join("\n")}\n`);
console.log(`wrote ${file} (${bytes.length} bytes) and pinned it in SHA256SUMS`);
