// @vitest-environment node
//
// T-018-061 · FR-018-58 (the detector engine feeds the exported graph with the shipped 640 x 640 frame and its `orig_target_sizes`, no NMS), FR-018-57
// (the `unet` engine), FR-018-38 and FR-018-39 (typed protocol, hostile requests answered with typed errors, no uncaught error), FR-018-37 (progress and
// Abort of the model download) and FR-018-43 (a model is named by its manifest artefact id, never by a path of the request).
//
// The engines are exercised through the engine host (`createEngineHost`) with a fake ORT session, so the contract of contracts/engines/detector and unet
// (request and result validators) is the oracle for the message shapes; the numbers of the fake graph are written out in the test.
import { createHash } from "node:crypto";
import { describe, expect, it } from "vitest";
import { createEngineHost } from "~/engines/host/host";
import { createMlBackend, ML_ENGINE_VERSION } from "~/engines/ml/backend";
import { DETECTOR_CLASSES, ORIG_TARGET_SIZES, U8_TO_F32 } from "~/engines/ml/detector";
import { DownloadAborted, type OrtLike, type SessionLike, type TensorLike } from "~/engines/ml/ort";
import { UNET_TILE } from "~/engines/ml/unet";

const sha = (b: Uint8Array) => createHash("sha256").update(b).digest("hex");
const modelBytes = Uint8Array.from({ length: 640 }, (_, i) => (i * 13 + 5) & 255);
const MODEL = { artefact: "d-fine-n-fp16-test", sha256: sha(modelBytes), bytes: modelBytes.length };

interface Probe {
  creates: number;
  fetches: number;
  feeds: Array<Record<string, TensorLike>>;
}

function fakeOrt(
  probe: Probe,
  answer: (feeds: Record<string, TensorLike>) => Record<string, TensorLike>,
): OrtLike {
  return {
    env: { wasm: {} },
    Tensor: class {
      constructor(
        readonly type: string,
        readonly data: ArrayBufferView,
        readonly dims: readonly number[],
      ) {}
    } as unknown as OrtLike["Tensor"],
    InferenceSession: {
      async create() {
        probe.creates++;
        const session: SessionLike = {
          inputNames: [],
          outputNames: [],
          async run(feeds) {
            probe.feeds.push(feeds);
            return answer(feeds);
          },
        };
        return session;
      },
    },
  };
}

function detectorAnswer(): Record<string, TensorLike> {
  const labels = new BigInt64Array(300);
  const boxes = new Float32Array(1200);
  const scores = new Float32Array(300);
  // row 0: a haul truck at 0.9, row 1: a person at 0.35 (below the display threshold), row 2: a boulder at 0.6
  labels[0] = 0n;
  boxes.set([10, 20, 110, 220], 0);
  scores[0] = 0.9;
  labels[1] = 3n;
  boxes.set([300, 300, 340, 360], 4);
  scores[1] = 0.35;
  labels[2] = 4n;
  boxes.set([5, 600, 45, 640], 8);
  scores[2] = 0.6;
  return {
    labels: { type: "int64", data: labels, dims: [1, 300] },
    boxes: { type: "float32", data: boxes, dims: [1, 300, 4] },
    scores: { type: "float32", data: scores, dims: [1, 300] },
  };
}

function setup(
  opts: {
    bytes?: Uint8Array;
    answer?: () => Record<string, TensorLike>;
    onProgress?: (r: number, t: number) => void;
  } = {},
) {
  const probe: Probe = { creates: 0, fetches: 0, feeds: [] };
  const served = opts.bytes ?? modelBytes;
  const backend = createMlBackend("detector", {
    catalogue: {
      urlOf: (id) => (id === MODEL.artefact ? "https://site.test/assets/run/model.onnx" : undefined),
    },
    runtime: async () => fakeOrt(probe, opts.answer ?? detectorAnswer),
    fetchImpl: async () => {
      probe.fetches++;
      return new Response(served.slice());
    },
    ...(opts.onProgress ? { onProgress: opts.onProgress } : {}),
  });
  const host = createEngineHost({ loaded: { detector: ML_ENGINE_VERSION }, engines: { detector: backend } });
  return { probe, backend, host };
}

const request = (
  over: Record<string, unknown> = {},
  frame = { rows: 640, cols: 640, channels: 3, byte_length: 640 * 640 * 3 },
) => ({
  kind: "input",
  engine: "detector",
  engine_version: ML_ENGINE_VERSION,
  function: "detect",
  args: {
    model: MODEL,
    variant: "d-fine-n-fp16",
    frame: {
      dtype: "uint8",
      shape: { rows: frame.rows, cols: frame.cols, channels: frame.channels },
      byte_length: frame.byte_length,
    },
    score_threshold: 0.4,
    ...over,
  },
});

const frameBytes = () => Uint8Array.from({ length: 640 * 640 * 3 }, (_, i) => (i * 7 + 3) & 255);

describe("the detector engine through the host (FR-018-58, FR-018-38)", () => {
  it("FR-018-58 · feeds `images` float32 [1, 3, 640, 640] from the u8 table and `orig_target_sizes` int64 [[640, 640]], and answers the detections above the threshold", async () => {
    const { probe, backend, host } = setup();
    const frame = frameBytes();
    backend.stage({ frame });
    const res = await host.request(request());
    expect(res.kind).toBe("output");
    const feed = probe.feeds[0] as Record<string, TensorLike>;
    const images = feed.images as TensorLike;
    expect(images.type).toBe("float32");
    expect(Array.from(images.dims)).toEqual([1, 3, 640, 640]);
    const data = images.data as Float32Array;
    expect(data[0]).toBe(U8_TO_F32[frame[0] as number]);
    expect(data[640 * 640 + 5]).toBe(U8_TO_F32[frame[3 * 5 + 1] as number]);
    const sizes = feed.orig_target_sizes as TensorLike;
    expect(sizes.type).toBe("int64");
    expect(Array.from(sizes.dims)).toEqual([1, 2]);
    expect(Array.from(sizes.data as BigInt64Array)).toEqual(Array.from(ORIG_TARGET_SIZES));
    const result = (
      res as unknown as {
        result: {
          detections: Array<{ label: string; score: number; box_xyxy_px: number[] }>;
          boxes_px: { byte_length: number };
        };
      }
    ).result;
    expect(result.detections.map((d) => d.label)).toEqual(["haul_truck", "boulder"]); // 0.35 is not above 0.4; no NMS
    expect(result.detections[0]?.box_xyxy_px).toEqual([10, 20, 110, 220]);
    expect(result.boxes_px.byte_length).toBe(4800);
    expect(DETECTOR_CLASSES).toContain(result.detections[1]?.label);
  });

  it("the raw graph outputs are available to the caller after the request (for the parity and the overlay)", async () => {
    const { backend, host } = setup();
    backend.stage({ frame: frameBytes() });
    await host.request(request());
    const raw = backend.take();
    expect(raw?.boxes).toHaveLength(1200);
    expect(raw?.scores[0]).toBeCloseTo(0.9, 6);
    expect(backend.take()).toBeUndefined(); // taken once
  });

  it("FR-018-37 · the model is downloaded once, its progress is reported over the manifest size, and the session is reused", async () => {
    const seen: Array<[number, number]> = [];
    const { probe, backend, host } = setup({ onProgress: (r, t) => seen.push([r, t]) });
    for (let i = 0; i < 2; i++) {
      backend.stage({ frame: frameBytes() });
      expect((await host.request(request())).kind).toBe("output");
    }
    expect(probe.fetches).toBe(1);
    expect(probe.creates).toBe(1);
    expect(seen[0]).toEqual([0, 640]);
    expect(seen.at(-1)).toEqual([640, 640]);
  });

  it("FR-018-37 · prepare() downloads ahead of the request, and an Abort leaves the engine as before: the next prepare downloads again and works", async () => {
    const probe: Probe = { creates: 0, fetches: 0, feeds: [] };
    const controller = new AbortController();
    let first = true;
    const backend = createMlBackend("detector", {
      catalogue: { urlOf: () => "https://site.test/m.onnx" },
      runtime: async () => fakeOrt(probe, detectorAnswer),
      fetchImpl: async () => {
        probe.fetches++;
        if (first) {
          first = false;
          return new Response(new ReadableStream<Uint8Array>({ pull: () => new Promise(() => undefined) }));
        }
        return new Response(modelBytes.slice());
      },
    });
    const pending = backend.prepare(MODEL, { signal: controller.signal });
    setTimeout(() => controller.abort(), 15);
    await expect(pending).rejects.toBeInstanceOf(DownloadAborted);
    expect(probe.creates).toBe(0);
    await backend.prepare(MODEL);
    expect(probe.fetches).toBe(2);
    expect(probe.creates).toBe(1);
  });

  it("FR-018-39 · a served file that is not the manifest's is never run: E_RUNTIME ModelHashError, no session", async () => {
    const tampered = modelBytes.slice();
    tampered[10] = (tampered[10] as number) ^ 1;
    const { probe, backend, host } = setup({ bytes: tampered });
    backend.stage({ frame: frameBytes() });
    const res = await host.request(request());
    expect(res).toMatchObject({ kind: "error", code: "E_RUNTIME", detail: { name: "ModelHashError" } });
    expect(probe.creates).toBe(0);
  });

  it("FR-018-39 · a frame that is not 640 x 640 x 3, a threshold above 1 and NaN are typed errors answered by the host without a download", async () => {
    const { probe, host } = setup();
    expect(
      await host.request(request({}, { rows: 320, cols: 640, channels: 3, byte_length: 320 * 640 * 3 })),
    ).toMatchObject({ kind: "error", code: "E_SCHEMA" });
    expect(await host.request(request({ score_threshold: 1.5 }))).toMatchObject({
      kind: "error",
      code: "E_RANGE",
    });
    expect(await host.request(request({ score_threshold: Number.NaN }))).toMatchObject({
      kind: "error",
      code: "E_NONFINITE",
    });
    expect(await host.request(request({ variant: "d-fine-x" }))).toMatchObject({
      kind: "error",
      code: "E_SCHEMA",
    });
    expect(probe.fetches).toBe(0);
  });

  it("FR-018-43 · an artefact id that the manifest does not list, or a frame that was not staged, is E_RUNTIME and nothing is fetched", async () => {
    const { probe, backend, host } = setup();
    backend.stage({ frame: frameBytes() });
    const unknown = await host.request(
      request({ model: { artefact: "not-listed", sha256: MODEL.sha256, bytes: MODEL.bytes } }),
    );
    expect(unknown).toMatchObject({ kind: "error", code: "E_RUNTIME" });
    const unstaged = await host.request(request());
    expect(unstaged).toMatchObject({ kind: "error", code: "E_RUNTIME" });
    expect(probe.fetches).toBe(0);
  });

  it("FR-018-58 · a graph that answers fewer than 300 rows is refused (the post-processor and the top-300 are inside the graph)", async () => {
    const short = () => ({
      labels: { type: "int64", data: new BigInt64Array(10), dims: [1, 10] },
      boxes: { type: "float32", data: new Float32Array(40), dims: [1, 10, 4] },
      scores: { type: "float32", data: new Float32Array(10), dims: [1, 10] },
    });
    const { backend, host } = setup({ answer: short });
    backend.stage({ frame: frameBytes() });
    expect(await host.request(request())).toMatchObject({ kind: "error", code: "E_RUNTIME" });
  });
});

describe("the unet engine through the host (FR-018-57)", () => {
  const tileReq = (over: Record<string, unknown> = {}) => ({
    kind: "input",
    engine: "unet",
    engine_version: ML_ENGINE_VERSION,
    function: "segment",
    args: {
      model: MODEL,
      tile: {
        dtype: "uint8",
        shape: { rows: UNET_TILE, cols: UNET_TILE, channels: 3 },
        byte_length: UNET_TILE * UNET_TILE * 3,
      },
      min_area_px: 4,
      ...over,
    },
  });

  function unetSetup() {
    const probe: Probe = { creates: 0, fetches: 0, feeds: [] };
    const n = UNET_TILE * UNET_TILE;
    const answer = () => {
      const scores = new Float32Array(3 * n);
      // a 40 x 40 interior block surrounded by a one pixel boundary ring on a background
      for (let y = 100; y < 142; y++)
        for (let x = 100; x < 142; x++) {
          const edge = y === 100 || y === 141 || x === 100 || x === 141;
          const c = edge ? 2 : 1;
          scores[c * n + y * UNET_TILE + x] = 0.9;
          scores[0 * n + y * UNET_TILE + x] = 0.05;
        }
      for (let i = 0; i < n; i++)
        if (scores[i] === 0 && scores[n + i] === 0 && scores[2 * n + i] === 0) scores[i] = 1;
      return { scores: { type: "float32", data: scores, dims: [1, 3, UNET_TILE, UNET_TILE] } } as Record<
        string,
        TensorLike
      >;
    };
    const backend = createMlBackend("unet", {
      catalogue: { urlOf: () => "https://site.test/unet.onnx" },
      runtime: async () => fakeOrt(probe, answer),
      fetchImpl: async () => new Response(modelBytes.slice()),
    });
    const host = createEngineHost({ loaded: { unet: ML_ENGINE_VERSION }, engines: { unet: backend } });
    return { probe, backend, host };
  }

  it("FR-018-57 · feeds `image` from the training normalisation tables and answers the per-class scores, the class map and the instance count", async () => {
    const { probe, backend, host } = unetSetup();
    const tile = new Uint8Array(UNET_TILE * UNET_TILE * 3).fill(128);
    backend.stage({ tile });
    const res = await host.request(tileReq());
    expect(res.kind).toBe("output");
    const feed = (probe.feeds[0] as Record<string, TensorLike>).image as TensorLike;
    expect(Array.from(feed.dims)).toEqual([1, 3, UNET_TILE, UNET_TILE]);
    expect((feed.data as Float32Array)[0]).toBeCloseTo((128 / 255 - 0.485) / 0.229, 6); // channel 0 at byte 128, by hand
    const result = (
      res as unknown as {
        result: {
          instance_count: number;
          scores: { byte_length: number };
          class_map: { byte_length: number };
        };
      }
    ).result;
    expect(result.instance_count).toBe(1);
    expect(result.scores.byte_length).toBe(3 * UNET_TILE * UNET_TILE * 4);
    expect(result.class_map.byte_length).toBe(UNET_TILE * UNET_TILE);
    const raw = backend.take();
    expect(raw?.decoded?.instanceCount).toBe(1);
    expect(raw?.decoded?.labels[120 * UNET_TILE + 120]).toBe(1);
  });

  it("FR-018-39 · a tile larger than 512 is E_SIZE and a min_area_px other than 4 is E_RANGE, both before any download", async () => {
    const { probe, host } = unetSetup();
    const big = tileReq();
    (big.args.tile as { shape: { rows: number } }).shape.rows = 1024;
    expect(await host.request(big)).toMatchObject({ kind: "error", code: "E_SIZE" });
    expect(await host.request(tileReq({ min_area_px: 5 }))).toMatchObject({ kind: "error", code: "E_RANGE" });
    expect(probe.fetches).toBe(0);
  });
});
