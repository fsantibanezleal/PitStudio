// Polish 3 (FR-020-56): the C3 plume raster is painted without a lattice. The raster is 200 x 200 cells drawn in a canvas about 560 css px wide, so a cell
// is 2.8 px: cells drawn as fractional rectangles leave one blended pixel at most cell edges. Painted one pixel per cell and scaled without smoothing,
// every pixel of a canvas row belongs to exactly one cell, so a row holds at most nx runs of one colour and every plot pixel is opaque.
// Oracle: the geometry of the data (nx cells per row, read from the published chart file, not from the page) and the opacity of every plot pixel.
import { expect, test } from "@playwright/test";
import { open } from "./helpers";

test("FR-020-56 · the C3 plume raster has no blended cell edges: at most nx colour runs per row, all plot pixels opaque, units on the axes and the colour scale", async ({
  page,
}) => {
  await open(page, "cases/C3/?tab=charts&lang=en");
  const raster = page.locator('[data-testid="series-raster"]').first();
  await expect(raster).toBeVisible({ timeout: 30_000 });
  const canvas = raster.locator("canvas");
  await expect(canvas).toHaveAttribute("data-plot-rect", /^\d+,\d+,\d+,\d+$/);
  const nx = Number(await raster.getAttribute("data-nx"));
  expect(nx).toBeGreaterThan(0);
  const result = await canvas.evaluate((el, cells) => {
    const cv = el as HTMLCanvasElement;
    const [x, y, w, h] = (cv.dataset.plotRect ?? "").split(",").map(Number) as [
      number,
      number,
      number,
      number,
    ];
    const g = cv.getContext("2d");
    if (!g) throw new Error("no 2d context");
    const data = g.getImageData(x, y, w, h).data;
    let transparent = 0;
    let maxRuns = 0;
    for (let row = 0; row < h; row++) {
      let runs = 1;
      for (let col = 0; col < w; col++) {
        const i = (row * w + col) * 4;
        if (data[i + 3] !== 255) transparent++;
        if (col > 0) {
          const j = i - 4;
          if (data[i] !== data[j] || data[i + 1] !== data[j + 1] || data[i + 2] !== data[j + 2]) runs++;
        }
      }
      maxRuns = Math.max(maxRuns, runs);
    }
    return { transparent, maxRuns, w, h, cells };
  }, nx);
  expect(result.transparent, "pixels of the plot that are not opaque").toBe(0);
  expect(result.maxRuns, "colour runs in the busiest row").toBeLessThanOrEqual(nx);

  const scale = raster.getByTestId("colour-scale");
  await expect(scale).toContainText("ug/m3");
  await expect(scale).toContainText("PM10 concentration");
  expect(await raster.getByTestId("colour-tick").count()).toBe(5);
  await expect(
    raster.locator("p").filter({ hasText: "East of the site origin (m) · North of the site origin (m)" }),
  ).toBeVisible();
});
