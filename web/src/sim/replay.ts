// The replays of published runs (FR-018-96, FR-016-19, DC-018-03): the replay manifest that lists the shards of one replay, the checked
// resolution of a shard path, and the sampling of a decoded shard at a clock time. Pure functions, no three.js: this file is part of
// the initial JavaScript of the case pages. The shards themselves are requested only once the visitor plays or scrubs (see useReplay).
import type { ArtefactRecord } from "~/cases/types";

export interface ReplayShardEntry {
  header: string;
  payload: string;
  bytes: number;
  sha256: string;
  frames: { start: number; count: number };
}

export interface ReplayManifest {
  kind: "pose" | "particle" | "point" | "field";
  fps: number;
  frames: number;
  items: number;
  /** (frames - 1) / fps: the time of the last frame. */
  durationS: number;
  solver: { name: string; version: string };
  seed: number;
  bbox: { min: number[]; max: number[] };
  shards: ReplayShardEntry[];
}

const MAX_SHARD_BYTES = 10_000_000;
const SHA = /^[0-9a-f]{64}$/;
const REL =
  /^[A-Za-z0-9_]([A-Za-z0-9._-]{0,98}[A-Za-z0-9_])?(\/[A-Za-z0-9_]([A-Za-z0-9._-]{0,98}[A-Za-z0-9_])?){0,15}$/;
const isInt = (n: unknown, lo: number, hi: number): n is number =>
  typeof n === "number" && Number.isInteger(n) && n >= lo && n <= hi;
const isNum = (n: unknown): n is number => typeof n === "number" && Number.isFinite(n);

/** The replay manifests of a case: artefacts of kind shard whose file is `replay-manifest.json` and that list the case. */
export function replayManifestsOf(artefacts: readonly ArtefactRecord[], caseId: string): ArtefactRecord[] {
  return artefacts.filter(
    (a) => a.kind === "shard" && a.path.endsWith("/replay-manifest.json") && a.cases?.includes(caseId),
  );
}

/** A shard file beside its manifest: a plain relative path or nothing (never `..`, a scheme, a leading slash or a backslash). */
export function resolveShardPath(manifestPath: string, relative: string): string | null {
  if (!REL.test(relative) || relative.includes("..")) return null;
  const slash = manifestPath.lastIndexOf("/");
  return slash < 0 ? relative : `${manifestPath.slice(0, slash + 1)}${relative}`;
}

function box(v: unknown): { min: number[]; max: number[] } | null {
  const b = v as { min?: unknown; max?: unknown } | null;
  if (!b || !Array.isArray(b.min) || !Array.isArray(b.max) || b.min.length !== 3 || b.max.length !== 3)
    return null;
  return b.min.every(isNum) && b.max.every(isNum) ? { min: b.min as number[], max: b.max as number[] } : null;
}

/** The manifest of a replay, or null when any rule of the contract (DC-018-03, the 10 MB limit, the paths, the digests) fails. */
export function readReplayManifest(raw: unknown): ReplayManifest | null {
  if (typeof raw !== "object" || raw === null || Array.isArray(raw)) return null;
  const r = raw as Record<string, unknown>;
  if (r.document !== "replay-manifest" || r.units !== "m") return null;
  // DC-018-03 lists three manifest kinds; a manifest of `field` shards is read too (the header of each shard is `kind: field`): the contract
  // has no manifest kind for a field replay, see the report of web-showcase-2026-12-03 (open question).
  if (r.kind !== "pose" && r.kind !== "particle" && r.kind !== "point" && r.kind !== "field") return null;
  if (!isNum(r.fps) || r.fps <= 0 || r.fps > 240) return null;
  if (
    !isInt(r.frames, 1, 10_000_000) ||
    !isInt(r.items, 1, 1_666_666) ||
    !isInt(r.seed, 0, Number.MAX_SAFE_INTEGER)
  )
    return null;
  const solver = r.solver as { name?: unknown; version?: unknown } | undefined;
  if (typeof solver?.name !== "string" || typeof solver.version !== "string") return null;
  const bbox = box(r.bbox_m);
  if (!bbox || !Array.isArray(r.shards) || r.shards.length === 0 || r.shards.length > 1000) return null;
  const shards: ReplayShardEntry[] = [];
  let next = 0;
  for (const s of r.shards as Array<Record<string, unknown>>) {
    const f = s?.frames as { start?: unknown; count?: unknown } | undefined;
    if (typeof s?.header !== "string" || typeof s.payload !== "string") return null;
    if (!REL.test(s.header) || !REL.test(s.payload) || s.header.includes("..") || s.payload.includes(".."))
      return null;
    if (!isInt(s.bytes, 1, MAX_SHARD_BYTES) || typeof s.sha256 !== "string" || !SHA.test(s.sha256))
      return null;
    if (!isInt(f?.start, 0, 10_000_000) || !isInt(f?.count, 1, 10_000_000) || f.start !== next) return null;
    next = f.start + f.count;
    shards.push({
      header: s.header,
      payload: s.payload,
      bytes: s.bytes,
      sha256: s.sha256,
      frames: { start: f.start, count: f.count },
    });
  }
  if (next !== r.frames) return null;
  return {
    kind: r.kind,
    fps: r.fps,
    frames: r.frames,
    items: r.items,
    durationS: (r.frames - 1) / r.fps,
    solver: { name: solver.name, version: solver.version },
    seed: r.seed,
    bbox,
    shards,
  };
}

/**
 * The values of every item at time `t`: the linear interpolation of the two recorded frames around `t`, the first frame before the
 * start, the last after the end, and the first frame for a time that is not a finite number. `values` is frame, item, channel order.
 */
export function sampleFrame(
  values: Float64Array,
  shape: { frames: number; items: number; channels: number; fps: number },
  t: number,
): Float64Array {
  const per = shape.items * shape.channels;
  const at = Number.isFinite(t) ? Math.min(Math.max(t * shape.fps, 0), shape.frames - 1) : 0;
  const i = Math.floor(at);
  const j = Math.min(i + 1, shape.frames - 1);
  const w = at - i;
  const out = new Float64Array(per);
  for (let k = 0; k < per; k++) {
    const a = values[i * per + k] as number;
    const b = values[j * per + k] as number;
    out[k] = a + (b - a) * w;
  }
  return out;
}
