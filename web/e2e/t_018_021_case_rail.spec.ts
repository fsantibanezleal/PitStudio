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
        // FR-018-98: a ready case links to its page, a case in production does not (the published runs decide which is which)
        if ((await item.getAttribute("data-state")) === "ready")
          await expect(item.getByRole("link")).toHaveAttribute("href", `${BASE}app/${id}/`);
        else await expect(item.getByRole("link")).toHaveCount(0);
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
  test("FR-018-03 · selecting the ready case in the rail opens it inside the App and highlights it, without playing anything", async ({
    page,
  }) => {
    await open(page, "app/");
    await page.getByTestId("case-rail").locator('li[data-case-id="A1"] a').click();
    await expect(page.getByTestId("showcase-stage")).toBeVisible({ timeout: 30000 });
    expect(new URL(page.url()).pathname).toBe(`${BASE}app/A1/`);
    const rail = page.getByTestId("case-rail");
    await expect(rail).toBeVisible();
    await expect(rail.locator("a[aria-current='page']")).toHaveCount(1);
    await expect(rail.locator('li[data-case-id="A1"] a')).toHaveAttribute("aria-current", "page");
    const anyPlaying = await page.evaluate(() =>
      [...document.querySelectorAll("video")].some((v) => !v.paused),
    );
    expect(anyPlaying).toBe(false);
  });

  test("FR-018-98 · /app/B2/ is a case in production: no page, the visitor lands on /app/", async ({
    page,
  }) => {
    await open(page, "app/B2/");
    await expect(page).toHaveURL(/\/app\/?$/);
    await expect(page.getByTestId("case-rail").locator('li[data-case-id="B2"]')).toHaveAttribute(
      "data-state",
      "in-production",
    );
  });

  test("FR-018-89 · each rail entry states what is ready, from the published runs", async ({ page }) => {
    await open(page, "app/");
    const rail = page.getByTestId("case-rail");
    await expect(rail.locator('li[data-case-id="A1"]')).toContainText(/\d+ results?/);
    await expect(rail.locator('li[data-case-id="A1"]')).toContainText(/\d{4}-\d{2}-\d{2}/);
  });

  test("FR-018-03 · every known case id answers: a ready case opens its page, a case in production goes to /app/", async ({
    page,
  }) => {
    for (const id of CASE_IDS) {
      await open(page, "app/");
      const li = page.getByTestId("case-rail").locator(`li[data-case-id="${id}"]`);
      // the state is set once the web manifest has been read
      await expect(li).toHaveAttribute("data-state", /^(ready|in-production)$/);
      const state = await li.getAttribute("data-state");
      await open(page, `app/${id}/`);
      if (state === "ready") {
        await expect(page.getByTestId("showcase-stage")).toBeVisible({ timeout: 30000 });
        await expect(page.getByTestId("case-rail").locator(`li[data-case-id="${id}"] a`)).toHaveAttribute(
          "aria-current",
          "page",
        );
      } else {
        await expect(page).toHaveURL(/\/app\/?$/, { timeout: 30000 });
      }
    }
  });
});
