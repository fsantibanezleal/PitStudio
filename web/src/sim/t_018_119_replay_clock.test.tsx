// T-018-119 [red] · FR-018-95 FR-018-96 FR-018-22 FR-016-19: the clock drives real content, and is shown only where something is time-driven.
// Owner, 2026-12-01: on /app, Play and Step moved only the slider. Rules under test: (1) a page shows the clock only when at least one
// time-driven artefact is on it (a replay video or a replay of published shards); (2) the replay manifest of a published run is read and
// validated (the A1 run 20261201T155919Z-a1-fleet-replay: 12 trucks, 3601 frames at 2 fps); (3) a frame at time t is the lerp of the two
// recorded frames around t, clamped at both ends; (4) the clock has a playback speed.
// Oracles: the counts of the published replay manifest (read from the run's own file); lerp and clamp by hand; the artefact records are
// hand-built per data-model 001 section 2.5.
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { fireEvent, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { ArtefactRecord } from "~/cases/types";
import { renderApp } from "~/test-support/render";
import { ClockControls } from "./ClockControls";
import { ClockSlot } from "./ClockSlot";
import { createClock } from "./clock";
import { readReplayManifest, replayManifestsOf, resolveShardPath, sampleFrame } from "./replay";
import { timeDrivenOf } from "./timeDriven";

const RUN = "20261201T155919Z-a1-fleet-replay";
const real = JSON.parse(
  readFileSync(join(process.cwd(), "public", "assets", RUN, "replay-manifest.json"), "utf8"),
) as Record<string, unknown>;

function rec(id: string, path: string, extra: Record<string, unknown> = {}): ArtefactRecord {
  return {
    id,
    run_id: RUN,
    git_sha: "a".repeat(40),
    path,
    bytes: 100,
    sha256: "1".repeat(64),
    kind: "shard",
    producer: { tool: "minehaulsim", stage: { id: "s05_synthesize" } },
    inputs: [],
    cases: ["A1"],
    lane: "static",
    ...extra,
  } as unknown as ArtefactRecord;
}
const manifestRec = rec("a1-replay-manifest", `assets/${RUN}/replay-manifest.json`);
const video = rec("c2-flood-h264", "assets/r/c2.mp4", {
  kind: "video",
  lane: "replay",
  cases: ["C2"],
  encoder: { codec: "h264", width: 1280, height: 720, fps: 30, duration_s: 20 },
});
const table = rec("a1-results", "assets/r/results-summary.json", { kind: "table" });
const chart = rec("a1-chart", "assets/r/c.json", { kind: "chart-series" });

describe("FR-018-95 · which pages have a clock", () => {
  it("FR-018-95 · a page with nothing time-driven has none: tables, charts and stills do not count", () => {
    expect(timeDrivenOf([table, chart], "A1", []).any).toBe(false);
    expect(timeDrivenOf([], "A1", []).any).toBe(false);
  });
  it("FR-018-95 · a replay manifest of the case makes the page time-driven, a manifest of another case does not", () => {
    expect(timeDrivenOf([manifestRec, table], "A1", [])).toMatchObject({ any: true, replays: 1, videos: 0 });
    expect(timeDrivenOf([manifestRec], "B1", []).any).toBe(false);
  });
  it("FR-018-95 · a replay video makes it time-driven", () => {
    expect(timeDrivenOf([video], "C2", [{ id: "c2-flood" } as never]).any).toBe(true);
  });
  it("FR-018-95 · a shard that is not a replay manifest (a payload or a header) is not counted on its own", () => {
    const payload = rec("a1-replay-shard-000", `assets/${RUN}/shards/shard-000.bin`);
    expect(timeDrivenOf([payload], "A1", []).any).toBe(false);
  });
  it("FR-018-95 · ClockSlot draws the transport only when something is time-driven", async () => {
    const clock = createClock({ duration: 10, fps: 10, timeSource: { now: () => 0 } });
    const none = await renderApp(<ClockSlot artefacts={[table]} caseId="A1" clock={clock} videos={[]} />);
    expect(none.container.querySelector("[data-testid='sim-clock']")).toBeNull();
    none.unmount();
    await renderApp(<ClockSlot artefacts={[manifestRec]} caseId="A1" clock={clock} videos={[]} />);
    expect(screen.getByTestId("sim-clock")).toBeTruthy();
  });
});

describe("FR-018-96 · the replay manifest", () => {
  it("FR-018-96 · is found by its id and path, per case", () => {
    expect(replayManifestsOf([manifestRec, table], "A1").map((a) => a.id)).toEqual(["a1-replay-manifest"]);
    expect(replayManifestsOf([manifestRec], "A2")).toEqual([]);
  });
  it("FR-018-96 · reads the published manifest: 12 poses, 3601 frames at 2 fps, a duration of 1800 s, one shard of at most 10 MB", () => {
    const m = readReplayManifest(real);
    expect(m).not.toBeNull();
    expect(m?.kind).toBe("pose");
    expect(m?.items).toBe(12);
    expect(m?.frames).toBe(3601);
    expect(m?.fps).toBe(2);
    expect(m?.durationS).toBe(1800);
    expect(m?.solver).toEqual({ name: "minehaulsim", version: "0.12.1" });
    expect(m?.shards).toHaveLength(1);
    expect((m?.shards[0]?.bytes ?? 1e9) <= 10_000_000).toBe(true);
  });
  it("FR-018-96 · a document that is not a replay manifest, has an oversized shard or a path out of the folder is nothing", () => {
    const shard = (real.shards as Array<Record<string, unknown>>)[0] as Record<string, unknown>;
    for (const bad of [
      null,
      [],
      {},
      { ...real, document: "other" },
      { ...real, fps: 0 },
      { ...real, shards: [] },
      { ...real, shards: [{ ...shard, bytes: 10_000_001 }] },
      { ...real, shards: [{ ...shard, payload: "../../x.bin" }] },
      { ...real, shards: [{ ...shard, payload: "/etc/x" }] },
      { ...real, shards: [{ ...shard, sha256: "zz" }] },
    ]) {
      expect(readReplayManifest(bad)).toBeNull();
    }
  });
  it("FR-018-96 · a shard path is resolved against the folder of the manifest and nothing else", () => {
    expect(resolveShardPath(`/site/assets/${RUN}/replay-manifest.json`, "shards/shard-000.bin")).toBe(
      `/site/assets/${RUN}/shards/shard-000.bin`,
    );
    expect(resolveShardPath("assets/r/replay-manifest.json", "../x")).toBeNull();
    expect(resolveShardPath("assets/r/replay-manifest.json", "https://x/y.bin")).toBeNull();
  });
});

describe("FR-018-22 · sampleFrame", () => {
  // two frames of two items with channels x, y: frame 0 = [[0,0],[10,100]], frame 1 = [[10,20],[30,300]], at 2 fps
  const values = Float64Array.from([0, 0, 10, 100, 10, 20, 30, 300]);
  const shape = { frames: 2, items: 2, channels: 2, fps: 2 };
  it("FR-018-22 · is the recorded frame at a frame time and the lerp between two frames in between", () => {
    expect(Array.from(sampleFrame(values, shape, 0))).toEqual([0, 0, 10, 100]);
    expect(Array.from(sampleFrame(values, shape, 0.5))).toEqual([10, 20, 30, 300]);
    expect(Array.from(sampleFrame(values, shape, 0.25))).toEqual([5, 10, 20, 200]);
  });
  it("FR-018-22 · clamps before the first and after the last frame, and never throws on a bad time", () => {
    expect(Array.from(sampleFrame(values, shape, -3))).toEqual([0, 0, 10, 100]);
    expect(Array.from(sampleFrame(values, shape, 99))).toEqual([10, 20, 30, 300]);
    expect(Array.from(sampleFrame(values, shape, Number.NaN))).toEqual([0, 0, 10, 100]);
  });
});

describe("FR-018-22 · the clock moves the content, not only the slider: speed", () => {
  it("FR-018-22 · the transport offers a playback speed that sets the clock rate", async () => {
    let now = 0;
    const clock = createClock({ duration: 100, fps: 10, timeSource: { now: () => now } });
    await renderApp(<ClockControls clock={clock} />);
    const speed = screen.getByRole("combobox", { name: /speed/i });
    fireEvent.change(speed, { target: { value: "10" } });
    expect(clock.getState().rate).toBe(10);
    clock.play();
    now = 2;
    clock.tick();
    expect(clock.getState().t).toBe(20);
  });
});
