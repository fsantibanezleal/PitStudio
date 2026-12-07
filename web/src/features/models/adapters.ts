// Adapters of the "Run in your browser" slot of the image overlay viewer (`onRunInBrowser(image)`), track M1. The viewer shows the recorded predictions of
// a published run first; this module recomputes the same frame live with the engine host and returns the live result and its agreement with the recorded
// one. The model is downloaded on the first run with progress and an Abort (FR-018-37); an Abort or an error leaves the adapter idle and the next run starts
// clean. Boxes are COCO results in the pixels of the shipped frame (clipped to it), masks are label maps at the tile resolution.
import { ML_ENGINE_VERSION, type MlBackend } from "../../engines/ml/backend";
import { DETECTOR_CLASSES } from "../../engines/ml/detector";
import { DETECTOR_SIZE } from "../../engines/ml/detectorRun";
import type { ModelRef, Progress } from "../../engines/ml/ort";
import { UNET_TILE } from "../../engines/ml/unet";

/** An image of a published run's list. `url` is the absolute address of its file. */
export interface FrameRef {
  id: number;
  file_name: string;
  url: string;
  width: number;
  height: number;
}

export type Stage = "download" | "decode" | "infer" | "done" | "idle";

export interface RunControl {
  signal?: AbortSignal;
  /** Bytes received over the manifest size of the model (FR-018-37). */
  onProgress?: Progress;
  onStage?: (stage: Stage) => void;
}

export interface CocoResult {
  image_id: number;
  category_id: number;
  bbox: [number, number, number, number];
  score: number;
}

/** A typed failure of the engine host (FR-018-38) as the viewer shows it. */
export class ModelRunError extends Error {
  readonly code: string;
  readonly detail?: string;
  constructor(code: string, message: string, detail?: string) {
    super(message);
    this.name = "ModelRunError";
    this.code = code;
    if (detail !== undefined) this.detail = detail;
  }
}

export interface Agreement {
  matched: number;
  recorded: number;
  live: number;
  meanIou: number;
  /** 2 x matched / (recorded + live); 1 when both lists are empty. */
  agreement: number;
}

export interface Host {
  request(
    raw: unknown,
  ): Promise<{ kind: string; code?: string; message?: string; detail?: { name?: string } }>;
}

export interface DecodedImage {
  rgb: Uint8Array;
  width: number;
  height: number;
}

const round = (v: number, digits: number) => Number(v.toFixed(digits));

/** COCO results of a graph output: the rows above the threshold, class = label + 1, boxes clipped to the frame, rows without area dropped. */
export function toCocoResults(
  imageId: number,
  out: { labels: BigInt64Array | number[]; boxes: Float32Array; scores: Float32Array },
  threshold: number,
): CocoResult[] {
  if (!Number.isFinite(threshold) || threshold < 0 || threshold > 1)
    throw new RangeError("the display threshold must lie in [0, 1]");
  const n = out.scores.length;
  if (out.labels.length !== n || out.boxes.length !== 4 * n)
    throw new RangeError("boxes, labels and scores have inconsistent lengths");
  const results: CocoResult[] = [];
  for (let i = 0; i < n; i++) {
    const score = out.scores[i] as number;
    if (!(score > threshold)) continue;
    const label = Number(out.labels[i]);
    if (!Number.isInteger(label) || label < 0 || label >= DETECTOR_CLASSES.length)
      throw new RangeError(
        `label index ${String(out.labels[i])} is outside 0..${DETECTOR_CLASSES.length - 1}`,
      );
    const x0 = Math.min(Math.max(out.boxes[4 * i] as number, 0), DETECTOR_SIZE);
    const y0 = Math.min(Math.max(out.boxes[4 * i + 1] as number, 0), DETECTOR_SIZE);
    const x1 = Math.min(Math.max(out.boxes[4 * i + 2] as number, 0), DETECTOR_SIZE);
    const y1 = Math.min(Math.max(out.boxes[4 * i + 3] as number, 0), DETECTOR_SIZE);
    if (x1 - x0 <= 0 || y1 - y0 <= 0) continue;
    results.push({
      image_id: imageId,
      category_id: label + 1,
      bbox: [round(x0, 3), round(y0, 3), round(x1 - x0, 3), round(y1 - y0, 3)],
      score: round(score, 6),
    });
  }
  return results;
}

/** IoU of two [x, y, w, h] boxes. */
export function boxIou(a: readonly number[], b: readonly number[]): number {
  const [ax, ay, aw, ah] = a as [number, number, number, number];
  const [bx, by, bw, bh] = b as [number, number, number, number];
  const iw = Math.min(ax + aw, bx + bw) - Math.max(ax, bx);
  const ih = Math.min(ay + ah, by + bh) - Math.max(ay, by);
  if (iw <= 0 || ih <= 0) return 0;
  const inter = iw * ih;
  return inter / (aw * ah + bw * bh - inter);
}

/** Greedy matching, highest live score first: a live box takes the unmatched recorded box of its class with the best IoU of at least `iouMin`. */
export function matchDetections(
  recorded: readonly CocoResult[],
  live: readonly CocoResult[],
  iouMin: number,
): Agreement {
  const taken = new Set<number>();
  let matched = 0;
  let sum = 0;
  for (const l of [...live].sort((p, q) => q.score - p.score)) {
    let best = -1;
    let bestIou = iouMin;
    recorded.forEach((r, k) => {
      if (taken.has(k) || r.category_id !== l.category_id) return;
      const iou = boxIou(r.bbox, l.bbox);
      if (iou >= bestIou) {
        best = k;
        bestIou = iou;
      }
    });
    if (best >= 0) {
      taken.add(best);
      matched++;
      sum += bestIou;
    }
  }
  const total = recorded.length + live.length;
  return {
    matched,
    recorded: recorded.length,
    live: live.length,
    meanIou: matched ? sum / matched : 0,
    agreement: total === 0 ? 1 : (2 * matched) / total,
  };
}

function stages(ctl?: RunControl) {
  const emit = (s: Stage) => ctl?.onStage?.(s);
  return {
    emit,
    /** Runs `body`; any failure, an Abort included, reports `idle` and is rethrown. */
    async guard<T>(body: () => Promise<T>): Promise<T> {
      try {
        return await body();
      } catch (error) {
        emit("idle");
        throw error;
      }
    },
  };
}

function assertOk(res: { kind: string; code?: string; message?: string; detail?: { name?: string } }): void {
  if (res.kind === "error")
    throw new ModelRunError(res.code ?? "E_RUNTIME", res.message ?? "the engine failed", res.detail?.name);
}

export interface DetectorAdapterOptions {
  backend: MlBackend;
  host: Host;
  model: ModelRef;
  variant: "d-fine-n-fp32" | "d-fine-n-fp16" | "d-fine-s-int8";
  loadFrame: (url: string) => Promise<DecodedImage>;
  threshold: number;
  /** The recorded predictions of the frame (COCO results in frame pixels), for the agreement. */
  recorded?: (image: FrameRef) => readonly CocoResult[];
}

export interface DetectorRun {
  results: CocoResult[];
  agreement?: Agreement;
  model: { artefact: string; sha256: string };
  elapsedMs: number;
}

export function createDetectorAdapter(
  opts: DetectorAdapterOptions,
): (image: FrameRef, ctl?: RunControl) => Promise<DetectorRun> {
  return async (image, ctl) => {
    const s = stages(ctl);
    return s.guard(async () => {
      s.emit("download");
      await opts.backend.prepare(opts.model, {
        ...(ctl?.signal ? { signal: ctl.signal } : {}),
        ...(ctl?.onProgress ? { onProgress: ctl.onProgress } : {}),
      });
      s.emit("decode");
      const frame = await opts.loadFrame(image.url);
      if (
        frame.width !== DETECTOR_SIZE ||
        frame.height !== DETECTOR_SIZE ||
        frame.rgb.length !== DETECTOR_SIZE * DETECTOR_SIZE * 3
      )
        throw new RangeError(
          `the frame is ${frame.width} x ${frame.height}, the detector takes the shipped ${DETECTOR_SIZE} x ${DETECTOR_SIZE}`,
        );
      s.emit("infer");
      opts.backend.stage({ frame: frame.rgb });
      const started = performance.now();
      const res = await opts.host.request({
        kind: "input",
        engine: "detector",
        engine_version: ML_ENGINE_VERSION,
        function: "detect",
        args: {
          model: { artefact: opts.model.artefact, sha256: opts.model.sha256, bytes: opts.model.bytes },
          variant: opts.variant,
          frame: {
            dtype: "uint8",
            shape: { rows: DETECTOR_SIZE, cols: DETECTOR_SIZE, channels: 3 },
            byte_length: frame.rgb.length,
          },
          score_threshold: opts.threshold,
        },
      });
      const elapsedMs = performance.now() - started;
      assertOk(res);
      const raw = opts.backend.take();
      if (!raw) throw new ModelRunError("E_RUNTIME", "the engine kept no output");
      const results = toCocoResults(image.id, raw, opts.threshold);
      const recorded = opts.recorded?.(image);
      s.emit("done");
      return {
        results,
        ...(recorded
          ? {
              agreement: matchDetections(
                recorded.filter((r) => r.score > opts.threshold),
                results,
                0.5,
              ),
            }
          : {}),
        model: { artefact: opts.model.artefact, sha256: opts.model.sha256 },
        elapsedMs,
      };
    });
  };
}

export interface UnetAdapterOptions {
  backend: MlBackend;
  host: Host;
  model: ModelRef;
  loadTile: (url: string) => Promise<DecodedImage>;
  /** The recorded foreground mask of the photo (1 = fragment), for the agreement. */
  recordedForeground?: (image: FrameRef) => Uint8Array | undefined;
}

export interface UnetRun {
  labels: Int32Array;
  foreground: Uint8Array;
  width: number;
  height: number;
  instanceCount: number;
  status: "fit" | "no-fit";
  /** Fragment sizes in pixels of the tile (the pixel scale of the photos is not recorded). */
  x50_px?: number;
  x80_px?: number;
  foregroundIou?: number;
  model: { artefact: string; sha256: string };
  elapsedMs: number;
}

function maskIou(a: Uint8Array, b: Uint8Array): number {
  let inter = 0;
  let union = 0;
  for (let i = 0; i < a.length; i++) {
    const p = a[i] !== 0;
    const q = (b[i] as number) !== 0;
    if (p && q) inter++;
    if (p || q) union++;
  }
  return union === 0 ? 1 : inter / union;
}

export function createUnetAdapter(
  opts: UnetAdapterOptions,
): (image: FrameRef, ctl?: RunControl) => Promise<UnetRun> {
  return async (image, ctl) => {
    const s = stages(ctl);
    return s.guard(async () => {
      s.emit("download");
      await opts.backend.prepare(opts.model, {
        ...(ctl?.signal ? { signal: ctl.signal } : {}),
        ...(ctl?.onProgress ? { onProgress: ctl.onProgress } : {}),
      });
      s.emit("decode");
      const tile = await opts.loadTile(image.url);
      if (
        tile.width !== UNET_TILE ||
        tile.height !== UNET_TILE ||
        tile.rgb.length !== UNET_TILE * UNET_TILE * 3
      )
        throw new RangeError(
          `the photo is ${tile.width} x ${tile.height}, the segmenter takes the shipped ${UNET_TILE} x ${UNET_TILE}`,
        );
      s.emit("infer");
      opts.backend.stage({ tile: tile.rgb });
      const started = performance.now();
      const res = await opts.host.request({
        kind: "input",
        engine: "unet",
        engine_version: ML_ENGINE_VERSION,
        function: "segment",
        args: {
          model: { artefact: opts.model.artefact, sha256: opts.model.sha256, bytes: opts.model.bytes },
          tile: {
            dtype: "uint8",
            shape: { rows: UNET_TILE, cols: UNET_TILE, channels: 3 },
            byte_length: tile.rgb.length,
          },
          min_area_px: 4,
        },
      });
      const elapsedMs = performance.now() - started;
      assertOk(res);
      const decoded = opts.backend.take()?.decoded;
      if (!decoded) throw new ModelRunError("E_RUNTIME", "the engine kept no output");
      const recorded = opts.recordedForeground?.(image);
      s.emit("done");
      return {
        labels: decoded.labels,
        foreground: decoded.foreground,
        width: UNET_TILE,
        height: UNET_TILE,
        instanceCount: decoded.instanceCount,
        status: decoded.status,
        ...(decoded.x50_px !== undefined ? { x50_px: decoded.x50_px } : {}),
        ...(decoded.x80_px !== undefined ? { x80_px: decoded.x80_px } : {}),
        ...(recorded ? { foregroundIou: maskIou(decoded.foreground, recorded) } : {}),
        model: { artefact: opts.model.artefact, sha256: opts.model.sha256 },
        elapsedMs,
      };
    });
  };
}
