// @vitest-environment node
// FR-018-63 · FR-018-51 · FR-018-52 · FR-010-01 · FR-010-02 · FR-010-07 · FR-010-08 · FR-010-09 · FR-010-10: the TypeScript section engine of
// the C1 workbench equals the Python limit-equilibrium reference (pitstudio.slope) on the three published wall sections, for the published
// Hoek-Brown inputs and for the Mohr-Coulomb inputs the workbench opens with, and refuses hostile input.
//
// Oracle: the fixture `web/src/cases/c1/c1-section-parity.json`, written by `pitstudio_pipeline.slope.c1_workbench_parity` from the Python
// reference (never typed in). Tolerance of FR-018-51 for an iterative function: |y_ts - y_py| <= 1e-12 s_y + rtol |y_py| with
// rtol = max(1e-9, 10 x the solver tolerance 1e-9) = 1e-8, s_y the unit scale (1 for F, 1 m for a coordinate, 1 degree for theta, 1 kPa
// for c'). FR-018-52: the failing-sample count equals the reference's exactly when fed the reference's sample matrix, and with its own
// generator it satisfies |p_ts - p_py| <= 3 sqrt(p_py (1 - p_py) / N) + 1 / N.
//
// `C1_PARITY_WRITE=1 pnpm vitest run c1SectionParity` writes the parity report `public/assets/c1-workbench-parity.json` that the C1 page
// reads (FR-018-63: without a passing report for this engine version the workbench shows the precomputed results only); the last test
// of the file fails when the committed report is not the one of the current fixture and engine sources.
import { createHash } from "node:crypto";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { hoekBrownToMohrCoulomb } from "./hoekBrown";
import {
  analyseSection,
  bishopFos,
  type Circle,
  type CircleRejected,
  InvalidSectionError,
  prepareSection,
  SECTION_ENGINE_VERSION,
  spencerFos,
  validateSection,
} from "./sectionLem";
import {
  candidateIndices,
  checkSeed,
  type Distribution,
  drawSamples,
  InvalidSamplingError,
  minimumFactors,
  probabilityOfFailure,
} from "./sectionPof";

const FIXTURE_URL = new URL("../../../cases/c1/c1-section-parity.json", import.meta.url);
const REPORT_URL = new URL("../../../../public/assets/c1-workbench-parity.json", import.meta.url);
const RTOL = 1e-8;
const ATOL = 1e-12;

interface RefCircle {
  index: number;
  circle: Circle;
  bishop: { fos?: number; iterations?: number; rejected?: string };
  spencer: { fos?: number; theta_deg?: number; iterations?: number; rejected?: string };
}
interface RefRow {
  fos: number;
  critical_circle: Circle;
  iterations: number;
  rejected_circles: number;
  theta_deg?: number;
}
interface RefCase {
  id: string;
  wall: string;
  model: string;
  document: unknown;
  grid_circles: number;
  analysis: Record<string, RefRow>;
  circles: RefCircle[];
  probe_pof: {
    n: number;
    candidates: number;
    seed: number;
    distributions: Distribution[];
    samples: Record<string, number[]>;
    candidate_circles: Circle[];
    min_factors: (number | null)[];
    failures: number;
  };
  prng_pof: { n: number; candidates: number; seed: number; failures: number; pof: number };
}
interface Fixture {
  hoek_brown_conversion: {
    gsi: number;
    m_i: number;
    sigma_ci_mpa: number;
    d: number;
    sigma_n_kpa: number;
    c_kpa: number;
    phi_deg: number;
  }[];
  cases: RefCase[];
}

const fixtureText = readFileSync(FIXTURE_URL, "utf-8");
const fixture = JSON.parse(fixtureText) as Fixture;

/** The largest ratio |y_ts - y_py| / (atol + rtol |y_py|) seen; at most 1 passes. */
const worst = { ratio: 0, absolute: 0, relative: 0, checked: 0 };
function agree(ts: number, py: number, what: string, scale = 1): void {
  const allowed = ATOL * scale + RTOL * Math.abs(py);
  const diff = Math.abs(ts - py);
  worst.checked++;
  worst.absolute = Math.max(worst.absolute, diff);
  worst.relative = Math.max(worst.relative, diff / Math.max(Math.abs(py), 1e-300));
  worst.ratio = Math.max(worst.ratio, diff / allowed);
  if (!(diff <= allowed)) throw new Error(`${what}: ts ${ts} vs py ${py}, |diff| ${diff} > ${allowed}`);
}

const pointsOf = (c: Circle) => [c.entry_x_m, c.exit_x_m, c.centre_x_m, c.centre_z_m, c.radius_m];

describe("section engine parity with pitstudio.slope (FR-018-63)", () => {
  it("FR-018-51 · the Hoek-Brown to Mohr-Coulomb conversion equals the reference on >= 200 vectors, both ends of every range", () => {
    expect(fixture.hoek_brown_conversion.length).toBeGreaterThanOrEqual(200);
    for (const v of fixture.hoek_brown_conversion) {
      const r = hoekBrownToMohrCoulomb(v.gsi, v.m_i, v.sigma_ci_mpa, v.d, v.sigma_n_kpa);
      agree(r.cKpa, v.c_kpa, `c' at ${JSON.stringify(v)}`);
      agree(r.phiDeg, v.phi_deg, `phi' at ${JSON.stringify(v)}`);
    }
  });

  it("FR-010-01 · the fixture holds the three published sections, both strength models", () => {
    expect(fixture.cases.map((c) => c.id).sort()).toEqual([
      "usgs-3dep-bingham-s1",
      "usgs-3dep-bingham-s1-mc",
      "usgs-3dep-bingham-s2",
      "usgs-3dep-bingham-s2-mc",
      "usgs-3dep-bingham-s3",
      "usgs-3dep-bingham-s3-mc",
    ]);
  });

  for (const ref of fixture.cases) {
    describe(ref.id, () => {
      it(`FR-010-01 · ${ref.id}: Bishop and Spencer minimum, critical circle and rejected count equal the reference`, {
        timeout: 900_000,
      }, () => {
        const a = analyseSection(ref.document);
        const rows = Object.fromEntries(a.fos.map((r) => [r.method, r]));
        for (const method of ["bishop", "spencer"] as const) {
          const want = ref.analysis[method] as RefRow;
          const got = rows[method];
          expect(got?.status).toBe("ok");
          agree(got?.fos as number, want.fos, `${ref.id} ${method} F`);
          expect(got?.rejected_circles).toBe(want.rejected_circles);
          expect(got?.circles_evaluated).toBe(ref.grid_circles);
          const g = pointsOf(got?.critical_circle as Circle);
          const w = pointsOf(want.critical_circle);
          g.forEach((v, i) => {
            agree(v, w[i] as number, `${ref.id} ${method} critical circle[${i}]`);
          });
          if (method === "bishop") expect(got?.iterations).toBe(want.iterations);
          if (method === "spencer")
            agree(got?.theta_deg as number, want.theta_deg as number, `${ref.id} theta`);
        }
      });

      it(`FR-010-09 · ${ref.id}: ${ref.circles.length} sampled circles, Bishop and Spencer values and rejection classes equal the reference`, {
        timeout: 900_000,
      }, () => {
        const p = prepareSection(validateSection(ref.document));
        for (const rc of ref.circles) {
          if (rc.bishop.rejected !== undefined) {
            let reason = "";
            try {
              bishopFos(p, rc.circle);
            } catch (e) {
              reason = (e as CircleRejected).reason;
            }
            expect(reason).toBe(rc.bishop.rejected);
          } else {
            const b = bishopFos(p, rc.circle);
            agree(b.fos, rc.bishop.fos as number, `${ref.id} circle ${rc.index} Bishop F`);
            expect(b.iterations).toBe(rc.bishop.iterations);
          }
          if (rc.spencer.rejected !== undefined) {
            let reason = "";
            try {
              spencerFos(p, rc.circle);
            } catch (e) {
              reason = (e as CircleRejected).reason;
            }
            expect(reason).toBe(rc.spencer.rejected);
          } else {
            const s = spencerFos(p, rc.circle);
            agree(s.fos, rc.spencer.fos as number, `${ref.id} circle ${rc.index} Spencer F`);
            agree(s.theta_deg, rc.spencer.theta_deg as number, `${ref.id} circle ${rc.index} theta`);
          }
        }
      });

      it(`FR-018-52 · ${ref.id}: fed the reference's sample matrix the failing count is exactly the reference's`, {
        timeout: 900_000,
      }, () => {
        const probe = ref.probe_pof;
        const p = prepareSection(validateSection(ref.document));
        const dists = probe.distributions;
        // the generator: the same samples as numpy's PCG64 through SeedSequence (P-018-04), by inverse CDF
        const own = drawSamples(dists, probe.n, probe.seed);
        for (const [key, values] of Object.entries(probe.samples)) {
          const mine = own.get(key) as Float64Array;
          values.forEach((v, i) => {
            agree(mine[i] as number, v, `${ref.id} sample ${key}[${i}]`);
          });
        }
        // the candidate set: the same circles
        const { indices, arrays } = candidateIndices(p, probe.candidates);
        indices.forEach((idx, j) => {
          const c = probe.candidate_circles[j] as Circle;
          const mine = [arrays.ee[idx], arrays.xx[idx], arrays.cx[idx], arrays.cz[idx], arrays.rad[idx]].map(
            (v, i) => (p.mirrored && i < 3 ? -(v as number) : (v as number)),
          );
          mine.forEach((v, i) => {
            agree(v, pointsOf(c)[i] as number, `${ref.id} candidate ${j}[${i}]`);
          });
        });
        // the minima and the count, on the reference's own matrix
        const matrix = new Map(Object.entries(probe.samples).map(([k, v]) => [k, Float64Array.from(v)]));
        const mins = minimumFactors(ref.document, probe.candidate_circles, matrix, dists, probe.n);
        let failures = 0;
        mins.forEach((m, i) => {
          const want = probe.min_factors[i];
          if (want === null) expect(m).toBe(Number.POSITIVE_INFINITY);
          else agree(m, want as number, `${ref.id} sample ${i} minimum factor`);
          if (m < 1 || m === Number.POSITIVE_INFINITY) failures++;
        });
        expect(failures).toBe(probe.failures);
      });

      it(`FR-018-52 · ${ref.id}: the PoF at the published live settings (N, K, seed) is within 3 sqrt(p(1-p)/N) + 1/N of the reference`, {
        timeout: 3_600_000,
      }, () => {
        const want = ref.prng_pof;
        const r = probabilityOfFailure(ref.document, {
          n: want.n,
          candidates: want.candidates,
          seed: want.seed,
        });
        const bound = 3 * Math.sqrt((want.pof * (1 - want.pof)) / want.n) + 1 / want.n;
        expect(Math.abs(r.pof - want.pof)).toBeLessThanOrEqual(bound);
      });
    });
  }
});

// biome-ignore lint/suspicious/noExplicitAny: a hostile document is mutated field by field
type Doc = Record<string, any>;
const clone = (doc: unknown): Doc => JSON.parse(JSON.stringify(doc)) as Doc;

describe("hostile sections and controls are refused with the field and its valid range (FR-010-07, FR-010-10)", () => {
  const base = (fixture.cases.find((c) => c.id === "usgs-3dep-bingham-s3-mc") as RefCase).document;
  const hostile: [string, (d: Doc) => void, string][] = [
    [
      "a negative cohesion",
      (d) => {
        d.materials[0].cohesion_kpa = -1;
      },
      "/materials/0/cohesion_kpa",
    ],
    [
      "a cohesion above 100000 kPa",
      (d) => {
        d.materials[0].cohesion_kpa = 100001;
      },
      "/materials/0/cohesion_kpa",
    ],
    [
      "a friction angle of 61 degrees",
      (d) => {
        d.materials[0].friction_angle_deg = 61;
      },
      "/materials/0/friction_angle_deg",
    ],
    [
      "a unit weight of 0",
      (d) => {
        d.materials[0].unit_weight_kn_per_m3 = 0;
      },
      "/materials/0/unit_weight_kn_per_m3",
    ],
    [
      "a unit weight above 40",
      (d) => {
        d.materials[0].unit_weight_kn_per_m3 = 41;
      },
      "/materials/0/unit_weight_kn_per_m3",
    ],
    [
      "r_u of 1",
      (d) => {
        d.pore_pressure_ratio = 1;
      },
      "/pore_pressure_ratio",
    ],
    [
      "a negative r_u",
      (d) => {
        d.pore_pressure_ratio = -0.1;
      },
      "/pore_pressure_ratio",
    ],
    [
      "9 slices",
      (d) => {
        d.analysis.slices = 9;
      },
      "/analysis/slices",
    ],
    [
      "201 slices (the web cap)",
      (d) => {
        d.analysis.slices = 201;
      },
      "/analysis/slices",
    ],
    [
      "a fractional slice count",
      (d) => {
        d.analysis.slices = 50.5;
      },
      "/analysis/slices",
    ],
    [
      "100001 samples (the web cap)",
      (d) => {
        d.analysis.pof.samples = 100001;
      },
      "/analysis/pof/samples",
    ],
    [
      "0 samples",
      (d) => {
        d.analysis.pof.samples = 0;
      },
      "/analysis/pof/samples",
    ],
    [
      "fewer than 2 ground vertices",
      (d) => {
        d.ground = [[0, 0]];
      },
      "/ground",
    ],
    [
      "a non-increasing ground x",
      (d) => {
        d.ground[5][0] = d.ground[4][0];
      },
      "/ground/5/0",
    ],
    [
      "a non-finite ground z",
      (d) => {
        d.ground[3][1] = Number.POSITIVE_INFINITY;
      },
      "/ground/3",
    ],
    [
      "a crest outside the ground",
      (d) => {
        d.crest_x_m = -5;
      },
      "/crest_x_m",
    ],
    [
      "a slope height of 0",
      (d) => {
        d.toe_x_m = d.crest_x_m;
      },
      "/crest_x_m",
    ],
    [
      "an unknown method",
      (d) => {
        d.analysis.methods = ["janbu"];
      },
      "/analysis/methods",
    ],
    [
      "an unknown material model",
      (d) => {
        d.materials[0].model = "elastic";
      },
      "/materials/0/model",
    ],
    [
      "Hoek-Brown fields on a Mohr-Coulomb material",
      (d) => {
        d.materials[0].gsi = 50;
      },
      "/materials/0/gsi",
    ],
    [
      "more than 100000 trial circles",
      (d) => {
        d.analysis.search = {
          ...d.analysis.search,
          entry_points: 1000,
          exit_points: 1000,
          radius_ratios: 1,
        };
      },
      "/analysis/search",
    ],
    [
      "rho_min above rho_max",
      (d) => {
        d.analysis.search.rho_min = 5;
      },
      "/analysis/search/rho_min",
    ],
    [
      "a missing materials list",
      (d) => {
        delete d.materials;
      },
      "/materials",
    ],
  ];
  for (const [name, mutate, field] of hostile) {
    it(`FR-010-07 · ${name} raises InvalidSectionError at ${field} and returns no factor of safety`, () => {
      const d = clone(base);
      mutate(d);
      let caught: unknown;
      try {
        analyseSection(d);
      } catch (e) {
        caught = e;
      }
      expect(caught).toBeInstanceOf(InvalidSectionError);
      expect((caught as InvalidSectionError).field).toBe(field);
      expect((caught as InvalidSectionError).validRange.length).toBeGreaterThan(0);
    });
  }

  it("FR-010-07 · a non-finite number in the section is refused (NaN is not valid JSON, so it reaches the engine only from a control)", () => {
    const d = clone(base);
    d.materials[0].cohesion_kpa = Number.NaN;
    expect(() => analyseSection(d)).toThrow(InvalidSectionError);
  });

  it("FR-010-07 · a section that is not an object is refused", () => {
    for (const bad of [null, 3, "x", [], undefined])
      expect(() => validateSection(bad)).toThrow(InvalidSectionError);
  });

  it("FR-010-08 · a bad sample count, candidate count, seed or distribution raises InvalidSamplingError before any sample is drawn", () => {
    for (const bad of [0, -1, 1.5, 100001, Number.NaN]) {
      expect(() => probabilityOfFailure(base, { n: bad })).toThrow(InvalidSamplingError);
    }
    expect(() => probabilityOfFailure(base, { n: 10, candidates: 0 })).toThrow(InvalidSamplingError);
    expect(() => probabilityOfFailure(base, { n: 10, candidates: 1_000_000 })).toThrow(InvalidSamplingError);
    for (const seed of [-1, 1.5, Number.NaN, 2 ** 60])
      expect(() => checkSeed(seed)).toThrow(InvalidSamplingError);
    const a = clone(base);
    a.analysis.pof.distributions[0] = { ...a.analysis.pof.distributions[0], cv: -1 };
    expect(() => probabilityOfFailure(a, { n: 10, candidates: 2, seed: 1 })).toThrow(InvalidSamplingError);
    const b = clone(base);
    b.analysis.pof.distributions[1] = { ...b.analysis.pof.distributions[1], sd: 0 };
    expect(() => probabilityOfFailure(b, { n: 10, candidates: 2, seed: 1 })).toThrow(InvalidSamplingError);
    const c = clone(base);
    c.analysis.pof.distributions[1] = {
      ...c.analysis.pof.distributions[1],
      truncate_lower: 70,
      truncate_upper: 60,
    };
    expect(() => probabilityOfFailure(c, { n: 10, candidates: 2, seed: 1 })).toThrow(InvalidSamplingError);
  });
});

describe("the parity report of the build (FR-018-63)", () => {
  const sha = (text: string): string => createHash("sha256").update(text).digest("hex");
  const sources = ["hoekBrown.ts", "sectionLem.ts", "sectionPof.ts"].map((f) =>
    readFileSync(new URL(`./${f}`, import.meta.url), "utf-8"),
  );
  const engineSha = sha(sources.map(sha).join(":"));

  function report() {
    return {
      kind: "c1-workbench-parity-report",
      schema_version: "1.0",
      engine: "geotech-section",
      engine_version: SECTION_ENGINE_VERSION,
      reference: "pitstudio.slope (lem, pof, hoekbrown), Python, numpy",
      class: "analytical-iterative",
      tolerance: {
        atol_s_y: ATOL,
        rtol: RTOL,
        statement: "|y_ts - y_py| <= 1e-12 s_y + rtol |y_py|, rtol = max(1e-9, 10 x 1e-9) (FR-018-51)",
      },
      pof_tolerance:
        "failing count equal on the reference sample matrix; own generator within 3 sqrt(p(1-p)/N) + 1/N (FR-018-52)",
      fixture_sha256: sha(fixtureText),
      engine_sha256: engineSha,
      cases: fixture.cases.map((c) => c.id),
      values_compared: worst.checked,
      max_observed_error: {
        absolute: worst.absolute,
        relative: worst.relative,
        ratio_to_tolerance: worst.ratio,
      },
      verdict: worst.ratio <= 1 && worst.checked > 0 ? "pass" : "fail",
    };
  }

  it("FR-018-63 · the parity report of this engine version passes and is the one of the current fixture and engine sources", () => {
    const fresh = report();
    expect(fresh.verdict).toBe("pass");
    if (process.env.C1_PARITY_WRITE === "1") {
      mkdirSync(new URL("./", REPORT_URL), { recursive: true });
      writeFileSync(REPORT_URL, `${JSON.stringify(fresh, null, 1)}\n`, "utf-8");
    }
    const committed = JSON.parse(readFileSync(REPORT_URL, "utf-8")) as Record<string, unknown>;
    expect(committed.verdict).toBe("pass");
    expect(committed.engine_version).toBe(SECTION_ENGINE_VERSION);
    expect(committed.fixture_sha256).toBe(fresh.fixture_sha256);
    expect(committed.engine_sha256).toBe(fresh.engine_sha256);
  });
});
