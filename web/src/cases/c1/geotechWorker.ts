// The `geotech` worker of the C1 workbench: solves a section and runs the PoF off the page thread (spec 010 FR-010-10, spec 018 FR-018-41).
// A request is {id, op: "solve" | "pof", doc, options}; the answer is {id, ok, result, ms} or {id, ok: false, error}; a PoF also posts
// {id, progress: [done, total]}. Compute time is measured here (the page wraps it in performance.measure).
import { analyseSection } from "~/engines/analytical/geotech/sectionLem";
import { type PofOptions, probabilityOfFailure } from "~/engines/analytical/geotech/sectionPof";

export interface WorkerRequest {
  id: number;
  op: "solve" | "pof";
  doc: unknown;
  options?: Pick<PofOptions, "n" | "candidates" | "seed" | "collectMinima">;
}

export interface WorkerFailure {
  name: string;
  message: string;
  field?: string;
  validRange?: string;
}

export type WorkerReply =
  | { id: number; ok: true; result: unknown; ms: number }
  | { id: number; ok: false; error: WorkerFailure }
  | { id: number; progress: [number, number] };

export function failureOf(e: unknown): WorkerFailure {
  const x = e as { name?: string; message?: string; field?: string; validRange?: string };
  return {
    name: x.name ?? "Error",
    message: String(x.message ?? e),
    field: x.field,
    validRange: x.validRange,
  };
}

/** Runs one request; shared by the worker and by the in-thread fallback. */
export function handle(req: WorkerRequest, post: (reply: WorkerReply) => void): void {
  try {
    const t0 = performance.now();
    const result =
      req.op === "solve"
        ? analyseSection(req.doc)
        : probabilityOfFailure(req.doc, {
            ...req.options,
            onProgress: (done, total) => post({ id: req.id, progress: [done, total] }),
          });
    post({ id: req.id, ok: true, result, ms: performance.now() - t0 });
  } catch (e) {
    post({ id: req.id, ok: false, error: failureOf(e) });
  }
}

if (typeof self !== "undefined" && typeof (self as { document?: unknown }).document === "undefined") {
  self.onmessage = (event: MessageEvent<WorkerRequest>) =>
    handle(event.data, (reply) => self.postMessage(reply));
}
