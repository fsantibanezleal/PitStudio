// @vitest-environment node
//
// T-018-062 · the adapters that fill the `onRunInBrowser(image)` slot of the image overlay viewer (track M1): "Run in your browser" loads the ONNX model on
// demand with progress and an Abort (FR-018-37), recomputes the frame through the engine host (FR-018-58 for the B2 detector, FR-018-57 for the D1 U-Net)
// and shows the live result next to the recorded one with their agreement. Boxes are COCO results in the pixels of the shipped frame, clipped to it.
//
// Oracles: the COCO results rules of pitstudio_pipeline.perception.b2_browser.results_from_graph (the same hand-built vectors as tests/pipeline/test_models_browser_bundle.py),
// the IoU of two boxes written out by hand (100 x 100 against the same box moved by 50 px: 1/3), and counting.
import { describe, expect, it } from "vitest";
import type { MlBackend, RawOutput } from "~/engines/ml/backend";
import { DownloadAborted, type ModelRef } from "~/engines/ml/ort";
import { UNET_TILE } from "~/engines/ml/unet";
import {
  type Agreement,
  boxIou,
  createDetectorAdapter,
  createUnetAdapter,
  ModelRunError,
  matchDetections,
  toCocoResults,
} from "~/features/models/adapters";

const note = <T>(list: unknown[], request: unknown, answer: T): T => {
  list.push(request);
  return answer;
};

const MODEL: ModelRef = { artefact: "d-fine-n-fp16", sha256: "a".repeat(64), bytes: 1000 };

describe("COCO results of a graph output (FR-018-58)", () => {
  it("keeps the rows above the threshold, class = label + 1, boxes clipped to the 640 frame, zero-area boxes dropped, no suppression", () => {
    const labels = BigInt64Array.from([0n, 3n, 1n, 4n, 0n]);
    const boxes = Float32Array.from([
      10, 20, 110, 220, 630, 630, 700, 700, 5, 5, 5, 50, 1, 1, 3, 3, 12, 22, 112, 222,
    ]);
    const scores = Float32Array.from([0.9, 0.6, 0.8, 0.3, 0.85]);
    const got = toCocoResults(5, { labels, boxes, scores }, 0.4);
    expect(got.map((r) => [r.category_id, r.image_id])).toEqual([
      [1, 5],
      [4, 5],
      [1, 5],
    ]);
    expect(got[0]?.bbox).toEqual([10, 20, 100, 200]);
    expect(got[1]?.bbox).toEqual([630, 630, 10, 10]);
    expect(got[2]?.score).toBeCloseTo(0.85, 6); // two near-identical boxes of one class are both kept: no NMS
  });

  it("refuses a threshold outside [0, 1] and arrays of different lengths", () => {
    const out = { labels: new BigInt64Array(1), boxes: new Float32Array(4), scores: new Float32Array(1) };
    expect(() => toCocoResults(1, out, 1.2)).toThrow(RangeError);
    expect(() => toCocoResults(1, { ...out, scores: new Float32Array(2) }, 0.5)).toThrow(RangeError);
  });
});

describe("agreement of the live and the recorded detections", () => {
  const box = (x: number, y: number, w: number, h: number, c = 1, s = 0.9) => ({
    image_id: 1,
    category_id: c,
    bbox: [x, y, w, h] as [number, number, number, number],
    score: s,
  });

  it("the IoU of two 100 x 100 boxes shifted by 50 px is 1/3", () => {
    expect(boxIou([0, 0, 100, 100], [50, 0, 100, 100])).toBeCloseTo(1 / 3, 12);
    expect(boxIou([0, 0, 10, 10], [20, 20, 10, 10])).toBe(0);
    expect(boxIou([0, 0, 10, 10], [0, 0, 10, 10])).toBe(1);
  });

  it("matches one live box to one recorded box of the same class at IoU >= 0.5, highest score first", () => {
    const recorded = [
      box(0, 0, 100, 100, 1, 0.9),
      box(300, 300, 50, 50, 2, 0.8),
      box(500, 100, 40, 40, 4, 0.7),
    ];
    const live = [
      box(2, 2, 100, 100, 1, 0.95),
      box(302, 300, 50, 50, 3, 0.8) /* wrong class */,
      box(10, 10, 20, 20, 5, 0.6),
    ];
    const a = matchDetections(recorded, live, 0.5);
    expect(a.matched).toBe(1);
    expect(a.recorded).toBe(3);
    expect(a.live).toBe(3);
    expect(a.meanIou).toBeGreaterThan(0.9);
    expect(a.agreement).toBeCloseTo(2 / (3 + 3), 12); // 2 * matched / (recorded + live)
  });

  it("two identical lists agree fully and two empty lists agree trivially", () => {
    const l = [box(0, 0, 10, 10), box(50, 50, 20, 20, 3)];
    expect(matchDetections(l, l, 0.5).agreement).toBe(1);
    const none: Agreement = matchDetections([], [], 0.5);
    expect(none.agreement).toBe(1);
    expect(none.matched).toBe(0);
  });
});

function fakeBackend(
  raw: RawOutput | undefined,
  opts: {
    onPrepare?: (
      ref: ModelRef,
      o?: { signal?: AbortSignal; onProgress?: (r: number, t: number) => void },
    ) => Promise<void>;
  } = {},
) {
  const calls: string[] = [];
  const staged: Array<Record<string, Uint8Array | undefined>> = [];
  const backend = {
    runtime: "fake",
    run: async () => ({}),
    terminate() {},
    stage(b) {
      calls.push("stage");
      staged.push(b as Record<string, Uint8Array | undefined>);
    },
    async prepare(ref, o) {
      calls.push("prepare");
      await opts.onPrepare?.(ref, o);
    },
    take: () => raw,
  } satisfies MlBackend;
  return { backend, calls, staged };
}

const okDetectorResponse = {
  kind: "output",
  engine: "detector",
  engine_version: "1.0.0",
  function: "detect",
  result: { detections: [] },
};
const frameRgb = new Uint8Array(640 * 640 * 3).fill(10);

describe("the B2 detector adapter (FR-018-58, FR-018-37)", () => {
  const raw = (): RawOutput => ({
    labels: BigInt64Array.from([0n, 4n]),
    boxes: Float32Array.from([10, 20, 110, 220, 5, 600, 45, 640]),
    scores: Float32Array.from([0.9, 0.2]),
  });

  it("loads the model, decodes the frame, requests the host, and returns the live COCO results with the agreement against the recorded ones", async () => {
    const { backend, calls, staged } = fakeBackend(raw());
    const requests: unknown[] = [];
    const stages: string[] = [];
    const progress: Array<[number, number]> = [];
    const adapter = createDetectorAdapter({
      backend,
      host: { request: async (r) => note(requests, r, okDetectorResponse) },
      model: MODEL,
      variant: "d-fine-n-fp16",
      loadFrame: async () => ({ rgb: frameRgb, width: 640, height: 640 }),
      threshold: 0.4,
      recorded: () => [{ image_id: 7, category_id: 1, bbox: [10, 20, 100, 200], score: 0.88 }],
    });
    const out = await adapter(
      { id: 7, file_name: "frames/f-07.webp", url: "https://x/f-07.webp", width: 640, height: 640 },
      {
        onStage: (s) => stages.push(s),
        onProgress: (r, t) => progress.push([r, t]),
      },
    );
    expect(calls).toEqual(["prepare", "stage"]);
    expect(staged[0]?.frame).toBe(frameRgb);
    expect(stages).toEqual(["download", "decode", "infer", "done"]);
    expect(requests[0]).toMatchObject({
      kind: "input",
      engine: "detector",
      function: "detect",
      args: {
        variant: "d-fine-n-fp16",
        score_threshold: 0.4,
        model: MODEL,
        frame: { dtype: "uint8", byte_length: 640 * 640 * 3 },
      },
    });
    expect(out.results).toEqual([{ image_id: 7, category_id: 1, bbox: [10, 20, 100, 200], score: 0.9 }]);
    expect(out.agreement?.agreement).toBe(1);
    expect(out.model).toEqual({ artefact: MODEL.artefact, sha256: MODEL.sha256 });
    expect(out.elapsedMs).toBeGreaterThanOrEqual(0);
    expect(progress).toEqual([]); // the fake backend downloads nothing
  });

  it("forwards the download progress and an Abort leaves the adapter idle: DownloadAborted, no frame decoded, no request", async () => {
    const controller = new AbortController();
    const stages: string[] = [];
    let decoded = 0;
    const requests: unknown[] = [];
    const { backend } = fakeBackend(raw(), {
      onPrepare: async (_ref, o) => {
        o?.onProgress?.(100, 1000);
        await new Promise((_, reject) =>
          o?.signal?.addEventListener("abort", () => reject(new DownloadAborted())),
        );
      },
    });
    const adapter = createDetectorAdapter({
      backend,
      host: { request: async (r) => note(requests, r, okDetectorResponse) },
      model: MODEL,
      variant: "d-fine-n-fp16",
      loadFrame: async () => {
        decoded++;
        return { rgb: frameRgb, width: 640, height: 640 };
      },
      threshold: 0.4,
    });
    const progress: Array<[number, number]> = [];
    const pending = adapter(
      { id: 1, file_name: "f.webp", url: "u", width: 640, height: 640 },
      {
        signal: controller.signal,
        onStage: (s) => stages.push(s),
        onProgress: (r, t) => progress.push([r, t]),
      },
    );
    setTimeout(() => controller.abort(), 10);
    await expect(pending).rejects.toBeInstanceOf(DownloadAborted);
    expect(progress).toEqual([[100, 1000]]);
    expect(stages).toEqual(["download", "idle"]);
    expect(decoded).toBe(0);
    expect(requests).toHaveLength(0);
  });

  it("a frame that is not 640 x 640 is a RangeError before any request", async () => {
    const { backend } = fakeBackend(raw());
    const requests: unknown[] = [];
    const adapter = createDetectorAdapter({
      backend,
      host: { request: async (r) => note(requests, r, okDetectorResponse) },
      model: MODEL,
      variant: "d-fine-n-fp16",
      loadFrame: async () => ({ rgb: new Uint8Array(100 * 100 * 3), width: 100, height: 100 }),
      threshold: 0.4,
    });
    await expect(adapter({ id: 1, file_name: "f.webp", url: "u", width: 100, height: 100 })).rejects.toThrow(
      RangeError,
    );
    expect(requests).toHaveLength(0);
  });

  it("a typed error of the host becomes a ModelRunError with its code, and the adapter reports idle", async () => {
    const { backend } = fakeBackend(raw());
    const stages: string[] = [];
    const adapter = createDetectorAdapter({
      backend,
      host: {
        request: async () => ({
          kind: "error",
          code: "E_RUNTIME",
          message: "boom",
          detail: { name: "ModelHashError" },
        }),
      },
      model: MODEL,
      variant: "d-fine-n-fp16",
      loadFrame: async () => ({ rgb: frameRgb, width: 640, height: 640 }),
      threshold: 0.4,
    });
    const failure = adapter(
      { id: 1, file_name: "f.webp", url: "u", width: 640, height: 640 },
      { onStage: (s) => stages.push(s) },
    );
    await expect(failure).rejects.toBeInstanceOf(ModelRunError);
    await expect(failure).rejects.toMatchObject({ code: "E_RUNTIME" });
    expect(stages.at(-1)).toBe("idle");
  });

  it("without a recorded list the agreement is absent, not zero", async () => {
    const { backend } = fakeBackend(raw());
    const adapter = createDetectorAdapter({
      backend,
      host: { request: async () => okDetectorResponse },
      model: MODEL,
      variant: "d-fine-n-fp16",
      loadFrame: async () => ({ rgb: frameRgb, width: 640, height: 640 }),
      threshold: 0.4,
    });
    const out = await adapter({ id: 1, file_name: "f.webp", url: "u", width: 640, height: 640 });
    expect(out.agreement).toBeUndefined();
  });
});

describe("the D1 U-Net adapter (FR-018-57)", () => {
  const n = UNET_TILE * UNET_TILE;
  const decoded = () => {
    const labels = new Int32Array(n);
    const foreground = new Uint8Array(n);
    for (let y = 100; y < 140; y++)
      for (let x = 100; x < 140; x++) {
        labels[y * UNET_TILE + x] = 1;
        foreground[y * UNET_TILE + x] = 1;
      }
    return { labels, foreground, instanceCount: 1, status: "fit" as const, x50_px: 31.5, x80_px: 38.2 };
  };
  const raw = (): RawOutput => ({
    boxes: new Float32Array(0),
    labels: new BigInt64Array(0),
    scores: new Float32Array(3 * n),
    decoded: { ...decoded(), scores: new Float32Array(3 * n), classMap: new Uint8Array(n) },
  });
  const tile = new Uint8Array(n * 3).fill(90);

  it("returns the live mask, the instance count and x50 and x80 in tile pixels, and the foreground IoU against the recorded mask", async () => {
    const { backend, calls } = fakeBackend(raw());
    const requests: Array<{ engine: string; function: string; args: Record<string, unknown> }> = [];
    const recordedMask = new Uint8Array(n);
    for (let y = 100; y < 140; y++) for (let x = 110; x < 150; x++) recordedMask[y * UNET_TILE + x] = 1; // shifted by 10 px
    const adapter = createUnetAdapter({
      backend,
      host: {
        request: async (r) =>
          note(requests, r, {
            kind: "output",
            engine: "unet",
            engine_version: "1.0.0",
            function: "segment",
            result: {},
          }),
      },
      model: { artefact: "unet-int8", sha256: "b".repeat(64), bytes: 5000 },
      loadTile: async () => ({ rgb: tile, width: UNET_TILE, height: UNET_TILE }),
      recordedForeground: () => recordedMask,
    });
    const out = await adapter({ id: 3, file_name: "photos/p-03.webp", url: "u", width: 512, height: 512 });
    expect(calls).toEqual(["prepare", "stage"]);
    expect(requests[0]).toMatchObject({
      engine: "unet",
      function: "segment",
      args: { min_area_px: 4, tile: { byte_length: n * 3 } },
    });
    expect(out.instanceCount).toBe(1);
    expect(out.x50_px).toBe(31.5);
    expect(out.x80_px).toBe(38.2);
    expect(out.labels).toHaveLength(n);
    // intersection 30 x 40 = 1200, union 2 x 1600 - 1200 = 2000
    expect(out.foregroundIou).toBeCloseTo(1200 / 2000, 12);
  });

  it("a tile that is not 512 x 512 is a RangeError before any request, and an Abort leaves the adapter idle", async () => {
    const { backend } = fakeBackend(raw());
    const requests: unknown[] = [];
    const adapter = createUnetAdapter({
      backend,
      host: { request: async (r) => note(requests, r, {}) as never },
      model: { artefact: "unet-int8", sha256: "b".repeat(64), bytes: 5000 },
      loadTile: async () => ({ rgb: new Uint8Array(30), width: 10, height: 1 }),
    });
    await expect(adapter({ id: 1, file_name: "p.webp", url: "u", width: 10, height: 1 })).rejects.toThrow(
      RangeError,
    );
    expect(requests).toHaveLength(0);
    const controller = new AbortController();
    controller.abort();
    const stages: string[] = [];
    const a2 = createUnetAdapter({
      backend: fakeBackend(raw(), {
        onPrepare: async () => {
          throw new DownloadAborted();
        },
      }).backend,
      host: { request: async () => ({}) as never },
      model: { artefact: "unet-int8", sha256: "b".repeat(64), bytes: 5000 },
      loadTile: async () => ({ rgb: tile, width: UNET_TILE, height: UNET_TILE }),
    });
    await expect(
      a2(
        { id: 1, file_name: "p.webp", url: "u", width: 512, height: 512 },
        { signal: controller.signal, onStage: (s) => stages.push(s) },
      ),
    ).rejects.toBeInstanceOf(DownloadAborted);
    expect(stages.at(-1)).toBe("idle");
  });
});
