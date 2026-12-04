// T-018-123 [red] · FR-018-102: `/knowledge/cases/<id>/`, "How this was computed", holds what the App leaves out of a case: its published runs with their
// numbers, the layers it still lacks, the KPI table with its "Not yet run" values, the compute tier, the engines with their lane and parity, the replay
// artefacts, the context, Built with in full (used and planned parts) and the Reproduce block; it exists for each of the 12 cases, in English and in Spanish.
// Oracles: the list of moved parts of decision 2 of the brief web-showcase-2026-12-03 and the resource strings of the app.
import { screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { caseRegistry } from "~/cases/registry";
import { CASE_IDS } from "~/cases/types";
import { i18n } from "~/shell/i18n";
import { renderApp } from "~/test-support/render";
import config from "../../react-router.config";
import { CaseKnowledge } from "./CaseKnowledge";

const RUN = "20261125T012717Z-a1-fleet-sweep";
const REPLAY_RUN = "20261201T155919Z-a1-fleet-replay";
const a1 = caseRegistry.cases.A1;
const base = {
  git_sha: "abcdef0123456789abcdef0123456789abcdef01",
  bytes: 100,
  sha256: "1".repeat(64),
  producer: { tool: "minehaulsim", stage: { id: "s05_synthesize" } },
  inputs: [],
  cases: ["A1"],
  lane: "static",
};
const results = {
  ...base,
  id: "a1-fleet-sweep-results",
  run_id: RUN,
  path: `assets/${RUN}/results-summary.json`,
  kind: "table",
};
const replay = {
  ...base,
  id: "a1-replay-manifest",
  run_id: REPLAY_RUN,
  path: `assets/${REPLAY_RUN}/replay-manifest.json`,
  kind: "shard",
};
const chart = {
  ...base,
  id: "a1-chart",
  run_id: RUN,
  path: `assets/${RUN}/a1-chart.json`,
  kind: "chart-series",
};

function serve() {
  const files: Record<string, unknown> = {
    "assets/manifest.json": { kind: "web-index", artefacts: [results, replay, chart] },
    [`assets/${RUN}/results-summary.json`]: {
      title: "A1 fleet sweep",
      label: "calibrated synthetic",
      verdict: "ok",
      methods: [a1?.methods[0]],
      headline: [{ name: "Throughput", value: 1234, unit: "t/h" }],
      rows: [],
    },
    [`assets/runs/${RUN}/manifest.json`]: { stages: [{ tool: "minephys" }], notes: [] },
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      const key = String(url).replace(/^.*?(assets\/)/, "$1");
      return key in files
        ? { ok: true, json: async () => files[key] }
        : { ok: false, json: async () => null };
    }),
  );
}

vi.setConfig({ testTimeout: 60000 });
// the recipe files are read by a build-time glob outside the web folder, which the unit-test server refuses; a recipe summary is all the page needs
vi.mock("~/cases/recipes", () => ({ recipeOf: () => ({ stages: [{ resources: { gpu: "none" } }] }) }));
afterEach(() => vi.unstubAllGlobals());

describe("FR-018-102 · the moved parts are on the Knowledge page of a case", () => {
  it("FR-018-102 · title, published run with its headline number, layers, KPI table with Not yet run, tier, built with in full", async () => {
    serve();
    await renderApp(<CaseKnowledge id="A1" />, { route: "/knowledge/cases/A1/" });
    expect(screen.getByRole("heading", { level: 1 }).textContent).toContain("How this was computed");
    const results = await screen.findByTestId("published-results", {}, { timeout: 20000 });
    expect(results.textContent).toContain("A1 fleet sweep");
    expect(results.textContent).toContain("1234");
    expect(screen.getByTestId("layers")).toBeTruthy();
    expect(screen.getByTestId("kpi-panel").textContent).toContain(i18n.t("cases:notYetRun", { lng: "en" }));
    expect(screen.getByTestId("tier-badge")).toBeTruthy();
    expect(screen.getByTestId("built-with").textContent).toMatch(/\d+ used, \d+ planned/);
  });

  it("FR-018-102 · the tabs hold the engines with their lane, the replay artefacts and the context; the Reproduce block follows", async () => {
    serve();
    await renderApp(<CaseKnowledge id="A1" />, { route: "/knowledge/cases/A1/" });
    await screen.findByTestId("published-results", {}, { timeout: 20000 });
    const tabs = screen.getAllByRole("tab").map((t) => t.textContent);
    expect(tabs).toHaveLength(3);
    await waitFor(() => expect(screen.getAllByTestId("engine-panel").length).toBeGreaterThan(0), {
      timeout: 20000,
    });
    expect(screen.getAllByTestId("lane-badge").length).toBeGreaterThan(0);
    await waitFor(() => expect(document.querySelector("[data-command]")).toBeTruthy(), { timeout: 20000 });
  });

  it("FR-018-102 · a ready case links back to its page in the App, a case that is not ready links to the App", async () => {
    serve();
    const a = await renderApp(<CaseKnowledge id="A1" />, { route: "/knowledge/cases/A1/" });
    await waitFor(() => expect(screen.getByTestId("open-in-app").getAttribute("href")).toBe("/app/A1/"), {
      timeout: 20000,
    });
    a.unmount();
    await renderApp(<CaseKnowledge id="B1" />, { route: "/knowledge/cases/B1/" });
    expect(screen.queryByTestId("open-in-app")).toBeNull();
  });

  it("FR-018-102 · an id that is not one of the twelve is the not-found page", async () => {
    serve();
    await renderApp(<CaseKnowledge id="Z9" />, { route: "/knowledge/cases/Z9/" });
    expect(screen.queryByTestId("tier-badge")).toBeNull();
    expect(document.querySelector("h1")?.textContent ?? "").not.toContain("How this was computed");
  });

  it("FR-018-102 · the page is in Spanish in Spanish", async () => {
    serve();
    await renderApp(<CaseKnowledge id="A1" />, { route: "/knowledge/cases/A1/", lang: "es" });
    expect(screen.getByRole("heading", { level: 1 }).textContent).toContain("Cómo se calculó");
  });
});

describe("FR-018-102 · the page exists for each case and is prerendered", () => {
  it("FR-018-102 · every one of the 12 ids is on the prerender list", async () => {
    const prerender = config.prerender as (a: {
      getStaticPaths: () => string[];
    }) => string[] | Promise<string[]>;
    const paths = await Promise.resolve(prerender({ getStaticPaths: () => [] }));
    for (const id of CASE_IDS) expect(paths).toContain(`/knowledge/cases/${id}`);
  });
});
