// T-018-115 [red] · FR-018-02 FR-018-09 FR-018-88 FR-018-89 FR-018-90 FR-018-91: the App, its rail with status, the overview, the
// Knowledge sub-navigation and the redirect of an old URL. Oracles: counts and dates computed by hand from the records below.
import { screen, within } from "@testing-library/react";
import { Route, Routes, useLocation } from "react-router";
import { describe, expect, it } from "vitest";
import { shellConfig } from "~/app/config";
import { AppOverview } from "~/cases/AppOverview";
import { CaseRail } from "~/cases/CaseRail";
import { railStatuses } from "~/cases/railStatus";
import type { ArtefactRecord } from "~/cases/types";
import { KnowledgeNav } from "~/shell/KnowledgeNav";
import { LegacyRedirect } from "~/shell/LegacyRedirect";
import { loadCaseRegistry } from "~/test-support/fixtures";
import { props, renderApp } from "~/test-support/render";

const registry = loadCaseRegistry();

function rec(id: string, run: string, cases: string[]): ArtefactRecord {
  return props<ArtefactRecord>({
    id,
    run_id: run,
    git_sha: "a".repeat(40),
    path: `assets/${run}/${id}.json`,
    bytes: 10,
    sha256: "1".repeat(64),
    kind: "table",
    producer: { tool: "pitstudio", stage: { id: "s05_synthesize" } },
    inputs: [],
    cases,
    lane: "static",
  });
}
const artefacts = [
  rec("a1-fleet-sweep-results", "20261125T012717Z-a1-fleet-sweep", ["A1"]),
  rec("a1-queue-vs-fleet", "20261125T012717Z-a1-fleet-sweep", ["A1"]),
  rec("a1-scene-results", "20261122T062641Z-a1-scene-bingham", ["A1"]),
  rec("b2-sdg-results", "20261201T051646Z-b2-sdg-gallery", ["B2"]),
  rec("c2-chart-only", "20261125T035023Z-c2-cpu-40m", ["C2"]),
];

describe("FR-018-89 · railStatuses", () => {
  const status = railStatuses(artefacts);
  it("FR-018-89 · counts the runs with a published result and takes the date of the latest of them", () => {
    expect(status.A1).toEqual({ results: 2, latest: "2026-11-25" });
    expect(status.B2).toEqual({ results: 1, latest: "2026-12-01" });
  });
  it("FR-018-89 · a case with no result is not run and has no date", () => {
    expect(status.C2).toEqual({ results: 0, latest: null });
    expect(status.E1).toEqual({ results: 0, latest: null });
  });
});

describe("FR-018-02, FR-018-89 · the rail", () => {
  it("FR-018-02 · every entry links to /app/<id>/ and the open case is aria-current", async () => {
    const { container } = await renderApp(<CaseRail registry={props(registry)} selected="A3" />);
    const items = [...container.querySelectorAll<HTMLElement>("li[data-case-id]")];
    expect(items).toHaveLength(12);
    for (const li of items) {
      const id = li.dataset.caseId as string;
      const link = within(li).getByRole("link");
      expect(link.getAttribute("href")).toBe(`/app/${id}/`);
      expect(link.getAttribute("aria-current")).toBe(id === "A3" ? "page" : null);
    }
  });

  it("FR-018-89 · each entry says what is ready with the date of the latest run, in English", async () => {
    const { container } = await renderApp(
      <CaseRail registry={props(registry)} status={railStatuses(artefacts)} />,
    );
    const text = (id: string) => container.querySelector(`li[data-case-id="${id}"]`)?.textContent ?? "";
    expect(text("A1")).toContain("2 results");
    expect(text("A1")).toContain("2026-11-25");
    expect(text("B2")).toContain("1 result");
    expect(text("B2")).not.toContain("1 results");
    expect(text("C2")).toContain("Not yet run");
    expect(text("C2")).not.toMatch(/\d{4}-\d{2}-\d{2}/);
  });

  it("FR-018-89 · and in Spanish", async () => {
    const { container } = await renderApp(
      <CaseRail registry={props(registry)} status={railStatuses(artefacts)} />,
      { lang: "es" },
    );
    const text = (id: string) => container.querySelector(`li[data-case-id="${id}"]`)?.textContent ?? "";
    expect(text("A1")).toContain("2 resultados");
    expect(text("B2")).toContain("1 resultado");
    expect(text("B2")).not.toContain("1 resultados");
    expect(text("C2")).toContain("Sin ejecutar");
  });
});

describe("FR-018-09 · the overview table", () => {
  it("FR-018-09 · one row per case with its status, each linking to /app/<id>/", async () => {
    const { container } = await renderApp(
      <AppOverview registry={props(registry)} status={railStatuses(artefacts)} />,
    );
    const table = container.querySelector("table[data-table='app-overview']") as HTMLElement;
    const rows = [...table.querySelectorAll<HTMLElement>("tbody tr[data-case-id]")];
    expect(rows).toHaveLength(12);
    const a1 = rows.find((r) => r.dataset.caseId === "A1") as HTMLElement;
    expect(within(a1).getByRole("link").getAttribute("href")).toBe("/app/A1/");
    expect(a1.textContent).toContain("2 results");
    expect(a1.textContent).toContain("2026-11-25");
    const e1 = rows.find((r) => r.dataset.caseId === "E1") as HTMLElement;
    expect(e1.textContent).toContain("Not yet run");
    expect(table.querySelectorAll("th[scope='col']").length).toBeGreaterThanOrEqual(4);
  });
});

describe("FR-018-91 · the navigation", () => {
  it("FR-018-91 · the top navigation has exactly three entries: Introduction, App, Knowledge", () => {
    expect(shellConfig.routes.map((r) => r.path)).toEqual(["/", "/app", "/knowledge"]);
  });

  it("FR-018-91 · the Knowledge sub-navigation lists Reference, Theory, Methods, Results and Studio", async () => {
    await renderApp(<KnowledgeNav />, { route: "/knowledge/theory/" });
    const nav = screen.getByRole("navigation", { name: /knowledge/i });
    const links = within(nav).getAllByRole("link");
    expect(links.map((l) => l.getAttribute("href"))).toEqual([
      "/knowledge/",
      "/knowledge/theory/",
      "/knowledge/methods/",
      "/knowledge/results/",
      "/knowledge/studio/",
    ]);
    expect(links.map((l) => l.textContent)).toEqual(["Reference", "Theory", "Methods", "Results", "Studio"]);
    expect(links[1]?.getAttribute("aria-current")).toBe("page");
  });
});

describe("FR-018-90 · LegacyRedirect", () => {
  function Where() {
    const l = useLocation();
    return <p data-testid="where">{l.pathname + l.search + l.hash}</p>;
  }
  const tree = (
    <Routes>
      <Route path="/cases/*" element={<LegacyRedirect />} />
      <Route path="/studio/*" element={<LegacyRedirect />} />
      <Route path="*" element={<Where />} />
    </Routes>
  );

  it("FR-018-90 · /cases/A3/?tab=charts lands on /app/A3/ with its query", async () => {
    await renderApp(tree, { route: "/cases/A3/?tab=charts" });
    expect((await screen.findByTestId("where")).textContent).toBe("/app/A3/?tab=charts");
  });

  it("FR-018-90 · a studio run lands under Knowledge and keeps the fragment", async () => {
    await renderApp(tree, { route: "/studio/runs/x1/#a" });
    expect((await screen.findByTestId("where")).textContent).toBe("/knowledge/studio/runs/x1/#a");
  });
});
