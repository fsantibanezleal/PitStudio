// @vitest-environment node
//
// T-018-063 · FR-018-58: the parity of the detector is measured on the detections, not on the position of a row. The graph returns its 300 selected
// queries ordered by score; two runtimes that differ by 1e-5 in a score can swap two rows whose scores are equal to that precision, with different
// boxes. The comparison therefore matches every detection above a score of 0.5 to the nearest box of the other run among its rows above 0.4 (the band is
// far wider than the numerical difference), and reports the largest box distance in px, the label agreement of the matches and the detections that
// have no counterpart. Permuting the rows of a run never changes the verdict.
//
// Oracles: hand-built row sets with known distances (0.3 px, 2 px), and permutation of the rows.
import { describe, expect, it } from "vitest";
import { compareDetections, type DetectorRows } from "~/engines/ml/prodcheck/compare";

function rows(entries: Array<[number, number, number, number, number, number]>): DetectorRows {
  return {
    boxes: Float32Array.from(entries.flatMap((e) => [e[0], e[1], e[2], e[3]])),
    labels: BigInt64Array.from(entries.map((e) => BigInt(e[4]))),
    scores: Float32Array.from(entries.map((e) => e[5])),
  };
}

const REF: Array<[number, number, number, number, number, number]> = [
  [10, 20, 110, 220, 0, 0.99],
  [300, 300, 340, 360, 3, 0.95],
  [5, 600, 45, 640, 4, 0.7],
  [100, 100, 130, 130, 1, 0.2], // below the high threshold
];

describe("detector parity on detections (FR-018-58)", () => {
  it("identical runs match exactly", () => {
    const r = compareDetections(rows(REF), rows(REF));
    expect(r.max_abs_px).toBe(0);
    expect(r.label_agreement).toBe(1);
    expect(r.unmatched_ref).toBe(0);
    expect(r.unmatched_live).toBe(0);
    expect(r.ref_detections).toBe(3);
  });

  it("a shift of 0.3 px is within the 0.5 px tolerance and 2 px is not, and the largest distance is reported", () => {
    const near = rows(
      REF.map((e, i) => (i === 1 ? [e[0] + 0.3, e[1], e[2], e[3] - 0.2, e[4], e[5]] : e)) as typeof REF,
    );
    expect(compareDetections(rows(REF), near).max_abs_px).toBeCloseTo(0.3, 3); // float32 boxes
    const far = rows(
      REF.map((e, i) => (i === 2 ? [e[0], e[1] - 2, e[2], e[3], e[4], e[5]] : e)) as typeof REF,
    );
    expect(compareDetections(rows(REF), far).max_abs_px).toBeCloseTo(2, 3);
  });

  it("the order of the rows does not matter: swapping two rows of near-equal score leaves the verdict unchanged", () => {
    const swapped = [REF[1], REF[0], REF[2], REF[3]] as typeof REF;
    expect(compareDetections(rows(REF), rows(swapped))).toEqual(compareDetections(rows(REF), rows(REF)));
  });

  it("a detection above 0.5 whose nearest box in the other run is farther than 5 px, or that has none, is unmatched, in either direction", () => {
    const missing = rows(REF.filter((_, i) => i !== 2));
    const a = compareDetections(rows(REF), missing);
    expect(a.unmatched_ref).toBe(1);
    expect(a.unmatched_live).toBe(0);
    const b = compareDetections(missing, rows(REF));
    expect(b.unmatched_live).toBe(1);
    expect(b.unmatched_ref).toBe(0);
  });

  it("a match with another label lowers the label agreement", () => {
    const wrong = rows(REF.map((e, i) => (i === 0 ? [e[0], e[1], e[2], e[3], 2, e[5]] : e)) as typeof REF);
    const r = compareDetections(rows(REF), wrong);
    expect(r.label_agreement).toBeCloseTo(4 / 6, 12); // 3 matches each way, 2 of them agree each way
    expect(r.max_abs_px).toBe(0);
  });

  it("a row at 0.49 in one run and 0.51 in the other is still matched (the band)", () => {
    const a = rows([[1, 1, 50, 50, 0, 0.51]]);
    const b = rows([[1, 1, 50, 50, 0, 0.49]]);
    const r = compareDetections(a, b);
    expect(r.unmatched_ref).toBe(0);
    expect(r.max_abs_px).toBe(0);
  });
});
