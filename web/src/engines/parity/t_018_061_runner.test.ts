// @vitest-environment node
//
// T-018-061 (Rapier half, polish 3) · FR-018-54: the browser parity runner installs `window.__pitstudio.parity` and judges a traffic fixture by the snapshot hash
// of every vector against its golden. Oracle: the Node goldens of the fixture web/tests/fixtures/parity/traffic (a vector whose golden is altered by one hex digit must
// be counted as a mismatch, an unknown engine and a malformed fixture are refused), and the hook contract of web/e2e/support/parity.ts.
import { describe, expect, it } from "vitest";
import { loadParityFixtures } from "~/test-support/parity-fixtures";
import { installParityRunner, runParity } from "./runner";

const fixture = loadParityFixtures("traffic").find((f) => f.function === "simulate");

describe("installParityRunner", () => {
  it("FR-018-54 · sets window.__pitstudio.parity with ready last, keeps the other hooks, and exposes run and trafficHash", () => {
    const target: { __pitstudio?: Record<string, unknown> } = { __pitstudio: { other: 1 } };
    const hooks = installParityRunner(target);
    expect(hooks.ready).toBe(true);
    expect(target.__pitstudio?.other).toBe(1);
    const parity = target.__pitstudio?.parity as typeof hooks;
    expect(parity.run).toBeTypeOf("function");
    expect(parity.trafficHash).toBeTypeOf("function");
  });
});

describe("runParity", () => {
  it("FR-018-54 · a traffic fixture whose goldens are the Node hashes passes with zero mismatches", async () => {
    expect(fixture).toBeDefined();
    const subset = { ...fixture, cases: (fixture?.cases ?? []).slice(0, 3) };
    const r = await runParity("traffic", subset);
    expect(r).toMatchObject({ engine: "traffic", vectors: 3, mismatches: 0, verdict: "pass" });
  }, 60_000);

  it("FR-018-54 · a golden that differs by one hex digit is a mismatch and the verdict fails, naming the vector", async () => {
    const cases = (fixture?.cases ?? []).slice(0, 2).map((c) => ({ ...c, output: { ...c.output } }));
    const hash = cases[1]?.output.snapshot_sha256 as string;
    (cases[1] as { output: Record<string, unknown> }).output.snapshot_sha256 =
      (hash.startsWith("0") ? "1" : "0") + hash.slice(1);
    const r = await runParity("traffic", { ...fixture, cases });
    expect(r.vectors).toBe(2);
    expect(r.mismatches).toBe(1);
    expect(r.verdict).toBe("fail");
    expect(r.details?.[0]).toContain("#1");
  }, 60_000);

  it("FR-018-67 · an empty fixture does not pass, an unknown engine and a malformed fixture are refused", async () => {
    expect((await runParity("traffic", { cases: [] })).verdict).toBe("fail");
    await expect(runParity("nope", { cases: [] })).rejects.toThrow(RangeError);
    await expect(runParity("traffic", null)).rejects.toThrow(TypeError);
    await expect(runParity("traffic", { cases: "x" })).rejects.toThrow(TypeError);
  });
});
