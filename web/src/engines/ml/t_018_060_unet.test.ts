// @vitest-environment node
//
// T-018-060 · FR-018-57 and FR-012-19, FR-012-20 on the browser side of the `unet` engine: the u8 lookup tables equal the training normalisation, the
// tile becomes the CHW graph input, the decoder reproduces the Python decoder label for label, and a wrong answer of the graph is refused.
// The model parity itself (WASM against ONNX Runtime CPU on the golden set) is measured on the real files by the production-path run.
//
// Oracles: numpy float32 `((i / 255) - mean_c) / std_c` (SHA-256 of the 3 x 256 table and spot values, computed by
// pitstudio_pipeline.export.browser_models.normalisation_tables); the labels of fixtures/unet-decode.json come from
// pitstudio_pipeline.fragmentation.labels.decode_instances (scipy.ndimage.label, skimage.segmentation.watershed); small hand-built score maps.
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import type { SessionLike, TensorLike } from "~/engines/ml/ort";
import { classMap, decodeInstances, runUnet, tileToInput, UNET_TABLES, UNET_TILE } from "~/engines/ml/unet";

const f32 = (b64: string) => new Float32Array(Uint8Array.from(Buffer.from(b64, "base64")).buffer);
const i32 = (b64: string) => new Int32Array(Uint8Array.from(Buffer.from(b64, "base64")).buffer);

describe("normalisation tables (FR-012-20)", () => {
  it("FR-012-20 · three tables of 256 float32 whose bytes hash to numpy's: 1d8b9af1…3897", () => {
    expect(UNET_TABLES).toHaveLength(3);
    const all = new Float32Array(768);
    UNET_TABLES.forEach((t, c) => {
      expect(t).toBeInstanceOf(Float32Array);
      expect(t).toHaveLength(256);
      all.set(t, 256 * c);
    });
    const bytes = new Uint8Array(all.buffer);
    expect(createHash("sha256").update(bytes).digest("hex")).toBe(
      "1d8b9af12b7b391827f7c801265239e21435c7e29b4d78c6189a35e437633897",
    );
  });

  it("FR-012-20 · spot values equal numpy's bit for bit", () => {
    const want: Array<[number, number, number]> = [
      [0, 0, -2.1179039478302],
      [0, 255, 2.248908281326294],
      [1, 128, 0.20518219470977783],
      [2, 51, -0.9155555367469788],
      [2, 255, 2.640000104904175],
    ];
    for (const [c, i, v] of want) expect((UNET_TABLES[c] as Float32Array)[i], `c${c} i${i}`).toBe(v);
  });
});

describe("the graph input (FR-012-20, FR-012-23)", () => {
  it("HWC uint8 becomes CHW float32 through the per-channel tables: a 2 x 2 tile written out by hand", () => {
    const tile = Uint8Array.from([0, 51, 255, 255, 128, 0, 1, 2, 3, 10, 20, 30]);
    const t = tileToInput(tile, 2, 2);
    expect(t).toHaveLength(12);
    const pick = (c: number, v: number) => (UNET_TABLES[c] as Float32Array)[v] as number;
    // channel 0 over (y, x) row-major, then channel 1, then channel 2
    expect(Array.from(t)).toEqual([
      pick(0, 0),
      pick(0, 255),
      pick(0, 1),
      pick(0, 10),
      pick(1, 51),
      pick(1, 128),
      pick(1, 2),
      pick(1, 20),
      pick(2, 255),
      pick(2, 0),
      pick(2, 3),
      pick(2, 30),
    ]);
  });

  it("a wrong length or a non-positive size is a RangeError and the tile is not modified", () => {
    const tile = new Uint8Array(2 * 2 * 3).fill(9);
    const copy = Uint8Array.from(tile);
    tileToInput(tile, 2, 2);
    expect(tile).toEqual(copy);
    expect(() => tileToInput(new Uint8Array(11), 2, 2)).toThrow(RangeError);
    expect(() => tileToInput(tile, 0, 2)).toThrow(RangeError);
    expect(() => tileToInput(tile, 2, 1.5)).toThrow(RangeError);
  });
});

describe("class map (FR-012-19)", () => {
  it("is the arg-max over background, interior and boundary, ties to the lowest class", () => {
    // 1 x 3 pixels, channels first: bg [.5,.1,.4], int [.3,.1,.4], bnd [.2,.8,.2] -> classes 0, 2, 0 (tie bg/boundary at pixel 2 -> 0)
    const scores = Float32Array.from([0.5, 0.1, 0.4, 0.3, 0.1, 0.4, 0.2, 0.8, 0.2]);
    expect(Array.from(classMap(scores, 1, 3))).toEqual([0, 2, 0]);
    expect(() => classMap(new Float32Array(8), 1, 3)).toThrow(RangeError);
  });
});

describe("the decoder equals the Python decoder (FR-012-19)", () => {
  const fx = JSON.parse(
    readFileSync(fileURLToPath(new URL("./fixtures/unet-decode.json", import.meta.url)), "utf8"),
  ) as {
    cases: Array<{
      seed: number;
      rows: number;
      cols: number;
      scores_f32_b64: string;
      labels_i32_b64: string;
      instances: number;
      foreground: number;
    }>;
  };

  for (const c of fx.cases) {
    it(`FR-012-19 · seed ${c.seed} (${c.rows} x ${c.cols}): the label map equals scipy and skimage's, ${c.instances} instances`, () => {
      const scores = f32(c.scores_f32_b64);
      const want = i32(c.labels_i32_b64);
      const got = decodeInstances(scores, c.rows, c.cols);
      expect(got.instanceCount).toBe(c.instances);
      expect(got.labels).toHaveLength(want.length);
      let diff = 0;
      for (let i = 0; i < want.length; i++) if (got.labels[i] !== want[i]) diff++;
      expect(diff).toBe(0);
      expect(got.foreground.reduce((a, b) => a + b, 0)).toBe(c.foreground);
    });
  }
});

describe("the decoder on hand-built score maps (FR-012-19)", () => {
  /** 16 x 16 map from a class grid: 0 background, 1 interior, 2 boundary, with confident probabilities. */
  function scoresOf(grid: number[][]): Float32Array {
    const rows = grid.length;
    const cols = (grid[0] as number[]).length;
    const s = new Float32Array(3 * rows * cols);
    for (let y = 0; y < rows; y++)
      for (let x = 0; x < cols; x++) {
        const c = (grid[y] as number[])[x] as number;
        for (let k = 0; k < 3; k++) s[k * rows * cols + y * cols + x] = k === c ? 0.9 : 0.05;
      }
    return s;
  }
  const paint = (g: number[][], y: number, x: number, v: number) => {
    const row = g[y];
    if (row) row[x] = v;
  };
  const blank = () => Array.from({ length: 16 }, () => Array<number>(16).fill(0));

  it("two interior blobs split by a boundary column give two instances, and the boundary pixels join an adjacent one", () => {
    const g = blank();
    for (let y = 2; y < 10; y++) {
      for (let x = 2; x < 6; x++) paint(g, y, x, 1);
      paint(g, y, 6, 2);
      for (let x = 7; x < 11; x++) paint(g, y, x, 1);
    }
    const d = decodeInstances(scoresOf(g), 16, 16);
    expect(d.instanceCount).toBe(2);
    const at = (y: number, x: number) => d.labels[y * 16 + x];
    expect(at(3, 3)).toBe(1);
    expect(at(3, 8)).toBe(2);
    expect([1, 2]).toContain(at(3, 6)); // the boundary pixel belongs to a neighbour
    expect(at(0, 0)).toBe(0);
    expect(d.foreground.reduce((a, b) => a + b, 0)).toBe(8 * 9);
  });

  it("an interior blob smaller than 4 pixels is not an instance and its pixels stay unassigned", () => {
    const g = blank();
    paint(g, 13, 13, 1);
    paint(g, 13, 14, 1);
    paint(g, 14, 13, 1); // 3 pixels
    for (let y = 2; y < 6; y++) for (let x = 2; x < 6; x++) paint(g, y, x, 1);
    const d = decodeInstances(scoresOf(g), 16, 16);
    expect(d.instanceCount).toBe(1);
    expect(d.labels[13 * 16 + 13]).toBe(0);
  });

  it("no interior pixel gives no instance", () => {
    const d = decodeInstances(scoresOf(blank()), 16, 16);
    expect(d.instanceCount).toBe(0);
    expect(d.labels.every((v) => v === 0)).toBe(true);
  });
});

describe("runUnet (FR-018-57, FR-018-39)", () => {
  function session(outLength: number): { s: SessionLike; feeds: Array<Record<string, TensorLike>> } {
    const feeds: Array<Record<string, TensorLike>> = [];
    const s: SessionLike = {
      inputNames: ["image"],
      outputNames: ["scores"],
      async run(f) {
        feeds.push(f);
        const data = new Float32Array(outLength);
        for (let i = 0; i < outLength / 3; i++) data[i] = 1; // every pixel is background
        return { scores: { type: "float32", data, dims: [1, 3, UNET_TILE, UNET_TILE] } };
      },
    };
    return { s, feeds };
  }
  const tensor = (type: string, data: ArrayBufferView, dims: readonly number[]): TensorLike => ({
    type,
    data,
    dims,
  });

  it("feeds `image` as float32 [1, 3, 512, 512] and returns the scores, the class map and the instance count", async () => {
    const { s, feeds } = session(3 * UNET_TILE * UNET_TILE);
    const out = await runUnet(s, new Uint8Array(UNET_TILE * UNET_TILE * 3).fill(100), tensor);
    expect(feeds).toHaveLength(1);
    const feed = feeds[0]?.image as TensorLike;
    expect(feed.type).toBe("float32");
    expect(Array.from(feed.dims)).toEqual([1, 3, UNET_TILE, UNET_TILE]);
    expect((feed.data as Float32Array)[0]).toBe((UNET_TABLES[0] as Float32Array)[100]);
    expect(out.scores).toHaveLength(3 * UNET_TILE * UNET_TILE);
    expect(out.classMap.every((v) => v === 0)).toBe(true);
    expect(out.instanceCount).toBe(0);
  });

  it("a tile that is not 512 x 512 x 3 bytes is a RangeError before any run", async () => {
    const { s, feeds } = session(3 * UNET_TILE * UNET_TILE);
    await expect(runUnet(s, new Uint8Array(10), tensor)).rejects.toThrow(RangeError);
    expect(feeds).toHaveLength(0);
  });

  it("an answer whose scores are not 3 x 512 x 512 float32, or hold a non-finite value, is refused", async () => {
    const short = session(3 * 10);
    await expect(runUnet(short.s, new Uint8Array(UNET_TILE * UNET_TILE * 3), tensor)).rejects.toThrow(
      RangeError,
    );
    const bad: SessionLike = {
      inputNames: ["image"],
      outputNames: ["scores"],
      async run() {
        const data = new Float32Array(3 * UNET_TILE * UNET_TILE);
        data[5] = Number.NaN;
        return { scores: { type: "float32", data, dims: [1, 3, UNET_TILE, UNET_TILE] } };
      },
    };
    await expect(runUnet(bad, new Uint8Array(UNET_TILE * UNET_TILE * 3), tensor)).rejects.toThrow(RangeError);
  });
});
