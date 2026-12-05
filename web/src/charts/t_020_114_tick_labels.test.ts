// T-020-114 [red] · FR-020-58: axis tick labels keep the digits that tell neighbouring ticks apart. The live check of batch 3 found every
// y tick of the C1 radar maps reading 4487000 and the x ticks repeating: UTM coordinates were cut to four significant digits.
// Oracles: the labels written by hand from the tick values (arithmetic), the distinctness rule of the FR.
import { describe, expect, it } from "vitest";
import { fmtTicks, ticks } from "~/charts/Chart";

describe("FR-020-58 · fmtTicks", () => {
  it("FR-020-58 · UTM northings with a step of 500 m are all different and whole", () => {
    const values = ticks(4486000, 4488000, "linear", 5);
    expect(values).toEqual([4486000, 4486500, 4487000, 4487500, 4488000]);
    expect(fmtTicks(values, "en")).toEqual(["4486000", "4486500", "4487000", "4487500", "4488000"]);
  });

  it("FR-020-58 · a narrow window far from the origin keeps the units digit that the step needs", () => {
    expect(fmtTicks([4487020, 4487040, 4487060], "en")).toEqual(["4487020", "4487040", "4487060"]);
    expect(fmtTicks([512340, 512350, 512360], "en")).toEqual(["512340", "512350", "512360"]);
  });

  it("FR-020-58 · fractional steps keep as many decimals as the step has, and no more", () => {
    expect(fmtTicks([0, 0.1, 0.2, 0.3], "en")).toEqual(["0", "0.1", "0.2", "0.3"]);
    expect(fmtTicks([0.25, 0.5, 0.75], "en")).toEqual(["0.25", "0.5", "0.75"]);
    expect(fmtTicks([1000, 2000, 3000], "en")).toEqual(["1000", "2000", "3000"]);
  });

  it("FR-020-58 · the Spanish decimal separator is used, without a grouping separator", () => {
    expect(fmtTicks([0.5, 1, 1.5], "es")).toEqual(["0,5", "1", "1,5"]);
  });

  it("FR-020-58 · any tick set of the generic tick function has distinct labels", () => {
    for (const [lo, hi] of [
      [0, 1],
      [4486123, 4486789],
      [512000, 513200],
      [-3.2, 7.9],
      [1e-4, 5e-4],
      [4487000, 4487001],
    ] as const) {
      const labels = fmtTicks(ticks(lo, hi, "linear", 5), "en");
      expect(new Set(labels).size).toBe(labels.length);
    }
  });

  it("FR-020-58 · no ticks, one tick and non-finite values never throw", () => {
    expect(fmtTicks([], "en")).toEqual([]);
    expect(fmtTicks([4487000], "en")).toEqual(["4487000"]);
    expect(fmtTicks([Number.NaN, 1, 2], "en")[0]).toBe("");
  });
});
