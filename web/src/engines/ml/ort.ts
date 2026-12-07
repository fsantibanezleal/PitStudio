// ORT-web session of the browser models (FR-018-35, FR-018-37, FR-018-57): the runtime is loaded from the same origin on demand (never bundled,
// FR-018-33), one thread and the WASM execution provider (no SharedArrayBuffer, FR-018-35), the model file is downloaded with progress and an
// Abort that stops it within 500 ms (FR-018-37) and is run only when its SHA-256 and size equal its manifest entry (hostile input, FR-018-39).

/** The part of an ORT tensor that the engines read. */
export interface TensorLike {
  readonly type: string;
  readonly data: ArrayBufferView | ArrayLike<number | bigint>;
  readonly dims: readonly number[];
}

export interface SessionLike {
  readonly inputNames: readonly string[];
  readonly outputNames: readonly string[];
  run(feeds: Record<string, TensorLike>): Promise<Record<string, TensorLike>>;
  release?(): Promise<void>;
}

/** The part of the `onnxruntime-web` module that this code uses (the real module satisfies it). */
export interface OrtLike {
  env: { wasm: { numThreads?: number; wasmPaths?: unknown; proxy?: boolean; simd?: boolean } };
  Tensor: new (type: string, data: ArrayBufferView, dims: readonly number[]) => TensorLike;
  InferenceSession: {
    create(model: Uint8Array, options?: Record<string, unknown>): Promise<SessionLike>;
  };
}

/** A manifest entry of a model file (engine schemas DC-018-02: artefact id, SHA-256 and size in bytes). */
export interface ModelRef {
  artefact: string;
  sha256: string;
  bytes: number;
}

export class ModelFetchError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "ModelFetchError";
  }
}

/** The file received does not equal its manifest entry: it is never run. */
export class ModelHashError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "ModelHashError";
  }
}

export class DownloadAborted extends Error {
  constructor() {
    super("the download was aborted");
    this.name = "DownloadAborted";
  }
}

export type Progress = (received: number, total: number) => void;

export interface FetchOptions {
  fetchImpl?: typeof fetch;
  signal?: AbortSignal;
  onProgress?: Progress;
}

export async function sha256Hex(bytes: Uint8Array): Promise<string> {
  const copy = new Uint8Array(bytes.byteLength);
  copy.set(bytes);
  const digest = await globalThis.crypto.subtle.digest("SHA-256", copy);
  return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, "0")).join("");
}

/**
 * Downloads a model file: bytes received are reported over the manifest size (`ref.bytes`), an abort rejects with `DownloadAborted`
 * at once and cancels the stream, and a file whose size or SHA-256 differs from `ref` is refused with `ModelHashError`.
 */
export async function fetchModelBytes(
  url: string,
  ref: ModelRef,
  opts: FetchOptions = {},
): Promise<Uint8Array> {
  const { signal, onProgress } = opts;
  const doFetch = opts.fetchImpl ?? globalThis.fetch.bind(globalThis);
  if (signal?.aborted) throw new DownloadAborted();
  let response: Response;
  try {
    response = await doFetch(url, signal ? { signal } : undefined);
  } catch (error) {
    if (signal?.aborted) throw new DownloadAborted();
    throw new ModelFetchError(
      `the model could not be downloaded: ${error instanceof Error ? error.message : String(error)}`,
    );
  }
  if (!response.ok) throw new ModelFetchError(`the model request answered ${response.status}`);
  if (response.body === null) throw new ModelFetchError("the model response has no body");
  const reader = response.body.getReader();
  const chunks: Uint8Array[] = [];
  let received = 0;
  let wasAborted = false;
  const aborted = new Promise<never>((_, reject) => {
    signal?.addEventListener(
      "abort",
      () => {
        wasAborted = true;
        reader.cancel().catch(() => undefined);
        reject(new DownloadAborted());
      },
      { once: true },
    );
  });
  aborted.catch(() => undefined); // the rejection is raised only inside the race below
  onProgress?.(0, ref.bytes);
  try {
    for (;;) {
      const step = await Promise.race([reader.read(), aborted]);
      if (step.done) break;
      chunks.push(step.value);
      received += step.value.byteLength;
      if (received > ref.bytes)
        throw new ModelHashError(`the model is larger than its manifest size of ${ref.bytes} bytes`);
      onProgress?.(received, ref.bytes);
    }
  } catch (error) {
    if (error instanceof DownloadAborted || error instanceof ModelHashError) {
      reader.cancel().catch(() => undefined);
      throw error;
    }
    throw new ModelFetchError(
      `the model download failed: ${error instanceof Error ? error.message : String(error)}`,
    );
  }
  if (wasAborted) throw new DownloadAborted();
  if (received !== ref.bytes)
    throw new ModelHashError(`the model has ${received} bytes, its manifest entry ${ref.bytes}`);
  const bytes = new Uint8Array(received);
  let at = 0;
  for (const c of chunks) {
    bytes.set(c, at);
    at += c.byteLength;
  }
  if ((await sha256Hex(bytes)) !== ref.sha256)
    throw new ModelHashError(`the SHA-256 of ${ref.artefact} differs from its manifest entry`);
  return bytes;
}

/** Applies the single-thread, same-origin configuration of FR-018-35 and creates a WASM session. */
export async function createWasmSession(
  ort: OrtLike,
  bytes: Uint8Array,
  runtimeBase?: string,
): Promise<SessionLike> {
  ort.env.wasm.numThreads = 1;
  ort.env.wasm.proxy = false;
  if (runtimeBase !== undefined) ort.env.wasm.wasmPaths = runtimeBase;
  return ort.InferenceSession.create(bytes, {
    executionProviders: ["wasm"],
    graphOptimizationLevel: "all",
  });
}

export interface OrtRuntimeOptions {
  /** Absolute or origin-relative folder that holds `ort.wasm.min.mjs`, `ort-wasm-simd-threaded.mjs` and its `.wasm` (same origin). */
  runtimeBase: string;
  /** Replaces the dynamic import (tests, previews). */
  importer?: (url: string) => Promise<unknown>;
}

const loaded = new Map<string, Promise<OrtLike>>();

/** The ORT-web module of the runtime folder, imported once. The URL import is opaque to the bundler: the runtime is not part of any chunk. */
export function loadOrt(opts: OrtRuntimeOptions): Promise<OrtLike> {
  const base = opts.runtimeBase.endsWith("/") ? opts.runtimeBase : `${opts.runtimeBase}/`;
  const key = base;
  const hit = loaded.get(key);
  if (hit) return hit;
  const url = new URL("ort.wasm.min.mjs", new URL(base, globalThis.location?.href ?? "http://localhost/"))
    .href;
  const importer = opts.importer ?? ((u: string) => import(/* @vite-ignore */ u));
  const promise = importer(url).then((mod) => {
    const ort = ((mod as { default?: unknown }).default ?? mod) as OrtLike;
    if (!ort?.InferenceSession || !ort.env) throw new ModelFetchError("the ORT-web runtime did not load");
    ort.env.wasm.wasmPaths = base;
    return ort;
  });
  loaded.set(key, promise);
  promise.catch(() => loaded.delete(key));
  return promise;
}

/** Forgets the imported runtimes (tests). */
export function resetOrtCache(): void {
  loaded.clear();
}
