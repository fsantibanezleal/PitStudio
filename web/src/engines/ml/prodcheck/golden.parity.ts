// Golden-set parity of a browser model on the WASM path (FR-018-57, FR-018-58): every golden input goes through the real engine (the engine host, the
// ORT-web 1.30 WASM runtime on one thread, the model file with its SHA-256) and the answer is compared with the ONNX Runtime CPU (Python) reference
// stored in the golden bundle (pitstudio_pipeline.perception.b2_browser golden, pitstudio_pipeline.fragmentation.d1_browser export). The verdict is
// written as a parity record (the entry of the parity report, DC-018-05, plus the model and the runtime) to PARITY_OUT.
//
// Environment: PARITY_ENGINE (detector | unet), PARITY_GOLDEN (bundle manifest .json), PARITY_MODEL (.onnx), PARITY_OUT (record .json),
// PARITY_LIMIT (optional: first N inputs only), PARITY_VARIANT (detector request label, default d-fine-n-fp16).
import { createHash } from "node:crypto";
import { readFileSync, statSync, writeFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { expect, it } from "vitest";
import { createEngineHost } from "../../host/host";
import { createMlBackend, ML_ENGINE_VERSION } from "../backend";
import { loadOrt } from "../ort";
import { compareDetections } from "./compare";

interface FileEntry {
  file: string;
  dtype: string;
  shape: number[];
  sha256: string;
}
interface Manifest {
  name: string;
  files: Record<string, FileEntry>;
  n: number;
  model_sha256: string;
}

const env = (k: string, required = true): string => {
  const v = process.env[k];
  if (!v && required) throw new Error(`${k} is not set`);
  return v ?? "";
};

const HERE = dirname(fileURLToPath(import.meta.url));
const DIST = resolve(HERE, "../../../../node_modules/onnxruntime-web/dist/");

function read(manifestPath: string, m: Manifest, key: string): Buffer {
  const entry = m.files[key] as FileEntry;
  const bytes = readFileSync(resolve(dirname(manifestPath), entry.file));
  const sha = createHash("sha256").update(bytes).digest("hex");
  if (sha !== entry.sha256) throw new Error(`${entry.file}: SHA-256 differs from the manifest`);
  return bytes;
}

const f32 = (b: Buffer) => new Float32Array(b.buffer, b.byteOffset, b.byteLength / 4);
const i64 = (b: Buffer) => new BigInt64Array(b.buffer, b.byteOffset, b.byteLength / 8);

it(`golden parity of ${process.env.PARITY_ENGINE ?? "(no engine)"} on the WASM path`, async () => {
  const engine = env("PARITY_ENGINE") as "detector" | "unet";
  const goldenPath = resolve(env("PARITY_GOLDEN"));
  const modelPath = resolve(env("PARITY_MODEL"));
  const manifest = JSON.parse(readFileSync(goldenPath, "utf8")) as Manifest;
  const model = readFileSync(modelPath);
  const sha = createHash("sha256").update(model).digest("hex");
  expect(sha, "the model file is the one the golden bundle was made for").toBe(manifest.model_sha256);
  const ref = { artefact: `${engine}-parity-model`, sha256: sha, bytes: model.byteLength };
  const backend = createMlBackend(engine, {
    catalogue: { urlOf: () => "file:///model.onnx" },
    runtime: () =>
      loadOrt({
        runtimeBase: pathToFileURL(`${DIST}/`).href,
        importer: (u) => import(/* @vite-ignore */ u),
      }),
    fetchImpl: async () => new Response(new Uint8Array(model)),
  });
  const host = createEngineHost({
    loaded: { [engine]: ML_ENGINE_VERSION },
    engines: { [engine]: backend },
    timeoutMs: { [engine]: 600_000 },
  });
  const limit = process.env.PARITY_LIMIT ? Number(process.env.PARITY_LIMIT) : Number.POSITIVE_INFINITY;
  const started = performance.now();
  let record: Record<string, unknown>;

  if (engine === "detector") {
    const frames = read(goldenPath, manifest, "frames_u8");
    const refLabels = i64(read(goldenPath, manifest, "labels"));
    const refBoxes = f32(read(goldenPath, manifest, "boxes"));
    const refScores = f32(read(goldenPath, manifest, "scores"));
    const n = Math.min(manifest.n, limit);
    const frameBytes = 640 * 640 * 3;
    let maxPx = 0;
    let maxScore = 0;
    let unmatched = 0;
    let agreement = 0;
    let positionalPx = 0;
    let detections = 0;
    for (let i = 0; i < n; i++) {
      backend.stage({ frame: new Uint8Array(frames.buffer, frames.byteOffset + i * frameBytes, frameBytes) });
      const res = await host.request({
        kind: "input",
        engine: "detector",
        engine_version: ML_ENGINE_VERSION,
        function: "detect",
        args: {
          model: ref,
          variant: process.env.PARITY_VARIANT ?? "d-fine-n-fp16",
          frame: { dtype: "uint8", shape: { rows: 640, cols: 640, channels: 3 }, byte_length: frameBytes },
          score_threshold: 0.3,
        },
      });
      expect(res.kind, JSON.stringify(res)).toBe("output");
      const raw = backend.take();
      if (!raw) throw new Error("no raw output");
      const rows = {
        boxes: refBoxes.subarray(i * 1200, (i + 1) * 1200),
        labels: refLabels.subarray(i * 300, (i + 1) * 300),
        scores: refScores.subarray(i * 300, (i + 1) * 300),
      };
      const cmp = compareDetections(rows, raw);
      if (cmp.unmatched_ref + cmp.unmatched_live > 0) console.log(`frame ${i}`, JSON.stringify(cmp));
      maxPx = Math.max(maxPx, cmp.max_abs_px);
      maxScore = Math.max(maxScore, cmp.max_abs_score);
      unmatched += cmp.unmatched_ref + cmp.unmatched_live;
      agreement += cmp.label_agreement;
      detections += cmp.ref_detections;
      for (let k = 0; k < 1200; k++)
        positionalPx = Math.max(positionalPx, Math.abs((raw.boxes[k] as number) - (rows.boxes[k] as number)));
    }
    record = {
      engine: "detector",
      vectors: n,
      max_error: {
        abs_px: maxPx,
        abs_score: maxScore,
        top1_agreement: agreement / n,
        mismatches: unmatched,
      },
      detections_compared: detections,
      positional_max_abs_px_informational: positionalPx,
      method:
        "detections above 0.5 matched to the nearest box among the other run's rows above 0.4 (prodcheck/compare.ts)",
      tolerance: { class: "detector-wasm", max_abs_px: 0.5, top1_agreement_min: 0.995 },
    };
  } else {
    const inputs = read(goldenPath, manifest, "inputs_u8");
    const refScores = f32(read(goldenPath, manifest, "scores_ort_cpu"));
    const n = Math.min(manifest.n, limit);
    const tileBytes = 512 * 512 * 3;
    const n2 = 512 * 512;
    let maxAbs = 0;
    let agree = 0;
    let pixels = 0;
    for (let i = 0; i < n; i++) {
      backend.stage({ tile: new Uint8Array(inputs.buffer, inputs.byteOffset + i * tileBytes, tileBytes) });
      const res = await host.request({
        kind: "input",
        engine: "unet",
        engine_version: ML_ENGINE_VERSION,
        function: "segment",
        args: {
          model: ref,
          tile: { dtype: "uint8", shape: { rows: 512, cols: 512, channels: 3 }, byte_length: tileBytes },
          min_area_px: 4,
        },
      });
      expect(res.kind, JSON.stringify(res)).toBe("output");
      const scores = backend.take()?.scores;
      if (!scores) throw new Error("no raw output");
      const base = i * 3 * n2;
      for (let p = 0; p < n2; p++) {
        let got = 0;
        let want = 0;
        for (let c = 0; c < 3; c++) {
          const a = scores[c * n2 + p] as number;
          const b = refScores[base + c * n2 + p] as number;
          maxAbs = Math.max(maxAbs, Math.abs(a - b));
          if (a > (scores[got * n2 + p] as number)) got = c;
          if (b > (refScores[base + want * n2 + p] as number)) want = c;
        }
        pixels++;
        if (got === want) agree++;
      }
    }
    record = {
      engine: "unet",
      vectors: n,
      max_error: { abs: maxAbs, top1_agreement: agree / pixels },
      tolerance: { class: "ml-wasm-fp32", max_abs: 1e-4, top1_agreement_min: 0.995 },
    };
  }
  const out = {
    ...record,
    model: {
      sha256: sha,
      bytes: model.byteLength,
      file: modelPath.split(/[\\/]/).pop(),
      size_on_disk: statSync(modelPath).size,
    },
    golden: manifest.name,
    runtime: "onnxruntime-web 1.30.0, WASM, 1 thread (Node 24, the WASM build of the browser)",
    reference: "ONNX Runtime CPU 1.30.0 (Python)",
    seconds: (performance.now() - started) / 1000,
  };
  writeFileSync(env("PARITY_OUT", false) || "parity-record.json", JSON.stringify(out, null, 1));
  const err = record.max_error as Record<string, number>;
  const tol = record.tolerance as Record<string, number>;
  if (engine === "detector") {
    expect(err.mismatches, "detections without a counterpart").toBe(0);
    expect(err.abs_px, "largest box difference in px").toBeLessThanOrEqual(tol.max_abs_px as number);
  } else {
    expect(err.abs, "largest score difference").toBeLessThanOrEqual(tol.max_abs as number);
  }
  expect(err.top1_agreement).toBeGreaterThanOrEqual(tol.top1_agreement_min as number);
}, 7_200_000);
