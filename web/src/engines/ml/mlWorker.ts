// The module worker of the ML engines (FR-018-36): the one place that names the worker file, so that the bundler emits it as its own chunk.
import type { WorkerLike } from "./workerBackend";

export function createMlWorker(): WorkerLike {
  return new Worker(new URL("./worker.ts", import.meta.url), { type: "module" });
}
