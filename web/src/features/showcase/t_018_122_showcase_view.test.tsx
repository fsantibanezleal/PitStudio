// T-018-122 [red] · FR-018-101: the case view of a ready case is a showcase. Top to bottom: one line with the question; a full-width 3D viewport with the
// controls beside it; the trained-model results; the render; the charts; then a compact "Built with" and one link "How this was computed". Nothing
// is a placeholder: no "Not yet run", no fixture label, no tier badge, parity note, lane chip, provenance chip, run chip or Reproduce block on the page,
// in English and in Spanish; every visual carries its attribution line; a layer without a published artefact is not drawn at all.
// Oracles: the layout of decision 1 and the forbidden texts of decision 2 of the brief web-showcase-2026-12-03, taken from the app's own resource
// strings (so a reworded placeholder is still caught); the fixtures are the example corpus of DC-020-05 and a replay manifest written by hand.
import { readFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { CasePage } from "~/cases/CasePage";
import { caseRegistry } from "~/cases/registry";
import { i18n } from "~/shell/i18n";
import { renderApp } from "~/test-support/render";
import { makeManifest, makeShard } from "../../../tests/support/replayFixtures";

const HERE = dirname(fileURLToPath(import.meta.url));
const EXAMPLES = resolve(HERE, "../../../../specs/020-web-knowledge/contracts/examples");
const example = (name: string) =>
  JSON.parse(readFileSync(join(EXAMPLES, `chart-series.${name}.json`), "utf-8"));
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
  licence_class: "own",
  spdx: "CC-BY-4.0",
};
const chartRecord = {
  ...base,
  id: "a1-chart",
  run_id: RUN,
  path: `assets/${RUN}/a1-chart.json`,
  kind: "chart-series",
  lane: "static",
};
const replayRecord = {
  ...base,
  id: "a1-replay-manifest",
  run_id: REPLAY_RUN,
  path: `assets/${REPLAY_RUN}/replay-manifest.json`,
  kind: "shard",
  lane: "static",
};

const resultsRecord = {
  ...base,
  id: "a1-fleet-sweep-results",
  run_id: RUN,
  path: `assets/${RUN}/results-summary.json`,
  kind: "table",
  lane: "static",
};

const shard = makeShard({
  kind: "pose",
  channels: [
    { name: "x", unit: "m", min: -100, max: 100 },
    { name: "y", unit: "m", min: -100, max: 100 },
    { name: "z", unit: "m", min: 0, max: 50 },
    { name: "loaded", unit: "1", min: 0, max: 1 },
  ],
  values: [0, 0, 1, 0, 10, 10, 1, 1],
  frames: 1,
  items: 2,
});
const replayManifest = makeManifest("pose", [shard], {
  items: 2,
  solver: { name: "minehaulsim", version: "0.1.0" },
});

function serve(artefacts: unknown[]) {
  const files: Record<string, unknown> = {
    "assets/manifest.json": { kind: "web-index", artefacts },
    // the corpus example says it is a contract fixture; the chart of a published run says what it shows
    [`assets/${RUN}/a1-chart.json`]: JSON.parse(
      JSON.stringify({ ...example("valid-kpi-link"), case: "A1", kpi: a1?.kpis[0]?.id }).replace(
        /[^"]*fixture of the contract tests, not a result/g,
        "Calibrated synthetic fleet sweep",
      ),
    ),
    [`assets/${REPLAY_RUN}/replay-manifest.json`]: replayManifest,
    [`assets/${RUN}/results-summary.json`]: {
      title: "A1 fleet sweep",
      label: "calibrated synthetic",
      verdict: "ok",
      methods: [a1?.methods[0]],
      headline: [{ name: "Throughput", value: 1, unit: "t/h" }],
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

// the page loads its chunks (charts, the 3D view) and reads six files: allow for a loaded machine
vi.setConfig({ testTimeout: 60000 });

afterEach(() => vi.unstubAllGlobals());

const FORBIDDEN_KEYS = [
  "cases:notYetRun",
  "cases:tier.t0",
  "cases:tier.t1",
  "cases:tier.t2",
  "cases:tier.label",
  "cases:lane.live",
  "cases:lane.replay",
  "cases:lane.static",
  "cases:reproduce.title",
  "cases:builtWith.plannedSentence",
  "cases:engine.notice.noBackend",
  "cases:engine.notice.parity",
];
const FORBIDDEN_WORDS = [/fixture/i, /parity/i, /paridad/i, /provenance/i, /procedencia/i];

async function open(lang: "en" | "es") {
  serve([chartRecord, replayRecord, resultsRecord]);
  await renderApp(<CasePage id="A1" />, { lang, route: "/app/A1/" });
  await waitFor(() => expect(screen.getByTestId("showcase-stage")).toBeTruthy(), { timeout: 20000 });
  await waitFor(() => expect(document.querySelector("[data-chart-series]")).toBeTruthy(), { timeout: 20000 });
}

describe("FR-018-101 · the order of the showcase", () => {
  it("FR-018-101 · question, then the viewport with its controls beside it, then the charts, then Built with and one link to How this was computed", async () => {
    await open("en");
    const order = [
      "case-question",
      "showcase-viewport",
      "showcase-controls",
      "showcase-charts",
      "built-with-used",
      "how-computed",
    ].map((id) => screen.getByTestId(id));
    for (let i = 1; i < order.length; i++) {
      const before = order[i - 1] as HTMLElement;
      const after = order[i] as HTMLElement;
      expect(before.compareDocumentPosition(after) & Node.DOCUMENT_POSITION_FOLLOWING, `${i}`).toBeTruthy();
    }
    const stage = screen.getByTestId("showcase-stage");
    expect(stage.contains(screen.getByTestId("showcase-viewport"))).toBe(true);
    expect(stage.contains(screen.getByTestId("showcase-controls"))).toBe(true);
    const links = [...document.querySelectorAll('a[href="/knowledge/cases/A1/"]')];
    expect(links).toHaveLength(1);
  });

  it("FR-018-101 · a layer without a published artefact is not drawn: no model-results section and no render section for A1", async () => {
    await open("en");
    expect(screen.queryByTestId("showcase-models")).toBeNull();
    expect(screen.queryByTestId("showcase-render")).toBeNull();
    expect(screen.queryByTestId("scene-render")).toBeNull();
  });

  it("FR-018-101 · the clock exists once, because a replay of the case is time-driven", async () => {
    await open("en");
    expect(screen.getAllByTestId("sim-clock")).toHaveLength(1);
    expect(screen.getByTestId("showcase-controls").contains(screen.getByTestId("sim-clock"))).toBe(true);
    expect(screen.getAllByRole("slider")).toHaveLength(1);
  });
});

describe.each(["en", "es"] as const)("FR-018-101 · no placeholder on a ready case (%s)", (lang) => {
  it(`FR-018-101 · none of the placeholder, badge, parity or provenance texts is on the page (${lang})`, async () => {
    await open(lang);
    const page = (document.querySelector("article") as HTMLElement).textContent ?? "";
    for (const key of FORBIDDEN_KEYS) {
      const text = i18n.t(key, { lng: lang, defaultValue: "" });
      if (text.length > 3) expect(page, key).not.toContain(text);
    }
    for (const word of FORBIDDEN_WORDS) expect(page).not.toMatch(word);
    expect(
      document.querySelector(
        '[data-testid="tier-badge"], [data-testid="lane-badge"], [data-testid="provenance-chip"]',
      ),
    ).toBeNull();
    expect(
      document.querySelector('[data-testid="kpis-not-run"], [data-testid="kpi-panel"], [data-command]'),
    ).toBeNull();
  });

  it(`FR-018-101 · every visual carries its attribution line (${lang})`, async () => {
    await open(lang);
    const visuals = [...document.querySelectorAll("[data-visual]")];
    expect(visuals.length).toBeGreaterThan(0);
    for (const v of visuals) {
      expect(v.querySelector("[data-producer]"), v.getAttribute("data-visual") ?? "").not.toBeNull();
      expect((v.querySelector("[data-producer]")?.textContent ?? "").length).toBeGreaterThan(10);
    }
  });
});
