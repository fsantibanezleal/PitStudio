// The browser parity runner (DC-018-04, FR-018-54): the page `<base>parity/` installs `window.__pitstudio.parity`, through which the Playwright tests run a
// parity fixture of an engine in the browser and read back a verdict (web/e2e/support/parity.ts holds the contract). The runner never touches the network
// once loaded; an engine's runtime (Rapier for `traffic`) is imported on the first run that needs it, not with the page (FR-018-33).
import { simulate, trafficHash } from "../traffic/simulate";

export interface ParityResult {
  engine: string;
  fixture: string;
  vectors: number;
  mismatches: number;
  verdict: "pass" | "fail";
  maxError: Record<string, number>;
  details?: string[];
}

interface FixtureShape {
  file?: string;
  engine?: string;
  fixture?: string;
  cases: Array<{ name?: string; input: unknown; output: Record<string, unknown> }>;
}

const MAX_DETAILS = 20;

/** Runs every vector of a rigid-body-hash fixture and counts the vectors whose snapshot hash or step count differs from the Node golden. */
async function runTraffic(fixture: FixtureShape): Promise<ParityResult> {
  const details: string[] = [];
  let mismatches = 0;
  for (const [i, v] of fixture.cases.entries()) {
    const got = await simulate(v.input);
    const want = v.output;
    if (got.snapshot_sha256 !== want.snapshot_sha256 || got.steps !== want.steps) {
      mismatches++;
      if (details.length < MAX_DETAILS)
        details.push(
          `#${i} ${v.name ?? ""}: hash ${got.snapshot_sha256} against golden ${String(want.snapshot_sha256)}`,
        );
    }
  }
  return {
    engine: "traffic",
    fixture: fixture.file ?? `${fixture.engine ?? "traffic"}/${fixture.fixture ?? ""}`,
    vectors: fixture.cases.length,
    mismatches,
    verdict: mismatches === 0 && fixture.cases.length > 0 ? "pass" : "fail",
    maxError: { hash_mismatches: mismatches },
    ...(details.length > 0 ? { details } : {}),
  };
}

export async function runParity(engine: string, fixture: unknown): Promise<ParityResult> {
  if (typeof fixture !== "object" || fixture === null || !Array.isArray((fixture as FixtureShape).cases))
    throw new TypeError("a parity fixture is an object with a `cases` array");
  if (engine === "traffic") return runTraffic(fixture as FixtureShape);
  throw new RangeError(`no browser parity runner for engine ${JSON.stringify(engine)}`);
}

export interface ParityHooks {
  ready: boolean;
  run(engine: string, fixture: unknown): Promise<ParityResult>;
  trafficHash(args: unknown): Promise<string>;
}

/** Puts the hooks on `target.__pitstudio.parity`; `ready` is the last thing set. */
export function installParityRunner(target: { __pitstudio?: Record<string, unknown> }): ParityHooks {
  const hooks: ParityHooks = { ready: false, run: runParity, trafficHash };
  target.__pitstudio = { ...(target.__pitstudio ?? {}), parity: hooks };
  hooks.ready = true;
  return hooks;
}
