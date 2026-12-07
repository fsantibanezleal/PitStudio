// The arithmetic of the shard layers (FR-018-99), kept free of three.js so it is part of no 3D chunk and is unit tested: the colour of a field
// value, the transparency rule, the legend, the radius of a particle, the cumulative mask of a point shard and the frame a clock time shows.
import type { ShardChannel } from "~/assets/shard";

export type ColourScale = "sequential" | "diverging";
export type Rgb = [number, number, number];

export interface FieldStyle {
  name: string;
  unit: string;
  scale: ColourScale;
  min: number;
  max: number;
  /** transparent below it (sequential), or while |value| is below it (diverging) */
  threshold: number;
}

// colour-blind safe: a sequential blue to yellow ramp (dark to light) and a diverging blue, white, orange ramp
const SEQUENTIAL: Rgb[] = [
  [8, 29, 88],
  [34, 94, 168],
  [29, 145, 192],
  [127, 205, 187],
  [237, 248, 177],
];
const DIVERGING: Rgb[] = [
  [33, 102, 172],
  [146, 197, 222],
  [247, 247, 247],
  [244, 165, 130],
  [178, 24, 43],
];

/** The case thresholds the header does not carry: flood depth is not drawn below 5 cm (the brief of web-showcase-2026-12-03, decision 5). */
const CASE_THRESHOLDS: Readonly<Record<string, number>> = { depth: 0.05 };
const DIVERGING_CHANNELS: ReadonlySet<string> = new Set(["dz", "dh", "change", "displacement_diff"]);

function ramp(stops: readonly Rgb[], u: number): Rgb {
  const x = Math.min(Math.max(Number.isFinite(u) ? u : 0, 0), 1) * (stops.length - 1);
  const i = Math.min(Math.floor(x), stops.length - 2);
  const w = x - i;
  const a = stops[i] as Rgb;
  const b = stops[i + 1] as Rgb;
  return [a[0] + (b[0] - a[0]) * w, a[1] + (b[1] - a[1]) * w, a[2] + (b[2] - a[2]) * w].map(
    Math.round,
  ) as Rgb;
}

/** The colour of position `u` (0 to 1) on a scale. */
export function colorAt(scale: ColourScale, u: number): Rgb {
  return ramp(scale === "diverging" ? DIVERGING : SEQUENTIAL, u);
}

/** The style of a field channel: the scale from its name, the range from the header, the threshold from the case or the caller. */
export function fieldStyle(channel: ShardChannel, opts: { threshold?: number } = {}): FieldStyle {
  const scale: ColourScale = DIVERGING_CHANNELS.has(channel.name) ? "diverging" : "sequential";
  return {
    name: channel.name,
    unit: channel.unit,
    scale,
    min: channel.min,
    max: channel.max,
    threshold: opts.threshold ?? CASE_THRESHOLDS[channel.name] ?? 0,
  };
}

/** The RGBA pixels of one frame of a field (one channel): transparent where the value is not finite or does not reach the threshold. */
export function fieldRGBA(frame: ArrayLike<number>, style: FieldStyle): Uint8ClampedArray {
  const out = new Uint8ClampedArray(frame.length * 4);
  const span = style.max - style.min || 1;
  for (let i = 0; i < frame.length; i++) {
    const v = frame[i] as number;
    const hidden =
      !Number.isFinite(v) ||
      (style.scale === "diverging" ? Math.abs(v) < style.threshold : v < style.threshold);
    if (hidden) continue;
    const [r, g, b] = colorAt(style.scale, (v - style.min) / span);
    out[i * 4] = r;
    out[i * 4 + 1] = g;
    out[i * 4 + 2] = b;
    out[i * 4 + 3] = 255;
  }
  return out;
}

export interface Legend {
  name: string;
  unit: string;
  min: number;
  max: number;
  threshold: number;
  scale: ColourScale;
  /** a CSS gradient of the colour scale, low to high */
  gradient: string;
}

export function legendOf(style: FieldStyle): Legend {
  const stops = (style.scale === "diverging" ? DIVERGING : SEQUENTIAL).map(
    (c, i, all) => `rgb(${c[0]}, ${c[1]}, ${c[2]}) ${Math.round((i / (all.length - 1)) * 100)}%`,
  );
  return {
    name: style.name,
    unit: style.unit,
    min: style.min,
    max: style.max,
    threshold: style.threshold,
    scale: style.scale,
    gradient: `linear-gradient(to right, ${stops.join(", ")})`,
  };
}

/** The radius of each particle of a frame: the `radius` channel when the shard has one, else 0.25 of the mean spacing of the bounding box. */
export function particleRadius(
  channels: readonly ShardChannel[],
  frame: ArrayLike<number>,
  items: number,
  bbox?: { min: number[]; max: number[] },
): Float32Array {
  const out = new Float32Array(items);
  const at = channels.findIndex((c) => c.name === "radius");
  if (at >= 0) {
    for (let i = 0; i < items; i++) out[i] = frame[i * channels.length + at] as number;
    return out;
  }
  const dims = bbox ? bbox.max.map((hi, k) => Math.max(hi - (bbox.min[k] as number), 0)) : [1, 1, 1];
  const volume = dims.reduce((a, b) => a * (b || 1), 1);
  out.fill(0.25 * (volume / Math.max(items, 1)) ** (1 / 3));
  return out;
}

/**
 * The points a cumulative point shard shows at clock time `t` of `duration`: the points whose period is at most the period the clock has
 * reached, `maxPeriod x t / duration`. A clock without a duration shows every point.
 */
export function periodMask(
  period: ArrayLike<number>,
  t: number,
  duration: number,
  maxPeriod: number,
): Uint8Array {
  const out = new Uint8Array(period.length);
  const reached =
    duration > 0 ? (Math.min(Math.max(t, 0), duration) / duration) * maxPeriod : Number.POSITIVE_INFINITY;
  for (let i = 0; i < period.length; i++) out[i] = (period[i] as number) <= reached ? 1 : 0;
  return out;
}

/** The recorded frame a clock time shows: the last one at or before `t`, clamped to the replay; the first for a time that is not a number. */
export function visibleFrame(t: number, fps: number, frames: number): number {
  if (!Number.isFinite(t) || frames < 1) return 0;
  return Math.min(Math.max(Math.floor(t * fps + 1e-9), 0), frames - 1);
}
