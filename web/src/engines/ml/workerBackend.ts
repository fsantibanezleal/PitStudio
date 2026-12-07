// Main-thread side of the ML engines (FR-018-36): an `MlBackend` whose work happens in a module worker. The engine host and the adapters use it exactly as
// the in-thread backend of backend.ts; progress, Abort and typed errors cross the worker boundary (FR-018-37, FR-018-39).
import type { EngineRequest } from "../host/protocol";
import type { MlBackend, RawOutput, Staged } from "./backend";
import { DownloadAborted, ModelFetchError, ModelHashError, type ModelRef, type Progress } from "./ort";
import type { WorkerInit } from "./workerHost";

export interface WorkerLike {
  postMessage(message: unknown, transfer?: Transferable[]): void;
  addEventListener(type: "message", listener: (event: { data: unknown }) => void): void;
  terminate(): void;
}

export interface WorkerBackendOptions extends WorkerInit {
  worker: WorkerLike;
  onProgress?: Progress;
}

interface Pending {
  resolve(value: Record<string, unknown>): void;
  reject(error: Error): void;
  onProgress?: Progress | undefined;
}

function revive(error: { name: string; message: string }): Error {
  if (error.name === "DownloadAborted") return new DownloadAborted();
  if (error.name === "ModelHashError") return new ModelHashError(error.message);
  if (error.name === "ModelFetchError") return new ModelFetchError(error.message);
  const e = error.name === "RangeError" ? new RangeError(error.message) : new Error(error.message);
  e.name = error.name;
  return e;
}

export function createWorkerBackend(engine: "detector" | "unet", opts: WorkerBackendOptions): MlBackend {
  const { worker } = opts;
  const pending = new Map<number, Pending>();
  let next = 0;
  let staged: Staged = {};
  let last: RawOutput | undefined;
  let ended = false;

  worker.addEventListener("message", (event) => {
    const m = event.data as {
      id: number;
      event?: string;
      received?: number;
      total?: number;
      ok?: boolean;
      error?: { name: string; message: string };
    } & Record<string, unknown>;
    const p = pending.get(m.id);
    if (!p) return;
    if (m.event === "progress") {
      (p.onProgress ?? opts.onProgress)?.(m.received as number, m.total as number);
      return;
    }
    pending.delete(m.id);
    if (m.ok) p.resolve(m);
    else p.reject(revive(m.error as { name: string; message: string }));
  });

  function call(
    message: Record<string, unknown>,
    extra: { onProgress?: Progress; signal?: AbortSignal } = {},
  ): Promise<Record<string, unknown>> {
    if (ended) return Promise.reject(new Error("the worker was terminated"));
    const id = next++;
    return new Promise((resolve, reject) => {
      pending.set(id, { resolve, reject, onProgress: extra.onProgress });
      const abort = () => {
        if (!pending.delete(id)) return;
        worker.postMessage({ id: next++, op: "abort", target: id });
        reject(new DownloadAborted());
      };
      if (extra.signal?.aborted) {
        pending.delete(id);
        reject(new DownloadAborted());
        return;
      }
      extra.signal?.addEventListener("abort", abort, { once: true });
      worker.postMessage({ id, ...message });
    });
  }

  const ready = call({
    op: "init",
    engine,
    init: { catalogue: opts.catalogue, runtimeBase: opts.runtimeBase },
  });
  ready.catch(() => undefined);

  return {
    runtime: "ort-web-worker",
    async run(request: EngineRequest, ctx: { signal: AbortSignal }) {
      const buffers = staged;
      staged = {};
      await ready;
      const answer = await call({ op: "run", request, buffers }, { signal: ctx.signal });
      last = answer.raw as RawOutput | undefined;
      return answer.response;
    },
    terminate() {
      ended = true;
      worker.terminate();
      for (const p of pending.values()) p.reject(new Error("the worker was terminated"));
      pending.clear();
    },
    stage(buffers: Staged) {
      staged = { ...buffers };
    },
    async prepare(ref: ModelRef, extra?: { signal?: AbortSignal; onProgress?: Progress }) {
      await ready;
      await call({ op: "prepare", ref }, extra ?? {});
    },
    take() {
      const raw = last;
      last = undefined;
      return raw;
    },
  };
}
