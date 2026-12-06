// Worker side of the ML engines (FR-018-36): the model download, the ORT-web session and the graph run live here, off the main thread. The main thread
// talks to it through `workerBackend.ts`. Messages are plain clonable objects; an error crosses as { name, message }.
import type { MlBackend, RawOutput, Staged } from "./backend";
import type { ModelRef, Progress } from "./ort";

export interface WorkerScope {
  postMessage(message: unknown, transfer?: Transferable[]): void;
  addEventListener(type: "message", listener: (event: { data: unknown }) => void): void;
}

export interface WorkerInit {
  /** Manifest artefact id to the absolute URL of its file (FR-018-43). */
  catalogue: Record<string, string>;
  /** Same-origin folder of the ORT-web runtime files. */
  runtimeBase: string;
}

export interface WorkerHostOptions {
  createBackend(engine: "detector" | "unet", init: WorkerInit): MlBackend;
}

interface Message {
  id: number;
  op: "init" | "prepare" | "abort" | "run";
  engine?: "detector" | "unet";
  init?: WorkerInit;
  ref?: ModelRef;
  target?: number;
  request?: unknown;
  buffers?: Staged;
}

const errorOf = (error: unknown) => ({
  name: error instanceof Error ? error.name : "Error",
  message: error instanceof Error ? error.message : String(error),
});

export function transferables(raw: RawOutput | undefined): Transferable[] {
  if (!raw) return [];
  const list: Transferable[] = [raw.boxes.buffer, raw.labels.buffer, raw.scores.buffer];
  if (raw.decoded)
    list.push(
      raw.decoded.labels.buffer,
      raw.decoded.foreground.buffer,
      raw.decoded.scores.buffer,
      raw.decoded.classMap.buffer,
    );
  // a buffer shared by two views (the U-Net scores are the decoded scores) may be listed once only
  return [...new Set(list)].filter((b): b is ArrayBuffer => b instanceof ArrayBuffer);
}

/** Starts answering the messages of the main thread on `scope`. */
export function attachMlWorker(scope: WorkerScope, opts: WorkerHostOptions): void {
  let backend: MlBackend | undefined;
  const aborts = new Map<number, AbortController>();
  scope.addEventListener("message", (event) => {
    const m = event.data as Message;
    const reply = (body: Record<string, unknown>, transfer: Transferable[] = []) =>
      scope.postMessage({ id: m.id, ...body }, transfer);
    if (m.op === "init") {
      backend = opts.createBackend(m.engine as "detector" | "unet", m.init as WorkerInit);
      reply({ ok: true });
      return;
    }
    if (m.op === "abort") {
      aborts.get(m.target as number)?.abort();
      return;
    }
    if (!backend) {
      reply({ ok: false, error: { name: "Error", message: "the worker was not initialised" } });
      return;
    }
    const controller = new AbortController();
    aborts.set(m.id, controller);
    const progress: Progress = (received, total) =>
      scope.postMessage({ id: m.id, event: "progress", received, total });
    const done = (async () => {
      if (m.op === "prepare") {
        await backend?.prepare(m.ref as ModelRef, { signal: controller.signal, onProgress: progress });
        reply({ ok: true });
      } else {
        backend?.stage(m.buffers ?? {});
        const response = await backend?.run(m.request as never, { signal: controller.signal });
        const raw = backend?.take();
        reply({ ok: true, response, raw }, transferables(raw));
      }
    })();
    done
      .catch((error: unknown) => reply({ ok: false, error: errorOf(error) }))
      .finally(() => aborts.delete(m.id));
  });
}
