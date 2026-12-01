// Candidate-set Monte-Carlo probability of failure of a C1 section and its Wilson interval (spec 010 FR-010-03, FR-010-08, FR-010-10).
// Port of pitstudio.slope.pof: the generator is numpy's PCG64 through SeedSequence (spec 018 P-018-04), every distribution consumes n
// uniform draws in list order, a truncated normal is drawn by inverse CDF (never by rejection), the candidate set is the K lowest-F
// circles of the mean-parameter Bishop search, a sample fails when its minimum factor is below 1, and a sample for which Bishop is
// invalid on every candidate counts as a failure.
import type { C1SlopeSection } from "~/contracts/generated/slope-section";
import { PCG64 } from "../../random/pcg64";
import { SeedSequence } from "../../random/seedSequence";
import { AnalyticalError } from "../errors";
import { normalCdf, normalPpf } from "../normal";
import {
  bishopBatch,
  bishopSolve,
  type Circle,
  EMPTY,
  geometry,
  gridArrays,
  makeGeo,
  makeScratch,
  OK,
  type Prepared,
  prepareSection,
  type Strength,
  strengthOf,
  validateSection,
  WEB_MAX_SAMPLES,
  weights,
} from "./sectionLem";

export const Z95 = 1.96;
export const CANDIDATE_SET = "lowest-F circles of the mean-parameter Bishop search";
const TINY = 2 ** -54;
const DENORM = 5e-324;

/** The sample count, the candidate count, the seed or a distribution is out of range (FR-010-08). */
export class InvalidSamplingError extends AnalyticalError {
  constructor(message: string) {
    super("E_RANGE", message);
    this.name = "InvalidSamplingError";
  }
}

export interface Distribution {
  material_id?: string;
  parameter: string;
  distribution: "normal" | "lognormal" | "uniform";
  mean?: number;
  sd?: number;
  cv?: number;
  truncate_lower?: number;
  truncate_upper?: number;
  lower?: number;
  upper?: number;
}

function value(d: Record<string, unknown>, key: string, what: string): number {
  const v = d[key];
  if (typeof v !== "number" || !Number.isFinite(v))
    throw new InvalidSamplingError(`${what}: ${key} must be a finite number, got ${String(v)}`);
  return v;
}

export function checkDistribution(raw: unknown): Distribution {
  if (raw === null || typeof raw !== "object" || Array.isArray(raw))
    throw new InvalidSamplingError("a distribution must be an object");
  const d = raw as Record<string, unknown>;
  const kind = d.distribution;
  if (kind === "normal") {
    const mean = value(d, "mean", "normal");
    const sd = value(d, "sd", "normal");
    if (!(sd > 0)) throw new InvalidSamplingError(`normal: sd must be > 0, got ${sd}`);
    const lo = "truncate_lower" in d ? value(d, "truncate_lower", "normal") : Number.NEGATIVE_INFINITY;
    const hi = "truncate_upper" in d ? value(d, "truncate_upper", "normal") : Number.POSITIVE_INFINITY;
    if (!(lo < hi)) throw new InvalidSamplingError(`normal: the truncation interval [${lo}, ${hi}] is empty`);
    const a = (lo - mean) / sd;
    const b = (hi - mean) / sd;
    if (!(normalCdf(b) - normalCdf(a) > 0 || normalCdf(-a) - normalCdf(-b) > 0))
      throw new InvalidSamplingError("normal: the truncation interval has no probability mass");
  } else if (kind === "lognormal") {
    const mean = value(d, "mean", "lognormal");
    const cv = value(d, "cv", "lognormal");
    if (!(mean > 0) || !(cv > 0))
      throw new InvalidSamplingError(`lognormal: mean and cv must be > 0, got ${mean} and ${cv}`);
  } else if (kind === "uniform") {
    const lo = value(d, "lower", "uniform");
    const hi = value(d, "upper", "uniform");
    if (!(lo < hi)) throw new InvalidSamplingError(`uniform: lower ${lo} must be below upper ${hi}`);
  } else throw new InvalidSamplingError(`unknown distribution ${String(kind)}`);
  if (typeof d.parameter !== "string") throw new InvalidSamplingError("a distribution names its parameter");
  return d as unknown as Distribution;
}

export const sampleKey = (d: Distribution): string =>
  d.material_id === undefined ? d.parameter : `${d.material_id}.${d.parameter}`;

export function checkSamples(n: unknown, max = WEB_MAX_SAMPLES): number {
  if (typeof n !== "number" || !Number.isInteger(n) || n < 1 || n > max)
    throw new InvalidSamplingError(`sample count must be an integer in [1, ${max}], got ${String(n)}`);
  return n;
}

export function checkSeed(seed: unknown): number {
  if (typeof seed !== "number" || !Number.isInteger(seed) || seed < 0 || seed > Number.MAX_SAFE_INTEGER)
    throw new InvalidSamplingError(`seed must be an integer in [0, 2**53), got ${String(seed)}`);
  return seed;
}

export function wilsonInterval(k: number, n: number, z = Z95): [number, number] {
  const p = k / n;
  const centre = p + (z * z) / (2 * n);
  const half = z * Math.sqrt((p * (1 - p)) / n + (z * z) / (4 * n * n));
  const denom = 1 + (z * z) / n;
  return [Math.max(0, (centre - half) / denom), Math.min(1, (centre + half) / denom)];
}

const clip = (x: number, lo: number, hi: number): number => Math.min(Math.max(x, lo), hi);

function drawOne(d: Distribution, u0: number): number {
  if (d.distribution === "uniform")
    return (d.lower as number) + ((d.upper as number) - (d.lower as number)) * u0;
  const u = clip(u0, TINY, 1 - TINY);
  if (d.distribution === "lognormal") {
    const sigma2 = Math.log1p((d.cv as number) ** 2);
    const mu = Math.log(d.mean as number) - sigma2 / 2;
    return Math.exp(mu + Math.sqrt(sigma2) * normalPpf(u));
  }
  const mean = d.mean as number;
  const sd = d.sd as number;
  const lo = d.truncate_lower ?? Number.NEGATIVE_INFINITY;
  const hi = d.truncate_upper ?? Number.POSITIVE_INFINITY;
  const a = (lo - mean) / sd;
  const b = (hi - mean) / sd;
  let x: number;
  if (a >= 0) {
    const sa = normalCdf(-a);
    const sb = normalCdf(-b);
    const q = clip(sa - u * (sa - sb), sb > 0 ? sb : DENORM, sa);
    x = mean - sd * normalPpf(q);
  } else {
    const pa = normalCdf(a);
    const pb = normalCdf(b);
    x = mean + sd * normalPpf(clip(pa + u * (pb - pa), pa > 0 ? pa : DENORM, pb < 1 ? pb : 1 - TINY));
  }
  return clip(x, lo, hi);
}

/** One float64 array of `n` values per distribution, from the seeded PCG64 stream (the module comment says how). */
export function drawSamples(
  distributions: Distribution[],
  n: number,
  seed: number,
): Map<string, Float64Array> {
  const count = checkSamples(n, 1_000_000);
  checkSeed(seed);
  for (const d of distributions) checkDistribution(d);
  const gen = new PCG64(new SeedSequence(seed));
  const out = new Map<string, Float64Array>();
  for (const d of distributions) {
    const u = new Float64Array(count);
    for (let i = 0; i < count; i++) u[i] = gen.random();
    out.set(
      sampleKey(d),
      u.map((v) => drawOne(d, v)),
    );
  }
  return out;
}

/** The `k` lowest-F circles of the mean-parameter Bishop search (solver-frame indices) and the grid. */
export function candidateIndices(
  p: Prepared,
  k: number,
): { indices: number[]; arrays: ReturnType<typeof gridArrays> } {
  const arrays = gridArrays(p);
  const { f, st } = bishopBatch(p, arrays, p.slices, 1e-9, 100);
  const valid: number[] = [];
  for (let i = 0; i < st.length; i++) if (st[i] === OK) valid.push(i);
  if (k > valid.length)
    throw new InvalidSamplingError(`candidates ${k} exceed the ${valid.length} valid circles of the search`);
  valid.sort((x, y) => (f[x] as number) - (f[y] as number) || x - y);
  return { indices: valid.slice(0, k), arrays };
}

export interface PofOptions {
  n?: number;
  candidates?: number;
  seed?: number;
  /** Keep the minimum factor of every sample (histogram) instead of stopping a sample at its first failing candidate. */
  collectMinima?: boolean;
  onProgress?: (done: number, total: number) => void;
  clock?: () => number;
}

export interface PofResult {
  method: "bishop";
  candidate_set: string;
  samples: number;
  candidates: number;
  failures: number;
  pof: number;
  wilson_95: { lower: number; upper: number; z: number };
  seed: number;
  /** Per-sample minimum factor over the candidates (Infinity where no candidate is valid), only with `collectMinima`. */
  min_factors?: Float64Array;
  elapsed_ms: number;
}

const PARAM: Record<string, keyof Strength | "gamma"> = {
  cohesion_kpa: "c",
  friction_angle_deg: "tp",
  gsi: "gsi",
  m_i: "mI",
  sigma_ci_mpa: "sigmaCi",
  disturbance_d: "d",
  unit_weight_kn_per_m3: "gamma",
};

/** Candidate-set PoF of a section (FR-010-03); `n`, `candidates` and `seed` default to `analysis.pof` of the section. */
export function probabilityOfFailure(raw: unknown, opts: PofOptions = {}): PofResult {
  const clock = opts.clock ?? (() => performance.now());
  const t0 = clock();
  const doc: C1SlopeSection = validateSection(raw);
  const p = prepareSection(doc);
  const settings = doc.analysis.pof;
  const n = checkSamples(opts.n ?? settings?.samples);
  const seed = checkSeed(opts.seed ?? settings?.seed);
  const k = opts.candidates ?? settings?.candidates;
  if (typeof k !== "number" || !Number.isInteger(k) || k < 1)
    throw new InvalidSamplingError(`candidates must be an integer >= 1, got ${String(k)}`);
  const distributions = (settings?.distributions ?? []).map((d) => checkDistribution(d));
  for (const d of distributions) {
    if (d.parameter !== "pore_pressure_ratio" && !p.layers.some((l) => l.id === d.material_id))
      throw new InvalidSamplingError(`material ${String(d.material_id)} is not defined`);
  }
  const { indices, arrays } = candidateIndices(p, k);
  const samples = drawSamples(distributions, n, seed);

  const L = p.layers.length;
  const slices = p.slices;
  const geos = indices.map((idx) => {
    const g = makeGeo(slices, L);
    geometry(p, arrays, idx, g);
    return g;
  });
  const base = strengthOf(p);
  const gammaBase = Float64Array.from(p.layers, (l) => l.gamma);
  const w0 = geos.map((g) => {
    const w = new Float64Array(slices);
    weights(g, gammaBase, w);
    return w;
  });
  // the sampled parameter of each distribution: (layer index, strength field) or the pore-pressure ratio
  const sampled = distributions.map((d) => {
    const arr = samples.get(sampleKey(d)) as Float64Array;
    if (d.parameter === "pore_pressure_ratio") return { arr, layer: -1, field: "ru" as const };
    return {
      arr,
      layer: p.layers.findIndex((l) => l.id === d.material_id),
      field: PARAM[d.parameter] as keyof Strength | "gamma",
    };
  });
  const gammaSampled = sampled.some((s) => s.field === "gamma");
  const st: Strength = {
    hb: base.hb,
    c: Float64Array.from(base.c),
    tp: Float64Array.from(base.tp),
    gsi: Float64Array.from(base.gsi),
    mI: Float64Array.from(base.mI),
    sigmaCi: Float64Array.from(base.sigmaCi),
    d: Float64Array.from(base.d),
    anyHb: base.anyHb,
  };
  const gamma = Float64Array.from(gammaBase);
  const wSample = new Float64Array(slices);
  const sc = makeScratch(slices);
  const out = { f: 0, iterations: 0, status: EMPTY };
  const minima = opts.collectMinima ? new Float64Array(n) : undefined;
  let failures = 0;
  for (let s = 0; s < n; s++) {
    let ru = p.ru;
    for (const m of sampled) {
      const v = m.arr[s] as number;
      if (m.field === "ru") ru = v;
      else if (m.field === "gamma") gamma[m.layer] = v;
      else if (m.field === "tp") st.tp[m.layer] = Math.tan((v * Math.PI) / 180);
      else (st[m.field] as Float64Array)[m.layer] = v;
    }
    let min = Number.POSITIVE_INFINITY;
    for (let j = 0; j < geos.length; j++) {
      const g = geos[j] as (typeof geos)[number];
      let w = w0[j] as Float64Array;
      if (gammaSampled) {
        weights(g, gamma, wSample);
        w = wSample;
      }
      bishopSolve(g, w, ru, st, 1e-9, 100, sc, out);
      if (out.status === OK && out.f < min) {
        min = out.f;
        if (min < 1 && !minima) break;
      }
    }
    if (minima) minima[s] = min;
    if (min < 1 || min === Number.POSITIVE_INFINITY) failures++;
    if (opts.onProgress && (s + 1) % 100 === 0) opts.onProgress(s + 1, n);
  }
  const [lower, upper] = wilsonInterval(failures, n);
  const result: PofResult = {
    method: "bishop",
    candidate_set: CANDIDATE_SET,
    samples: n,
    candidates: k,
    failures,
    pof: failures / n,
    wilson_95: { lower, upper, z: Z95 },
    seed,
    elapsed_ms: clock() - t0,
  };
  if (minima) result.min_factors = minima;
  return result;
}

/** Per-sample minimum factors over given candidate circles for a given sample matrix (the parity probe of the fixture). */
export function minimumFactors(
  raw: unknown,
  circles: Circle[],
  samples: Map<string, Float64Array>,
  distributions: Distribution[],
  n: number,
): Float64Array {
  const p = prepareSection(validateSection(raw));
  const L = p.layers.length;
  const st = strengthOf(p);
  const gamma = Float64Array.from(p.layers, (l) => l.gamma);
  const geos = circles.map((c) => {
    const g = makeGeo(p.slices, L);
    const a = {
      ee: Float64Array.of((p.mirrored ? -1 : 1) * c.entry_x_m),
      xx: Float64Array.of((p.mirrored ? -1 : 1) * c.exit_x_m),
      cx: Float64Array.of((p.mirrored ? -1 : 1) * c.centre_x_m),
      cz: Float64Array.of(c.centre_z_m),
      rad: Float64Array.of(c.radius_m),
    };
    geometry(p, a, 0, g);
    return g;
  });
  const sc = makeScratch(p.slices);
  const w = new Float64Array(p.slices);
  const out = { f: 0, iterations: 0, status: EMPTY };
  const result = new Float64Array(n);
  for (let s = 0; s < n; s++) {
    let ru = p.ru;
    for (const d of distributions) {
      const v = (samples.get(sampleKey(d)) as Float64Array)[s] as number;
      if (d.parameter === "pore_pressure_ratio") ru = v;
      else {
        const layer = p.layers.findIndex((l) => l.id === d.material_id);
        const field = PARAM[d.parameter];
        if (field === "gamma") gamma[layer] = v;
        else if (field === "tp") st.tp[layer] = Math.tan((v * Math.PI) / 180);
        else (st[field as "c"] as Float64Array)[layer] = v;
      }
    }
    let min = Number.POSITIVE_INFINITY;
    for (const g of geos) {
      weights(g, gamma, w);
      bishopSolve(g, w, ru, st, 1e-9, 100, sc, out);
      if (out.status === OK && out.f < min) min = out.f;
    }
    result[s] = min;
  }
  return result;
}
