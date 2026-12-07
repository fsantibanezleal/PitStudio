// In-page code of the production-path check (browser.mjs): the engines of track M1 exactly as the case view will use them (the `detector` and `unet` host
// backends behind the engine host, the `onRunInBrowser` adapters, the same-origin ORT-web WASM runtime on one thread). It is built by Vite into the scratch
// folder of the check and injected into a page of the served build; it is not part of the site. The raw graph outputs are returned beside the adapters'
// results so that the driver can compare them with ONNX Runtime CPU (Python).
import { createDetectorAdapter, createUnetAdapter, type FrameRef } from "../../../features/models/adapters";
import { loadRgbFromUrl } from "../../../features/models/loadFrame";
import { createEngineHost } from "../../host/host";
import { ML_ENGINE_VERSION, type MlBackend, type RawOutput } from "../backend";
import type { ModelRef } from "../ort";
import { createWorkerBackend } from "../workerBackend";
import { compareDetections } from "./compare";

interface CheckConfig {
  runtimeBase: string;
  modelUrl: string;
  /** The module worker that hosts the engine (FR-018-36). */
  workerUrl: string;
  model: ModelRef;
  variant?: "d-fine-n-fp32" | "d-fine-n-fp16" | "d-fine-s-int8";
  threshold?: number;
  images: FrameRef[];
  /** Reference rows of the images (ONNX Runtime CPU): 300 rows each. */
  refs?: Array<{ boxes: number[]; labels: number[]; scores: number[] }>;
}

function setup(engine: "detector" | "unet", cfg: CheckConfig) {
  const progress: Array<[number, number]> = [];
  const raws: Array<RawOutput | undefined> = [];
  const backend = createWorkerBackend(engine, {
    worker: new Worker(cfg.workerUrl, { type: "module" }),
    runtimeBase: cfg.runtimeBase,
    catalogue: { [cfg.model.artefact]: cfg.modelUrl },
    onProgress: (r, t) => progress.push([r, t]),
  });
  const wrapped: MlBackend = {
    ...backend,
    take() {
      const raw = backend.take();
      raws.push(raw);
      return raw;
    },
  };
  const host = createEngineHost({
    loaded: { [engine]: ML_ENGINE_VERSION },
    engines: { [engine]: wrapped },
    timeoutMs: { [engine]: 120_000 },
  });
  return { backend: wrapped, host, progress, raws };
}

const long: number[] = [];
try {
  new PerformanceObserver((list) => {
    for (const e of list.getEntries()) long.push(e.duration);
  }).observe({ type: "longtask", buffered: true });
} catch {
  // long task entries are not available everywhere
}

const environment = () => ({
  crossOriginIsolated: self.crossOriginIsolated,
  sharedArrayBuffer: typeof SharedArrayBuffer,
  userAgent: navigator.userAgent,
  webgpu: "gpu" in navigator,
  worker: typeof Worker,
});

(window as unknown as { mlCheck: unknown }).mlCheck = {
  async detector(cfg: CheckConfig) {
    const { backend, host, progress, raws } = setup("detector", cfg);
    const adapter = createDetectorAdapter({
      backend,
      host,
      model: cfg.model,
      variant: cfg.variant ?? "d-fine-n-fp32",
      loadFrame: (url) => loadRgbFromUrl(url),
      threshold: cfg.threshold ?? 0.3,
    });
    const runs = [];
    for (const [i, image] of cfg.images.entries()) {
      const out = await adapter(image);
      const raw = raws.at(-1);
      const ref = cfg.refs?.[i];
      runs.push({
        id: image.id,
        detections: out.results.length,
        elapsedMs: out.elapsedMs,
        comparison: raw && ref ? compareDetections(ref, raw) : undefined,
      });
    }
    return { runs, progress, environment: environment(), longTasksMs: long };
  },
  async unet(cfg: CheckConfig) {
    const { backend, host, progress, raws } = setup("unet", cfg);
    const adapter = createUnetAdapter({
      backend,
      host,
      model: cfg.model,
      loadTile: (url) => loadRgbFromUrl(url),
    });
    const runs = [];
    for (const image of cfg.images) {
      const out = await adapter(image);
      const raw = raws.at(-1);
      const scores = raw?.scores ?? new Float32Array(0);
      // the scores of the whole tile are compared in the page against the reference; only a digest of the labels leaves it
      runs.push({
        id: image.id,
        instanceCount: out.instanceCount,
        x50_px: out.x50_px,
        x80_px: out.x80_px,
        elapsedMs: out.elapsedMs,
        scores: Array.from(scores),
        labels: Array.from(out.labels),
      });
    }
    return { runs, progress, environment: environment(), longTasksMs: long };
  },
};
