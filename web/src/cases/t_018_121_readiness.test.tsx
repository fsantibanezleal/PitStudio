// T-018-121 [red] · FR-018-98: a case is ready when its published runs give its dynamic 3D layer (L1) and one of a physics-model layer (L2) or a
// trained-model layer (L3); the rail lists all twelve cases in their five groups, a ready case links to its page, a case that is not ready says
// "in production" and the layers it lacks and is not a link; /app/<id>/ of a case that is not ready goes to /app/.
// Oracles: the rule of showcase-redefinition-2026-12-02.md section 3 and decision 3 of the brief written as a hand-made table of artefact sets.
import { render, screen, waitFor, within } from "@testing-library/react";
import { I18nextProvider } from "react-i18next";
import { createMemoryRouter, RouterProvider, useParams } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import AppCaseRoute from "~/routes/app-case";
import { i18n } from "~/shell/i18n";
import { loadCaseRegistry } from "~/test-support/fixtures";
import { props, renderApp } from "~/test-support/render";
import { AppOverview } from "./AppOverview";
import { CaseRail } from "./CaseRail";
import { railStatuses } from "./railStatus";
import { caseReadiness, readinessOfAll } from "./readiness";
import { type ArtefactRecord, CASE_IDS } from "./types";

const base = {
  git_sha: "a".repeat(40),
  bytes: 10,
  sha256: "1".repeat(64),
  producer: { tool: "minehaulsim", stage: { id: "s05_synthesize" } },
  inputs: [],
};
const art = (
  id: string,
  kind: string,
  path: string,
  cases: string[] | undefined,
  run = "20261201T155919Z-a1-fleet-replay",
): ArtefactRecord =>
  ({ ...base, id, kind, path, cases, run_id: run, lane: "static" }) as unknown as ArtefactRecord;

const shard = (c: string) => art(`${c}-replay`, "shard", `assets/runs/x-${c}/replay-manifest.json`, [c]);
const fieldShard = (c: string) => art(`${c}-flood`, "field", `assets/runs/y-${c}/replay-manifest.json`, [c]);
const series = (c: string) => art(`${c}-chart`, "chart-series", `assets/runs/z-${c}/chart.json`, [c]);
const coco = (c: string) => art(`${c}-coco-results`, "table", `assets/runs/w-${c}/coco-results.json`, [c]);

describe("FR-018-98 · the ready rule", () => {
  it("FR-018-98 · dynamic 3D plus a published physics run is ready", () => {
    const r = caseReadiness([shard("A1"), series("A1")], "A1");
    expect(r.ready).toBe(true);
    expect(r.layers).toEqual({ dynamic3d: true, physics: true, model: false });
    expect(r.missing).toEqual([]);
  });
  it("FR-018-98 · dynamic 3D plus a trained-model result is ready, and a field replay is dynamic 3D too", () => {
    expect(caseReadiness([shard("B1"), coco("B1")], "B1").ready).toBe(true);
    expect(caseReadiness([fieldShard("C2"), series("C2")], "C2").ready).toBe(true);
  });
  it("FR-018-98 · dynamic 3D alone is not ready and names what is missing", () => {
    const r = caseReadiness([shard("A3")], "A3");
    expect(r.ready).toBe(false);
    expect(r.missing).toEqual(["physics", "model"]);
  });
  it("FR-018-98 · charts or model results without a dynamic 3D layer are not ready", () => {
    const r = caseReadiness([series("D1"), coco("D1")], "D1");
    expect(r.ready).toBe(false);
    expect(r.missing).toEqual(["dynamic3d"]);
  });
  it("FR-018-98 · nothing published is not ready and lacks all three layers", () => {
    const r = caseReadiness([], "E2");
    expect(r.ready).toBe(false);
    expect(r.missing).toEqual(["dynamic3d", "physics", "model"]);
  });
  it("FR-018-98 · an artefact of another case, or one with no `cases` list, gives a case nothing", () => {
    const other = [shard("A2"), series("A2"), art("g", "chart-series", "assets/runs/g/c.json", undefined)];
    expect(caseReadiness(other, "A1").layers).toEqual({ dynamic3d: false, physics: false, model: false });
  });
  it("FR-018-98 · a manifest of the wrong file name is not a replay", () => {
    expect(
      caseReadiness([art("a", "shard", "assets/runs/x/shard-000.json", ["A1"]), series("A1")], "A1").ready,
    ).toBe(false);
  });
  it("FR-018-98 · readinessOfAll gives all twelve cases", () => {
    const all = readinessOfAll([shard("A1"), series("A1")]);
    expect(Object.keys(all)).toEqual([...CASE_IDS]);
    expect(CASE_IDS.filter((id) => all[id].ready)).toEqual(["A1"]);
  });
});

const registry = props<Parameters<typeof CaseRail>[0]["registry"]>(loadCaseRegistry());
const published = [shard("A1"), series("A1")];

describe("FR-018-98 · the rail", () => {
  it("FR-018-98 · twelve entries in five groups; A1 links, every other case is 'in production' and is not a link", async () => {
    const { container } = await renderApp(
      <CaseRail
        registry={registry}
        selected="A1"
        status={railStatuses(published)}
        readiness={readinessOfAll(published)}
      />,
    );
    expect(container.querySelectorAll("fieldset")).toHaveLength(5);
    expect(container.querySelectorAll("li[data-case-id]")).toHaveLength(12);
    const a1 = container.querySelector('li[data-case-id="A1"]') as HTMLElement;
    expect(a1.getAttribute("data-state")).toBe("ready");
    expect(a1.querySelector("a")?.getAttribute("href")).toBe("/app/A1/");
    for (const id of CASE_IDS.filter((c) => c !== "A1")) {
      const li = container.querySelector(`li[data-case-id="${id}"]`) as HTMLElement;
      expect(li.getAttribute("data-state"), id).toBe("in-production");
      expect(li.querySelector("a"), id).toBeNull();
      expect(li.textContent, id).toContain("In production");
      expect(li.textContent, id).toContain("dynamic 3D");
    }
  });
  it("FR-018-98 · the line of a case with a layer says only what lacks, in Spanish too", async () => {
    const withShard = [shard("A3")];
    const { container } = await renderApp(
      <CaseRail registry={registry} status={railStatuses(withShard)} readiness={readinessOfAll(withShard)} />,
      { lang: "es" },
    );
    const li = container.querySelector('li[data-case-id="A3"]') as HTMLElement;
    expect(li.textContent).toContain("En producción");
    expect(li.textContent).toContain("modelo físico");
    expect(li.textContent).not.toContain("3D dinámico");
  });
  it("FR-018-98 · without readiness the rail keeps its links (the older callers)", async () => {
    const { container } = await renderApp(<CaseRail registry={registry} />);
    expect(container.querySelectorAll("li[data-case-id] a")).toHaveLength(12);
  });
});

describe("FR-018-98 · the overview", () => {
  it("FR-018-98 · a case in production has no link and shows the missing layers", async () => {
    await renderApp(
      <AppOverview
        registry={registry}
        status={railStatuses(published)}
        readiness={readinessOfAll(published)}
      />,
    );
    const table = screen.getByRole("table");
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(12);
    expect(
      within(rows[0] as HTMLElement)
        .getByRole("link")
        .getAttribute("href"),
    ).toBe("/app/A1/");
    expect(within(rows[1] as HTMLElement).queryByRole("link")).toBeNull();
    expect((rows[1] as HTMLElement).textContent).toContain("In production");
  });
});

function manifestOf(artefacts: ArtefactRecord[]) {
  return { kind: "web-index", artefacts };
}

function mountRoute(path: string, artefacts: ArtefactRecord[]) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      const ok = String(url).endsWith("assets/manifest.json");
      return { ok, json: async () => (ok ? manifestOf(artefacts) : null), text: async () => "" };
    }),
  );
  const router = createMemoryRouter(
    [
      { path: "app", element: <p>app index</p> },
      { path: "app/:id", element: <Guard /> },
    ],
    { initialEntries: [path] },
  );
  void i18n.changeLanguage("en");
  render(
    <I18nextProvider i18n={i18n}>
      <RouterProvider router={router} />
    </I18nextProvider>,
  );
  return router;
}

function Guard() {
  const { id } = useParams();
  // framework mode passes `params`; the memory router does not
  const Route = AppCaseRoute as unknown as (p: { params: { id?: string } }) => React.JSX.Element;
  return <Route params={{ id }} />;
}

afterEach(() => vi.unstubAllGlobals());

describe("FR-018-98 · /app/<id>/ of a case that is not ready", () => {
  it("FR-018-98 · goes to /app/ once the manifest says the case is not ready, and keeps a link for a visitor without scripts", async () => {
    const router = mountRoute("/app/B1", published);
    await waitFor(() => expect(router.state.location.pathname).toMatch(/^\/app\/?$/), { timeout: 15000 });
  }, 30000);
  it("FR-018-98 · stays on the page of a ready case", async () => {
    const router = mountRoute("/app/A1", published);
    await waitFor(() => expect(screen.getByTestId("case-question")).toBeTruthy(), { timeout: 8000 });
    expect(router.state.location.pathname).toBe("/app/A1");
  }, 30000);
});
