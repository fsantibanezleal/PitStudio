// Limit equilibrium of a C1 wall section in the browser (spec 010 FR-010-01, FR-010-02, FR-010-07, FR-010-09, FR-010-10): the slip-circle
// search over the deterministic grid of section 7, Bishop's simplified method and Spencer's method on equal-width slices, with the
// generalised Hoek-Brown strength re-evaluated at every iteration. Port of pitstudio.slope.lem and pitstudio.slope.section; the
// iterations, the stop rules, the geometric tail of the fixed point and the rejection classes are those of the reference, so the
// results agree with it within the tolerance of the parity report (FR-018-51, FR-018-63).
//
// Conventions of the reference: the sliding direction is +x (a section that faces -x is analysed as its mirror image and mapped
// back); a circle is given by its entry and exit abscissas, centre and radius; the slice base angle sin(alpha) = (x_c - x_mid) / R.
import type { C1SlopeSection } from "~/contracts/generated/slope-section";
import { AnalyticalError } from "../errors";
import { hoekBrownToMohrCoulomb } from "./hoekBrown";

export { SECTION_ENGINE_VERSION } from "./sectionVersion";
export const M_ALPHA_MIN = 0.2;
export const LIVE_SPENCER_CIRCLES = 64;
export const MAX_CIRCLES = 100_000;
/** The web caps of FR-010-10 (spec 018 engine `geotech`): n_s at most 200, N at most 10^5. */
export const WEB_MAX_SLICES = 200;
export const WEB_MAX_SAMPLES = 100_000;

export const OK = 0;
export const NONCONV = 1;
export const MALPHA = 2;
export const EMPTY = 3;
export const NOTHETA = 4;
export type Reason = "non-convergence" | "m_alpha" | "empty-mass" | "no-theta";
const REASONS: Record<number, Reason> = {
  [NONCONV]: "non-convergence",
  [MALPHA]: "m_alpha",
  [EMPTY]: "empty-mass",
  [NOTHETA]: "no-theta",
};

/** A rejected section or control value: `field` is the JSON pointer, `validRange` the range in words (FR-010-07, FR-010-10). */
export class InvalidSectionError extends AnalyticalError {
  readonly field: string;
  readonly validRange: string;
  constructor(field: string, validRange: string, reason = "value outside the valid range") {
    super("E_RANGE", `${field || "/"}: ${reason} (valid range: ${validRange})`.slice(0, 400));
    this.name = "InvalidSectionError";
    this.field = field;
    this.validRange = validRange;
  }
}

/** The circle is excluded from the minimum; `reason` is one of the four classes of FR-010-09. */
export class CircleRejected extends Error {
  readonly reason: Reason;
  constructor(reason: Reason) {
    super(reason);
    this.name = "CircleRejected";
    this.reason = reason;
  }
}

export interface Circle {
  entry_x_m: number;
  exit_x_m: number;
  centre_x_m: number;
  centre_z_m: number;
  radius_m: number;
}

// ---------------------------------------------------------------------------------------------------------------------------------
// guards (FR-010-07, FR-010-10)

function finite(v: unknown): v is number {
  return typeof v === "number" && Number.isFinite(v);
}

function num(
  doc: Record<string, unknown>,
  key: string,
  pointer: string,
  lo: number,
  hi: number,
  open: { lo?: boolean; hi?: boolean } = {},
  required = true,
): number | undefined {
  const v = doc[key];
  const range = `number ${open.lo ? ">" : ">="} ${lo} and ${open.hi ? "<" : "<="} ${hi}`;
  if (v === undefined) {
    if (required) throw new InvalidSectionError(`${pointer}/${key}`, range, "required value is missing");
    return undefined;
  }
  if (!finite(v)) throw new InvalidSectionError(`${pointer}/${key}`, range, "not a finite number");
  if (open.lo ? v <= lo : v < lo)
    throw new InvalidSectionError(`${pointer}/${key}`, range, "below the valid range");
  if (open.hi ? v >= hi : v > hi)
    throw new InvalidSectionError(`${pointer}/${key}`, range, "above the valid range");
  return v;
}

function int(doc: Record<string, unknown>, key: string, pointer: string, lo: number, hi: number): number {
  const v = num(doc, key, pointer, lo, hi) as number;
  if (!Number.isInteger(v))
    throw new InvalidSectionError(`${pointer}/${key}`, `integer >= ${lo} and <= ${hi}`, "not an integer");
  return v;
}

function obj(v: unknown, pointer: string): Record<string, unknown> {
  if (v === null || typeof v !== "object" || Array.isArray(v))
    throw new InvalidSectionError(pointer, "an object", "not an object");
  return v as Record<string, unknown>;
}

const MC_FIELDS = ["cohesion_kpa", "friction_angle_deg"];
const HB_FIELDS = ["gsi", "m_i", "sigma_ci_mpa", "disturbance_d"];

/**
 * Validates a `slope-section` document (spec 010 FR-010-07, and the web caps of FR-010-10: n_s <= 200, N <= 10^5) and returns it
 * typed; raises `InvalidSectionError` naming the first violated field and its valid range. Nothing is returned for a rejected one.
 */
export function validateSection(raw: unknown): C1SlopeSection {
  const doc = obj(raw, "");
  const ground = doc.ground;
  if (!Array.isArray(ground) || ground.length < 2 || ground.length > 10000)
    throw new InvalidSectionError(
      "/ground",
      "array of 2 to 10000 points [x, z]",
      "ground is not a point list in range",
    );
  let previous = Number.NEGATIVE_INFINITY;
  ground.forEach((p, i) => {
    if (!Array.isArray(p) || p.length !== 2 || !finite(p[0]) || !finite(p[1]))
      throw new InvalidSectionError(
        `/ground/${i}`,
        "point [x, z] of two finite numbers (m)",
        "malformed ground point",
      );
    if (Math.abs(p[0]) > 1e6 || Math.abs(p[1]) > 1e6)
      throw new InvalidSectionError(
        `/ground/${i}`,
        "coordinates within +-1000000 m",
        "coordinate out of range",
      );
    if (!(p[0] > previous))
      throw new InvalidSectionError(
        `/ground/${i}/0`,
        "ground x strictly increasing",
        "ground x is not strictly increasing",
      );
    previous = p[0];
  });
  const first = (ground[0] as number[])[0] as number;
  const last = (ground[ground.length - 1] as number[])[0] as number;
  const crest = num(doc, "crest_x_m", "", -1e6, 1e6) as number;
  const toe = num(doc, "toe_x_m", "", -1e6, 1e6) as number;
  for (const [key, v] of [
    ["crest_x_m", crest],
    ["toe_x_m", toe],
  ] as const)
    if (v < first || v > last)
      throw new InvalidSectionError(
        `/${key}`,
        `within the ground x range [${first}, ${last}]`,
        `${key} is outside the ground x range`,
      );
  const gx = Float64Array.from(ground as number[][], (p) => p[0] as number);
  const gz = Float64Array.from(ground as number[][], (p) => p[1] as number);
  const height = interp(crest, gx, gz) - interp(toe, gx, gz);
  if (!(height > 0))
    throw new InvalidSectionError(
      "/crest_x_m",
      "slope height z(crest) - z(toe) > 0",
      `slope height ${height} m is not positive`,
    );
  num(doc, "pore_pressure_ratio", "", 0, 1, { hi: true });

  const mats = doc.materials;
  if (!Array.isArray(mats) || mats.length < 1 || mats.length > 8)
    throw new InvalidSectionError(
      "/materials",
      "array of 1 to 8 materials",
      "materials is not a list in range",
    );
  const ids = new Set<string>();
  let lastBottom = Number.POSITIVE_INFINITY;
  mats.forEach((m, i) => {
    const at = `/materials/${i}`;
    const mat = obj(m, at);
    if (typeof mat.id !== "string" || !/^[a-z][a-z0-9_]{0,63}$/.test(mat.id))
      throw new InvalidSectionError(
        `${at}/id`,
        "string matching ^[a-z][a-z0-9_]{0,63}$",
        "invalid material id",
      );
    if (ids.has(mat.id))
      throw new InvalidSectionError(`${at}/id`, "unique material ids", `id '${mat.id}' repeats`);
    ids.add(mat.id);
    if (mat.model !== "mohr-coulomb" && mat.model !== "hoek-brown")
      throw new InvalidSectionError(
        `${at}/model`,
        "one of mohr-coulomb, hoek-brown",
        "unknown material model",
      );
    num(mat, "unit_weight_kn_per_m3", at, 0, 40, { lo: true });
    const other = mat.model === "mohr-coulomb" ? HB_FIELDS : MC_FIELDS;
    for (const k of other)
      if (mat[k] !== undefined)
        throw new InvalidSectionError(
          `${at}/${k}`,
          "a material states either Mohr-Coulomb or Hoek-Brown fields, never both",
          "field of the other model",
        );
    if (mat.model === "mohr-coulomb") {
      num(mat, "cohesion_kpa", at, 0, 1e5);
      num(mat, "friction_angle_deg", at, 0, 60);
    } else {
      num(mat, "gsi", at, 0, 100);
      num(mat, "m_i", at, 0, 100, { lo: true });
      num(mat, "sigma_ci_mpa", at, 0, 1000, { lo: true });
      num(mat, "disturbance_d", at, 0, 1);
    }
    if (i < mats.length - 1) {
      const bottom = num(mat, "bottom_z_m", at, -1e6, 1e6) as number;
      if (!(bottom < lastBottom))
        throw new InvalidSectionError(
          `${at}/bottom_z_m`,
          "bottom_z_m on every layer but the lowest, strictly decreasing",
          "layer bottom not below the layer above",
        );
      lastBottom = bottom;
    }
  });

  const analysis = obj(doc.analysis, "/analysis");
  if (analysis.mode !== "live" && analysis.mode !== "baked")
    throw new InvalidSectionError("/analysis/mode", "one of live, baked", "unknown mode");
  const methods = analysis.methods;
  if (
    !Array.isArray(methods) ||
    methods.length < 1 ||
    methods.length > 2 ||
    new Set(methods).size !== methods.length ||
    methods.some((m) => m !== "bishop" && m !== "spencer")
  )
    throw new InvalidSectionError(
      "/analysis/methods",
      "1 or 2 distinct methods from bishop, spencer",
      "unknown method",
    );
  int(analysis, "slices", "/analysis", 10, analysis.mode === "live" ? WEB_MAX_SLICES : 500);
  const search = obj(analysis.search, "/analysis/search");
  const entries = int(search, "entry_points", "/analysis/search", 2, 1000);
  const exits = int(search, "exit_points", "/analysis/search", 2, 1000);
  const ratios = int(search, "radius_ratios", "/analysis/search", 1, 100);
  const rhoMin = num(search, "rho_min", "/analysis/search", 1, 100, { lo: true }) as number;
  const rhoMax = num(search, "rho_max", "/analysis/search", 1, 100, { lo: true }) as number;
  if (!(rhoMin < rhoMax))
    throw new InvalidSectionError(
      "/analysis/search/rho_min",
      "rho_min < rho_max",
      "rho_min is not below rho_max",
    );
  if (entries * exits * ratios > MAX_CIRCLES)
    throw new InvalidSectionError(
      "/analysis/search",
      `entry x exit x radius ratios <= ${MAX_CIRCLES} trial circles`,
      `${entries * exits * ratios} trial circles exceed the limit`,
    );
  if (analysis.pof !== undefined) {
    const pof = obj(analysis.pof, "/analysis/pof");
    int(pof, "samples", "/analysis/pof", 1, analysis.mode === "live" ? WEB_MAX_SAMPLES : 1_000_000);
    int(pof, "candidates", "/analysis/pof", 1, 100_000);
    if (!Number.isInteger(pof.seed) || (pof.seed as number) < 0)
      throw new InvalidSectionError("/analysis/pof/seed", "integer >= 0", "invalid seed");
    if (!Array.isArray(pof.distributions) || pof.distributions.length < 1 || pof.distributions.length > 32)
      throw new InvalidSectionError(
        "/analysis/pof/distributions",
        "array of 1 to 32 distributions",
        "invalid distribution list",
      );
  }
  return raw as C1SlopeSection;
}

// ---------------------------------------------------------------------------------------------------------------------------------
// prepared section

export interface Layer {
  id: string;
  hb: boolean;
  gamma: number;
  bottom: number;
  c: number;
  phiDeg: number;
  gsi: number;
  mI: number;
  sigmaCi: number;
  d: number;
}

export interface Prepared {
  doc: C1SlopeSection;
  mirrored: boolean;
  gx: Float64Array;
  gz: Float64Array;
  crest: number;
  toe: number;
  layers: Layer[];
  bottoms: Float64Array;
  ru: number;
  mode: "live" | "baked";
  methods: string[];
  slices: number;
  search: { entry: number; exit: number; ratios: number; rhoMin: number; rhoMax: number };
  height: number;
}

/** np.interp: linear interpolation, constant beyond the first and the last vertex. */
export function interp(x: number, xp: Float64Array, fp: Float64Array): number {
  const n = xp.length;
  if (x <= (xp[0] as number)) return fp[0] as number;
  if (x >= (xp[n - 1] as number)) return fp[n - 1] as number;
  let lo = 0;
  let hi = n - 1;
  while (hi - lo > 1) {
    const mid = (lo + hi) >> 1;
    if ((xp[mid] as number) <= x) lo = mid;
    else hi = mid;
  }
  const slope = ((fp[lo + 1] as number) - (fp[lo] as number)) / ((xp[lo + 1] as number) - (xp[lo] as number));
  return slope * (x - (xp[lo] as number)) + (fp[lo] as number);
}

/** The solver-frame section of a document that is already valid. */
export function prepareSection(doc: C1SlopeSection): Prepared {
  let gx = Float64Array.from(doc.ground, (p) => p[0]);
  let gz = Float64Array.from(doc.ground, (p) => p[1]);
  let crest = doc.crest_x_m;
  let toe = doc.toe_x_m;
  const mirrored = crest > toe;
  if (mirrored) {
    gx = gx.map((v) => -v).reverse();
    gz = gz.reverse();
    crest = -crest;
    toe = -toe;
  }
  const rows = doc.materials as C1SlopeSection["materials"][number][];
  const layers: Layer[] = rows.map((m, i) => ({
    id: m.id,
    hb: m.model === "hoek-brown",
    gamma: m.unit_weight_kn_per_m3,
    bottom: i === rows.length - 1 ? Number.NEGATIVE_INFINITY : (m.bottom_z_m ?? Number.NEGATIVE_INFINITY),
    c: m.cohesion_kpa ?? 0,
    phiDeg: m.friction_angle_deg ?? 0,
    gsi: m.gsi ?? 0,
    mI: m.m_i ?? 0,
    sigmaCi: m.sigma_ci_mpa ?? 0,
    d: m.disturbance_d ?? 0,
  }));
  const s = doc.analysis.search;
  return {
    doc,
    mirrored,
    gx,
    gz,
    crest,
    toe,
    layers,
    bottoms: Float64Array.from(layers, (l) => l.bottom),
    ru: doc.pore_pressure_ratio,
    mode: doc.analysis.mode,
    methods: [...doc.analysis.methods],
    slices: doc.analysis.slices,
    search: {
      entry: s.entry_points,
      exit: s.exit_points,
      ratios: s.radius_ratios,
      rhoMin: s.rho_min,
      rhoMax: s.rho_max,
    },
    height: interp(crest, gx, gz) - interp(toe, gx, gz),
  };
}

export const groundAt = (p: Prepared, x: number): number => interp(x, p.gx, p.gz);

// ---------------------------------------------------------------------------------------------------------------------------------
// the search grid (section 7 of spec 010)

function linspace(start: number, stop: number, num: number): Float64Array {
  const out = new Float64Array(num);
  const step = (stop - start) / (num - 1);
  for (let i = 0; i < num; i++) out[i] = i * step + start;
  out[num - 1] = stop;
  return out;
}

function geomspace(start: number, stop: number, num: number): Float64Array {
  if (num === 1) return Float64Array.of(start);
  const e = linspace(Math.log10(start), Math.log10(stop), num);
  const out = e.map((v) => 10 ** v);
  out[0] = start;
  out[num - 1] = stop;
  return out;
}

/** Solver-frame circles as parallel arrays: entry, exit, centre x, centre z, radius. */
export interface CircleArrays {
  ee: Float64Array;
  xx: Float64Array;
  cx: Float64Array;
  cz: Float64Array;
  rad: Float64Array;
}

function circlesThrough(p: Prepared, ee: number[], xx: number[], rho: number[]): CircleArrays {
  const m = ee.length;
  const out: CircleArrays = {
    ee: Float64Array.from(ee),
    xx: Float64Array.from(xx),
    cx: new Float64Array(m),
    cz: new Float64Array(m),
    rad: new Float64Array(m),
  };
  for (let i = 0; i < m; i++) {
    const e = ee[i] as number;
    const x = xx[i] as number;
    const r = rho[i] as number;
    const ze = groundAt(p, e);
    const zx = groundAt(p, x);
    const dx = x - e;
    const dz = zx - ze;
    const length = Math.hypot(dx, dz);
    const half = length / 2;
    const off = half * Math.sqrt(r * r - 1);
    out.cx[i] = (e + x) / 2 + (-dz / length) * off;
    out.cz[i] = (ze + zx) / 2 + (dx / length) * off;
    out.rad[i] = r * half;
  }
  return out;
}

export function gridArrays(p: Prepared): CircleArrays {
  const height = p.height;
  const mid = p.crest + 0.5 * (p.toe - p.crest);
  const entry = linspace(p.crest - 2 * height, mid, p.search.entry);
  const exit = linspace(mid, p.toe + height, p.search.exit);
  const rho = geomspace(p.search.rhoMin, p.search.rhoMax, p.search.ratios);
  const ee: number[] = [];
  const xx: number[] = [];
  const rr: number[] = [];
  for (const e of entry)
    for (const x of exit)
      if (x > e)
        for (const r of rho) {
          ee.push(e);
          xx.push(x);
          rr.push(r);
        }
  return circlesThrough(p, ee, xx, rr);
}

const toUser = (p: Prepared, a: CircleArrays, i: number): Circle =>
  p.mirrored
    ? {
        entry_x_m: -(a.ee[i] as number),
        exit_x_m: -(a.xx[i] as number),
        centre_x_m: -(a.cx[i] as number),
        centre_z_m: a.cz[i] as number,
        radius_m: a.rad[i] as number,
      }
    : {
        entry_x_m: a.ee[i] as number,
        exit_x_m: a.xx[i] as number,
        centre_x_m: a.cx[i] as number,
        centre_z_m: a.cz[i] as number,
        radius_m: a.rad[i] as number,
      };

/** The deterministic trial circles, entry-major, then exit, then radius ratio (document frame). */
export function circleGrid(p: Prepared): Circle[] {
  const a = gridArrays(p);
  return Array.from(a.ee, (_, i) => toUser(p, a, i));
}

/** A circle of the document frame as a solver-frame one-element array set. */
export function circleToSolver(p: Prepared, c: Circle): CircleArrays {
  const s = p.mirrored ? -1 : 1;
  return {
    ee: Float64Array.of(s * c.entry_x_m),
    xx: Float64Array.of(s * c.exit_x_m),
    cx: Float64Array.of(s * c.centre_x_m),
    cz: Float64Array.of(c.centre_z_m),
    rad: Float64Array.of(c.radius_m),
  };
}

// ---------------------------------------------------------------------------------------------------------------------------------
// slice geometry

export interface Geo {
  n: number;
  b: number;
  sin: Float64Array;
  cos: Float64Array;
  tan: Float64Array;
  ib: Int32Array;
  /** thickness of each layer inside the column of each slice: thick[layer][slice] */
  thick: Float64Array[];
}

export function makeGeo(n: number, layers: number): Geo {
  return {
    n,
    b: 0,
    sin: new Float64Array(n),
    cos: new Float64Array(n),
    tan: new Float64Array(n),
    ib: new Int32Array(n),
    thick: Array.from({ length: layers }, () => new Float64Array(n)),
  };
}

/** Fills `g` for one circle; false when the circle has an empty mass or slices outside the circle (`needTan` false skips tan alpha). */
export function geometry(p: Prepared, a: CircleArrays, k: number, g: Geo, needTan = true): boolean {
  const n = g.n;
  const ee = a.ee[k] as number;
  const xx = a.xx[k] as number;
  const cx = a.cx[k] as number;
  const cz = a.cz[k] as number;
  const rad = a.rad[k] as number;
  const b = (xx - ee) / n;
  g.b = b;
  if (!(Number.isFinite(b) && b > 0)) return false;
  const L = p.layers.length;
  const bottoms = p.bottoms;
  const gx = p.gx;
  const gz = p.gz;
  const last = gx.length - 1;
  // the slice midpoints ascend, so the ground segment under them is walked, not searched (np.interp's value, same formula)
  let j = 0;
  while (j < last - 1 && (gx[j + 1] as number) <= ee + 0.5 * b) j++;
  for (let i = 0; i < n; i++) {
    const xm = ee + (i + 0.5) * b;
    let s = (cx - xm) / rad;
    if (!(Math.abs(s) < 1)) return false;
    if (s < -0.999999999) s = -0.999999999;
    else if (s > 0.999999999) s = 0.999999999;
    const c = Math.sqrt(1 - s * s);
    const zbase = cz - rad * c;
    let zg: number;
    if (xm <= (gx[0] as number)) zg = gz[0] as number;
    else if (xm >= (gx[last] as number)) zg = gz[last] as number;
    else {
      while ((gx[j + 1] as number) <= xm) j++;
      const slope = ((gz[j + 1] as number) - (gz[j] as number)) / ((gx[j + 1] as number) - (gx[j] as number));
      zg = slope * (xm - (gx[j] as number)) + (gz[j] as number);
    }
    if (!(zg - zbase > 0)) return false;
    g.sin[i] = s;
    g.cos[i] = c;
    if (needTan) g.tan[i] = s / c; // tan(alpha) is read by the Hoek-Brown iteration only
    if (L === 1) {
      // one layer: its thickness is the whole column (zg - zbase > 0 was just checked) and the base layer is 0
      (g.thick[0] as Float64Array)[i] = zg - zbase;
      g.ib[i] = 0;
      continue;
    }
    let ib = 0;
    for (let l = 0; l < L; l++) {
      const top = l === 0 ? Number.POSITIVE_INFINITY : (bottoms[l - 1] as number);
      const t = Math.min(zg, top) - Math.max(zbase, bottoms[l] as number);
      (g.thick[l] as Float64Array)[i] = t > 0 ? t : 0;
    }
    for (let l = 0; l < L - 1; l++) if (zbase <= (bottoms[l] as number)) ib++;
    g.ib[i] = ib;
  }
  return true;
}

/** Slice weights by the midpoint rule: the unit weights of the layers integrated over the column. */
export function weights(g: Geo, gamma: ArrayLike<number>, out: Float64Array): void {
  for (let i = 0; i < g.n; i++) {
    let w = 0;
    for (let l = 0; l < g.thick.length; l++)
      w = w + (gamma[l] as number) * ((g.thick[l] as Float64Array)[i] as number);
    out[i] = w * g.b;
  }
}

// ---------------------------------------------------------------------------------------------------------------------------------
// Bishop

/** Strength of the layers: the Mohr-Coulomb pair of each layer (c' kPa, tan phi') and the Hoek-Brown inputs of the HB layers. */
export interface Strength {
  hb: Uint8Array;
  c: Float64Array;
  tp: Float64Array;
  gsi: Float64Array;
  mI: Float64Array;
  sigmaCi: Float64Array;
  d: Float64Array;
  anyHb: boolean;
}

export function strengthOf(p: Prepared): Strength {
  const L = p.layers.length;
  const s: Strength = {
    hb: new Uint8Array(L),
    c: new Float64Array(L),
    tp: new Float64Array(L),
    gsi: new Float64Array(L),
    mI: new Float64Array(L),
    sigmaCi: new Float64Array(L),
    d: new Float64Array(L),
    anyHb: false,
  };
  p.layers.forEach((l, i) => {
    s.hb[i] = l.hb ? 1 : 0;
    s.c[i] = l.c;
    s.tp[i] = Math.tan((l.phiDeg * Math.PI) / 180);
    s.gsi[i] = l.gsi;
    s.mI[i] = l.mI;
    s.sigmaCi[i] = l.sigmaCi;
    s.d[i] = l.d;
    if (l.hb) s.anyHb = true;
  });
  return s;
}

export interface BishopOut {
  f: number;
  iterations: number;
  status: number;
}

export interface Scratch {
  base: Float64Array;
  stp: Float64Array;
  sn: Float64Array;
  cc: Float64Array;
  tp: Float64Array;
  length: Float64Array;
}

export function makeScratch(n: number): Scratch {
  return {
    base: new Float64Array(n),
    stp: new Float64Array(n),
    sn: new Float64Array(n),
    cc: new Float64Array(n),
    tp: new Float64Array(n),
    length: new Float64Array(n),
  };
}

const RAD = Math.PI / 180;

/** Bishop's fixed point of one circle (`_bishop_core` of the reference for one row); returns F, the iterations and the status. */
export function bishopSolve(
  g: Geo,
  w: Float64Array,
  ru: number,
  st: Strength,
  tol: number,
  maxIter: number,
  sc: Scratch,
  out: BishopOut,
): BishopOut {
  const n = g.n;
  const { sin, cos, tan, ib } = g;
  const b = g.b;
  let drive = 0;
  for (let i = 0; i < n; i++) drive += (w[i] as number) * (sin[i] as number);
  if (!(drive > 0)) {
    out.f = Number.NaN;
    out.iterations = 0;
    out.status = EMPTY;
    return out;
  }
  const hb = st.anyHb;
  if (hb) {
    for (let i = 0; i < n; i++) {
      sc.length[i] = b / (cos[i] as number);
      sc.sn[i] = ((w[i] as number) * (cos[i] as number)) / (sc.length[i] as number);
    }
  } else {
    for (let i = 0; i < n; i++) {
      const l = ib[i] as number;
      const tp0 = st.tp[l] as number;
      sc.base[i] = (st.c[l] as number) * b + (w[i] as number) * (1 - ru) * tp0;
      sc.stp[i] = (sin[i] as number) * tp0;
    }
  }
  let f = 1;
  let dprev = 0;
  const minM = (fNow: number): number => {
    let mm = Number.POSITIVE_INFINITY;
    for (let i = 0; i < n; i++) {
      const m = hb
        ? (cos[i] as number) * (1 + ((tan[i] as number) * (sc.tp[i] as number)) / fNow)
        : (cos[i] as number) + (sc.stp[i] as number) / fNow;
      if (Number.isNaN(m)) return Number.NaN;
      if (m < mm) mm = m;
    }
    return mm;
  };
  for (let it = 1; it <= maxIter; it++) {
    let sum = 0;
    const rf = 1 / f; // one division per iteration instead of one per slice (the last bit of m only)
    for (let i = 0; i < n; i++) {
      let m: number;
      let base: number;
      if (hb) {
        const l = ib[i] as number;
        let c: number;
        let tp: number;
        if (st.hb[l]) {
          const r = hoekBrownToMohrCoulomb(
            st.gsi[l] as number,
            st.mI[l] as number,
            st.sigmaCi[l] as number,
            st.d[l] as number,
            sc.sn[i] as number,
          );
          c = r.cKpa;
          tp = Math.tan(r.phiDeg * RAD);
        } else {
          c = st.c[l] as number;
          tp = st.tp[l] as number;
        }
        sc.cc[i] = c;
        sc.tp[i] = tp;
        m = (cos[i] as number) * (1 + ((tan[i] as number) * tp) / f);
        base = c * b + (w[i] as number) * (1 - ru) * tp;
      } else {
        m = (cos[i] as number) + (sc.stp[i] as number) * rf;
        base = sc.base[i] as number;
      }
      sum += base / m;
    }
    const fNew = sum / drive;
    if (hb) {
      for (let i = 0; i < n; i++) {
        const nEff =
          ((w[i] as number) * (1 - ru) - ((sc.cc[i] as number) * b * (tan[i] as number)) / fNew) /
          ((cos[i] as number) * (1 + ((tan[i] as number) * (sc.tp[i] as number)) / fNew));
        const v = nEff / (sc.length[i] as number);
        sc.sn[i] = v > 0 ? v : 0; // np.maximum(x, 0): a NaN stays NaN
        if (Number.isNaN(v)) sc.sn[i] = Number.NaN;
      }
    }
    const d = fNew - f;
    const finiteF = Number.isFinite(fNew) && fNew > 0;
    const conv = finiteF && Math.abs(d) <= tol * Math.max(1, Math.abs(fNew));
    if (conv || !finiteF) {
      let ratio = dprev !== 0 ? d / dprev : 0;
      ratio = Number.isFinite(ratio) ? Math.min(Math.max(ratio, 0), 0.95) : 0;
      const fFin = conv ? fNew + (d * ratio) / (1 - ratio) : Number.NaN;
      const mm = minM(fNew);
      const badM = !(mm > M_ALPHA_MIN);
      let status = badM && Number.isFinite(mm) ? MALPHA : conv ? OK : NONCONV;
      if (conv && !(fFin > 0) && !badM) status = NONCONV;
      out.f = status === OK ? fFin : Number.NaN;
      out.iterations = it;
      out.status = status;
      return out;
    }
    dprev = d;
    f = fNew;
  }
  const mm = minM(f);
  out.f = Number.NaN;
  out.iterations = maxIter;
  out.status = Number.isFinite(mm) && !(mm > M_ALPHA_MIN) ? MALPHA : NONCONV;
  return out;
}

export interface Opts {
  slices?: number;
  maxIterations?: number;
  tolerance?: number;
}

/** Bishop's factor of one circle of the document frame; raises `CircleRejected`. */
export function bishopFos(p: Prepared, circle: Circle, opts: Opts = {}): { fos: number; iterations: number } {
  const n = opts.slices ?? p.slices;
  const g = makeGeo(n, p.layers.length);
  const a = circleToSolver(p, circle);
  const st = strengthOf(p);
  const w = new Float64Array(n);
  if (!geometry(p, a, 0, g)) throw new CircleRejected("empty-mass");
  weights(
    g,
    Float64Array.from(p.layers, (l) => l.gamma),
    w,
  );
  const r = bishopSolve(g, w, p.ru, st, opts.tolerance ?? 1e-9, opts.maxIterations ?? 100, makeScratch(n), {
    f: 0,
    iterations: 0,
    status: 0,
  });
  if (r.status !== OK) throw new CircleRejected(REASONS[r.status] as Reason);
  return { fos: r.f, iterations: r.iterations };
}

/** Bishop on every circle of the solver-frame arrays: (F, iterations, status). */
export function bishopBatch(
  p: Prepared,
  a: CircleArrays,
  n: number,
  tol: number,
  maxIter: number,
): { f: Float64Array; it: Int32Array; st: Int8Array } {
  const m = a.ee.length;
  const f = new Float64Array(m).fill(Number.NaN);
  const it = new Int32Array(m);
  const st = new Int8Array(m).fill(EMPTY);
  const g = makeGeo(n, p.layers.length);
  const w = new Float64Array(n);
  const gamma = Float64Array.from(p.layers, (l) => l.gamma);
  const strength = strengthOf(p);
  const sc = makeScratch(n);
  const out: BishopOut = { f: 0, iterations: 0, status: 0 };
  for (let k = 0; k < m; k++) {
    if (!geometry(p, a, k, g, strength.anyHb)) continue;
    weights(g, gamma, w);
    bishopSolve(g, w, p.ru, strength, tol, maxIter, sc, out);
    f[k] = out.f;
    it[k] = out.iterations;
    st[k] = out.status;
  }
  return { f, it, st };
}

// ---------------------------------------------------------------------------------------------------------------------------------
// Spencer

interface SpencerSlices {
  alpha: Float64Array;
  w: Float64Array;
  sin: Float64Array;
  cos: Float64Array;
  length: Float64Array;
  a: Float64Array;
  tp: Float64Array;
  ib: Int32Array;
  ru: number;
}

function spencerSlices(p: Prepared, circle: Circle, n: number): SpencerSlices {
  const a = circleToSolver(p, circle);
  const g = makeGeo(n, p.layers.length);
  if (!geometry(p, a, 0, g)) throw new CircleRejected("empty-mass");
  const w = new Float64Array(n);
  weights(
    g,
    Float64Array.from(p.layers, (l) => l.gamma),
    w,
  );
  const st = strengthOf(p);
  const sl: SpencerSlices = {
    alpha: g.sin.map((s) => Math.asin(s)),
    w,
    sin: g.sin,
    cos: g.cos,
    length: g.cos.map((c) => g.b / c),
    a: new Float64Array(n),
    tp: new Float64Array(n),
    ib: g.ib,
    ru: p.ru,
  };
  for (let i = 0; i < n; i++) {
    const l = g.ib[i] as number;
    sl.tp[i] = st.tp[l] as number;
    sl.a[i] =
      (st.c[l] as number) * (sl.length[i] as number) +
      ((w[i] as number) * (g.cos[i] as number) - (sl.ru * (w[i] as number)) / (g.cos[i] as number)) *
        (sl.tp[i] as number);
  }
  return sl;
}

/** Work arrays of the Spencer factors of one section, shared by every theta of a root search (no allocation per factor). */
interface Workspace {
  cos: Float64Array;
  sin: Float64Array;
  top: Float64Array;
  bot: Float64Array;
}

const makeWorkspace = (n: number): Workspace => ({
  cos: new Float64Array(n),
  sin: new Float64Array(n),
  top: new Float64Array(n),
  bot: new Float64Array(n),
});

/** cos and sin of alpha + theta of every slice, once for both factors of one theta. */
function anglesAt(sl: SpencerSlices, theta: number, ws: Workspace): void {
  for (let i = 0; i < ws.cos.length; i++) {
    const ang = (sl.alpha[i] as number) + theta;
    ws.cos[i] = Math.cos(ang);
    ws.sin[i] = Math.sin(ang);
  }
}

/**
 * Force or moment factor at the angles of `anglesAt`: NaN where invalid, and the iterations (0 when none converged).
 * One reciprocal per slice serves both sums (the last bit of each term only).
 */
function spencerFactor(
  sl: SpencerSlices,
  ws: Workspace,
  kind: "force" | "moment",
  tol: number,
  maxIter: number,
): { f: number; it: number } {
  const n = ws.cos.length;
  const { cos: cosang, sin: sinang, top, bot } = ws;
  for (let i = 0; i < n; i++) {
    const k = kind === "force" ? 1 : (cosang[i] as number);
    top[i] = (sl.a[i] as number) * k;
    bot[i] = (sl.w[i] as number) * (sl.sin[i] as number) * k;
  }
  let f = 1;
  let dprev = 0;
  for (let it = 1; it <= maxIter; it++) {
    let invalid = false;
    let st = 0;
    let sb = 0;
    for (let i = 0; i < n; i++) {
      const den = f * (cosang[i] as number) + (sinang[i] as number) * (sl.tp[i] as number);
      if (den <= 0) invalid = true;
      const r = 1 / den;
      st += (top[i] as number) * r;
      sb += (bot[i] as number) * r;
    }
    const fNew = st / sb;
    if (!Number.isFinite(fNew) || fNew <= 0) invalid = true;
    const d = fNew - f;
    if (!invalid && Math.abs(d) <= tol * Math.max(1, Math.abs(f))) {
      const raw = dprev !== 0 ? d / dprev : 0;
      const ratio = Math.min(Math.max(raw, 0), 0.95);
      return { f: fNew + (d * ratio) / (1 - ratio), it };
    }
    if (invalid) return { f: Number.NaN, it: 0 };
    dprev = d;
    f = fNew;
  }
  return { f: Number.NaN, it: 0 };
}

const GRID_STEPS = 81;
const gridTheta = (i: number): number => ((-80 + 2 * i) * Math.PI) / 180;

/** (F, theta radians, iterations) at the root of F_force - F_moment nearest to zero (`_spencer_root`). */
function spencerRoot(sl: SpencerSlices, maxIter: number): { f: number; theta: number; it: number } {
  const ws = makeWorkspace(sl.alpha.length);
  const cache = new Map<number, number>();
  const diffAt = (i: number): number => {
    const hit = cache.get(i);
    if (hit !== undefined) return hit;
    const th = gridTheta(i);
    anglesAt(sl, th, ws);
    const v =
      spencerFactor(sl, ws, "force", 1e-11, maxIter).f - spencerFactor(sl, ws, "moment", 1e-11, maxIter).f;
    cache.set(i, v);
    return v;
  };
  // the interval nearest to theta = 0 first (ascending index on a tie), as min(|grid|) over every sign change does
  let found = -1;
  const mid = (GRID_STEPS - 1) / 2;
  for (let r = 0; r <= mid && found < 0; r++) {
    for (const i of r === 0 ? [mid] : [mid - r, mid + r]) {
      if (i < 0 || i > GRID_STEPS - 2) continue;
      const a = diffAt(i);
      const b = diffAt(i + 1);
      if (Number.isFinite(a) && Number.isFinite(b) && a * b <= 0) {
        found = i;
        break;
      }
    }
  }
  if (found < 0) throw new CircleRejected("no-theta");
  let lo = gridTheta(found);
  let hi = gridTheta(found + 1);
  let fLo = diffAt(found);
  let fHi = diffAt(found + 1);
  const evaluate = (theta: number): { force: number; moment: number; it: number } => {
    anglesAt(sl, theta, ws);
    const a = spencerFactor(sl, ws, "force", 1e-11, maxIter);
    const m = spencerFactor(sl, ws, "moment", 1e-11, maxIter);
    return { force: a.f, moment: m.f, it: m.it };
  };
  let side = 0;
  let theta = fLo === 0 ? lo : fHi === 0 ? hi : 0.5 * (lo + hi);
  let e = evaluate(theta);
  if (fLo !== 0 && fHi !== 0) {
    for (let k = 0; k < 80; k++) {
      theta = hi - (fHi * (hi - lo)) / (fHi - fLo);
      e = evaluate(theta);
      let val = e.force - e.moment;
      if (!Number.isFinite(val)) {
        theta = 0.5 * (lo + hi);
        e = evaluate(theta);
        val = e.force - e.moment;
        if (!Number.isFinite(val)) throw new CircleRejected("no-theta");
      }
      if (Math.abs(val) <= 1e-13 * Math.max(1, Math.abs(e.moment)) || Math.abs(hi - lo) < 1e-14) break;
      if (val * fHi > 0) {
        hi = theta;
        fHi = val;
        if (side === -1) fLo *= 0.5;
        side = -1;
      } else {
        lo = theta;
        fLo = val;
        if (side === 1) fHi *= 0.5;
        side = 1;
      }
    }
  }
  if (!(Number.isFinite(e.moment) && e.it > 0)) throw new CircleRejected("non-convergence");
  return { f: e.moment, theta, it: e.it };
}

function normalStress(sl: SpencerSlices, f: number, theta: number): Float64Array {
  const n = sl.alpha.length;
  const out = new Float64Array(n);
  for (let i = 0; i < n; i++) {
    const ang = (sl.alpha[i] as number) + theta;
    const den = f * Math.cos(ang) + Math.sin(ang) * (sl.tp[i] as number);
    const dq = ((sl.a[i] as number) - f * (sl.w[i] as number) * (sl.sin[i] as number)) / den;
    const nEff =
      (sl.w[i] as number) * (sl.cos[i] as number) -
      (sl.ru * (sl.w[i] as number)) / (sl.cos[i] as number) -
      dq * Math.sin(ang);
    const v = nEff / (sl.length[i] as number);
    out[i] = Number.isNaN(v) ? Number.NaN : v > 0 ? v : 0;
  }
  return out;
}

/** Re-evaluates (c', tan phi') of the Hoek-Brown slices at the normal stress `sn` and rebuilds the slice constants. */
function applyHb(sl: SpencerSlices, st: Strength, sn: Float64Array): void {
  const n = sl.alpha.length;
  for (let i = 0; i < n; i++) {
    const l = sl.ib[i] as number;
    let c = st.c[l] as number;
    let tp = st.tp[l] as number;
    if (st.hb[l]) {
      const r = hoekBrownToMohrCoulomb(
        st.gsi[l] as number,
        st.mI[l] as number,
        st.sigmaCi[l] as number,
        st.d[l] as number,
        sn[i] as number,
      );
      c = r.cKpa;
      tp = Math.tan(r.phiDeg * RAD);
    }
    sl.tp[i] = tp;
    sl.a[i] =
      c * (sl.length[i] as number) +
      ((sl.w[i] as number) * (sl.cos[i] as number) - (sl.ru * (sl.w[i] as number)) / (sl.cos[i] as number)) *
        tp;
  }
}

export interface SpencerResult {
  fos: number;
  theta_deg: number;
  iterations: number;
}

/** Spencer's factor and interslice angle on one circle of the document frame; raises `CircleRejected`. */
export function spencerFos(p: Prepared, circle: Circle, opts: Opts = {}): SpencerResult {
  const n = opts.slices ?? p.slices;
  const maxIter = opts.maxIterations ?? 100;
  const sl = spencerSlices(p, circle, n);
  let f: number;
  let theta: number;
  let it: number;
  const st = strengthOf(p);
  if (!st.anyHb) {
    ({ f, theta, it } = spencerRoot(sl, maxIter));
  } else {
    let sn: Float64Array = Float64Array.from(
      sl.w,
      (w, i) => (w * (sl.cos[i] as number)) / (sl.length[i] as number),
    );
    let previous = Number.NaN;
    f = theta = Number.NaN;
    it = 0;
    let settled = false;
    for (let k = 0; k < 100; k++) {
      applyHb(sl, st, sn);
      ({ f, theta, it } = spencerRoot(sl, maxIter));
      if (Math.abs(f - previous) <= 1e-10) {
        settled = true;
        break;
      }
      previous = f;
      sn = normalStress(sl, f, theta);
    }
    if (!settled) throw new CircleRejected("non-convergence");
  }
  const deg = (theta * 180) / Math.PI;
  if (!(deg > -90 && deg < 90)) throw new CircleRejected("no-theta");
  return { fos: f, theta_deg: p.mirrored ? -deg : deg, iterations: Math.max(1, Math.min(it, 100)) };
}

// ---------------------------------------------------------------------------------------------------------------------------------
// the search over the grid

export interface MethodRow {
  method: "bishop" | "spencer";
  status: "ok" | "no valid slip surface";
  slices: number;
  circles_evaluated: number;
  rejected_circles: number;
  fos?: number;
  critical_circle?: Circle;
  iterations?: number;
  theta_deg?: number;
}

export interface Analysis {
  section_id: string;
  fos: MethodRow[];
  /** The whole search took this many milliseconds in the worker or thread that ran it. */
  elapsed_ms: number;
}

function row(
  method: "bishop" | "spencer",
  n: number,
  evaluated: number,
  rejected: number,
  best: { circle: Circle; fos: number; iterations: number; theta?: number } | null,
): MethodRow {
  const r: MethodRow = {
    method,
    status: best ? "ok" : "no valid slip surface",
    slices: n,
    circles_evaluated: evaluated,
    rejected_circles: rejected,
  };
  if (best) {
    r.fos = best.fos;
    r.critical_circle = best.circle;
    r.iterations = best.iterations;
    if (method === "spencer") r.theta_deg = best.theta ?? 0;
  }
  return r;
}

/**
 * The indices of the `k` valid circles with the lowest factor, ordered by (factor, index): what a stable ascending sort of the valid
 * circles followed by a cut at `k` gives, without sorting all of them when `k` is small.
 */
export function lowestValid(f: Float64Array, st: Int8Array, k: number): number[] {
  const out: number[] = [];
  if (k > 128) {
    for (let i = 0; i < st.length; i++) if (st[i] === OK) out.push(i);
    return out.sort((x, y) => (f[x] as number) - (f[y] as number) || x - y).slice(0, k);
  }
  for (let i = 0; i < st.length; i++) {
    if (st[i] !== OK) continue;
    const v = f[i] as number;
    if (out.length === k && !(v < (f[out[k - 1] as number] as number))) continue; // ties keep the lower index
    let j = out.length === k ? k - 1 : out.length;
    while (j > 0 && v < (f[out[j - 1] as number] as number)) j--;
    if (out.length === k) out.pop();
    out.splice(j, 0, i);
  }
  return out;
}

/**
 * Minimum factor of safety of a section by Bishop and/or Spencer over the search grid (FR-010-01, FR-010-09). Spencer runs on the 64
 * lowest-Bishop circles in live mode and on every circle in baked mode.
 */
export function analyseSection(raw: unknown, clock: () => number = () => performance.now()): Analysis {
  const t0 = clock();
  const doc = validateSection(raw);
  const p = prepareSection(doc);
  const n = p.slices;
  const a = gridArrays(p);
  const total = a.ee.length;
  const needBishop = p.methods.includes("bishop") || (p.methods.includes("spencer") && p.mode === "live");
  let bf: Float64Array = new Float64Array(0);
  let bit: Int32Array = new Int32Array(0);
  let bst: Int8Array = new Int8Array(0);
  let bRejected = 0;
  if (needBishop) {
    ({ f: bf, it: bit, st: bst } = bishopBatch(p, a, n, 1e-9, 100));
    for (let i = 0; i < total; i++) if (bst[i] !== OK) bRejected++;
  }
  const rows: MethodRow[] = [];
  for (const method of p.methods as ("bishop" | "spencer")[]) {
    if (method === "bishop") {
      let best = -1;
      for (let i = 0; i < total; i++)
        if (bst[i] === OK && (best < 0 || (bf[i] as number) < (bf[best] as number))) best = i;
      rows.push(
        row(
          "bishop",
          n,
          total,
          bRejected,
          best < 0
            ? null
            : { circle: toUser(p, a, best), fos: bf[best] as number, iterations: bit[best] as number },
        ),
      );
      continue;
    }
    let pool: number[];
    let baseRejected = 0;
    if (p.mode === "live") {
      pool = lowestValid(bf, bst, LIVE_SPENCER_CIRCLES);
      baseRejected = bRejected;
    } else pool = Array.from({ length: total }, (_, i) => i);
    let sRejected = 0;
    let best: { circle: Circle; r: SpencerResult } | null = null;
    for (const i of pool) {
      const circle = toUser(p, a, i);
      try {
        const r = spencerFos(p, circle, { slices: n });
        if (best === null || r.fos < best.r.fos) best = { circle, r };
      } catch (e) {
        if (!(e instanceof CircleRejected)) throw e;
        sRejected++;
      }
    }
    rows.push(
      row(
        "spencer",
        n,
        total,
        baseRejected + sRejected,
        best
          ? { circle: best.circle, fos: best.r.fos, iterations: best.r.iterations, theta: best.r.theta_deg }
          : null,
      ),
    );
  }
  return { section_id: doc.section_id, fos: rows, elapsed_ms: clock() - t0 };
}
