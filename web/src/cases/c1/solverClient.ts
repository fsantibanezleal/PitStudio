// The page side of the `geotech` worker (spec 010 NFR-010-01, NFR-010-02, FR-010-10): one request per accepted input, each wrapped in
// `performance.measure("pitstudio:geotech:solve")` (a section solve) or `performance.measure("pitstudio:geotech:pof")` (a live PoF) with
// the compute time of the worker as its duration, so a request is observable and the lane-measurement suite can read the medians; the
// medians are exposed at `window.__pitstudio.lane.c1` = {solve_ms_median, pof_ms_median}. A module worker is used when the browser has
// one; otherwise the same handler runs on the page thread.
import type { Analysis } from "~/engines/analytical/geotech/sectionLem";
import type { PofOptions, PofResult } from "~/engines/analytical/geotech/sectionPof";
import type { WorkerFailure, WorkerReply, WorkerRequest } from "./geotechWorker";

export const SOLVE_MEASURE = "pitstudio:geotech:solve";
export const POF_MEASURE = "pitstudio:geotech:pof";
export const SOLVE_GATE_MS = 50; // NFR-010-01, median of 20 solves
export const POF_GATE_MS = 1000; // NFR-010-02, median of 5 live PoF runs

export class SolverError extends Error {
  readonly failure: WorkerFailure;
  constructor(failure: WorkerFailure) {
    super(failure.message);
    this.name = failure.name;
    this.failure = failure;
  }
}

export class Cancelled extends Error {
  constructor() {
    super("cancelled");
    this.name = "Cancelled";
  }
}

interface Pending {
  resolve: (v: { result: unknown; ms: number }) => void;
  reject: (e: Error) => void;
  progress?: (done: number, total: number) => void;
}

export const median = (xs: number[]): number => {
  const s = [...xs].sort((a, b) => a - b);
  const mid = Math.floor(s.length / 2);
  return s.length % 2 ? (s[mid] as number) : ((s[mid - 1] as number) + (s[mid] as number)) / 2;
};

const durations = { solve: [] as number[], pof: [] as number[] };

/** The measured medians of this page (the last 20 solves and the last 5 PoF runs); null until a first value exists. */
export function laneMedians(): { solve_ms_median: number | null; pof_ms_median: number | null } {
  return {
    solve_ms_median: durations.solve.length ? median(durations.solve.slice(-20)) : null,
    pof_ms_median: durations.pof.length ? median(durations.pof.slice(-5)) : null,
  };
}

function expose(): void {
  const m = laneMedians();
  const w = window as unknown as { __pitstudio?: { lane?: { c1?: unknown } } };
  w.__pitstudio = w.__pitstudio ?? {};
  w.__pitstudio.lane = w.__pitstudio.lane ?? {};
  // numbers only once measured: a gate is never decided on a value that does not exist
  w.__pitstudio.lane.c1 = {
    solve_ms_median: m.solve_ms_median ?? Number.NaN,
    pof_ms_median: m.pof_ms_median ?? Number.NaN,
  };
}

function measure(name: string, start: number, ms: number): void {
  try {
    performance.measure(name, { start, duration: ms });
  } catch {
    // a browser without the options form of measure: the medians below still hold
  }
}

/** One worker and its open requests; a PoF channel can be cancelled by replacing its worker without touching the solve channel. */
class Channel {
  private worker: Worker | null = null;
  private next = 1;
  private pending = new Map<number, Pending>();

  private ensure(): Worker | null {
    if (this.worker) return this.worker;
    if (typeof Worker === "undefined") return null;
    try {
      const w = new Worker(new URL("./geotechWorker.ts", import.meta.url), { type: "module" });
      w.onmessage = (event: MessageEvent<WorkerReply>) => this.reply(event.data);
      w.onerror = () =>
        this.failAll(new SolverError({ name: "WorkerError", message: "the geotech worker failed" }));
      this.worker = w;
      return w;
    } catch {
      return null;
    }
  }

  private reply(r: WorkerReply): void {
    const p = this.pending.get(r.id);
    if (!p) return;
    if ("progress" in r) {
      p.progress?.(r.progress[0], r.progress[1]);
      return;
    }
    this.pending.delete(r.id);
    if (r.ok) p.resolve({ result: r.result, ms: r.ms });
    else p.reject(new SolverError(r.error));
  }

  private failAll(e: Error): void {
    for (const p of this.pending.values()) p.reject(e);
    this.pending.clear();
  }

  send(
    req: Omit<WorkerRequest, "id">,
    progress?: Pending["progress"],
  ): Promise<{ result: unknown; ms: number }> {
    const id = this.next++;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject, progress });
      const w = this.ensure();
      if (w) w.postMessage({ ...req, id } satisfies WorkerRequest);
      else
        void import("./geotechWorker").then(({ handle }) =>
          // yield once so that the caller's state update lands before a long synchronous solve
          setTimeout(() => handle({ ...req, id }, (reply) => this.reply(reply)), 0),
        );
    });
  }

  /** Rejects every open request with `Cancelled` and drops the worker (a later request starts a new one). */
  cancel(): void {
    this.worker?.terminate();
    this.worker = null;
    this.failAll(new Cancelled());
  }
}

export class GeotechSolver {
  private readonly solveChannel = new Channel();
  private readonly pofChannel = new Channel();

  /** Solves a section; the duration of the worker is recorded as `pitstudio:geotech:solve`. */
  async solve(doc: unknown): Promise<{ analysis: Analysis; ms: number }> {
    const start = performance.now();
    const { result, ms } = await this.solveChannel.send({ op: "solve", doc });
    measure(SOLVE_MEASURE, start, ms);
    durations.solve.push(ms);
    expose();
    return { analysis: result as Analysis, ms };
  }

  /** Runs the live PoF on its own worker; `cancelPof()` stops it. The duration is recorded as `pitstudio:geotech:pof`. */
  async pof(
    doc: unknown,
    options: Pick<PofOptions, "n" | "candidates" | "seed" | "collectMinima">,
    onProgress?: (done: number, total: number) => void,
  ): Promise<{ pof: PofResult; ms: number }> {
    const start = performance.now();
    const { result, ms } = await this.pofChannel.send({ op: "pof", doc, options }, onProgress);
    measure(POF_MEASURE, start, ms);
    durations.pof.push(ms);
    expose();
    return { pof: result as PofResult, ms };
  }

  cancelPof(): void {
    this.pofChannel.cancel();
  }

  dispose(): void {
    this.solveChannel.cancel();
    this.pofChannel.cancel();
  }
}
