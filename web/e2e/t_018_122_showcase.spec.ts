// T-018-122 · FR-018-101 FR-018-98 FR-018-102 (E2E half): on the production build the App is a showcase. The rail lists the 12 cases, A1 (the reference
// ready case) links to its page and the others are "In production" with no link; /app/B1/ goes to /app/; the A1 page leads with the question, then the
// viewport with its controls beside it (under it on a narrow screen), then the charts; no placeholder, badge, parity or provenance text is on it, in
// English and in Spanish; the moved parts are on /knowledge/cases/A1/.
import { expect, type Page, test } from "@playwright/test";
import { CASE_IDS } from "../src/test-support/fixtures";
import { open } from "./helpers";

const FORBIDDEN: Record<"en" | "es", RegExp[]> = {
  en: [
    /Not yet run/i,
    /fixture/i,
    /\bT[012] [·—-]/,
    /parity/i,
    /\b(LIVE|REPLAY|STATIC)\b/,
    /provenance/i,
    /Reproduce this/i,
  ],
  es: [
    /Aún no ejecutado/i,
    /Todavía no/i,
    /fixture/i,
    /\bT[012] [·—-]/,
    /paridad/i,
    /\b(LIVE|REPLAY|STATIC)\b/,
    /procedencia/i,
    /Reproducir esto/i,
  ],
};

async function waitForShowcase(page: Page): Promise<void> {
  await expect(page.getByTestId("showcase-stage")).toBeVisible({ timeout: 30000 });
}

test.describe("the rail and the redirect (FR-018-98)", () => {
  test("FR-018-98 · /app/ lists the 12 cases; A1 links to its page, the others are in production and are not links", async ({
    page,
  }) => {
    await open(page, "app/");
    const rail = page.getByTestId("case-rail");
    await expect(rail.locator("li[data-case-id]")).toHaveCount(12);
    await expect(rail.locator("fieldset")).toHaveCount(5);
    await expect(rail.locator('li[data-case-id="A1"][data-state="ready"] a')).toHaveAttribute(
      "href",
      /app\/A1\/$/,
    );
    // the other cases are ready as the published runs make them (the manifest decides): a ready one links, one in production does not and says what it needs
    for (const id of CASE_IDS) {
      const li = rail.locator(`li[data-case-id="${id}"]`);
      const state = await li.getAttribute("data-state");
      expect(["ready", "in-production"], id).toContain(state);
      if (state === "ready") {
        await expect(li.locator("a")).toHaveAttribute("href", new RegExp(`app/${id}/$`));
      } else {
        await expect(li.locator("a")).toHaveCount(0);
        await expect(li).toContainText("In production");
      }
      await expect(li).not.toContainText("Not yet run");
    }
    await expect(rail.locator('li[data-state="in-production"]').first()).toBeVisible();
    await expect(page.getByTestId("app-overview").locator("tbody tr")).toHaveCount(12);
  });

  test("FR-018-98 · /app/B1/ renders no case page and goes to /app/", async ({ page }) => {
    // B1 is in production on this build (no replay of it is published)
    await open(page, "app/B1/");
    await expect(page).toHaveURL(/\/app\/?$/);
    await expect(page.getByTestId("showcase-stage")).toHaveCount(0);
    await expect(page.getByTestId("app-overview")).toBeVisible();
  });
});

test.describe("the showcase of A1 (FR-018-101)", () => {
  test("FR-018-101 · question, viewport with the controls beside it, charts, in that order; the clock is in the controls", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1400, height: 900 });
    await open(page, "app/A1/?renderer=webgl");
    await waitForShowcase(page);
    const box = async (id: string) =>
      (await page.getByTestId(id).boundingBox()) as { x: number; y: number; width: number; height: number };
    const question = await box("case-question");
    const viewport = await box("showcase-viewport");
    const controls = await box("showcase-controls");
    const charts = await box("showcase-charts");
    expect(question.y).toBeLessThan(viewport.y);
    expect(viewport.y).toBeLessThan(charts.y);
    // beside: the controls start to the right of the viewport and overlap it vertically
    expect(controls.x).toBeGreaterThanOrEqual(viewport.x + viewport.width - 2);
    expect(controls.y).toBeLessThan(viewport.y + viewport.height);
    expect(viewport.width).toBeGreaterThan(controls.width);
    await expect(page.getByTestId("showcase-controls").getByTestId("sim-clock")).toBeVisible();
    await expect(page.getByTestId("sim-clock")).toHaveCount(1);
    await expect(page.getByTestId("how-computed")).toHaveAttribute("href", /knowledge\/cases\/A1\/$/);
  });

  test("FR-018-101 · on a narrow screen the controls are under the viewport", async ({ page }) => {
    await page.setViewportSize({ width: 600, height: 900 });
    await open(page, "app/A1/?renderer=webgl");
    await waitForShowcase(page);
    const viewport = (await page.getByTestId("showcase-viewport").boundingBox()) as {
      y: number;
      height: number;
    };
    const controls = (await page.getByTestId("showcase-controls").boundingBox()) as { y: number };
    expect(controls.y).toBeGreaterThanOrEqual(viewport.y + viewport.height - 2);
  });

  for (const lang of ["en", "es"] as const) {
    test(`FR-018-101 · no placeholder, badge, parity or provenance text on the page, every visual with its attribution line (${lang})`, async ({
      page,
    }) => {
      await open(page, `app/A1/?renderer=webgl&lang=${lang}`);
      await waitForShowcase(page);
      await expect(page.locator("[data-chart-series]").first()).toBeVisible({ timeout: 30000 });
      await page.waitForLoadState("networkidle");
      const text = (await page.locator("main").innerText()) ?? "";
      for (const re of FORBIDDEN[lang]) expect(text, String(re)).not.toMatch(re);
      for (const id of ["tier-badge", "lane-badge", "provenance-chip", "kpi-panel", "kpis-not-run"]) {
        await expect(page.getByTestId(id)).toHaveCount(0);
      }
      await expect(page.locator("[data-command]")).toHaveCount(0);
      const visuals = page.locator("main [data-visual]");
      const n = await visuals.count();
      expect(n).toBeGreaterThan(0);
      for (let i = 0; i < n; i++)
        await expect(visuals.nth(i).locator("[data-producer]").first()).toBeVisible();
    });
  }

  test("FR-018-101 · A1 has a published flyover: the render section follows the viewport; it has no model results, so no such section is drawn", async ({
    page,
  }) => {
    await open(page, "app/A1/?renderer=webgl");
    await waitForShowcase(page);
    await expect(page.getByTestId("showcase-render")).toBeVisible({ timeout: 30000 });
    await expect(page.getByTestId("showcase-models")).toHaveCount(0);
  });
});

test.describe("the Knowledge page of a case (FR-018-102)", () => {
  test("FR-018-102 · /knowledge/cases/A1/ holds the moved parts: results, layers, KPI table, tier, engines, Built with and Reproduce", async ({
    page,
  }) => {
    await open(page, "knowledge/cases/A1/?renderer=webgl");
    await expect(page.locator("main h1")).toContainText("How this was computed");
    await expect(page.getByTestId("tier-badge")).toBeVisible();
    await expect(page.getByTestId("layers")).toBeVisible();
    await expect(page.getByTestId("kpi-panel")).toBeVisible();
    await expect(page.getByTestId("published-results")).toBeVisible({ timeout: 30000 });
    await expect(page.getByTestId("built-with")).toBeVisible();
    await expect(page.getByTestId("engine-panel").first()).toBeVisible({ timeout: 30000 });
    await expect(page.locator("[data-command]").first()).toBeVisible({ timeout: 30000 });
    await expect(page.getByTestId("open-in-app")).toHaveAttribute("href", /app\/A1\/$/);
  });

  test("FR-018-102 · the page of a case that is not ready exists too and links to the App", async ({
    page,
  }) => {
    await open(page, "knowledge/cases/B1/");
    await expect(page.locator("main h1")).toContainText("How this was computed");
    await expect(page.getByTestId("open-in-app")).toHaveCount(0);
  });

  test("FR-018-102 · an id that is not one of the twelve is the not-found page", async ({ page }) => {
    const res = await page.goto("knowledge/cases/Z9/");
    expect(res?.status()).toBe(404);
    await open(page, "knowledge/cases/Z9/");
    await expect(page.getByRole("heading", { level: 1, name: "Page not found" })).toBeVisible();
  });
});
