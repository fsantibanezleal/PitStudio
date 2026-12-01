// FR-018-63 · FR-010-04 · FR-010-05 · FR-010-10: the C1 workbench in the Simulate tab. The browser flows (the worker, the hostile controls on
// the built page, the lane gates) are the locked end-to-end tests web/e2e/c1-simulate.spec.ts and c1-lane-gates.spec.ts; this file holds
// the same contract at unit level, with the published run and the parity report served by a fetch double and the section engine running
// on the page thread (jsdom has no module worker).
//
// Oracles (independent of the code under test): the texts of FR-010-04 and FR-010-05; the ranges of FR-010-07; the published section
// charts of the run c1-wall-sections read from disk.

import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { renderApp } from "~/test-support/render";
import { GeotechSolver } from "./solverClient";
import { C1GeotechPanel } from "./Workbench";

const RUN = "20261124T032001Z-c1-wall-sections";
// the tests run from web/ (the jsdom environment has no file URL for this module)
const PUBLIC = resolve(process.cwd(), "public");
const parity = readFileSync(resolve(PUBLIC, "assets/c1-workbench-parity.json"), "utf-8");

function manifest() {
  const artefacts = ["s1", "s2", "s3"].map((k) => ({
    id: `c1-wall-${k}-section`,
    run_id: RUN,
    git_sha: "0".repeat(40),
    path: `assets/${RUN}/charts/c1-wall-${k}-section.json`,
    kind: "chart-series",
    lane: "static",
    producer: { tool: "pitstudio" },
    cases: ["C1"],
  }));
  return JSON.stringify({ kind: "web-index", artefacts });
}

function serve(opts: { parity?: boolean } = {}) {
  const fetchDouble = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    const path = url.replace(/^\/?/, "");
    if (path.endsWith("assets/c1-workbench-parity.json"))
      return opts.parity === false
        ? new Response("", { status: 404 })
        : new Response(parity, { status: 200 });
    if (path.endsWith("assets/manifest.json")) return new Response(manifest(), { status: 200 });
    if (path.includes(`assets/${RUN}/charts/`))
      return new Response(readFileSync(resolve(PUBLIC, path), "utf-8"), { status: 200 });
    return new Response("", { status: 404 });
  });
  vi.stubGlobal("fetch", fetchDouble);
  return fetchDouble;
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("the C1 workbench (spec 010)", () => {
  it("FR-018-63 · without a passing parity report of the section engine the lane stays precomputed, with the notice, and nothing is solved", async () => {
    serve({ parity: false });
    const solve = vi.spyOn(GeotechSolver.prototype, "solve");
    await renderApp(<C1GeotechPanel tier="t2" />);
    await waitFor(() => expect(screen.getByTestId("lane-badge").getAttribute("data-lane")).toBe("replay"));
    await waitFor(() => expect(screen.getByTestId("engine-notice")).toBeTruthy());
    expect(screen.queryByTestId("c1-workbench")).toBeNull();
    expect(solve).not.toHaveBeenCalled();
  });

  it("FR-018-63 · on T0 nothing is computed even with a passing report", async () => {
    serve();
    const solve = vi.spyOn(GeotechSolver.prototype, "solve");
    await renderApp(<C1GeotechPanel tier="t0" />);
    await waitFor(() => expect(screen.getByTestId("lane-badge").getAttribute("data-lane")).toBe("replay"));
    expect(screen.queryByTestId("c1-workbench")).toBeNull();
    expect(solve).not.toHaveBeenCalled();
  });

  it("FR-010-05 · the live workbench labels every output, opens with empty UNVERIFIED acceptance levels and keeps the last valid section on a hostile value", {
    timeout: 120_000,
  }, async () => {
    serve();
    const solve = vi.spyOn(GeotechSolver.prototype, "solve");
    await renderApp(<C1GeotechPanel tier="t2" />);
    const bishop = await screen.findByTestId("c1-fos-bishop", {}, { timeout: 100_000 });
    await waitFor(() => expect(bishop.textContent).toMatch(/^\d+\.\d\d$/), { timeout: 100_000 });
    expect(screen.getByRole("region", { name: "Slope section" })).toBeTruthy();
    expect(screen.getByTestId("lane-badge").getAttribute("data-lane")).toBe("live");
    // FR-010-04: the label of the live PoF; FR-010-05: the disclaimer next to the four outputs
    await waitFor(() => expect(screen.getByTestId("c1-pof-live").textContent).toMatch(/\d/), {
      timeout: 100_000,
    });
    expect(screen.getByText("PoF over the 64 most critical surfaces of the mean case")).toBeTruthy();
    expect(screen.getAllByText("Educational, not design software").length).toBeGreaterThanOrEqual(4);
    // FR-010-05: six acceptance levels, empty, flagged UNVERIFIED and configurable
    for (const scale of ["bench", "inter-ramp", "overall"])
      for (const measure of ["fos", "pof"]) {
        const group = screen.getByTestId(`c1-acceptance-${scale}-${measure}`);
        expect(group.textContent).toContain("UNVERIFIED");
        expect(group.textContent?.toLowerCase()).toContain("configurable");
        expect((group.querySelector("input") as HTMLInputElement).value).toBe("");
      }
    // no baked PoF is published in this run: the page says so and shows no number
    expect(screen.getByTestId("c1-pof-baked").textContent).toMatch(/not run/i);
    // FR-010-10: a hostile cohesion shows the range and the unit, keeps the section and sends nothing
    const before = bishop.textContent;
    const calls = solve.mock.calls.length;
    const cohesion = screen.getByRole("spinbutton", { name: "Cohesion c′ (kPa)" }) as HTMLInputElement;
    fireEvent.change(cohesion, { target: { value: "-1" } });
    fireEvent.blur(cohesion);
    const hint = screen.getByTestId("c1-hint-cohesion");
    expect(hint.textContent).toContain("[0, 100000]");
    expect(hint.textContent).toContain("kPa");
    expect(cohesion.value).toBe("150");
    expect(screen.getByTestId("c1-fos-bishop").textContent).toBe(before);
    expect(solve.mock.calls.length).toBe(calls);
    // a valid value clears the hint and sends one request
    fireEvent.change(cohesion, { target: { value: "170" } });
    fireEvent.blur(cohesion);
    await waitFor(() => expect(solve.mock.calls.length).toBe(calls + 1));
    expect(screen.getByTestId("c1-hint-cohesion").textContent).toBe("");
  });
});
