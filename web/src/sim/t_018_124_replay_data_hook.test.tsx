// T-018-124 [red] · FR-018-99 (hook half): the shards of a replay are requested only when the visitor plays, steps or scrubs, and a replay that fails
// its checks holds no data and says why in one line. Oracle: the request log of the `fetch` double (tests/support/replayFixtures.ts).
import { renderHook, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { readReplayManifest } from "~/sim/replay";
import { useReplayData } from "~/sim/useReplayData";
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
  return { shard, manifest: makeManifest("particle", [shard], { items }) };
}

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
