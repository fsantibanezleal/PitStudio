// The replay layer of the 3D pit (FR-018-96): the poses of a published replay as instanced boxes on the terrain, placed at the clock time.
// It lives in the 3D chunk. The shards are requested only once `active` is true (the visitor played, stepped or scrubbed), their SHA-256
// is verified against the replay manifest, and each is read whole or not at all (FR-018-45). Nothing is synthesised here: every position
// is a recorded frame or the interpolation of two recorded frames (sampleFrame).
import { useFrame, useThree } from "@react-three/fiber";
import { useEffect, useMemo, useRef, useState } from "react";
import { BoxGeometry, Color, type InstancedMesh, MeshStandardMaterial, Object3D } from "three";
import { readShard } from "~/assets/shard";
import type { SimClock } from "~/sim/clock";
import { type ReplayManifest, resolveShardPath, sampleFrame } from "~/sim/replay";

export type ReplayStatus = "idle" | "loading" | "ready" | "failed";

export interface ReplayLayerProps {
  manifestUrl: string;
  manifest: ReplayManifest;
  clock: SimClock;
  active: boolean;
  onStatus: (status: ReplayStatus, detail?: string) => void;
}

interface Loaded {
  values: Float64Array;
  shape: { frames: number; items: number; channels: number; fps: number };
}

async function sha256Hex(bytes: ArrayBuffer): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", bytes);
  return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

/** Reads every shard of the manifest, in order, into one array of frame, item, channel order. */
async function loadShards(
  manifestUrl: string,
  manifest: ReplayManifest,
  signal: AbortSignal,
): Promise<Loaded> {
  const channels = 4;
  const values = new Float64Array(manifest.frames * manifest.items * channels);
  for (const entry of manifest.shards) {
    const headerUrl = resolveShardPath(manifestUrl, entry.header);
    const payloadUrl = resolveShardPath(manifestUrl, entry.payload);
    if (!headerUrl || !payloadUrl) throw new Error("a shard path leaves the folder of its manifest");
    const [headerRes, payloadRes] = await Promise.all([
      fetch(headerUrl, { signal }),
      fetch(payloadUrl, { signal }),
    ]);
    if (!headerRes.ok || !payloadRes.ok) throw new Error("a shard file could not be fetched");
    const payload = await payloadRes.arrayBuffer();
    if (payload.byteLength !== entry.bytes)
      throw new Error("a shard has another size than its manifest says");
    if ((await sha256Hex(payload)) !== entry.sha256)
      throw new Error("integrity check failed: a shard digest differs");
    const shard = readShard(await headerRes.json(), payload);
    if (!shard.ok) throw new Error(shard.message);
    if (
      shard.items !== manifest.items ||
      shard.channels.length !== channels ||
      shard.frames !== entry.frames.count
    ) {
      throw new Error("a shard does not match its manifest entry");
    }
    values.set(shard.values, entry.frames.start * manifest.items * channels);
  }
  return { values, shape: { frames: manifest.frames, items: manifest.items, channels, fps: manifest.fps } };
}

const BOX = { length: 30, width: 14, height: 10 };
const LOADED = new Color("#d4a017");
const EMPTY = new Color("#3b6ea5");

export default function ReplayLayer({ manifestUrl, manifest, clock, active, onStatus }: ReplayLayerProps) {
  const gl = useThree((s) => s.gl);
  const [loaded, setLoaded] = useState<Loaded | null>(null);
  const mesh = useRef<InstancedMesh>(null);
  const yaw = useRef<Float64Array>(new Float64Array(manifest.items));
  const dummy = useMemo(() => new Object3D(), []);
  const geometry = useMemo(() => new BoxGeometry(BOX.length, BOX.width, BOX.height), []);
  const material = useMemo(() => new MeshStandardMaterial({ roughness: 0.6, metalness: 0.1 }), []);

  useEffect(() => {
    if (!active || loaded) return;
    const controller = new AbortController();
    onStatus("loading");
    loadShards(manifestUrl, manifest, controller.signal)
      .then((data) => {
        if (controller.signal.aborted) return;
        setLoaded(data);
        onStatus("ready");
      })
      .catch((e: unknown) => {
        if (!controller.signal.aborted) onStatus("failed", e instanceof Error ? e.message : "failed");
      });
    return () => controller.abort();
  }, [active, loaded, manifestUrl, manifest, onStatus]);

  useFrame(() => {
    const m = mesh.current;
    if (!m || !loaded) return;
    const t = clock.getState().t;
    const now = sampleFrame(loaded.values, loaded.shape, t);
    const next = sampleFrame(loaded.values, loaded.shape, t + 1 / loaded.shape.fps);
    const n = loaded.shape.items;
    for (let i = 0; i < n; i++) {
      const o = i * 4;
      const dx = (next[o] as number) - (now[o] as number);
      const dy = (next[o + 1] as number) - (now[o + 1] as number);
      if (dx * dx + dy * dy > 1e-6) (yaw.current as Float64Array)[i] = Math.atan2(dy, dx);
      dummy.position.set(now[o] as number, now[o + 1] as number, (now[o + 2] as number) + BOX.height / 2);
      dummy.rotation.set(0, 0, (yaw.current as Float64Array)[i] as number);
      dummy.updateMatrix();
      m.setMatrixAt(i, dummy.matrix);
      m.setColorAt(i, (now[o + 3] as number) >= 0.5 ? LOADED : EMPTY);
    }
    m.instanceMatrix.needsUpdate = true;
    if (m.instanceColor) m.instanceColor.needsUpdate = true;
    const el = gl.domElement;
    el.dataset.replayT = t.toFixed(3);
    el.dataset.replayX0 = (now[0] as number).toFixed(3);
    el.dataset.replayY0 = (now[1] as number).toFixed(3);
  });

  // the tileset group is turned from the site frame (x east, y north, z up) to three.js Y-up; the replay sits in the same frame
  return (
    <group rotation={[-Math.PI / 2, 0, 0]} visible={loaded !== null}>
      <instancedMesh ref={mesh} args={[geometry, material, manifest.items]} frustumCulled={false} />
    </group>
  );
}
