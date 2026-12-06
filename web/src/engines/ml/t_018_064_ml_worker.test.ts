// @vitest-environment node
//
// T-018-064 · FR-018-36 (engines run in module workers: the model download, the session and the graph run are off the main thread), FR-018-37 (progress and
// Abort cross the worker boundary), FR-018-38 and FR-018-39 (the engine host in front of the worker answers typed errors; a hostile model file is refused inside it).
//
// The worker and the main thread are two ends of an in-memory channel that structured-clones every message, as a real Worker does: nothing that is not
// clonable (an Error, a function) can cross, and the fake ORT session counts its runs on the worker side only. Oracles: counting, and the typed errors of the host.
import { createHash } from "node:crypto";
import { describe, expect, it } from "vitest";
import { createEngineHost } from "~/engines/host/host";
import { createMlBackend, ML_ENGINE_VERSION } from "~/engines/ml/backend";
import { DownloadAborted, type OrtLike, type SessionLike, type TensorLike } from "~/engines/ml/ort";
import { createWorkerBackend, type WorkerLike } from "~/engines/ml/workerBackend";
import { attachMlWorker, transferables, type WorkerScope } from "~/engines/ml/workerHost";

const sha = (b: Uint8Array) => createHash("sha256").update(b).digest("hex");
const modelBytes = Uint8Array.from({ length: 640 }, (_, i) => (i * 13 + 5) & 255);
const MODEL = { artefact: "d-fine-n-fp32-test", sha256: sha(modelBytes), bytes: modelBytes.length };

/** Two ends of a channel that clones every message asynchronously. */
function channel() {
  const main: { onmessage?: (e: { data: unknown }) => void } = {};
  const side: { onmessage?: (e: { data: unknown }) => void } = {};
  const deliver = (to: typeof main, data: unknown) =>
    setTimeout(() => to.onmessage?.({ data: structuredClone(data) }), 0);
  let terminated = false;
  const worker: WorkerLike & { terminated: () => boolean } = {
    postMessage: (data: unknown) => {
      if (!terminated) deliver(side, data);
    },
    addEventListener: (_t: "message", fn: (e: { data: unknown }) => void) => {
      main.onmessage = fn;
    },
    terminate: () => {
      terminated = true;
    },
    terminated: () => terminated,
  };
  const scope: WorkerScope = {
    postMessage: (data: unknown) => {
      if (!terminated) deliver(main, data);
    },
    addEventListener: (_t: "message", fn: (e: { data: unknown }) => void) => {
      side.onmessage = fn;
    },
  };
  return { worker, scope };
}

interface Probe {
  runs: number;
  creates: number;
  fetches: number;
}

function detectorAnswer(): Record<string, TensorLike> {
  const labels = new BigInt64Array(300);
  const boxes = new Float32Array(1200);
  const scores = new Float32Array(300);
  labels[0] = 0n;
  boxes.set([10, 20, 110, 220], 0);
  scores[0] = 0.9;
  return {
    labels: { type: "int64", data: labels, dims: [1, 300] },
    boxes: { type: "float32", data: boxes, dims: [1, 300, 4] },
    scores: { type: "float32", data: scores, dims: [1, 300] },
  };
}

function wire(opts: { served?: Uint8Array; hang?: boolean } = {}) {
  const probe: Probe = { runs: 0, creates: 0, fetches: 0 };
  const { worker, scope } = channel();
  let hang = opts.hang ?? false;
  attachMlWorker(scope, {
    createBackend: (engine, init) =>
      createMlBackend(engine, {
        catalogue: { urlOf: (id) => init.catalogue[id] },
        runtime: async () =>
          ({
            env: { wasm: {} },
            Tensor: class {
              constructor(
                readonly type: string,
                readonly data: ArrayBufferView,
                readonly dims: readonly number[],
              ) {}
            },
            InferenceSession: {
              async create() {
                probe.creates++;
                return {
                  inputNames: [],
                  outputNames: [],
                  async run() {
                    probe.runs++;
                    return detectorAnswer();
                  },
                } satisfies SessionLike;
              },
            },
          }) as unknown as OrtLike,
        fetchImpl: async () => {
          probe.fetches++;
          if (hang) {
            hang = false;
            return new Response(new ReadableStream<Uint8Array>({ pull: () => new Promise(() => undefined) }));
          }
          return new Response((opts.served ?? modelBytes).slice());
        },
        ...(init.progress ? { onProgress: init.progress } : {}),
      }),
  });
  const backend = createWorkerBackend("detector", {
    worker,
    runtimeBase: "https://site.test/models/ort/",
    catalogue: { [MODEL.artefact]: "https://site.test/models/m.onnx" },
  });
  const host = createEngineHost({ loaded: { detector: ML_ENGINE_VERSION }, engines: { detector: backend } });
  return { probe, backend, host, worker };
}

const request = () => ({
  kind: "input",
  engine: "detector",
  engine_version: ML_ENGINE_VERSION,
  function: "detect",
  args: {
    model: MODEL,
    variant: "d-fine-n-fp32",
    frame: { dtype: "uint8", shape: { rows: 640, cols: 640, channels: 3 }, byte_length: 640 * 640 * 3 },
    score_threshold: 0.4,
  },
});
const frame = () => Uint8Array.from({ length: 640 * 640 * 3 }, (_, i) => (i * 7 + 3) & 255);

describe("the engines in a module worker (FR-018-36)", () => {
  it("FR-018-36 · a detect request through the host is answered by the worker: the graph runs on the worker side, the raw outputs come back", async () => {
    const { probe, backend, host } = wire();
    backend.stage({ frame: frame() });
    const res = await host.request(request());
    expect(res.kind).toBe("output");
    const detections = (
      res as unknown as { result: { detections: Array<{ label: string; box_xyxy_px: number[] }> } }
    ).result.detections;
    expect(detections.map((d) => d.label)).toEqual(["haul_truck"]);
    expect(detections[0]?.box_xyxy_px).toEqual([10, 20, 110, 220]);
    expect(probe.runs).toBe(1);
    const raw = backend.take();
    expect(raw?.boxes).toBeInstanceOf(Float32Array);
    expect(raw?.boxes).toHaveLength(1200);
    expect(raw?.labels).toBeInstanceOf(BigInt64Array);
    expect(raw?.scores[0]).toBeCloseTo(0.9, 6);
    expect(backend.take()).toBeUndefined();
  });

  it("FR-018-37 · the download progress of the worker reaches the main thread, once per chunk, over the manifest size", async () => {
    const seen: Array<[number, number]> = [];
    const { backend } = wire();
    await backend.prepare(MODEL, { onProgress: (r, t) => seen.push([r, t]) });
    expect(seen[0]).toEqual([0, 640]);
    expect(seen.at(-1)).toEqual([640, 640]);
  });

  it("FR-018-37 · an Abort on the main thread stops the download in the worker: DownloadAborted, nothing loaded, and the next prepare works", async () => {
    const { probe, backend } = wire({ hang: true });
    const controller = new AbortController();
    const started = performance.now();
    const pending = backend.prepare(MODEL, { signal: controller.signal });
    setTimeout(() => controller.abort(), 20);
    await expect(pending).rejects.toBeInstanceOf(DownloadAborted);
    expect(performance.now() - started).toBeLessThan(500);
    expect(probe.creates).toBe(0);
    await backend.prepare(MODEL);
    expect(probe.creates).toBe(1);
    expect(probe.fetches).toBe(2);
  });

  it("FR-018-39 · a model file that is not the manifest's is refused inside the worker: the host answers E_RUNTIME with the error's name, no session exists", async () => {
    const tampered = modelBytes.slice();
    tampered[3] = (tampered[3] as number) ^ 1;
    const { probe, backend, host } = wire({ served: tampered });
    backend.stage({ frame: frame() });
    const res = await host.request(request());
    expect(res).toMatchObject({ kind: "error", code: "E_RUNTIME", detail: { name: "ModelHashError" } });
    expect(probe.creates).toBe(0);
  });

  it("FR-018-39 · a frame that was not staged is E_RUNTIME and the worker is not asked to download", async () => {
    const { probe, host } = wire();
    expect(await host.request(request())).toMatchObject({ kind: "error", code: "E_RUNTIME" });
    expect(probe.fetches).toBe(0);
  });

  it("the session is kept by the worker: two requests download and create once", async () => {
    const { probe, backend, host } = wire();
    for (let i = 0; i < 2; i++) {
      backend.stage({ frame: frame() });
      expect((await host.request(request())).kind).toBe("output");
    }
    expect(probe.fetches).toBe(1);
    expect(probe.creates).toBe(1);
    expect(probe.runs).toBe(2);
  });

  it("FR-018-46 · terminate() ends the worker and a pending request rejects instead of hanging", async () => {
    const { backend, worker } = wire({ hang: true });
    const pending = backend.prepare(MODEL);
    setTimeout(() => backend.terminate(), 10);
    await expect(pending).rejects.toThrow();
    expect(worker.terminated()).toBe(true);
  });
});

describe("the transfer list of a raw answer (found by the production path in Chromium)", () => {
  it("lists a buffer once even when two views share it, so that postMessage does not throw a duplicate-buffer error", () => {
    const scores = new Float32Array(12);
    const raw = {
      boxes: new Float32Array(0),
      labels: new BigInt64Array(0),
      scores,
      decoded: {
        labels: new Int32Array(4),
        foreground: new Uint8Array(4),
        scores,
        classMap: new Uint8Array(4),
        instanceCount: 0,
        status: "no-fit" as const,
      },
    };
    const list = transferables(raw);
    expect(new Set(list).size).toBe(list.length);
    expect(list).toContain(scores.buffer);
    expect(() => structuredClone(raw, { transfer: list })).not.toThrow();
  });
});
