// The shards of one replay, read whole or not at all (FR-018-96, FR-018-99, FR-018-45): every shard of the manifest is fetched, its size and
// SHA-256 checked against the manifest, its header validated against DC-018-03 and decoded (raw16, Float32 and 16-bit PNG), and the frames are
// laid out in one array of frame, item, channel order. Any failure throws an Error whose message is the one line the viewport shows.
import { readShardAsync, type ShardChannel } from "~/assets/shard";
import { type ReplayManifest, resolveShardPath } from "./replay";

export interface ReplayData {
  kind: ReplayManifest["kind"];
  fps: number;
  frames: number;
  items: number;
  channels: ShardChannel[];
  /** frame, item, channel order, in SI units */
  values: Float64Array;
  /** cells per row and rows of a `field` tile; null for the other kinds */
  grid: { width: number; height: number } | null;
}

async function sha256Hex(bytes: ArrayBuffer): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", bytes);
  return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

const same = (a: readonly ShardChannel[], b: readonly ShardChannel[]) =>
  a.length === b.length && a.every((c, i) => c.name === b[i]?.name && c.unit === b[i]?.unit);

export async function loadReplayData(
  manifestUrl: string,
  manifest: ReplayManifest,
  signal: AbortSignal,
  fetchImpl: typeof fetch = fetch,
): Promise<ReplayData> {
  let values: Float64Array | null = null;
  let channels: ShardChannel[] | null = null;
  let grid: ReplayData["grid"] = null;
  for (const entry of manifest.shards) {
    const headerUrl = resolveShardPath(manifestUrl, entry.header);
    const payloadUrl = resolveShardPath(manifestUrl, entry.payload);
    if (!headerUrl || !payloadUrl) throw new Error("a shard path leaves the folder of its manifest");
    const [headerRes, payloadRes] = await Promise.all([
      fetchImpl(headerUrl, { signal }),
      fetchImpl(payloadUrl, { signal }),
    ]);
    if (!headerRes.ok || !payloadRes.ok) throw new Error("a shard file could not be fetched");
    const payload = await payloadRes.arrayBuffer();
    if (payload.byteLength !== entry.bytes)
      throw new Error("a shard has another size than its manifest says");
    if ((await sha256Hex(payload)) !== entry.sha256)
      throw new Error("integrity check failed: a shard digest differs");
    const header = (await headerRes.json()) as { kind?: unknown; grid?: { width: number; height: number } };
    const shard = await readShardAsync(header, payload);
    if (!shard.ok) throw new Error(shard.message);
    if (
      shard.kind !== manifest.kind ||
      shard.items !== manifest.items ||
      shard.frames !== entry.frames.count ||
      (channels !== null && !same(channels, shard.channels))
    ) {
      throw new Error("a shard does not match its manifest entry");
    }
    if (shard.kind === "field") {
      if (!header.grid || header.grid.width < 1 || shard.items % header.grid.width !== 0) {
        throw new Error("a field shard has no grid its cells fit in");
      }
      grid = { width: header.grid.width, height: shard.items / header.grid.width };
    }
    channels ??= shard.channels;
    values ??= new Float64Array(manifest.frames * manifest.items * shard.channels.length);
    values.set(shard.values, entry.frames.start * manifest.items * shard.channels.length);
  }
  if (!values || !channels) throw new Error("the replay lists no shard");
  return {
    kind: manifest.kind,
    fps: manifest.fps,
    frames: manifest.frames,
    items: manifest.items,
    channels,
    values,
    grid,
  };
}
