// @vitest-environment node
//
// T-018-060 · FR-018-37 (download progress as bytes received over the manifest size, Abort within 500 ms), FR-018-35 (one thread, WASM provider),
// FR-018-39 (a model file that is not the manifest's is not run) and FR-018-57 (the WASM path of the real ORT-web equals numpy on a tiny graph).
//
// Oracles: node:crypto SHA-256 of the bytes served; a convolution written out with plain loops; the expected output stored in
// fixtures/tiny-conv.json was computed by numpy 2.5 and ONNX Runtime CPU 1.30 (Python), not by this code.
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { fileURLToPath, pathToFileURL } from "node:url";
import { describe, expect, it } from "vitest";
import {
  createWasmSession,
  DownloadAborted,
  fetchModelBytes,
  loadOrt,
  ModelFetchError,
  ModelHashError,
  type OrtLike,
  resetOrtCache,
  sha256Hex,
} from "~/engines/ml/ort";

const sha = (b: Uint8Array) => createHash("sha256").update(b).digest("hex");

function body(chunks: Uint8Array[], gapMs = 0): Response {
  let i = 0;
  const stream = new ReadableStream<Uint8Array>({
    async pull(controller) {
      if (gapMs) await new Promise((r) => setTimeout(r, gapMs));
      if (i < chunks.length) controller.enqueue(chunks[i++] as Uint8Array);
      else controller.close();
    },
  });
  return new Response(stream, { status: 200 });
}

const bytes = Uint8Array.from({ length: 1000 }, (_, i) => (i * 7 + 1) & 255);
const ref = { artefact: "tiny-model", sha256: sha(bytes), bytes: bytes.length };
const parts = [bytes.slice(0, 300), bytes.slice(300, 650), bytes.slice(650)];

describe("fetchModelBytes (FR-018-37, FR-018-39)", () => {
  it("FR-018-37 · reports bytes received over the manifest size, from 0 to the total, and returns the file", async () => {
    const seen: Array<[number, number]> = [];
    const got = await fetchModelBytes("m.onnx", ref, {
      fetchImpl: async () => body(parts),
      onProgress: (r, t) => seen.push([r, t]),
    });
    expect(Array.from(got)).toEqual(Array.from(bytes));
    expect(seen[0]).toEqual([0, 1000]);
    expect(seen.at(-1)).toEqual([1000, 1000]);
    expect(seen.map((s) => s[0])).toEqual([0, 300, 650, 1000]);
  });

  it("FR-018-37 · an Abort during the download rejects with DownloadAborted within 500 ms and cancels the stream", async () => {
    const controller = new AbortController();
    let cancelled = false;
    const stream = new ReadableStream<Uint8Array>({
      pull: () => new Promise(() => undefined), // never delivers
      cancel() {
        cancelled = true;
      },
    });
    const started = performance.now();
    const pending = fetchModelBytes("m.onnx", ref, {
      fetchImpl: async () => new Response(stream),
      signal: controller.signal,
    });
    setTimeout(() => controller.abort(), 20);
    await expect(pending).rejects.toBeInstanceOf(DownloadAborted);
    expect(performance.now() - started).toBeLessThan(500);
    await new Promise((r) => setTimeout(r, 10));
    expect(cancelled).toBe(true);
  });

  it("FR-018-37 · an already aborted signal never starts a request", async () => {
    const controller = new AbortController();
    controller.abort();
    let called = false;
    await expect(
      fetchModelBytes("m.onnx", ref, {
        fetchImpl: async () => {
          called = true;
          return body(parts);
        },
        signal: controller.signal,
      }),
    ).rejects.toBeInstanceOf(DownloadAborted);
    expect(called).toBe(false);
  });

  it("FR-018-39 · a file whose SHA-256 differs from the manifest is refused (never run)", async () => {
    const tampered = bytes.slice();
    tampered[500] = (tampered[500] as number) ^ 1;
    await expect(
      fetchModelBytes("m.onnx", ref, { fetchImpl: async () => body([tampered]) }),
    ).rejects.toBeInstanceOf(ModelHashError);
  });

  it("FR-018-39 · a file shorter or longer than the manifest size is refused, and a longer one is cut off as soon as it is longer", async () => {
    await expect(
      fetchModelBytes("m.onnx", ref, { fetchImpl: async () => body([bytes.slice(0, 999)]) }),
    ).rejects.toBeInstanceOf(ModelHashError);
    const extra = new Uint8Array(1500).fill(3);
    let pulled = 0;
    const stream = new ReadableStream<Uint8Array>({
      pull(c) {
        pulled++;
        if (pulled > 10) c.close();
        else c.enqueue(extra.slice(0, 300));
      },
    });
    await expect(
      fetchModelBytes("m.onnx", ref, { fetchImpl: async () => new Response(stream) }),
    ).rejects.toBeInstanceOf(ModelHashError);
    expect(pulled).toBeLessThanOrEqual(6);
  });

  it("FR-018-39 · an HTTP error and a network failure are ModelFetchError, not an uncaught error", async () => {
    await expect(
      fetchModelBytes("m.onnx", ref, { fetchImpl: async () => new Response("no", { status: 404 }) }),
    ).rejects.toBeInstanceOf(ModelFetchError);
    await expect(
      fetchModelBytes("m.onnx", ref, {
        fetchImpl: async () => {
          throw new TypeError("offline");
        },
      }),
    ).rejects.toBeInstanceOf(ModelFetchError);
  });

  it("sha256Hex equals node:crypto", async () => {
    expect(await sha256Hex(bytes)).toBe(sha(bytes));
  });
});

describe("the session configuration (FR-018-35)", () => {
  it("FR-018-35 · a session is created on the WASM provider with one thread and no proxy worker", async () => {
    const calls: unknown[] = [];
    const ort = {
      env: { wasm: {} as { numThreads?: number; proxy?: boolean; wasmPaths?: unknown } },
      Tensor: class {},
      InferenceSession: {
        async create(_b: Uint8Array, options?: Record<string, unknown>) {
          calls.push(options);
          return { inputNames: ["x"], outputNames: ["y"], run: async () => ({}) };
        },
      },
    } as unknown as OrtLike;
    await createWasmSession(ort, bytes, "/base/assets/runtimes/ort/");
    expect(ort.env.wasm.numThreads).toBe(1);
    expect(ort.env.wasm.proxy).toBe(false);
    expect(ort.env.wasm.wasmPaths).toBe("/base/assets/runtimes/ort/");
    expect((calls[0] as { executionProviders: string[] }).executionProviders).toEqual(["wasm"]);
  });

  it("FR-018-33 · the runtime module is imported once per folder, from the folder's own URL", async () => {
    resetOrtCache();
    const urls: string[] = [];
    const fake = { env: { wasm: {} }, Tensor: class {}, InferenceSession: { create: async () => ({}) } };
    const importer = async (u: string) => {
      urls.push(u);
      return fake;
    };
    const a = await loadOrt({ runtimeBase: "http://localhost/site/assets/runtimes/ort", importer });
    const b = await loadOrt({ runtimeBase: "http://localhost/site/assets/runtimes/ort/", importer });
    expect(a).toBe(b);
    expect(urls).toEqual(["http://localhost/site/assets/runtimes/ort/ort.wasm.min.mjs"]);
    expect((a as unknown as typeof fake).env.wasm).toMatchObject({
      wasmPaths: "http://localhost/site/assets/runtimes/ort/",
    });
  });
});

describe("the real ORT-web on the WASM path (FR-018-57)", () => {
  const fx = JSON.parse(
    readFileSync(fileURLToPath(new URL("./fixtures/tiny-conv.json", import.meta.url)), "utf8"),
  ) as { model_b64: string; input_f32_b64: string; output_f32_b64: string; shape: number[] };
  const dist = fileURLToPath(new URL("../../../node_modules/onnxruntime-web/dist/", import.meta.url));

  it("FR-018-57 · the tiny convolution equals the numpy and ONNX Runtime CPU reference within 1e-4", async () => {
    resetOrtCache();
    const ort = await loadOrt({
      runtimeBase: pathToFileURL(dist).href,
      importer: (u) => import(/* @vite-ignore */ u),
    });
    const model = Uint8Array.from(Buffer.from(fx.model_b64, "base64"));
    const session = await createWasmSession(ort, model);
    const input = new Float32Array(Uint8Array.from(Buffer.from(fx.input_f32_b64, "base64")).buffer);
    const want = new Float32Array(Uint8Array.from(Buffer.from(fx.output_f32_b64, "base64")).buffer);
    const out = await session.run({ image: new ort.Tensor("float32", input, fx.shape) });
    const got = out.scores?.data as Float32Array;
    expect(got).toHaveLength(want.length);
    let worst = 0;
    for (let i = 0; i < want.length; i++)
      worst = Math.max(worst, Math.abs((got[i] as number) - (want[i] as number)));
    expect(worst).toBeLessThanOrEqual(1e-4);
    await session.release?.();
  });
});
