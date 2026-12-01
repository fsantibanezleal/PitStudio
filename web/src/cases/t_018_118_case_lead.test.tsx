// T-018-118 [red] · FR-018-94 FR-018-11 FR-018-12: a case view leads with what the case answers and its visual results. Owner, 2026-12-01:
// the structure was "useless and confusing"; every case view must lead with the question and the visuals (the 3D pit, the published
// charts and maps, the models compared with their scores), and the tool lists come after them.
// Oracle: the order of FR-018-94 written by hand: question, scene (lead), tabs with the charts first (main), published results, Built with,
// footer (Reproduce).
import { screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { parseTabParam } from "~/shell/tabParam";
import { loadCaseRegistry } from "~/test-support/fixtures";
import { props, renderApp } from "~/test-support/render";
import { CaseStory } from "./BuiltWithView";
import { CASE_TAB_IDS } from "./CasePage";
import { caseEntry } from "./types";

const RUN = "20261125T012717Z-a1-fleet-sweep";
const summary = {
  title: "A1 fleet sweep",
  label: "calibrated synthetic",
  verdict: "ok",
  methods: [],
  headline: [{ name: "Throughput", value: 1, unit: "t/h" }],
  rows: [],
};
const artefacts = [
  {
    id: "a1-fleet-sweep-results",
    run_id: RUN,
    git_sha: "a".repeat(40),
    path: `assets/${RUN}/results-summary.json`,
    bytes: 10,
    sha256: "1".repeat(64),
    kind: "table",
    producer: { tool: "minehaulsim", stage: { id: "s05_synthesize" } },
    inputs: [],
    cases: ["A1"],
    lane: "static",
  },
];

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("FR-018-94 · the order of a case view", () => {
  it("FR-018-94 · question, scene, tabs, published results, Built with, footer: in that order", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => ({
        ok: String(url).includes("results-summary.json"),
        json: async () => summary,
      })),
    );
    const entry = caseEntry(props(loadCaseRegistry()), "A1");
    await renderApp(
      <CaseStory
        caseId="A1"
        entry={props(entry)}
        artefacts={props(artefacts)}
        ready
        lead={<div data-testid="lead" />}
        footer={<div data-testid="footer" />}
      >
        <div data-testid="main" />
      </CaseStory>,
    );
    await waitFor(() => expect(screen.getByTestId("published-results")).toBeTruthy());
    const order = ["case-question", "lead", "main", "published-results", "built-with", "footer"].map((id) =>
      screen.getByTestId(id),
    );
    for (let i = 1; i < order.length; i++) {
      const before = order[i - 1] as HTMLElement;
      const after = order[i] as HTMLElement;
      expect(before.compareDocumentPosition(after) & Node.DOCUMENT_POSITION_FOLLOWING, `${i}`).toBeTruthy();
    }
  });
});

describe("FR-018-11, FR-018-12 · the tabs", () => {
  it("FR-018-11 · the tabs are Charts, Simulate, Replay and Context; the Scene is above them, not a tab", () => {
    expect([...CASE_TAB_IDS]).toEqual(["charts", "simulate", "replay", "context"]);
  });
  it("FR-018-12 · the Charts tab opens by default, an unknown tab value falls back to it, and ?tab=scene too", () => {
    expect(parseTabParam("", CASE_TAB_IDS)).toBe("charts");
    expect(parseTabParam("?tab=nope", CASE_TAB_IDS)).toBe("charts");
    expect(parseTabParam("?tab=scene", CASE_TAB_IDS)).toBe("charts");
    expect(parseTabParam("?tab=replay", CASE_TAB_IDS)).toBe("replay");
  });
});
