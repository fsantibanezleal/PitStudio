// Entry of the ML engines' module worker (FR-018-36): `new Worker(new URL("./worker.ts", import.meta.url), { type: "module" })`, see mlWorker.ts.
import { createMlBackend } from "./backend";
import { loadOrt } from "./ort";
import { attachMlWorker, type WorkerScope } from "./workerHost";

attachMlWorker(self as unknown as WorkerScope, {
  createBackend: (engine, init) =>
    createMlBackend(engine, {
      catalogue: { urlOf: (id) => init.catalogue[id] },
      runtime: () => loadOrt({ runtimeBase: init.runtimeBase }),
    }),
});
