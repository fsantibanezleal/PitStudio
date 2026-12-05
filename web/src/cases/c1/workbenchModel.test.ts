// @vitest-environment node
// FR-010-10 · FR-010-07 · FR-010-04 · FR-018-63: the model of the C1 workbench: the strict reading of the control values and of the URL
// query, the section built from the published run, and the document handed to the section engine.
//
// Oracles (independent of the code under test): the ranges of FR-010-07 with the web caps of FR-010-10 written out below; the published
// section charts of the run `c1-wall-sections` and the parity fixture of the engine (written by the Python reference, never typed in);
// the Bishop and Spencer factors of the published sections (2.753, 1.866, 1.681 and 2.755, 1.863, 1.680, run c1-wall-sections).
import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { analyseSection, validateSection } from "~/engines/analytical/geotech/sectionLem";
import {
  arcPoints,
  baseFromChart,
  buildDocument,
  DEFAULT_SECTION,
  DEFAULTS,
  inRange,
  intervalText,
  parseNumeric,
  parseQuery,
  RANGES,
  readBaked,
  SECTION_KEYS,
} from "./workbenchModel";

const RUN = "20261124T032001Z-c1-wall-sections";
const chartUrl = (k: string) =>
  new URL(`../../../public/assets/${RUN}/charts/c1-wall-${k}-section.json`, import.meta.url);
const fixture = JSON.parse(readFileSync(new URL("./c1-section-parity.json", import.meta.url), "utf-8")) as {
  cases: { id: string; document: { ground: number[][]; crest_x_m: number; toe_x_m: number } }[];
};

describe("the controls and the query are read strictly (FR-010-10)", () => {
  it("FR-010-10 · the ranges are those of FR-010-07 with the web caps", () => {
    expect(intervalText(RANGES.cohesion)).toBe("[0, 100000]");
    expect(intervalText(RANGES.friction)).toBe("[0, 60]");
    expect(intervalText(RANGES["unit-weight"])).toBe("(0, 40]");
    expect(intervalText(RANGES.ru)).toBe("[0, 1)");
    expect(intervalText(RANGES.slices)).toBe("[10, 200]");
    expect(intervalText(RANGES.samples)).toBe("[1, 100000]");
    expect(RANGES["unit-weight"].unit).toBe("kN/m³");
    expect(RANGES.friction.unit).toBe("°");
  });

  it("FR-010-10 · the boundaries: closed ends accept, open ends refuse, an integer control refuses a fraction", () => {
    expect(inRange(0, RANGES.cohesion)).toBe(true);
    expect(inRange(100000, RANGES.cohesion)).toBe(true);
    expect(inRange(-1e-9, RANGES.cohesion)).toBe(false);
    expect(inRange(0, RANGES["unit-weight"])).toBe(false);
    expect(inRange(40, RANGES["unit-weight"])).toBe(true);
    expect(inRange(1, RANGES.ru)).toBe(false);
    expect(inRange(0.999999, RANGES.ru)).toBe(true);
    expect(inRange(10, RANGES.slices)).toBe(true);
    expect(inRange(9, RANGES.slices)).toBe(false);
    expect(inRange(50.5, RANGES.slices)).toBe(false);
    expect(inRange(200, RANGES.slices)).toBe(true);
    expect(inRange(201, RANGES.slices)).toBe(false);
    expect(inRange(Number.NaN, RANGES.friction)).toBe(false);
    expect(inRange(Number.POSITIVE_INFINITY, RANGES.friction)).toBe(false);
  });

  it("FR-010-10 · empty, non-numeric, NaN and infinite texts are not numbers", () => {
    for (const bad of [
      "",
      " ",
      "abc",
      "NaN",
      "Infinity",
      "-Infinity",
      "1e999",
      "1,5",
      "0x10",
      "1 2",
      null,
      undefined,
    ])
      expect(parseNumeric(bad as string)).toBeNull();
    expect(parseNumeric("150")).toBe(150);
    expect(parseNumeric(" -0.5 ")).toBe(-0.5);
    expect(parseNumeric("1e3")).toBe(1000);
    expect(parseNumeric(".25")).toBe(0.25);
  });

  const hostile: [string, string][] = [
    ["c", "-5"],
    ["phi", "61"],
    ["gamma", "41"],
    ["gamma", "0"],
    ["ru", "1.5"],
    ["ru", "1"],
    ["ns", "9"],
    ["ns", "201"],
    ["ns", "50.5"],
    ["n", "100001"],
    ["n", "0"],
    ["phi", "abc"],
    ["c", "NaN"],
    ["c", "Infinity"],
    ["c", ""],
  ];
  for (const [key, value] of hostile) {
    it(`FR-010-10 · the query ?${key}=${value} is refused and the default stays`, () => {
      const q = parseQuery(`?${key}=${encodeURIComponent(value)}`);
      expect(q.values).toEqual(DEFAULTS);
      expect(q.refused.length).toBe(1);
      expect(RANGES[q.refused[0] as keyof typeof RANGES].param).toBe(key);
    });
  }

  it("FR-010-10 · a repeated key is refused; valid values, the section and the model are read", () => {
    expect(parseQuery("?c=10&c=20").refused).toEqual(["cohesion"]);
    const q = parseQuery("?c=200&phi=30&gamma=25&ru=0.1&ns=80&n=500&s=1&model=hb");
    expect(q.refused).toEqual([]);
    expect(q.values).toMatchObject({
      cohesion: 200,
      friction: 30,
      "unit-weight": 25,
      ru: 0.1,
      slices: 80,
      samples: 500,
    });
    expect(q.section).toBe("s1");
    expect(q.model).toBe("hb");
    expect(parseQuery("?s=9").section).toBe(DEFAULT_SECTION);
    expect(parseQuery("").model).toBe("mc");
  });
});

describe("the section comes from the published run and is the one the engine was proven on (FR-018-63)", () => {
  for (const k of SECTION_KEYS) {
    it(`FR-018-63 · the ground, crest and toe of published section ${k} equal those of the parity fixture`, () => {
      const base = baseFromChart(JSON.parse(readFileSync(chartUrl(k), "utf-8")), k);
      const ref = (
        fixture.cases.find((c) => c.id === `usgs-3dep-bingham-${k}`) as (typeof fixture.cases)[number]
      ).document;
      expect(base).not.toBeNull();
      expect(base?.crest).toBe(ref.crest_x_m);
      expect(base?.toe).toBe(ref.toe_x_m);
      expect(base?.ground.length).toBe(ref.ground.length);
      base?.ground.forEach((p, i) => {
        expect(p[0]).toBe((ref.ground[i] as number[])[0]);
        expect(Math.abs(p[1] - ((ref.ground[i] as number[])[1] as number))).toBeLessThan(1e-9);
      });
    });
  }

  it("FR-010-10 · a chart that is not an ok section chart gives no section", () => {
    for (const bad of [
      null,
      3,
      {},
      { kind: "chart-series", status: "not-run" },
      { kind: "chart-series", status: "ok", section: {} },
    ])
      expect(baseFromChart(bad, "s1")).toBeNull();
    const chart = JSON.parse(readFileSync(chartUrl("s1"), "utf-8"));
    chart.section.polylines = chart.section.polylines.filter((l: { id: string }) => l.id !== "face");
    expect(baseFromChart(chart, "s1")).toBeNull();
  });

  it("FR-010-01 · the Hoek-Brown document of the defaults reproduces the published factors of safety of section 1", {
    timeout: 300_000,
  }, () => {
    const base = baseFromChart(JSON.parse(readFileSync(chartUrl("s1"), "utf-8")), "s1");
    const doc = buildDocument(base as NonNullable<typeof base>, DEFAULTS, "hb");
    expect(() => validateSection(doc)).not.toThrow();
    const a = analyseSection(doc);
    expect(a.fos.find((r) => r.method === "bishop")?.fos).toBeCloseTo(2.753, 3);
    expect(a.fos.find((r) => r.method === "spencer")?.fos).toBeCloseTo(2.755, 3);
  });

  it("FR-010-01 · the Mohr-Coulomb document of the defaults reproduces the reference factors of section 2", {
    timeout: 300_000,
  }, () => {
    const base = baseFromChart(JSON.parse(readFileSync(chartUrl("s2"), "utf-8")), "s2");
    const doc = buildDocument(base as NonNullable<typeof base>, DEFAULTS, "mc");
    const ref = (
      fixture.cases.find((c) => c.id === "usgs-3dep-bingham-s2-mc") as unknown as {
        analysis: Record<string, { fos: number }>;
      }
    ).analysis;
    const a = analyseSection(doc);
    expect(a.fos.find((r) => r.method === "bishop")?.fos).toBeCloseTo((ref.bishop as { fos: number }).fos, 8);
    expect(a.fos.find((r) => r.method === "spencer")?.fos).toBeCloseTo(
      (ref.spencer as { fos: number }).fos,
      8,
    );
  });

  it("FR-010-07 · every control value in range builds a valid document, with a cohesion of zero too", () => {
    const base = baseFromChart(JSON.parse(readFileSync(chartUrl("s3"), "utf-8")), "s3");
    for (const c of [0, 1, 150, 100000])
      for (const phi of [0, 38, 60])
        expect(() =>
          validateSection(
            buildDocument(
              base as NonNullable<typeof base>,
              { ...DEFAULTS, cohesion: c, friction: phi },
              "mc",
            ),
          ),
        ).not.toThrow();
  });

  it("FR-010-10 · the arc of a circle lies on the circle between its entry and exit", () => {
    const c = { entry_x_m: 0, exit_x_m: 100, centre_x_m: 50, centre_z_m: 80, radius_m: 100 };
    const pts = arcPoints(c, 11);
    expect(pts[0]).toEqual([0, 80 - Math.sqrt(100 ** 2 - 50 ** 2)]);
    for (const [x, z] of pts) expect(Math.hypot(x - 50, z - 80)).toBeCloseTo(100, 9);
  });
});

describe("the baked PoF table (FR-010-04)", () => {
  const chart = (rows: unknown[]) => ({
    status: "ok",
    table: {
      columns: [
        "section",
        "model",
        "cohesion-kpa",
        "friction-deg",
        "unit-weight",
        "ru",
        "slices",
        "samples",
        "candidates",
        "seed",
        "failures",
        "pof-percent",
        "wilson-lower-percent",
        "wilson-upper-percent",
      ].map((id) => ({ id })),
      rows,
    },
  });

  it("FR-010-04 · a row is read by its column ids; a row with a missing number is dropped, never completed", () => {
    const good = [
      "usgs-3dep-bingham-s2",
      "mohr-coulomb",
      150,
      38,
      26,
      0.2,
      200,
      20000,
      1024,
      20261007,
      2000,
      10,
      9.6,
      10.4,
    ];
    const bad = [
      "usgs-3dep-bingham-s1",
      "mohr-coulomb",
      150,
      38,
      26,
      0.2,
      200,
      20000,
      1024,
      20261007,
      0,
      null,
      0,
      0.02,
    ];
    const rows = readBaked(chart([good, bad]));
    expect(rows.length).toBe(1);
    expect(rows[0]).toMatchObject({
      section: "usgs-3dep-bingham-s2",
      cohesion: 150,
      pofPercent: 10,
      loPercent: 9.6,
      hiPercent: 10.4,
    });
    expect(readBaked({ status: "not-run" })).toEqual([]);
    expect(readBaked(null)).toEqual([]);
  });
});
