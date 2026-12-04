// T-018-124 [red] · FR-018-99: the 3D view draws the four shard kinds of DC-018-03. A `particle` shard as instanced spheres (size from a radius
// channel), a `field` as a colour layer on the terrain with a legend (value, unit, colour scale, transparent below a threshold and where the
// value is not a number), a `point` shard as a points layer coloured by elevation or a channel (a shard with a `period` channel shown
// cumulatively against the clock); every shard is requested only when the visitor plays, steps or scrubs, verified by SHA-256 and read whole or not at all.
// Oracles: the quantisation formula of P-018-68 (half a quantum of error), the colour rules and the 0.05 m flood threshold of the brief written by hand,
// fixture shards that validate against contracts/replay-shard.schema.json (tests/support/replayFixtures.ts).
import { renderHook, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { loadReplayData } from "~/sim/loadReplay";
import { readReplayManifest } from "~/sim/replay";
import { useReplayData } from "~/sim/useReplayData";
import {
  colorAt,
  fieldRGBA,
  fieldStyle,
  legendOf,
  particleRadius,
  periodMask,
  visibleFrame,
} from "~/terrain/layerMath";
import { makeManifest, makeShard, serveReplay } from "../../tests/support/replayFixtures";

const BASE = "assets/runs/R/";
const ch = (name: string, unit: string, min: number, max: number) => ({ name, unit, min, max });
const xyz = [ch("x", "m", -100, 100), ch("y", "m", -100, 100), ch("z", "m", 0, 50)];

function particleReplay() {
  const frames = 3;
  const items = 4;
  const values: number[] = [];
  for (let f = 0; f < frames; f++)
    for (let i = 0; i < items; i++) values.push(i * 10 - 15, f * 5, 10 + i, 0.5);
  const shard = makeShard({
    kind: "particle",
    channels: [...xyz, ch("radius", "m", 0, 2)],
    values,
    frames,
    items,
  });
  return { shard, manifest: makeManifest("particle", [shard], { items }), values };
}

describe("FR-018-99 · loading a replay of any kind", () => {
  it("FR-018-99 · a particle replay decodes within half a quantum of the written values, in frame, item, channel order", async () => {
    const { shard, manifest, values } = particleReplay();
    const served = serveReplay(BASE, manifest, [shard]);
    const parsed = readReplayManifest(manifest);
    expect(parsed).not.toBeNull();
    const data = await loadReplayData(
      `${BASE}replay-manifest.json`,
      parsed as never,
      new AbortController().signal,
      served.fetch,
    );
    expect(data.kind).toBe("particle");
    expect(data.frames).toBe(3);
    expect(data.items).toBe(4);
    expect(data.channels.map((c) => c.name)).toEqual(["x", "y", "z", "radius"]);
    const quantum = [200 / 65535, 200 / 65535, 50 / 65535, 2 / 65535];
    values.forEach((v, i) => {
      expect(Math.abs((data.values[i] as number) - v)).toBeLessThanOrEqual(
        (quantum[i % 4] as number) / 2 + 1e-12,
      );
    });
  });

  it("FR-018-99 · a field replay is read from a Float32 tile and from a 16-bit PNG, with its grid", async () => {
    const grid = { width: 3, height: 2 };
    const depth = [0, 0.02, 0.5, 1, 2, Number.NaN];
    const clean = depth.map((v) => (Number.isNaN(v) ? 0 : v));
    const f32 = makeShard({
      kind: "field",
      channels: [ch("depth", "m", 0, 2)],
      values: clean,
      frames: 1,
      items: 6,
      encoding: "float32",
      grid,
    });
    const png = makeShard({
      kind: "field",
      channels: [ch("depth", "m", 0, 2)],
      values: clean,
      frames: 1,
      items: 6,
      encoding: "png16",
      grid,
      name: "field-png",
    });
    for (const shard of [f32, png]) {
      const manifest = makeManifest("field", [shard], { items: 6 });
      const served = serveReplay(BASE, manifest, [shard]);
      const parsed = readReplayManifest(manifest);
      expect(parsed, shard.header.encoding as string).not.toBeNull();
      const data = await loadReplayData(
        `${BASE}replay-manifest.json`,
        parsed as never,
        new AbortController().signal,
        served.fetch,
      );
      expect(data.kind).toBe("field");
      expect(data.grid).toEqual(grid);
      expect(Array.from(data.values).map((v) => Math.round(v * 100) / 100)).toEqual([0, 0.02, 0.5, 1, 2, 0]);
    }
  });

  it("FR-018-99 · a payload whose digest differs draws nothing: the whole replay is refused", async () => {
    const { shard, manifest } = particleReplay();
    const wrong = { ...shard, payload: new Uint8Array(shard.payload).map((b, i) => (i === 3 ? b ^ 1 : b)) };
    const served = serveReplay(BASE, manifest, [wrong]);
    const parsed = readReplayManifest(manifest);
    await expect(
      loadReplayData(
        `${BASE}replay-manifest.json`,
        parsed as never,
        new AbortController().signal,
        served.fetch,
      ),
    ).rejects.toThrow(/digest/);
  });

  it("FR-018-99 · a manifest that lists a shard over 10 MB, or a path that leaves its folder, is no replay", () => {
    const { shard, manifest } = particleReplay();
    const big = JSON.parse(JSON.stringify(manifest));
    big.shards[0].bytes = 10_000_001;
    expect(readReplayManifest(big)).toBeNull();
    const out = JSON.parse(JSON.stringify(manifest));
    out.shards[0].header = "../secret/header.json";
    expect(readReplayManifest(out)).toBeNull();
    expect(readReplayManifest(manifest)).not.toBeNull();
    void shard;
  });

  it("FR-018-99 · a shard whose item count differs from the manifest is refused", async () => {
    const { shard, manifest } = particleReplay();
    const odd = JSON.parse(JSON.stringify(manifest));
    odd.items = 5;
    const served = serveReplay(BASE, odd, [shard]);
    const parsed = readReplayManifest(odd);
    await expect(
      loadReplayData(
        `${BASE}replay-manifest.json`,
        parsed as never,
        new AbortController().signal,
        served.fetch,
      ),
    ).rejects.toThrow(/manifest/);
  });
});

describe("FR-018-99 · shards are requested only when the visitor plays, steps or scrubs", () => {
  it("FR-018-99 · no request before `active`, one set of requests after it, and a refused replay is a status, not an exception", async () => {
    const { shard, manifest } = particleReplay();
    const served = serveReplay(BASE, manifest, [shard]);
    const parsed = readReplayManifest(manifest);
    const ref = { url: `${BASE}replay-manifest.json`, manifest: parsed as never };
    const { result, rerender } = renderHook(({ active }) => useReplayData(ref, active, served.fetch), {
      initialProps: { active: false },
    });
    await new Promise((r) => setTimeout(r, 30));
    expect(served.requests).toEqual([]);
    expect(result.current.status).toBe("idle");
    rerender({ active: true });
    await waitFor(() => expect(result.current.status).toBe("ready"));
    expect(served.requests.filter((u) => u.endsWith(".bin"))).toHaveLength(1);
    expect(result.current.data?.items).toBe(4);
  });

  it("FR-018-99 · a failing replay says why in one line and holds no data", async () => {
    const { shard, manifest } = particleReplay();
    const wrong = { ...shard, payload: new Uint8Array(shard.payload).map((b, i) => (i === 0 ? b ^ 1 : b)) };
    const served = serveReplay(BASE, manifest, [wrong]);
    const ref = { url: `${BASE}replay-manifest.json`, manifest: readReplayManifest(manifest) as never };
    const { result } = renderHook(() => useReplayData(ref, true, served.fetch));
    await waitFor(() => expect(result.current.status).toBe("failed"));
    expect(result.current.data).toBeNull();
    expect(result.current.detail).toMatch(/digest/);
  });
});

describe("FR-018-99 · the field layer: colours, threshold, legend", () => {
  const depth = fieldStyle(ch("depth", "m", 0, 2));
  it("FR-018-99 · flood depth is transparent below 0.05 m and where the value is not a number, opaque above", () => {
    expect(depth.threshold).toBe(0.05);
    const px = fieldRGBA([0, 0.049, 0.05, 1, 2, Number.NaN], depth);
    const alpha = [0, 1, 2, 3, 4, 5].map((i) => px[i * 4 + 3]);
    expect(alpha[0]).toBe(0);
    expect(alpha[1]).toBe(0);
    expect(alpha[2]).toBeGreaterThan(0);
    expect(alpha[3]).toBeGreaterThan(0);
    expect(alpha[4]).toBeGreaterThan(0);
    expect(alpha[5]).toBe(0);
  });
  it("FR-018-99 · a larger value has another colour than a smaller one (the scale is not flat)", () => {
    const lo = colorAt("sequential", 0.1);
    const hi = colorAt("sequential", 0.9);
    expect(lo).not.toEqual(hi);
  });
  it("FR-018-99 · a change field (dz) is diverging: zero is neutral, loss and gain differ, the band around zero is transparent", () => {
    const dz = fieldStyle(ch("dz", "m", -10, 10), { threshold: 0.3 });
    expect(dz.scale).toBe("diverging");
    const px = fieldRGBA([-5, -0.1, 0, 0.2, 5], dz);
    expect(px[3]).toBeGreaterThan(0);
    expect(px[7]).toBe(0);
    expect(px[11]).toBe(0);
    expect(px[15]).toBe(0);
    expect(px[19]).toBeGreaterThan(0);
    expect([px[0], px[1], px[2]]).not.toEqual([px[16], px[17], px[18]]);
  });
  it("FR-018-99 · the legend names the value, its unit, the range, the threshold and carries a colour gradient", () => {
    const legend = legendOf(depth);
    expect(legend.name).toBe("depth");
    expect(legend.unit).toBe("m");
    expect(legend.min).toBe(0);
    expect(legend.max).toBe(2);
    expect(legend.threshold).toBe(0.05);
    expect(legend.gradient).toMatch(/^linear-gradient\(/);
  });
});

describe("FR-018-99 · the particle and point layers", () => {
  it("FR-018-99 · the particle radius is the radius channel at the frame; without one it is a stated fraction of the particle spacing", () => {
    const withRadius = particleRadius(
      [ch("x", "m", 0, 1), ch("radius", "m", 0, 2)],
      new Float64Array([0.1, 0.5, 0.2, 0.7]),
      2,
    );
    expect(Array.from(withRadius)).toEqual([0.5, 0.7]);
    const bbox = { min: [0, 0, 0], max: [10, 10, 10] };
    const fallback = particleRadius([ch("x", "m", 0, 1)], new Float64Array([0.1, 0.2]), 1000, bbox);
    expect(fallback[0]).toBeCloseTo(0.25 * (1000 / 1000) ** (1 / 3), 6);
  });
  it("FR-018-99 · a point shard with a period channel is cumulative: the points whose period is at most the scaled clock time", () => {
    const period = [1, 2, 3, 4, 5];
    // clock at 40 % of its duration: periods up to 0.4 x 5 = 2
    const m = periodMask(period, 40, 100, 5);
    expect(Array.from(m)).toEqual([1, 1, 0, 0, 0]);
    expect(Array.from(periodMask(period, 0, 100, 5))).toEqual([0, 0, 0, 0, 0]);
    expect(Array.from(periodMask(period, 100, 100, 5))).toEqual([1, 1, 1, 1, 1]);
    expect(Array.from(periodMask(period, 50, 0, 5))).toEqual([1, 1, 1, 1, 1]);
  });
  it("FR-018-99 · the frame shown is the last one at or before the clock, clamped, for a replay of frames", () => {
    expect(visibleFrame(0, 10, 30)).toBe(0);
    expect(visibleFrame(1, 10, 30)).toBe(10);
    expect(visibleFrame(99, 10, 30)).toBe(29);
    expect(visibleFrame(Number.NaN, 10, 30)).toBe(0);
  });
});
