// T-018-119 · FR-018-95 FR-018-96 FR-018-22 (E2E half): on the production build, Play moves the content and not only the slider.
// A1 holds a published replay (20261201T155919Z-a1-fleet-replay): pressing Play loads the shards (never before), the 12 trucks of the 3D
// pit move with the clock (the canvas records the clock time and the position of truck 1 it drew), and a seek lands the scene on the same
// time. /app and a case without a time-driven artefact show no clock.
import { expect, test } from "@playwright/test";
import { open } from "./helpers";

// With SHOTS_DIR set, the gate keeps a screenshot of the scene at each clock time it reads (described in the gate report).
async function shot(page: import("@playwright/test").Page, name: string): Promise<void> {
  const dir = process.env.SHOTS_DIR;
  if (!dir) return;
  const canvas = page.getByTestId("scene-canvas");
  await canvas.scrollIntoViewIfNeeded();
  const box = await canvas.boundingBox();
  if (box) await page.screenshot({ path: `${dir}/${name}.png`, clip: box });
}

const SHARD = /replay-shard|shards\/shard-000\.bin/;

test.describe("the clock drives the replay (FR-018-96)", () => {
  test("FR-018-96 · no shard is requested before Play; Play loads it and the trucks move with the clock", async ({
    page,
  }) => {
    const shardRequests: string[] = [];
    page.on("request", (r) => {
      if (SHARD.test(r.url())) shardRequests.push(r.url());
    });
    await open(page, "app/A1/?renderer=webgl");
    await expect(page.getByTestId("sim-clock")).toBeVisible();
    await expect(page.getByTestId("scene-canvas")).toBeVisible();
    await page.waitForLoadState("networkidle");
    expect(shardRequests).toEqual([]);
    await expect(page.locator('[data-producer="replay"]').first()).toContainText("minehaulsim");

    await page.getByRole("combobox", { name: /speed/i }).selectOption("60");
    await page.getByTestId("sim-clock").getByRole("button", { name: "Play" }).click();
    const canvas = page.getByTestId("scene-canvas");
    await expect(canvas).toHaveAttribute("data-replay-t", /.+/, { timeout: 30000 });
    expect(shardRequests.length).toBeGreaterThan(0);
    await shot(page, "a1-play-first");
    const first = await canvas.evaluate((el) => ({
      t: el.getAttribute("data-replay-t"),
      x: el.getAttribute("data-replay-x0"),
      y: el.getAttribute("data-replay-y0"),
    }));
    await page.waitForTimeout(2500);
    const later = await canvas.evaluate((el) => ({
      t: el.getAttribute("data-replay-t"),
      x: el.getAttribute("data-replay-x0"),
      y: el.getAttribute("data-replay-y0"),
    }));
    await shot(page, "a1-play-later");
    expect(Number(later.t)).toBeGreaterThan(Number(first.t));
    expect(`${later.x},${later.y}`).not.toBe(`${first.x},${first.y}`);
  });

  test("FR-018-23 · a seek lands the scene on the same time as the clock", async ({ page }) => {
    await open(page, "app/A1/?renderer=webgl&t=900");
    const clock = page.getByTestId("sim-clock");
    await expect(clock).toHaveAttribute("data-t", "900");
    const canvas = page.getByTestId("scene-canvas");
    await expect(canvas).toHaveAttribute("data-replay-t", /900/, { timeout: 30000 });
  });
});

test.describe("a clock only where something is time-driven (FR-018-95)", () => {
  test("FR-018-95 · /app/ has no clock, a case without a time-driven artefact has none", async ({ page }) => {
    await open(page, "app/");
    await expect(page.getByTestId("sim-clock")).toHaveCount(0);
    // B2 has no replay published: its page does not exist and the visitor lands on /app/, which has no clock either
    await open(page, "app/B2/");
    await page.waitForLoadState("networkidle");
    await expect(page.getByTestId("sim-clock")).toHaveCount(0);
  });
});
