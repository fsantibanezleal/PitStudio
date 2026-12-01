// T-018-021 [red] · FR-018-02, FR-018-03 (E2E half) on the production build, route `/app/` (Explore); the root `/` lands on the Introduction (SHF-011).
//
// Observation hooks the green commit must provide on `/` (the unit test t_018_021_case_rail.test.tsx fixes the rail DOM):
//   [data-testid="case-rail"]        the rail container (a `nav` or `aside`), holding the `role="group"` / `li[data-case-id]` structure
//   [data-testid="kpi-panel"]        the panel of the selected case; attribute `data-case="<id>"` while a case is selected;
//                                    inside it one `[data-kpi="<kpi id>"]` row per HEADLINE KPI of the case (DC-018-01 `headline: true`)
//                                    showing the KPI name in the active language, and a link to `<base>cases/<id>/`
// Oracles: FR-018-02 / FR-018-03 text; titles, category names and headline KPIs from the valid case registry example (DC-018-01).
import { expect, test } from "@playwright/test";
import { CASE_IDS, GROUPS, headlineKpis, loadCaseRegistry } from "../src/test-support/fixtures";
import { open } from "./helpers";

const registry = loadCaseRegistry();
const BASE = process.env.BASE_PATH ?? "/";

test.describe("case rail (FR-018-02)", () => {
  test("SHF-011 · the root lands on the Introduction with its executive view, not on Explore", async ({
    page,
  }) => {
    await open(page, "");
    await expect(page.locator("[data-exec-tabs]")).toBeVisible();
    await expect(page.getByTestId("case-rail")).toHaveCount(0);
  });

  test("FR-018-02 · `/app/` shows 12 cases in 5 labelled groups in the order A, B, C, D, E with titles and links", async ({
    page,
  }) => {
    await open(page, "app/");
    const rail = page.getByTestId("case-rail");
    await expect(rail).toBeVisible();
    const groups = rail.getByRole("group");
    await expect(groups).toHaveCount(5);
    for (const [i, [letter, ids]] of GROUPS.entries()) {
      const group = groups.nth(i);
      await expect(group).toHaveAccessibleName(new RegExp(registry.categories[letter]?.title.en as string));
      await expect(group.locator("li[data-case-id]")).toHaveCount(ids.length);
      for (const [j, id] of ids.entries()) {
        const item = group.locator("li[data-case-id]").nth(j);
        await expect(item).toHaveAttribute("data-case-id", id);
        await expect(item).toContainText(registry.cases[id]?.title.en as string);
        await expect(item.getByRole("link")).toHaveAttribute("href", `${BASE}app/${id}/`);
      }
    }
    await expect(rail.locator("li[data-case-id]")).toHaveCount(12);
  });

  test("FR-018-02 · the rail follows the active language", async ({ page }) => {
    await open(page, "?lang=es");
    await expect(page.locator("html")).toHaveAttribute("lang", "es");
    const rail = page.getByTestId("case-rail");
    for (const id of CASE_IDS) {
      await expect(rail.locator(`li[data-case-id="${id}"]`)).toContainText(
        registry.cases[id]?.title.es as string,
      );
    }
    for (const [letter] of GROUPS) {
      await expect(
        rail.getByRole("group", { name: new RegExp(registry.categories[letter]?.title.es as string) }),
      ).toBeVisible();
    }
  });
});

test.describe("case selection (FR-018-03, FR-018-88)", () => {
  test("FR-018-03 · selecting a case in the rail opens it inside the App, highlights it and shows its headline KPIs within 2 s, without playing anything", async ({
    page,
  }) => {
    await open(page, "app/");
    await page.getByTestId("case-rail").locator('li[data-case-id="C1"] a').click();
    await expect(page.getByTestId("kpi-panel")).toHaveAttribute("data-case", "C1", { timeout: 2000 });
    expect(new URL(page.url()).pathname).toBe(`${BASE}app/C1/`);
    const rail = page.getByTestId("case-rail");
    await expect(rail).toBeVisible();
    await expect(rail.locator("a[aria-current='page']")).toHaveCount(1);
    await expect(rail.locator('li[data-case-id="C1"] a')).toHaveAttribute("aria-current", "page");
    const panel = page.getByTestId("kpi-panel");
    for (const kpi of headlineKpis(registry, "C1")) {
      await expect(panel.locator(`[data-kpi="${kpi.id}"]`)).toContainText(kpi.name.en);
    }
    await expect(panel.locator("[data-kpi]")).toHaveCount(headlineKpis(registry, "C1").length);
    const anyPlaying = await page.evaluate(() =>
      [...document.querySelectorAll("video")].some((v) => !v.paused),
    );
    expect(anyPlaying).toBe(false);
  });

  test("FR-018-03 · /app/B2/ opens with B2 highlighted in the rail and its headline KPIs shown", async ({
    page,
  }) => {
    await open(page, "app/B2/");
    await expect(page.getByTestId("case-rail").locator('li[data-case-id="B2"] a')).toHaveAttribute(
      "aria-current",
      "page",
    );
    const panel = page.getByTestId("kpi-panel");
    await expect(panel).toHaveAttribute("data-case", "B2");
    for (const kpi of headlineKpis(registry, "B2")) {
      await expect(panel.locator(`[data-kpi="${kpi.id}"]`)).toContainText(kpi.name.en);
    }
  });

  test("FR-018-89 · each rail entry states what is ready, from the published runs", async ({ page }) => {
    await open(page, "app/");
    const rail = page.getByTestId("case-rail");
    await expect(rail.locator('li[data-case-id="A1"]')).toContainText(/\d+ results?/);
    await expect(rail.locator('li[data-case-id="A1"]')).toContainText(/\d{4}-\d{2}-\d{2}/);
  });

  test("FR-018-03 · every known case id opens its case in the App", async ({ page }) => {
    for (const id of CASE_IDS) {
      await open(page, `app/${id}/`);
      await expect(page.getByTestId("kpi-panel")).toHaveAttribute("data-case", id);
      await expect(page.getByTestId("case-rail").locator(`li[data-case-id="${id}"] a`)).toHaveAttribute(
        "aria-current",
        "page",
      );
    }
  });
});
