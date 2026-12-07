// The C1 workbench model (spec 010 FR-010-04, FR-010-05, FR-010-10): the section the visitor edits, the ranges of its controls, the strict
// reading of the URL query, and the slope-section document the section engine solves. The ground and the face come from the published run
// `c1-wall-sections` (the section charts of the three wall sections); nothing about the pit is typed in. The strength inputs are the
// illustrative, UNVERIFIED ones of that run (no rock-mass data of the pit is sourced).
import type { C1SlopeSection } from "~/contracts/generated/slope-section";

export const SECTION_KEYS = ["s1", "s2", "s3"] as const;
export type SectionKey = (typeof SECTION_KEYS)[number];
export const DEFAULT_SECTION: SectionKey = "s2"; // mean-case F above 1 with a PoF of about 10 % for the Mohr-Coulomb inputs: a case where both numbers move
export const LIVE_CANDIDATES = 64; // FR-010-04: "PoF over the 64 most critical surfaces of the mean case"
export const POF_SEED = 20261007; // the recipe seed of the published run
export const SEARCH = {
  entry_points: 40,
  exit_points: 40,
  radius_ratios: 8,
  rho_min: 1.02,
  rho_max: 4.0,
} as const;
export const COHESION_CV = 0.3; // illustrative spread of c', UNVERIFIED
export const FRICTION_SD_DEG = 3; // illustrative spread of phi', UNVERIFIED

export type ControlKey = "cohesion" | "friction" | "unit-weight" | "ru" | "slices" | "samples";
export type HbKey = "gsi" | "mi" | "sci" | "d";
export type FieldKey = ControlKey | HbKey;
export type Model = "mc" | "hb";

export interface Range {
  /** The URL query key of the control. */
  param: string;
  lo: number;
  hi: number;
  loOpen?: boolean;
  hiOpen?: boolean;
  integer?: boolean;
  unit: string;
}

/** The ranges of FR-010-07 with the web caps of FR-010-10 (n_s at most 200, N at most 100000). */
export const RANGES: Record<FieldKey, Range> = {
  cohesion: { param: "c", lo: 0, hi: 100000, unit: "kPa" },
  friction: { param: "phi", lo: 0, hi: 60, unit: "°" },
  "unit-weight": { param: "gamma", lo: 0, hi: 40, loOpen: true, unit: "kN/m³" },
  ru: { param: "ru", lo: 0, hi: 1, hiOpen: true, unit: "" },
  slices: { param: "ns", lo: 10, hi: 200, integer: true, unit: "" },
  samples: { param: "n", lo: 1, hi: 100000, integer: true, unit: "" },
  gsi: { param: "gsi", lo: 0, hi: 100, unit: "" },
  mi: { param: "mi", lo: 0, hi: 100, loOpen: true, unit: "" },
  sci: { param: "sci", lo: 0, hi: 1000, loOpen: true, unit: "MPa" },
  d: { param: "d", lo: 0, hi: 1, unit: "" },
};

export const CONTROL_KEYS: ControlKey[] = ["cohesion", "friction", "unit-weight", "ru", "slices", "samples"];
export const HB_KEYS: HbKey[] = ["gsi", "mi", "sci", "d"];

export function inRange(v: number, r: Range): boolean {
  if (!Number.isFinite(v)) return false;
  if (r.integer && !Number.isInteger(v)) return false;
  if (r.loOpen ? v <= r.lo : v < r.lo) return false;
  if (r.hiOpen ? v >= r.hi : v > r.hi) return false;
  return true;
}

/** The interval in notation that needs no translation: `[0, 100000]`, `(0, 40]`, `[0, 1)`. */
export function intervalText(r: Range): string {
  return `${r.loOpen ? "(" : "["}${r.lo}, ${r.hi}${r.hiOpen ? ")" : "]"}`;
}

/** A number from the text of a control or of the query; null for an empty, non-numeric, NaN or infinite one. */
export function parseNumeric(text: string | null | undefined): number | null {
  if (text === null || text === undefined) return null;
  const trimmed = text.trim();
  if (trimmed === "" || !/^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$/.test(trimmed)) return null;
  const v = Number(trimmed);
  return Number.isFinite(v) ? v : null;
}

export interface Values {
  cohesion: number;
  friction: number;
  "unit-weight": number;
  ru: number;
  slices: number;
  samples: number;
  gsi: number;
  mi: number;
  sci: number;
  d: number;
}

/** The inputs the run published and the workbench opens with: illustrative and UNVERIFIED. */
export const DEFAULTS: Values = {
  cohesion: 150,
  friction: 38,
  "unit-weight": 26,
  ru: 0.2,
  slices: 50,
  samples: 2000,
  gsi: 50,
  mi: 10,
  sci: 60,
  d: 0.7,
};

export interface Query {
  values: Values;
  section: SectionKey;
  model: Model;
  /** The fields whose query value was refused (their hint shows the range and the unit; the default stays). */
  refused: FieldKey[];
}

/** Reads the query strictly: a value outside its range, a non-number or a repeated key is refused and the default stays. */
export function parseQuery(search: string): Query {
  const params = new URLSearchParams(search);
  const values: Values = { ...DEFAULTS };
  const refused: FieldKey[] = [];
  for (const key of Object.keys(RANGES) as FieldKey[]) {
    const r = RANGES[key];
    const all = params.getAll(r.param);
    if (all.length === 0) continue;
    const v = all.length === 1 ? parseNumeric(all[0]) : null;
    if (v !== null && inRange(v, r)) values[key] = v;
    else refused.push(key);
  }
  const s = params.get("s");
  const section = (SECTION_KEYS as readonly string[]).includes(`s${s}`)
    ? (`s${s}` as SectionKey)
    : DEFAULT_SECTION;
  const model: Model = params.get("model") === "hb" ? "hb" : "mc";
  return { values, section, model, refused };
}

export interface BaseSection {
  key: SectionKey;
  sectionId: string;
  ground: [number, number][];
  crest: number;
  toe: number;
}

const isPoint = (p: unknown): p is [number, number] =>
  Array.isArray(p) && p.length === 2 && p.every((v) => typeof v === "number" && Number.isFinite(v));

/** The base section of a published section chart (`c1-wall-sN-section`): the ground polyline and the face polyline. Null when unusable. */
export function baseFromChart(chart: unknown, key: SectionKey): BaseSection | null {
  if (typeof chart !== "object" || chart === null) return null;
  const c = chart as { kind?: unknown; status?: unknown; section?: { polylines?: unknown } };
  if (c.kind !== "chart-series" || c.status !== "ok" || !Array.isArray(c.section?.polylines)) return null;
  const lines = c.section.polylines as { id?: unknown; role?: unknown; points?: unknown }[];
  const ground = lines.find((l) => l.role === "ground")?.points;
  const face = lines.find((l) => l.id === "face")?.points;
  if (!Array.isArray(ground) || ground.length < 2 || !ground.every(isPoint)) return null;
  if (!Array.isArray(face) || face.length !== 2 || !face.every(isPoint)) return null;
  const [crest, toe] = face as [number, number][];
  return {
    key,
    sectionId: `usgs-3dep-bingham-${key}`,
    ground: ground as [number, number][],
    crest: (crest as [number, number])[0],
    toe: (toe as [number, number])[0],
  };
}

type Distribution = NonNullable<C1SlopeSection["analysis"]["pof"]>["distributions"][number];

/** The slope-section document of the section and the control values; the PoF spreads are illustrative and UNVERIFIED. */
export function buildDocument(base: BaseSection, v: Values, model: Model): C1SlopeSection {
  const material =
    model === "mc"
      ? {
          id: "rock",
          model: "mohr-coulomb" as const,
          unit_weight_kn_per_m3: v["unit-weight"],
          cohesion_kpa: v.cohesion,
          friction_angle_deg: v.friction,
        }
      : {
          id: "monzonite",
          model: "hoek-brown" as const,
          unit_weight_kn_per_m3: v["unit-weight"],
          gsi: v.gsi,
          m_i: v.mi,
          sigma_ci_mpa: v.sci,
          disturbance_d: v.d,
        };
  const distributions: Distribution[] =
    model === "mc"
      ? [
          ...(v.cohesion > 0
            ? [
                {
                  material_id: "rock",
                  parameter: "cohesion_kpa",
                  distribution: "lognormal",
                  mean: v.cohesion,
                  cv: COHESION_CV,
                } as Distribution,
              ]
            : []),
          {
            material_id: "rock",
            parameter: "friction_angle_deg",
            distribution: "normal",
            mean: v.friction,
            sd: FRICTION_SD_DEG,
            truncate_lower: 0,
            truncate_upper: 60,
          },
        ]
      : [
          {
            material_id: "monzonite",
            parameter: "gsi",
            distribution: "normal",
            mean: v.gsi,
            sd: 5,
            truncate_lower: Math.min(10, v.gsi),
            truncate_upper: 100,
          },
          {
            material_id: "monzonite",
            parameter: "sigma_ci_mpa",
            distribution: "lognormal",
            mean: v.sci,
            cv: COHESION_CV,
          },
        ];
  return {
    schema_version: "1.0",
    section_id: base.sectionId,
    source: { kind: "editor", site_label: "Bingham Canyon west wall, 3DEP 2018 (provisional)" },
    ground: base.ground as C1SlopeSection["ground"],
    crest_x_m: base.crest,
    toe_x_m: base.toe,
    materials: [material] as C1SlopeSection["materials"],
    pore_pressure_ratio: v.ru,
    analysis: {
      mode: "live",
      methods: ["bishop", "spencer"],
      slices: v.slices,
      search: { ...SEARCH },
      pof: {
        samples: v.samples,
        candidates: LIVE_CANDIDATES,
        seed: POF_SEED,
        distributions: distributions as never,
      },
    },
  };
}

/** The part of the critical circle that slides: x from entry to exit, z on the lower arc. */
export function arcPoints(
  c: { entry_x_m: number; exit_x_m: number; centre_x_m: number; centre_z_m: number; radius_m: number },
  count = 60,
): [number, number][] {
  const out: [number, number][] = [];
  for (let i = 0; i < count; i++) {
    const x = c.entry_x_m + ((c.exit_x_m - c.entry_x_m) * i) / (count - 1);
    const dz = Math.sqrt(Math.max(c.radius_m ** 2 - (x - c.centre_x_m) ** 2, 0));
    out.push([x, c.centre_z_m - dz]);
  }
  return out;
}

export interface BakedRow {
  section: string;
  model: string;
  cohesion: number;
  friction: number;
  unitWeight: number;
  ru: number;
  slices: number;
  samples: number;
  candidates: number;
  seed: number;
  failures: number;
  pofPercent: number;
  loPercent: number;
  hiPercent: number;
}

/** The rows of the baked-PoF table chart; a malformed row is dropped (nothing guessed). */
export function readBaked(chart: unknown): BakedRow[] {
  if (typeof chart !== "object" || chart === null) return [];
  const c = chart as { status?: unknown; table?: { columns?: { id?: unknown }[]; rows?: unknown[] } };
  if (c.status !== "ok" || !Array.isArray(c.table?.columns) || !Array.isArray(c.table?.rows)) return [];
  const ids = c.table.columns.map((col) => col.id);
  const out: BakedRow[] = [];
  for (const row of c.table.rows) {
    if (!Array.isArray(row)) continue;
    const at = (id: string): unknown => row[ids.indexOf(id)];
    const n = (id: string): number => (typeof at(id) === "number" ? (at(id) as number) : Number.NaN);
    const r: BakedRow = {
      section: String(at("section")),
      model: String(at("model")),
      cohesion: n("cohesion-kpa"),
      friction: n("friction-deg"),
      unitWeight: n("unit-weight"),
      ru: n("ru"),
      slices: n("slices"),
      samples: n("samples"),
      candidates: n("candidates"),
      seed: n("seed"),
      failures: n("failures"),
      pofPercent: n("pof-percent"),
      loPercent: n("wilson-lower-percent"),
      hiPercent: n("wilson-upper-percent"),
    };
    if (
      [
        r.cohesion,
        r.friction,
        r.unitWeight,
        r.ru,
        r.samples,
        r.candidates,
        r.pofPercent,
        r.loPercent,
        r.hiPercent,
      ].every(Number.isFinite)
    )
      out.push(r);
  }
  return out;
}
