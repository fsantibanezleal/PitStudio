// T-018-124 · FR-018-99 (E2E half): on the production build the 3D view draws particle, field and point shards under the one clock. The fixtures never
// reach the build: each test adds a fixture replay to the web manifest of the page and serves its shards through the browser's own routing (FR-018-70).
// A particle replay on A3 (instanced spheres), a flood field on C2 (a colour layer on the terrain with its legend, transparent below 0.05 m), a block
// model with a period channel on E1 (cumulative points in a frame of its own, no terrain); no shard is requested before Play; a shard whose digest
// differs draws nothing and the viewport says why in one line.
import { expect, type Page, type Route, test } from "@playwright/test";
import { type FixtureShard, makeManifest, makeShard } from "../tests/support/replayFixtures";
import { open } from "./helpers";

const FX = "20261203T000000Z-fixture-replay";
const FOLDER = `assets/runs/${FX}/`;

interface Injected {
  shardRequests: string[];
}

/** Adds the replay manifest of `caseId` to the web manifest the page reads and serves the fixture files. */
async function inject(
  page: Page,
  caseId: string,
  manifest: Record<string, unknown>,
  shards: FixtureShard[],
  tamper = false,
): Promise<Injected> {
  const seen: Injected = { shardRequests: [] };
  await page.route("**/assets/manifest.json", async (route: Route) => {
    const res = await route.fetch();
    const json = (await res.json()) as { artefacts: unknown[] };
    json.artefacts.push({
      id: `${caseId.toLowerCase()}-fixture-replay`,
      run_id: FX,
      git_sha: "a".repeat(40),
      path: `${FOLDER}replay-manifest.json`,
      bytes: 100,
      sha256: "1".repeat(64),
      kind: "shard",
      producer: { tool: "warp", stage: { id: "st50_physics" } },
      inputs: [],
      cases: [caseId],
      lane: "static",
    });
    await route.fulfill({ response: res, json });
  });
  await page.route(`**/${FOLDER}**`, async (route: Route) => {
    const url = new URL(route.request().url());
    const name = url.pathname.slice(url.pathname.indexOf(FOLDER) + FOLDER.length);
    if (name === "replay-manifest.json") return route.fulfill({ json: manifest });
    for (const s of shards) {
      if (name === s.headerPath) return route.fulfill({ json: s.header });
      if (name === s.payloadPath) {
        seen.shardRequests.push(name);
        const body = Buffer.from(s.payload);
        if (tamper) body[0] = (body[0] as number) ^ 1;
        return route.fulfill({ body, contentType: "application/octet-stream" });
      }
    }
    return route.fulfill({ status: 404 });
  });
  return seen;
}

const ch = (name: string, unit: string, min: number, max: number) => ({ name, unit, min, max });

function particles() {
  const frames = 30;
  const items = 6;
  const values: number[] = [];
  for (let f = 0; f < frames; f++)
    for (let i = 0; i < items; i++) values.push(-50 + i * 20 + f, -30 + f * 2, 20 + i, 1);
  const shard = makeShard({
    kind: "particle",
    channels: [
      ch("x", "m", -200, 200),
      ch("y", "m", -200, 200),
      ch("z", "m", 0, 100),
      ch("radius", "m", 0, 4),
    ],
    values,
    frames,
    items,
    fps: 1,
    bbox: { min: [-200, -200, 0], max: [200, 200, 100] },
  });
  return {
    shard,
    manifest: makeManifest("particle", [shard], { items, fps: 1, bbox: shard.header.bbox_m as never }),
  };
}

async function play(page: Page): Promise<void> {
  await page.getByRole("combobox", { name: /speed/i }).selectOption("10");
  await page.getByTestId("sim-clock").getByRole("button", { name: "Play" }).click();
}

test.describe("the layers of the shard kinds (FR-018-99)", () => {
  test("FR-018-99 · a particle replay: no request before Play, then spheres move with the clock", async ({
    page,
  }) => {
    const { shard, manifest } = particles();
    const seen = await inject(page, "A3", manifest, [shard]);
    await open(page, "app/A3/?renderer=webgl");
    await expect(page.getByTestId("sim-clock")).toBeVisible({ timeout: 30000 });
    await expect(page.getByTestId("scene-canvas")).toBeVisible();
    await page.waitForLoadState("networkidle");
    expect(seen.shardRequests).toEqual([]);
    await play(page);
    const canvas = page.getByTestId("scene-canvas");
    await expect(canvas).toHaveAttribute("data-particle-count", "6", { timeout: 30000 });
    expect(seen.shardRequests.length).toBeGreaterThan(0);
    const t1 = Number(await canvas.getAttribute("data-particle-t"));
    await page.waitForTimeout(1500);
    expect(Number(await canvas.getAttribute("data-particle-t"))).toBeGreaterThan(t1);
    await expect(page.getByTestId("showcase-controls").locator('[data-layer="particles"]')).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  });

  test("FR-018-99 · a field replay: the colour layer covers the terrain, with its legend (name, unit, threshold)", async ({
    page,
  }) => {
    const frames = 3;
    const W = 8;
    const H = 6;
    const values: number[] = [];
    for (let f = 0; f < frames; f++)
      for (let i = 0; i < W * H; i++) values.push(i % 7 === 0 ? 0 : ((i % 5) + f) * 0.4);
    const shard = makeShard({
      kind: "field",
      channels: [ch("depth", "m", 0, 4)],
      values,
      frames,
      items: W * H,
      fps: 1,
      encoding: "float32",
      grid: { width: W, height: H * frames },
      bbox: { min: [-800, -800, 0], max: [800, 800, 10] },
    });
    const manifest = makeManifest("field", [shard], {
      items: W * H,
      fps: 1,
      bbox: shard.header.bbox_m as never,
    });
    const seen = await inject(page, "C2", manifest, [shard]);
    await open(page, "app/C2/?renderer=webgl");
    await expect(page.getByTestId("sim-clock")).toBeVisible({ timeout: 30000 });
    await page.waitForLoadState("networkidle");
    expect(seen.shardRequests).toEqual([]);
    await expect(page.getByTestId("field-legend")).toHaveCount(0);
    await play(page);
    const legend = page.getByTestId("field-legend");
    await expect(legend).toBeVisible({ timeout: 30000 });
    await expect(legend).toContainText("depth");
    await expect(legend).toContainText("(m)");
    await expect(legend).toContainText("0.05");
    const canvas = page.getByTestId("scene-canvas");
    await expect(canvas).toHaveAttribute("data-field-cells", String(W * H), { timeout: 30000 });
    await expect
      .poll(async () => Number((await canvas.getAttribute("data-field-covered")) ?? 0), { timeout: 60000 })
      .toBeGreaterThan(0);
  });

  test("FR-018-99 · a block model with a period channel is cumulative, drawn in a frame of its own without terrain", async ({
    page,
  }) => {
    const items = 8;
    const values: number[] = [];
    for (let i = 0; i < items; i++) values.push(i * 10, i * 5, 100 - i, (i % 4) + 1, i * 1000);
    const shard = makeShard({
      kind: "point",
      channels: [
        ch("x", "m", 0, 100),
        ch("y", "m", 0, 50),
        ch("z", "m", 0, 100),
        ch("period", "1", 1, 4),
        ch("value", "1", 0, 8000),
      ],
      values,
      frames: 1,
      items,
      fps: 1,
      bbox: { min: [0, 0, 0], max: [100, 50, 100] },
    });
    const manifest = makeManifest("point", [shard], {
      items,
      fps: 1,
      bbox: shard.header.bbox_m as never,
      solver: { name: "minelib", version: "1.0" },
    });
    await inject(page, "E1", manifest, [shard]);
    await open(page, "app/E1/?renderer=webgl");
    await expect(page.getByTestId("sim-clock")).toBeVisible({ timeout: 30000 });
    await expect(page.getByTestId("own-frame")).toContainText("MineLib Marvin");
    await expect(page.getByTestId("own-frame")).toContainText("not on the Bingham terrain");
    await page.getByTestId("sim-clock").getByRole("button", { name: "Step forward" }).click();
    const canvas = page.getByTestId("scene-canvas");
    await expect(canvas).toHaveAttribute("data-point-count", String(items), { timeout: 30000 });
    const early = Number(await canvas.getAttribute("data-point-shown"));
    await page.getByTestId("sim-clock").getByRole("slider").fill("50");
    await expect
      .poll(async () => Number(await canvas.getAttribute("data-point-shown")))
      .toBeGreaterThan(early);
    await page.getByTestId("sim-clock").getByRole("slider").fill("60");
    await expect.poll(async () => Number(await canvas.getAttribute("data-point-shown"))).toBe(items);
  });

  test("FR-018-99 · a shard whose digest differs draws nothing and the viewport says why in one line", async ({
    page,
  }) => {
    const { shard, manifest } = particles();
    await inject(page, "A3", manifest, [shard], true);
    await open(page, "app/A3/?renderer=webgl");
    await expect(page.getByTestId("sim-clock")).toBeVisible({ timeout: 30000 });
    await play(page);
    await expect(page.getByTestId("viewport-status")).toContainText(/digest/i, { timeout: 30000 });
    await expect(page.getByTestId("scene-canvas")).not.toHaveAttribute("data-particle-count", /.+/);
  });
});
