// Host backends of the `detector` and `unet` engines (FR-018-38, FR-018-43, FR-018-57, FR-018-58): the engine host validates every request and every answer
// against contracts/engines/<engine>.schema.json; the backend resolves the model by its manifest artefact id, downloads it with progress and abort, refuses a
// file that is not the manifest's, keeps one WASM session per model and runs one frame or tile. The pixels travel beside the request (`stage`): the engine
// schemas describe a buffer by dtype, shape and byte length and close the request to any other property.
import type { EngineBackend } from "../host/host";
import type { EngineRequest } from "../host/protocol";
import { DETECTOR_CLASSES, type DetectorOutput, showDetections } from "./detector";
import { DETECTOR_QUERIES, DETECTOR_SIZE, runDetector } from "./detectorRun";
import {
  createWasmSession,
  fetchModelBytes,
  ModelFetchError,
  type ModelRef,
  type OrtLike,
  type Progress,
  type SessionLike,
} from "./ort";
import { runUnet, UNET_TILE, type UnetOutput } from "./unet";

export const ML_ENGINE_VERSION = "1.0.0";

/** Resolves a manifest artefact id to the URL of its file (FR-018-43); a request never carries a path. */
export interface ModelCatalogue {
  urlOf(artefact: string): string | undefined;
}

export interface MlBackendOptions {
  catalogue: ModelCatalogue;
  /** The ORT-web module (`loadOrt` bound to the runtime folder); called when a session is first needed. */
  runtime: () => Promise<OrtLike>;
  fetchImpl?: typeof fetch;
  /** Bytes received over the manifest size, as FR-018-37 shows them. */
  onProgress?: Progress;
}

export interface Staged {
  frame?: Uint8Array;
  tile?: Uint8Array;
}

export interface RawOutput {
  boxes: Float32Array;
  labels: BigInt64Array;
  scores: Float32Array;
  decoded?: UnetOutput;
}

export interface MlBackend extends EngineBackend {
  /** The pixels of the next request; consumed (and cleared) by it. */
  stage(buffers: Staged): void;
  /** Downloads and loads the model ahead of a request; an Abort rejects with `DownloadAborted` and leaves nothing loaded. */
  prepare(ref: ModelRef, opts?: { signal?: AbortSignal; onProgress?: Progress }): Promise<void>;
  /** The raw answer of the last request, once. */
  take(): RawOutput | undefined;
}

interface Loaded {
  session: SessionLike;
  ort: OrtLike;
}

const clip = (v: number) => Math.min(Math.max(v, 0), DETECTOR_SIZE);

function descriptor(dtype: string, shape: Record<string, number>, byteLength: number) {
  return { dtype, shape, byte_length: byteLength };
}

export function createMlBackend(engine: "detector" | "unet", opts: MlBackendOptions): MlBackend {
  const sessions = new Map<string, Promise<Loaded>>();
  let staged: Staged = {};
  let last: RawOutput | undefined;

  function load(ref: ModelRef, extra?: { signal?: AbortSignal; onProgress?: Progress }): Promise<Loaded> {
    const hit = sessions.get(ref.sha256);
    if (hit) return hit;
    const url = opts.catalogue.urlOf(ref.artefact);
    if (url === undefined)
      return Promise.reject(
        new ModelFetchError(`the manifest lists no artefact ${JSON.stringify(ref.artefact)}`),
      );
    const promise = (async () => {
      const bytes = await fetchModelBytes(url, ref, {
        ...(opts.fetchImpl ? { fetchImpl: opts.fetchImpl } : {}),
        ...(extra?.signal ? { signal: extra.signal } : {}),
        ...((extra?.onProgress ?? opts.onProgress)
          ? { onProgress: (extra?.onProgress ?? opts.onProgress) as Progress }
          : {}),
      });
      const ort = await opts.runtime();
      return { session: await createWasmSession(ort, bytes), ort };
    })();
    sessions.set(ref.sha256, promise);
    promise.catch(() => sessions.delete(ref.sha256));
    return promise;
  }

  const makeTensor = (ort: OrtLike) => (type: string, data: ArrayBufferView, dims: readonly number[]) =>
    new ort.Tensor(type, data, dims);

  async function detect(req: EngineRequest, signal: AbortSignal): Promise<unknown> {
    const args = req.args as { model: ModelRef; frame: { byte_length: number }; score_threshold: number };
    const frame = staged.frame;
    staged = {};
    if (!frame) throw new RangeError("no frame was staged for this request");
    if (frame.length !== args.frame.byte_length)
      throw new RangeError(
        `the staged frame holds ${frame.length} bytes, the request describes ${args.frame.byte_length}`,
      );
    const { session, ort } = await load(args.model, { signal });
    const output: DetectorOutput & { labels: BigInt64Array } = await runDetector(
      session,
      frame,
      makeTensor(ort),
    );
    last = { boxes: output.boxes, labels: output.labels, scores: output.scores };
    const detections = showDetections(output, args.score_threshold).map((d) => ({
      label: d.label,
      score: d.score,
      box_xyxy_px: d.box_xyxy_px.map(clip),
    }));
    if (!detections.every((d) => DETECTOR_CLASSES.includes(d.label)))
      throw new RangeError("a label is not a class of the graph");
    return {
      kind: "output",
      engine: "detector",
      engine_version: req.engine_version,
      function: "detect",
      result: {
        boxes_px: descriptor("float32", { rows: DETECTOR_QUERIES, components: 4 }, 4 * DETECTOR_QUERIES * 4),
        labels: descriptor("int64", { rows: DETECTOR_QUERIES }, DETECTOR_QUERIES * 8),
        scores: descriptor("float32", { rows: DETECTOR_QUERIES }, DETECTOR_QUERIES * 4),
        detections,
      },
    };
  }

  async function segment(req: EngineRequest, signal: AbortSignal): Promise<unknown> {
    const args = req.args as { model: ModelRef; tile: { byte_length: number } };
    const tile = staged.tile;
    staged = {};
    if (!tile) throw new RangeError("no tile was staged for this request");
    if (tile.length !== args.tile.byte_length)
      throw new RangeError(
        `the staged tile holds ${tile.length} bytes, the request describes ${args.tile.byte_length}`,
      );
    const { session, ort } = await load(args.model, { signal });
    const out = await runUnet(session, tile, makeTensor(ort));
    last = { boxes: new Float32Array(0), labels: new BigInt64Array(0), scores: out.scores, decoded: out };
    return {
      kind: "output",
      engine: "unet",
      engine_version: req.engine_version,
      function: "segment",
      result: {
        scores: descriptor(
          "float32",
          { classes: 3, rows: UNET_TILE, cols: UNET_TILE },
          3 * UNET_TILE * UNET_TILE * 4,
        ),
        class_map: descriptor("uint8", { rows: UNET_TILE, cols: UNET_TILE }, UNET_TILE * UNET_TILE),
        instance_count: out.instanceCount,
      },
    };
  }

  return {
    runtime: "ort-web-wasm",
    run: (request, ctx) =>
      engine === "detector" ? detect(request, ctx.signal) : segment(request, ctx.signal),
    terminate() {
      for (const p of sessions.values()) p.then((l) => l.session.release?.()).catch(() => undefined);
      sessions.clear();
    },
    stage(buffers) {
      staged = { ...buffers };
    },
    async prepare(ref, extra) {
      await load(ref, extra);
    },
    take() {
      const raw = last;
      last = undefined;
      return raw;
    },
  };
}
