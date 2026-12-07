// Production-path check of a browser model (track M1): the exported ONNX file runs in a page of the BUILT web app, served by scripts/serve-static.mjs, on
// the forced T2 tier (`?tier=t2`: no WebGPU, no cross-origin isolation, single-threaded WASM), through the engine host and the `onRunInBrowser` adapter, on
// published frames; the answer is compared with ONNX Runtime CPU (Python) from the golden bundle. The model, the frames and the ORT-web runtime files are
// served to the page from disk by request interception (the same origin as the page), because the case view that will ship them is built elsewhere and a
// Mendeley photo never goes into the build (FR-012-38).
//
//   node src/engines/ml/prodcheck/browser.mjs --engine detector|unet --golden BUNDLE.json --model FILE.onnx --site <web dir with build/client> --out RECORD.json
//        [--n 2] [--variant d-fine-n-fp32] [--port 4180] [--scratch DIR]
import { spawn } from "node:child_process";
import { createHash } from "node:crypto";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { crc32, deflateSync } from "node:zlib";
import { chromium } from "@playwright/test";
import { build } from "vite";

const HERE = dirname(fileURLToPath(import.meta.url));
const WEB = resolve(HERE, "../../../..");
const arg = (name, fallback) => {
  const i = process.argv.indexOf(`--${name}`);
  return i >= 0 ? process.argv[i + 1] : fallback;
};
const engine = arg("engine");
const golden = resolve(arg("golden"));
const modelPath = resolve(arg("model"));
const site = resolve(arg("site", WEB));
const outPath = resolve(arg("out", "browser-record.json"));
const n = Number(arg("n", "2"));
const port = Number(arg("port", "4180"));
const scratch = resolve(arg("scratch", join(process.env.TEMP ?? ".", "ml-prodcheck")));
if (!["detector", "unet"].includes(engine)) throw new Error("--engine must be detector or unet");
mkdirSync(scratch, { recursive: true });

function png(rgb, width, height) {
  const rows = Buffer.alloc((width * 3 + 1) * height);
  for (let y = 0; y < height; y++) {
    rows[y * (width * 3 + 1)] = 0;
    Buffer.from(rgb.buffer, rgb.byteOffset + y * width * 3, width * 3).copy(rows, y * (width * 3 + 1) + 1);
  }
  const chunk = (type, data) => {
    const body = Buffer.concat([Buffer.from(type), data]);
    const out = Buffer.alloc(12 + data.length);
    out.writeUInt32BE(data.length, 0);
    body.copy(out, 4);
    out.writeUInt32BE(crc32(body) >>> 0, 8 + data.length);
    return out;
  };
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(width, 0);
  ihdr.writeUInt32BE(height, 4);
  ihdr[8] = 8;
  ihdr[9] = 2;
  return Buffer.concat([
    Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]),
    chunk("IHDR", ihdr),
    chunk("IDAT", deflateSync(rows)),
    chunk("IEND", Buffer.alloc(0)),
  ]);
}

const manifest = JSON.parse(readFileSync(golden, "utf8"));
const file = (key) => readFileSync(resolve(dirname(golden), manifest.files[key].file));
const model = readFileSync(modelPath);
const sha = createHash("sha256").update(model).digest("hex");
if (sha !== manifest.model_sha256)
  throw new Error("the model file is not the one the golden bundle was made for");
const side = engine === "detector" ? 640 : 512;
const inputs = file(engine === "detector" ? "frames_u8" : "inputs_u8");
const images = [];
const pngs = new Map();
for (let i = 0; i < n; i++) {
  const bytes = inputs.subarray(i * side * side * 3, (i + 1) * side * side * 3);
  pngs.set(`image-${i}.png`, png(bytes, side, side));
  images.push({
    id: i + 1,
    file_name: `image-${i}.png`,
    url: `/__mlcheck/image-${i}.png`,
    width: side,
    height: side,
  });
}

// the page script, built from the sources of this checkout
await build({
  root: WEB,
  configFile: false,
  logLevel: "warn",
  resolve: { tsconfigPaths: true },
  build: {
    outDir: join(scratch, "dist"),
    emptyOutDir: true,
    minify: true,
    lib: { entry: join(HERE, "browser-entry.ts"), formats: ["es"], fileName: "ml-check" },
  },
});
await build({
  root: WEB,
  configFile: false,
  logLevel: "warn",
  resolve: { tsconfigPaths: true },
  build: {
    outDir: join(scratch, "dist-worker"),
    emptyOutDir: true,
    minify: true,
    lib: { entry: join(HERE, "..", "worker.ts"), formats: ["es"], fileName: "ml-worker" },
  },
});
const workerBundle = readFileSync(join(scratch, "dist-worker", "ml-worker.js"));
const bundle = readFileSync(join(scratch, "dist", "ml-check.js"));

const server = spawn(process.execPath, ["scripts/serve-static.mjs"], {
  cwd: site,
  env: { ...process.env, PORT: String(port), BASE_PATH: "/" },
  stdio: "ignore",
});
const pid = server.pid;
const origin = `http://localhost:${port}`;
let record;
try {
  for (let i = 0; ; i++) {
    try {
      if ((await fetch(`${origin}/`)).ok) break;
    } catch {
      // the server is starting
    }
    if (i > 60) throw new Error("the static server did not answer within 30 s");
    await new Promise((r) => setTimeout(r, 500));
  }
  const dist = join(WEB, "node_modules", "onnxruntime-web", "dist");
  const runtimeFiles = new Set([
    "ort.wasm.min.mjs",
    "ort-wasm-simd-threaded.mjs",
    "ort-wasm-simd-threaded.wasm",
  ]);
  const browser = await chromium.launch({ args: ["--disable-gpu", "--disable-features=WebGPU"] });
  const requests = [];
  try {
    const context = await browser.newContext();
    const page = await context.newPage();
    await page.route("**/__mlcheck/**", async (route) => {
      const name = new URL(route.request().url()).pathname.replace(/^.*__mlcheck\//, "");
      requests.push(name);
      if (name === "ml-check.js") return route.fulfill({ body: bundle, contentType: "text/javascript" });
      if (name === "ml-worker.js")
        return route.fulfill({ body: workerBundle, contentType: "text/javascript" });
      if (name === "model.onnx")
        return route.fulfill({ body: model, contentType: "application/octet-stream" });
      if (name.startsWith("ort/") && runtimeFiles.has(name.slice(4))) {
        const type = name.endsWith(".wasm") ? "application/wasm" : "text/javascript";
        return route.fulfill({ body: readFileSync(join(dist, name.slice(4))), contentType: type });
      }
      if (pngs.has(name)) return route.fulfill({ body: pngs.get(name), contentType: "image/png" });
      return route.fulfill({ status: 404, body: "not found" });
    });
    await page.goto(`${origin}/parity/?tier=t2`, { waitUntil: "load" });
    const title = await page.title();
    await page.addScriptTag({ type: "module", url: `${origin}/__mlcheck/ml-check.js` });
    await page.waitForFunction(() => typeof window.mlCheck === "object", undefined, { timeout: 30_000 });
    const refs = [];
    if (engine === "detector") {
      const b = file("labels");
      const refLabels = new BigInt64Array(b.buffer, b.byteOffset, b.byteLength / 8);
      const bx = file("boxes");
      const refBoxes = new Float32Array(bx.buffer, bx.byteOffset, bx.byteLength / 4);
      const sc = file("scores");
      const refScores = new Float32Array(sc.buffer, sc.byteOffset, sc.byteLength / 4);
      for (let i = 0; i < n; i++)
        refs.push({
          boxes: Array.from(refBoxes.subarray(i * 1200, (i + 1) * 1200)),
          labels: Array.from(refLabels.subarray(i * 300, (i + 1) * 300), Number),
          scores: Array.from(refScores.subarray(i * 300, (i + 1) * 300)),
        });
    }
    const cfg = {
      refs,
      runtimeBase: `${origin}/__mlcheck/ort/`,
      modelUrl: `${origin}/__mlcheck/model.onnx`,
      workerUrl: `${origin}/__mlcheck/ml-worker.js`,
      model: { artefact: `${engine}-prodcheck`, sha256: sha, bytes: model.byteLength },
      variant: arg("variant", "d-fine-n-fp32"),
      threshold: 0.3,
      images,
    };
    const started = Date.now();
    const answer = await page.evaluate(([e, c]) => window.mlCheck[e](c), [engine, cfg]);
    const seconds = (Date.now() - started) / 1000;
    const f32 = (key) => {
      const b = file(key);
      return new Float32Array(b.buffer, b.byteOffset, b.byteLength / 4);
    };
    const runs = [];
    if (engine === "detector") {
      answer.runs.forEach((r) => {
        runs.push({ image: r.id, detections: r.detections, ...r.comparison, elapsed_ms: r.elapsedMs });
      });
    } else {
      const ref = f32("scores_ort_cpu");
      const plane = 3 * 512 * 512;
      answer.runs.forEach((r, i) => {
        let maxAbs = 0;
        let agree = 0;
        const n2 = 512 * 512;
        for (let p = 0; p < n2; p++) {
          let got = 0;
          let want = 0;
          for (let c = 0; c < 3; c++) {
            const a = r.scores[c * n2 + p];
            const bb = ref[i * plane + c * n2 + p];
            maxAbs = Math.max(maxAbs, Math.abs(a - bb));
            if (a > r.scores[got * n2 + p]) got = c;
            if (bb > ref[i * plane + want * n2 + p]) want = c;
          }
          if (got === want) agree++;
        }
        runs.push({
          image: r.id,
          instance_count: r.instanceCount,
          x50_px: r.x50_px,
          x80_px: r.x80_px,
          max_abs: maxAbs,
          top1_agreement: agree / n2,
          elapsed_ms: r.elapsedMs,
        });
      });
    }
    record = {
      engine,
      page: `${origin}/parity/?tier=t2`,
      page_title: title,
      served_by: "web/scripts/serve-static.mjs on a clean build of the checked-out commit",
      environment: answer.environment,
      model: { sha256: sha, bytes: model.byteLength, file: modelPath.split(/[\\/]/).pop() },
      reference: "ONNX Runtime CPU 1.30.0 (Python), golden bundle " + manifest.name,
      progress_first_last: [answer.progress[0], answer.progress.at(-1)],
      long_tasks_over_100ms: answer.longTasksMs.filter((d) => d > 100).length,
      requests_to_check_folder: requests,
      seconds,
      runs,
    };
  } finally {
    await browser.close();
  }
} finally {
  server.kill();
  console.log(`static server pid ${pid} stopped`);
}
writeFileSync(outPath, JSON.stringify(record, null, 1));
console.log(JSON.stringify(record, null, 1));
