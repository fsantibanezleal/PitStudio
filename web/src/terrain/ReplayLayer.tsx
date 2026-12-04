// The replay layers of the 3D view (FR-018-96, FR-018-99): each published replay is drawn at the clock time by the layer of its kind. It lives in the
// 3D chunk. A replay's shards are requested only once `active` is true (the visitor played, stepped or scrubbed), their SHA-256 is verified against the
// replay manifest, and each is read whole or not at all (FR-018-45). Nothing is synthesised here: every position or value is a recorded frame or the
// interpolation of two recorded frames (sampleFrame).
import { useFrame, useThree } from "@react-three/fiber";
import { useEffect, useMemo, useRef } from "react";
import {
  BoxGeometry,
  BufferAttribute,
  BufferGeometry,
  Color,
  DataTexture,
  IcosahedronGeometry,
  type InstancedMesh,
  LinearFilter,
  Mesh,
  MeshStandardMaterial,
  Object3D,
  Points,
  PointsMaterial,
  RGBAFormat,
  UnsignedByteType,
} from "three";
import { float, positionWorld, select, texture as tslTexture, vec2, vec4 } from "three/tsl";
import { MeshBasicNodeMaterial } from "three/webgpu";
import type { SimClock } from "~/sim/clock";
import type { ReplayData } from "~/sim/loadReplay";
import { type ReplayManifest, sampleFrame } from "~/sim/replay";
import { type ReplayStatus, useReplayData } from "~/sim/useReplayData";
import {
  colorAt,
  fieldRGBA,
  fieldStyle,
  type Legend,
  legendOf,
  particleRadius,
  periodMask,
  visibleFrame,
} from "./layerMath";

export type { ReplayStatus } from "~/sim/useReplayData";

/** One replay on the canvas: its manifest, the page clock, whether the visitor asked for it, and what it reports back. */
export interface ReplayLayerProps {
  id: string;
  manifestUrl: string;
  manifest: ReplayManifest;
  clock: SimClock;
  active: boolean;
  hidden: boolean;
  onStatus: (id: string, status: ReplayStatus, detail?: string) => void;
  onLegend?: (id: string, legend: Legend | null) => void;
}

/** Reports the status of the loader up, once per change. */
function useStatus(props: ReplayLayerProps, status: ReplayStatus, detail?: string) {
  const { id, onStatus } = props;
  useEffect(() => onStatus(id, status, detail), [id, onStatus, status, detail]);
}

/** Facts the browser tests read from the canvas element: `data-<layer>-<name>`. */
function marker(el: HTMLElement, layer: string, entries: Record<string, string>) {
  for (const [k, v] of Object.entries(entries)) el.dataset[`${layer}${k}`] = v;
}

// --- pose: instanced boxes ---------------------------------------------------------------------------------------------

const BOX = { length: 30, width: 14, height: 10 };
const LOADED = new Color("#d4a017");
const EMPTY = new Color("#3b6ea5");

function PoseLayer({ data, clock }: ReplayLayerProps & { data: ReplayData }) {
  const gl = useThree((s) => s.gl);
  const mesh = useRef<InstancedMesh>(null);
  const yaw = useRef<Float64Array>(new Float64Array(data.items));
  const dummy = useMemo(() => new Object3D(), []);
  const geometry = useMemo(() => new BoxGeometry(BOX.length, BOX.width, BOX.height), []);
  const material = useMemo(() => new MeshStandardMaterial({ roughness: 0.6, metalness: 0.1 }), []);
  const channels = data.channels.length;
  const shape = useMemo(
    () => ({ frames: data.frames, items: data.items, channels, fps: data.fps }),
    [data, channels],
  );

  useFrame(() => {
    const m = mesh.current;
    if (!m) return;
    const t = clock.getState().t;
    const now = sampleFrame(data.values, shape, t);
    const next = sampleFrame(data.values, shape, t + 1 / data.fps);
    for (let i = 0; i < data.items; i++) {
      const o = i * channels;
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
    // read by the browser tests: the clock time drawn and the first vehicle's position
    const el = gl.domElement;
    el.dataset.replayT = t.toFixed(3);
    el.dataset.replayX0 = (now[0] as number).toFixed(3);
    el.dataset.replayY0 = (now[1] as number).toFixed(3);
  });
  return <instancedMesh ref={mesh} args={[geometry, material, data.items]} frustumCulled={false} />;
}

// --- particle: instanced spheres ---------------------------------------------------------------------------------------

function ParticleLayer({ data, clock, manifest }: ReplayLayerProps & { data: ReplayData }) {
  const gl = useThree((s) => s.gl);
  const mesh = useRef<InstancedMesh>(null);
  const dummy = useMemo(() => new Object3D(), []);
  const geometry = useMemo(() => new IcosahedronGeometry(1, 1), []);
  const material = useMemo(() => new MeshStandardMaterial({ color: "#8d6e4a", roughness: 0.9 }), []);
  const channels = data.channels.length;
  const shape = useMemo(
    () => ({ frames: data.frames, items: data.items, channels, fps: data.fps }),
    [data, channels],
  );

  useFrame(() => {
    const m = mesh.current;
    if (!m) return;
    const t = clock.getState().t;
    const frame = sampleFrame(data.values, shape, t);
    const radius = particleRadius(data.channels, frame, data.items, manifest.bbox);
    for (let i = 0; i < data.items; i++) {
      const o = i * channels;
      dummy.position.set(frame[o] as number, frame[o + 1] as number, frame[o + 2] as number);
      dummy.scale.setScalar(radius[i] as number);
      dummy.updateMatrix();
      m.setMatrixAt(i, dummy.matrix);
    }
    m.instanceMatrix.needsUpdate = true;
    marker(gl.domElement, "particle", {
      T: t.toFixed(3),
      Count: String(data.items),
      X0: (frame[0] as number).toFixed(3),
    });
  });
  return <instancedMesh ref={mesh} args={[geometry, material, data.items]} frustumCulled={false} />;
}

// --- point: a points layer, cumulative against the clock when the shard has a period channel ------------------------------

function PointLayer({ data, clock, manifest }: ReplayLayerProps & { data: ReplayData }) {
  const gl = useThree((s) => s.gl);
  const channels = data.channels;
  const periodAt = channels.findIndex((c) => c.name === "period");
  const colourAt = channels.findIndex((c) => ["value", "grade", "intensity"].includes(c.name));
  const built = useMemo(() => {
    const n = data.items;
    const stride = channels.length;
    const order = Array.from({ length: n }, (_, i) => i);
    if (periodAt >= 0) {
      order.sort(
        (a, b) =>
          (data.values[a * stride + periodAt] as number) - (data.values[b * stride + periodAt] as number),
      );
    }
    const pos = new Float32Array(n * 3);
    const col = new Float32Array(n * 3);
    const period = new Float64Array(n);
    const lo = colourAt >= 0 ? (channels[colourAt]?.min ?? 0) : (manifest.bbox.min[2] ?? 0);
    const hi = colourAt >= 0 ? (channels[colourAt]?.max ?? 1) : (manifest.bbox.max[2] ?? 1);
    let maxPeriod = 0;
    order.forEach((src, k) => {
      const o = src * stride;
      pos[k * 3] = data.values[o] as number;
      pos[k * 3 + 1] = data.values[o + 1] as number;
      pos[k * 3 + 2] = data.values[o + 2] as number;
      const v = colourAt >= 0 ? (data.values[o + colourAt] as number) : (data.values[o + 2] as number);
      const [r, g, b] = colorAt("sequential", (v - lo) / (hi - lo || 1));
      col[k * 3] = r / 255;
      col[k * 3 + 1] = g / 255;
      col[k * 3 + 2] = b / 255;
      if (periodAt >= 0) {
        period[k] = data.values[o + periodAt] as number;
        maxPeriod = Math.max(maxPeriod, period[k] as number);
      }
    });
    const geometry = new BufferGeometry();
    geometry.setAttribute("position", new BufferAttribute(pos, 3));
    geometry.setAttribute("color", new BufferAttribute(col, 3));
    geometry.computeBoundingSphere();
    return { geometry, period, maxPeriod };
  }, [data, channels, periodAt, colourAt, manifest]);
  const points = useMemo(() => {
    const p = new Points(
      built.geometry,
      new PointsMaterial({ size: 3, sizeAttenuation: false, vertexColors: true }),
    );
    p.frustumCulled = false;
    return p;
  }, [built]);

  useFrame(() => {
    const t = clock.getState().t;
    let shown = data.items;
    if (periodAt >= 0) {
      // the points are sorted by period, so the visible ones are a prefix
      shown = periodMask(built.period, t, clock.duration, built.maxPeriod).reduce((n, v) => n + v, 0);
    }
    built.geometry.setDrawRange(0, shown);
    marker(gl.domElement, "point", { T: t.toFixed(3), Shown: String(shown), Count: String(data.items) });
  });
  return <primitive object={points} />;
}

// --- field: a colour layer draped over the terrain meshes -------------------------------------------------------------------

/**
 * The field as a colour layer on the terrain: every loaded terrain mesh gets a child copy that shares its geometry and is coloured by the
 * field texture at the mesh's world position (the bounding box of the replay maps onto the texture; outside it the copy is transparent).
 * Row 0 of a tile is the southern edge of the box.
 */
function FieldLayer({ data, clock, manifest, onLegend, id }: ReplayLayerProps & { data: ReplayData }) {
  const gl = useThree((s) => s.gl);
  const scene = useThree((s) => s.scene);
  const grid = data.grid as { width: number; height: number };
  const style = useMemo(() => fieldStyle(data.channels[0] as ReplayData["channels"][number]), [data]);
  const texture = useMemo(() => {
    const t = new DataTexture(
      new Uint8Array(grid.width * grid.height * 4),
      grid.width,
      grid.height,
      RGBAFormat,
      UnsignedByteType,
    );
    t.magFilter = LinearFilter;
    t.minFilter = LinearFilter;
    t.needsUpdate = true;
    return t;
  }, [grid]);
  const material = useMemo(() => {
    const { min, max } = manifest.bbox;
    // the tileset group turns the site frame (x east, y north, z up) to Y-up: world x is x, world z is -y
    const u = positionWorld.x.sub(min[0] as number).div((max[0] as number) - (min[0] as number));
    const v = positionWorld.z
      .negate()
      .sub(min[1] as number)
      .div((max[1] as number) - (min[1] as number));
    const inside = u
      .greaterThanEqual(0)
      .and(u.lessThanEqual(1))
      .and(v.greaterThanEqual(0))
      .and(v.lessThanEqual(1));
    const c = tslTexture(texture, vec2(u, v));
    const m = new MeshBasicNodeMaterial({
      transparent: true,
      depthWrite: false,
      polygonOffset: true,
      polygonOffsetFactor: -2,
      polygonOffsetUnits: -2,
    });
    m.colorNode = vec4(c.rgb, c.a.mul(select(inside, float(1), float(0))));
    return m;
  }, [manifest, texture]);
  const last = useRef(-1);
  const scanned = useRef(0);
  const overlays = useRef<Mesh[]>([]);

  useEffect(() => {
    onLegend?.(id, legendOf(style));
    return () => onLegend?.(id, null);
  }, [id, onLegend, style]);

  useEffect(
    () => () => {
      for (const o of overlays.current) o.parent?.remove(o);
      overlays.current = [];
      material.dispose();
      texture.dispose();
    },
    [material, texture],
  );

  useFrame((state) => {
    const t = clock.getState().t;
    const f = visibleFrame(t, data.fps, data.frames);
    if (f !== last.current) {
      last.current = f;
      const per = data.items * data.channels.length;
      const one = new Float64Array(data.items);
      for (let i = 0; i < data.items; i++) one[i] = data.values[f * per + i * data.channels.length] as number;
      (texture.image.data as unknown as Uint8Array).set(fieldRGBA(one, style));
      texture.needsUpdate = true;
    }
    // tiles arrive while the visitor looks: cover the new ones a few times a second
    if (state.clock.elapsedTime - scanned.current > 0.4) {
      scanned.current = state.clock.elapsedTime;
      scene.traverse((o) => {
        const mesh = o as Mesh;
        if (!mesh.isMesh || mesh.userData.fieldOverlay || mesh.userData.fieldCovered === id || !mesh.geometry)
          return;
        // the instanced meshes of the other layers are not terrain
        if ((mesh as unknown as InstancedMesh).isInstancedMesh) return;
        mesh.userData.fieldCovered = id;
        const cover = new Mesh(mesh.geometry, material);
        cover.userData.fieldOverlay = true;
        cover.renderOrder = 2;
        mesh.add(cover);
        overlays.current.push(cover);
      });
    }
    marker(gl.domElement, "field", {
      T: t.toFixed(3),
      Frame: String(f),
      Cells: String(data.items),
      Covered: String(overlays.current.length),
    });
  });
  return null;
}

// --- the dispatcher ----------------------------------------------------------------------------------------------------

/** One replay of any kind: loads its shards once the visitor asked, reports its status, draws the layer of its kind. */
export default function ReplayLayer(props: ReplayLayerProps) {
  const state = useReplayData({ url: props.manifestUrl, manifest: props.manifest }, props.active);
  useStatus(props, state.status, state.detail);
  const { data } = state;
  if (!data) return null;
  // the tileset group is turned from the site frame (x east, y north, z up) to three.js Y-up; every layer sits in the same frame
  return (
    <group rotation={[-Math.PI / 2, 0, 0]} visible={!props.hidden}>
      {data.kind === "pose" && <PoseLayer {...props} data={data} />}
      {data.kind === "particle" && <ParticleLayer {...props} data={data} />}
      {data.kind === "point" && <PointLayer {...props} data={data} />}
      {data.kind === "field" && data.grid && <FieldLayer {...props} data={data} />}
    </group>
  );
}
