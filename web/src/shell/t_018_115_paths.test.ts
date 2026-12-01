// T-018-115 [red] · FR-018-90 FR-018-91: the old URLs map to the App and the Knowledge sub-pages, the links of the app are built in one place.
// Oracles: the mapping table of FR-018-90, written by hand from the owner's feedback of 2026-12-01 (not produced by the code).
import { describe, expect, it } from "vitest";
import {
  casePath,
  knowledgePath,
  legacyTarget,
  methodPath,
  studioRunPath,
  studioToolPath,
} from "~/shell/paths";

describe("FR-018-90 · legacyTarget", () => {
  const table: Array<[string, string]> = [
    ["/cases", "/app/"],
    ["/cases/", "/app/"],
    ["/cases/A3", "/app/A3/"],
    ["/cases/A3/", "/app/A3/"],
    ["/theory", "/knowledge/theory/"],
    ["/theory/", "/knowledge/theory/"],
    ["/methods", "/knowledge/methods/"],
    ["/methods/m07/", "/knowledge/methods/m07/"],
    ["/results", "/knowledge/results/"],
    ["/studio", "/knowledge/studio/"],
    ["/studio/tools/pitstudio/", "/knowledge/studio/tools/pitstudio/"],
    ["/studio/runs", "/knowledge/studio/runs/"],
    [
      "/studio/runs/20261201T051646Z-b2-sdg-gallery/",
      "/knowledge/studio/runs/20261201T051646Z-b2-sdg-gallery/",
    ],
    ["/studio/gpu", "/knowledge/studio/gpu/"],
  ];
  for (const [from, to] of table) {
    it(`FR-018-90 · ${from} gives ${to}`, () => {
      expect(legacyTarget(from)).toBe(to);
    });
  }

  it("FR-018-90 · a path that is not an old one gives null", () => {
    for (const p of [
      "/",
      "/app",
      "/app/A3/",
      "/knowledge/",
      "/knowledge/studio/",
      "/charts",
      "/other",
      "/cases2",
      "/studios",
    ]) {
      expect(legacyTarget(p)).toBeNull();
    }
  });

  it("FR-018-90 · the target is always inside the app, never a protocol-relative or external address", () => {
    for (const p of [
      "/cases/%2F%2Fevil.example",
      "/studio//evil.example",
      "/cases//evil.example/",
      "/cases/\\\\x",
    ]) {
      const target = legacyTarget(p);
      expect(target?.startsWith("/")).toBe(true);
      expect(target?.startsWith("//")).toBe(false);
      expect(target?.includes("\\")).toBe(false);
    }
  });
});

describe("FR-018-88 · the paths of the app", () => {
  it("FR-018-88 · a case is inside the App, with an optional tab", () => {
    expect(casePath("A3")).toBe("/app/A3/");
    expect(casePath("A3", "replay")).toBe("/app/A3/?tab=replay");
  });
  it("FR-018-91 · the Knowledge pages", () => {
    expect(knowledgePath()).toBe("/knowledge/");
    expect(knowledgePath("theory")).toBe("/knowledge/theory/");
    expect(methodPath("m07")).toBe("/knowledge/methods/m07/");
    expect(studioToolPath("pitstudio")).toBe("/knowledge/studio/tools/pitstudio/");
    expect(studioRunPath("a b")).toBe("/knowledge/studio/runs/a%20b/");
  });
});
