// T-020-101 (polish 3): FR-020-56 the raster map is painted one pixel per cell and scaled without smoothing to a whole device-pixel rectangle, so
// the draw leaves no lattice of blended cell edges, and its colour scale carries evenly spaced ticks.
//
// Oracles (none is the code under test): the first and last stops of the viridis map written out here from the published map (matplotlib viridis
// 0.0 is rgb(68, 1, 84), 1.0 is rgb(253, 231, 37)); the arithmetic of the equal spacing of the ticks; the rule that the edges of a rectangle of whole
// device pixels are integers and that its width is the rounded right edge minus the rounded left edge.
import { describe, expect, it } from "vitest";
import { colourTicks, deviceRect, rasterRgba } from "./rasterImage";

const COLOUR = { colormap: "viridis" as const, vmin: 0, vmax: 10 };

describe("rasterRgba", () => {
  it("FR-020-56 · paints one RGBA pixel per cell in row order: the ends of the scale are the ends of the viridis map, a gap is transparent", () => {
    const px = rasterRgba([0, 10, null, 20], 2, 2, COLOUR);
    expect(px).toBeInstanceOf(Uint8ClampedArray);
    expect(px.length).toBe(2 * 2 * 4);
    expect([...px.slice(0, 4)]).toEqual([68, 1, 84, 255]);
    expect([...px.slice(4, 8)]).toEqual([253, 231, 37, 255]);
    expect(px[11]).toBe(0);
    // a value above vmax saturates at the last stop (the scale saturates at its maximum)
    expect([...px.slice(12, 16)]).toEqual([253, 231, 37, 255]);
  });

  it("FR-020-56 · a value below vmin takes the first stop and a non-finite value is a gap", () => {
    const px = rasterRgba([-5, Number.NaN], 2, 1, COLOUR);
    expect([...px.slice(0, 4)]).toEqual([68, 1, 84, 255]);
    expect(px[7]).toBe(0);
  });

  it("FR-020-56 · refuses a value array that does not hold nx times ny cells", () => {
    expect(() => rasterRgba([1, 2, 3], 2, 2, COLOUR)).toThrow(RangeError);
  });
});

describe("deviceRect", () => {
  it("FR-020-56 · gives whole device pixels at every device pixel ratio, with the width the difference of the rounded edges", () => {
    for (const dpr of [1, 1.25, 1.5, 2, 2.625, 3]) {
      const r = deviceRect({ x: 64, y: 10, w: 560, h: 560 }, dpr);
      for (const v of [r.x, r.y, r.w, r.h]) expect(Number.isInteger(v)).toBe(true);
      expect(r.x).toBe(Math.round(64 * dpr));
      expect(r.x + r.w).toBe(Math.round(624 * dpr));
      expect(r.y + r.h).toBe(Math.round(570 * dpr));
    }
  });
});

describe("colourTicks", () => {
  it("FR-020-56 · n evenly spaced values from vmin to vmax, ends included", () => {
    expect(colourTicks(0, 5800, 5)).toEqual([0, 1450, 2900, 4350, 5800]);
    expect(colourTicks(-2, 3.25, 3)).toEqual([-2, 0.625, 3.25]);
  });

  it("FR-020-56 · a degenerate range gives the one value", () => {
    expect(colourTicks(4, 4, 5)).toEqual([4]);
  });
});
