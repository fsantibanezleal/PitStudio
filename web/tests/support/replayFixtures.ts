// Fixture shards for the tests of the showcase layers (FR-018-99, FR-018-96): a replay manifest and its shards written in DC-018-03 form
// (raw16 codes, 16-bit PNG and Float32 tiles). Tests only; no release build imports this folder (FR-018-70, the fixture rule).
import { createHash } from "node:crypto";
import { deflateSync } from "node:zlib";

export interface FixtureChannel {
  name: string;
  unit: string;
  min: number;
  max: number;
}

export interface FixtureShardOptions {
  kind: "pose" | "particle" | "point" | "field";
  channels: FixtureChannel[];
  /** frame, item, channel order, in channel units */
  values: number[];
  frames: number;
  items: number;
  fps?: number;
  /** `raw16` (default for pose, particle and point), `float32` or `png16` (fields) */
  encoding?: "raw16" | "float32" | "png16";
  grid?: { width: number; height: number };
  start?: number;
  bbox?: { min: number[]; max: number[] };
  name?: string;
}

export interface FixtureShard {
  header: Record<string, unknown>;
  payload: Uint8Array;
  sha256: string;
  headerPath: string;
  payloadPath: string;
  frames: { start: number; count: number };
}

const sha = (b: Uint8Array) => createHash("sha256").update(b).digest("hex");

function crc32(buf: Uint8Array): number {
  let c = ~0;
  for (const byte of buf) {
    c ^= byte;
    for (let k = 0; k < 8; k++) c = (c >>> 1) ^ (0xedb88320 & -(c & 1));
  }
  return ~c >>> 0;
}

function pngChunk(type: string, data: Uint8Array): Uint8Array {
  const out = new Uint8Array(12 + data.length);
  const dv = new DataView(out.buffer);
  dv.setUint32(0, data.length);
  for (let i = 0; i < 4; i++) out[4 + i] = type.charCodeAt(i);
  out.set(data, 8);
  dv.setUint32(8 + data.length, crc32(out.subarray(4, 8 + data.length)));
  return out;
}

/** A 16-bit greyscale PNG of `width` x `height` codes, filter type 0 on every row. */
export function png16(width: number, height: number, codes: Uint16Array): Uint8Array {
  const ihdr = new Uint8Array(13);
  const h = new DataView(ihdr.buffer);
  h.setUint32(0, width);
  h.setUint32(4, height);
  ihdr[8] = 16;
  const raw = new Uint8Array((width * 2 + 1) * height);
  for (let y = 0; y < height; y++) {
    const dv = new DataView(raw.buffer, y * (width * 2 + 1) + 1, width * 2);
    for (let x = 0; x < width; x++) dv.setUint16(x * 2, codes[y * width + x] as number);
  }
  const parts = [
    new Uint8Array([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    pngChunk("IHDR", ihdr),
    pngChunk("IDAT", new Uint8Array(deflateSync(raw))),
    pngChunk("IEND", new Uint8Array(0)),
  ];
  const out = new Uint8Array(parts.reduce((n, p) => n + p.length, 0));
  let at = 0;
  for (const p of parts) {
    out.set(p, at);
    at += p.length;
  }
  return out;
}

/** Quantised shard, written the way DC-018-03 reads it: uint16 codes spread affinely over [min, max] of each channel. */
export function makeShard(o: FixtureShardOptions): FixtureShard {
  const encoding = o.encoding ?? "raw16";
  const n = o.frames * o.items * o.channels.length;
  if (o.values.length !== n) throw new Error(`fixture: ${o.values.length} values for ${n} slots`);
  const name = o.name ?? `${o.kind}-000`;
  let payload: Uint8Array;
  let codeRange: { min: number; max: number } | undefined;
  if (encoding === "float32") {
    const buf = new ArrayBuffer(n * 4);
    const dv = new DataView(buf);
    o.values.forEach((v, i) => {
      dv.setFloat32(i * 4, v, true);
    });
    payload = new Uint8Array(buf);
  } else {
    const codes = new Uint16Array(n);
    o.values.forEach((v, i) => {
      const ch = o.channels[i % o.channels.length] as FixtureChannel;
      codes[i] = Math.round(((v - ch.min) / (ch.max - ch.min)) * 65535);
    });
    // the decoder spreads [min, max] of a channel over the declared code range: the full range, so a code means what the writer meant
    codeRange = { min: 0, max: 65535 };
    if (encoding === "png16") {
      const grid = o.grid as { width: number; height: number };
      payload = png16(grid.width, grid.height, codes);
    } else {
      const buf = new ArrayBuffer(n * 2);
      const dv = new DataView(buf);
      codes.forEach((c, i) => {
        dv.setUint16(i * 2, c, true);
      });
      payload = new Uint8Array(buf);
    }
  }
  const header: Record<string, unknown> = {
    document: "replay-shard-header",
    schema_version: "1.0",
    kind: o.kind,
    encoding,
    ...(codeRange ? { code_type: "uint16", code_range: codeRange } : {}),
    fps: o.fps ?? 10,
    frames: { start: o.start ?? 0, count: o.frames },
    items: o.items,
    channels: o.channels,
    bbox_m: o.bbox ?? { min: [-100, -100, 0], max: [100, 100, 50] },
    ...(o.grid ? { grid: o.grid } : {}),
    payload: { path: `${name}.bin`, bytes: payload.length, sha256: sha(payload) },
  };
  return {
    header,
    payload,
    sha256: sha(payload),
    headerPath: `shards/${name}.json`,
    payloadPath: `shards/${name}.bin`,
    frames: { start: o.start ?? 0, count: o.frames },
  };
}

/** The replay manifest of `shards` (all of one replay), with the solver of the fixture. */
export function makeManifest(
  kind: "pose" | "particle" | "point" | "field",
  shards: FixtureShard[],
  o: {
    fps?: number;
    items: number;
    bbox?: { min: number[]; max: number[] };
    solver?: { name: string; version: string };
  },
): Record<string, unknown> {
  const frames = shards.reduce((n, s) => n + s.frames.count, 0);
  return {
    document: "replay-manifest",
    schema_version: "1.0",
    kind,
    units: "m",
    bbox_m: o.bbox ?? { min: [-100, -100, 0], max: [100, 100, 50] },
    fps: o.fps ?? 10,
    frames,
    items: o.items,
    code_type: "uint16",
    solver: o.solver ?? { name: "warp", version: "1.12.0" },
    seed: 7,
    shards: shards.map((s) => ({
      header: s.headerPath,
      payload: s.payloadPath,
      bytes: s.payload.length,
      sha256: s.sha256,
      frames: s.frames,
    })),
  };
}

/** A `fetch` double that serves the manifest, the headers and the payloads of a fixture by URL suffix, and counts every request. */
export function serveReplay(
  base: string,
  manifest: unknown,
  shards: FixtureShard[],
): { fetch: typeof fetch; requests: string[] } {
  const requests: string[] = [];
  const files = new Map<string, { json?: unknown; bytes?: Uint8Array }>();
  files.set(`${base}replay-manifest.json`, { json: manifest });
  for (const s of shards) {
    files.set(`${base}${s.headerPath}`, { json: s.header });
    files.set(`${base}${s.payloadPath}`, { bytes: s.payload });
  }
  const impl = (async (input: RequestInfo | URL) => {
    const url = String(input);
    requests.push(url);
    const hit = files.get(url);
    if (!hit)
      return { ok: false, status: 404, json: async () => null, arrayBuffer: async () => new ArrayBuffer(0) };
    const bytes = hit.bytes ?? new Uint8Array();
    return {
      ok: true,
      status: 200,
      json: async () => hit.json,
      arrayBuffer: async () => bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength),
    };
  }) as unknown as typeof fetch;
  return { fetch: impl, requests };
}
