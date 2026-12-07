// The C1 workbench (spec 010 US-010-1, FR-010-04, FR-010-05, FR-010-10, NFR-010-01, NFR-010-02): the visitor edits a wall section in the
// browser and reads the factor of safety (Bishop, Spencer) and the probability of failure of the section engine, which runs in a worker
// only after its parity report against the Python limit-equilibrium reference confirms it (FR-018-63). Every output carries "Educational,
// not design software"; the acceptance levels are empty, configurable and flagged UNVERIFIED; a control or query value outside its range
// keeps the last valid section, shows the range and the unit, and sends no request to the worker (FR-010-10, FR-018-41).
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import type { Analysis } from "~/engines/analytical/geotech/sectionLem";
import type { PofResult } from "~/engines/analytical/geotech/sectionPof";
import { SECTION_ENGINE_VERSION } from "~/engines/analytical/geotech/sectionVersion";
import { EnginePanel, type EngineState, type PanelTier } from "../EnginePanel";
import { chartArtefacts, useWebManifest } from "../manifest";
import {
  Cancelled,
  GeotechSolver,
  laneMedians,
  POF_GATE_MS,
  SOLVE_GATE_MS,
  SolverError,
} from "./solverClient";
import styles from "./workbench.module.css";
import {
  arcPoints,
  type BakedRow,
  type BaseSection,
  baseFromChart,
  buildDocument,
  CONTROL_KEYS,
  DEFAULT_SECTION,
  DEFAULTS,
  type FieldKey,
  HB_KEYS,
  inRange,
  intervalText,
  LIVE_CANDIDATES,
  type Model,
  POF_SEED,
  parseNumeric,
  parseQuery,
  RANGES,
  readBaked,
  SECTION_KEYS,
  type SectionKey,
  type Values,
} from "./workbenchModel";

const BAKED_ID = "c1-workbench-baked-pof";
const PARITY_PATH = "assets/c1-workbench-parity.json";
const AUTO_POF_DELAY_MS = 400;
const WAIT = "…";
const NONE = "—";

// ---------------------------------------------------------------------------------------------------------------------------------
// what the page reads: the parity report, the published sections and the baked PoF

interface Parity {
  status: "loading" | "confirmed" | "refused";
  ratio?: number;
}

function useParity(): Parity {
  const [parity, setParity] = useState<Parity>({ status: "loading" });
  useEffect(() => {
    const controller = new AbortController();
    fetch(`${import.meta.env.BASE_URL}${PARITY_PATH}`, { signal: controller.signal })
      .then((res) => (res.ok ? res.json() : null))
      .then((r: unknown) => {
        const o = (typeof r === "object" && r !== null ? r : {}) as Record<string, unknown>;
        const ratio = (o.max_observed_error as { ratio_to_tolerance?: unknown } | undefined)
          ?.ratio_to_tolerance;
        const ok =
          o.kind === "c1-workbench-parity-report" &&
          o.verdict === "pass" &&
          o.engine_version === SECTION_ENGINE_VERSION &&
          typeof ratio === "number" &&
          ratio <= 1;
        setParity(ok ? { status: "confirmed", ratio: ratio as number } : { status: "refused" });
      })
      .catch(() => {
        if (!controller.signal.aborted) setParity({ status: "refused" });
      });
    return () => controller.abort();
  }, []);
  return parity;
}

interface Bases {
  status: "loading" | "ready";
  sections: Partial<Record<SectionKey, BaseSection>>;
  baked: BakedRow[];
}

function useBases(enabled: boolean): Bases {
  const manifest = useWebManifest();
  const [state, setState] = useState<Bases>({ status: "loading", sections: {}, baked: [] });
  const key = manifest.artefacts.map((a) => a.id).join("|");
  // biome-ignore lint/correctness/useExhaustiveDependencies: `key` stands for the artefact list
  useEffect(() => {
    if (!enabled || manifest.status !== "ready") return;
    const controller = new AbortController();
    const get = (path: string) =>
      fetch(`${import.meta.env.BASE_URL}${path}`, { signal: controller.signal })
        .then((res) => (res.ok ? res.json() : null))
        .catch(() => null);
    const charts = chartArtefacts(manifest.artefacts, "C1");
    void Promise.all([
      ...SECTION_KEYS.map(async (k) => {
        const a = charts.find((x) => x.id === `c1-wall-${k}-section`);
        return [k, a ? baseFromChart(await get(a.path), k) : null] as const;
      }),
      (async () => {
        const a = charts.find((x) => x.id === BAKED_ID);
        return a ? readBaked(await get(a.path)) : [];
      })(),
    ]).then((all) => {
      if (controller.signal.aborted) return;
      const baked = all[all.length - 1] as BakedRow[];
      const sections: Bases["sections"] = {};
      for (const entry of all.slice(0, SECTION_KEYS.length) as (readonly [SectionKey, BaseSection | null])[])
        if (entry[1]) sections[entry[0]] = entry[1];
      setState({ status: "ready", sections, baked });
    });
    return () => controller.abort();
  }, [enabled, manifest.status, key]);
  return state;
}

// ---------------------------------------------------------------------------------------------------------------------------------
// the section figure

function zAt(ground: [number, number][], x: number): number {
  let best = ground[0] as [number, number];
  for (let i = 1; i < ground.length; i++) {
    const p = ground[i] as [number, number];
    const q = ground[i - 1] as [number, number];
    if (q[0] <= x && x <= p[0]) return q[1] + ((p[1] - q[1]) * (x - q[0])) / (p[0] - q[0]);
    if (Math.abs(p[0] - x) < Math.abs(best[0] - x)) best = p;
  }
  return best[1];
}

function SectionFigure({
  base,
  analysis,
  label,
  axisX,
  axisZ,
}: {
  base: BaseSection;
  analysis: Analysis | null;
  label: string;
  axisX: string;
  axisZ: string;
}) {
  const bishop = analysis?.fos.find((r) => r.method === "bishop" && r.critical_circle);
  const arc = bishop?.critical_circle ? arcPoints(bishop.critical_circle) : [];
  const xs = [base.crest, base.toe, ...arc.map((p) => p[0])];
  const x0 = Math.min(...xs) - 40;
  const x1 = Math.max(...xs) + 40;
  const ground = base.ground.filter((p) => p[0] >= x0 && p[0] <= x1);
  const zs = [...ground.map((p) => p[1]), ...arc.map((p) => p[1])];
  const z0 = Math.min(...zs) - 15;
  const z1 = Math.max(...zs) + 15;
  const w = x1 - x0;
  const h = z1 - z0;
  const path = (pts: [number, number][]) =>
    pts.map((p, i) => `${i ? "L" : "M"}${(p[0] - x0).toFixed(1)} ${(z1 - p[1]).toFixed(1)}`).join(" ");
  const face: [number, number][] = [
    [base.crest, zAt(base.ground, base.crest)],
    [base.toe, zAt(base.ground, base.toe)],
  ];
  const fs = Math.max(w, h) / 36;
  return (
    <svg
      className={styles.figure}
      viewBox={`0 0 ${w.toFixed(1)} ${h.toFixed(1)}`}
      role="img"
      aria-label={label}
      data-testid="c1-section-figure"
    >
      <title>{label}</title>
      <path
        d={`${path(ground)} L${w.toFixed(1)} ${h.toFixed(1)} L0 ${h.toFixed(1)} Z`}
        className={styles.ground}
      />
      <path d={path(ground)} className={styles.groundLine} />
      <path d={path(face)} className={styles.face} />
      {arc.length > 0 && <path d={path(arc)} className={styles.slip} data-testid="c1-slip-surface" />}
      <text x={w / 2} y={h - fs * 0.3} fontSize={fs} textAnchor="middle" className={styles.axis}>
        {axisX}
      </text>
      <text x={fs} y={fs * 1.4} fontSize={fs} className={styles.axis}>
        {axisZ}
      </text>
    </svg>
  );
}

// ---------------------------------------------------------------------------------------------------------------------------------
// one numeric control

interface FieldProps {
  field: FieldKey;
  label: string;
  committed: number;
  hint: string | null;
  onCommit: (field: FieldKey, value: number | null) => void;
}

function NumberField({ field, label, committed, hint, onCommit }: FieldProps) {
  const [text, setText] = useState(String(committed));
  const last = useRef(committed);
  if (last.current !== committed) {
    last.current = committed;
    setText(String(committed));
  }
  const commit = () => {
    const v = parseNumeric(text);
    const r = RANGES[field];
    if (v === null || !inRange(v, r)) {
      onCommit(field, null);
      setText(String(committed)); // the last valid section is kept
      return;
    }
    onCommit(field, v);
  };
  const id = `c1wb-${field}`;
  return (
    <div className={styles.field}>
      <label htmlFor={id}>{label}</label>
      <input
        id={id}
        type="number"
        inputMode="decimal"
        step="any"
        value={text}
        aria-invalid={hint !== null}
        aria-describedby={`${id}-hint`}
        onChange={(event) => setText(event.target.value)}
        onBlur={commit}
        onKeyDown={(event) => {
          if (event.key === "Enter") {
            event.preventDefault();
            commit();
          }
        }}
      />
      <span id={`${id}-hint`} data-testid={`c1-hint-${field}`} className={styles.hint} role="status">
        {hint}
      </span>
    </div>
  );
}

// ---------------------------------------------------------------------------------------------------------------------------------
// the acceptance levels (FR-010-05)

const SCALES = ["bench", "inter-ramp", "overall"] as const;
type Measure = "fos" | "pof";

function AcceptanceLevels({ fos, pofPercent }: { fos: number | null; pofPercent: number | null }) {
  const { t } = useTranslation("cases");
  const [texts, setTexts] = useState<Record<string, string>>({});
  const entries = SCALES.flatMap((scale) =>
    (["fos", "pof"] as Measure[]).map((measure) => ({ scale, measure })),
  );
  return (
    <fieldset className={styles.acceptance}>
      <legend>{t("c1wb.acceptance")}</legend>
      <p className={styles.note}>{t("c1wb.acceptanceNote")}</p>
      <div className={styles.accGrid}>
        {entries.map(({ scale, measure }) => {
          const key = `${scale}-${measure}`;
          const name = t(`c1wb.accName.${measure}`, { scale: t(`c1wb.acc.${scale}`) });
          const v = parseNumeric(texts[key]);
          const valid = v !== null && (measure === "fos" ? v > 0 && v <= 10 : v >= 0 && v <= 100);
          const result = measure === "fos" ? fos : pofPercent;
          const above = valid && result !== null ? result >= (v as number) : null;
          return (
            <div key={key} data-testid={`c1-acceptance-${key}`} className={styles.accItem}>
              <label htmlFor={`c1wb-acc-${key}`}>{name}</label>
              <input
                id={`c1wb-acc-${key}`}
                type="number"
                step="any"
                value={texts[key] ?? ""}
                aria-invalid={(texts[key] ?? "") !== "" && !valid}
                onChange={(event) => setTexts({ ...texts, [key]: event.target.value })}
              />
              <span className={styles.badge}>{t("c1wb.unverified")}</span>
              <span className={styles.note}>{t("c1wb.configurable")}</span>
              {(texts[key] ?? "") !== "" && !valid && (
                <span className={styles.hint}>{t(`c1wb.accRange.${measure}`)}</span>
              )}
              {above !== null && (
                <output className={styles.note} data-testid={`c1-acceptance-result-${key}`}>
                  {t(`c1wb.${above ? "resultAbove" : "resultBelow"}.${measure}`)}
                </output>
              )}
            </div>
          );
        })}
      </div>
    </fieldset>
  );
}

// ---------------------------------------------------------------------------------------------------------------------------------
// the workbench

function laneNow(): { solve: number | null; pof: number | null } {
  const m = laneMedians();
  return { solve: m.solve_ms_median, pof: m.pof_ms_median };
}

function rangeHint(t: (key: string, o?: Record<string, unknown>) => string, f: FieldKey): string {
  const r = RANGES[f];
  return t("c1wb.range", { range: intervalText(r), unit: r.unit }).replace(/\s+\./, ".");
}

const pct = (p: number): string => (100 * p).toFixed(2);
const fmt = (v: number, digits = 2): string => v.toFixed(digits);

interface Committed {
  values: Values;
  section: SectionKey;
  model: Model;
}

function Workbench({
  bases,
  onState,
}: {
  bases: Bases;
  onState: (s: { state: EngineState; requests: number }) => void;
}) {
  const { t } = useTranslation("cases");
  // the query, read once: the workbench mounts only on the client, after the published sections were fetched
  const [initial] = useState(() => {
    const q = parseQuery(window.location.search);
    const refused: Partial<Record<FieldKey, string>> = {};
    for (const f of q.refused) refused[f] = rangeHint(t, f);
    const start: Committed = {
      values: q.values,
      section: bases.sections[q.section] ? q.section : DEFAULT_SECTION,
      model: q.model,
    };
    return { start, refused };
  });
  const [committed, setCommitted] = useState<Committed>(initial.start);
  const [hints, setHints] = useState<Partial<Record<FieldKey, string>>>(initial.refused);
  const [analysis, setAnalysis] = useState<Analysis | null>(null);
  const [pof, setPof] = useState<{ result: PofResult; key: string } | null>(null);
  const [pofState, setPofState] = useState<{ running: boolean; done: number; total: number }>({
    running: false,
    done: 0,
    total: 0,
  });
  const [error, setError] = useState<string | null>(null);
  const [lane, setLane] = useState<{ solve: number | null; pof: number | null }>({ solve: null, pof: null });
  const solver = useRef<GeotechSolver | null>(null);
  const requests = useRef(0);
  const token = useRef(0);
  const first = useRef(true);
  const autoTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    solver.current = new GeotechSolver();
    return () => {
      if (autoTimer.current) clearTimeout(autoTimer.current);
      solver.current?.dispose();
      solver.current = null;
    };
  }, []);

  const base = bases.sections[committed.section];
  const doc = useMemo(
    () => (base ? buildDocument(base, committed.values, committed.model) : null),
    [committed, base],
  );
  const docKey = useMemo(
    () =>
      doc
        ? JSON.stringify(doc.analysis.pof) +
          JSON.stringify(doc.materials) +
          doc.pore_pressure_ratio +
          doc.section_id
        : "",
    [doc],
  );

  const runPof = useCallback(
    async (d: NonNullable<typeof doc>, key: string, mine: number, together?: () => void) => {
      const s = solver.current;
      if (!s) return;
      setPofState({ running: true, done: 0, total: d.analysis.pof?.samples ?? 0 });
      requests.current += 1;
      try {
        const { pof: result } = await s.pof(
          d,
          { n: d.analysis.pof?.samples, candidates: LIVE_CANDIDATES, seed: POF_SEED },
          (done, total) => {
            if (mine === token.current) setPofState({ running: true, done, total });
          },
        );
        if (mine !== token.current) return;
        together?.();
        setPof({ result, key });
        setLane(laneNow());
      } catch (e) {
        if (e instanceof Cancelled) return;
        if (mine === token.current) setError(e instanceof SolverError ? e.failure.message : String(e));
      } finally {
        if (mine === token.current) setPofState((p) => ({ ...p, running: false }));
      }
    },
    [],
  );

  // every accepted input: one section solve; the first run also computes the live PoF, later ones do so after a pause
  // biome-ignore lint/correctness/useExhaustiveDependencies: the document stands for the committed inputs
  useEffect(() => {
    const s = solver.current;
    if (!s || !doc) return;
    const mine = ++token.current;
    if (autoTimer.current) clearTimeout(autoTimer.current);
    s.cancelPof();
    setError(null);
    const firstRun = first.current;
    first.current = false;
    requests.current += 1;
    onState({ state: "running", requests: requests.current });
    void (async () => {
      try {
        const { analysis: a } = await s.solve(doc);
        if (mine !== token.current) return;
        // the first run shows the section and its PoF together, so that the lane gate of the page is decided on both measurements
        if (firstRun && committed.model === "mc") await runPof(doc, docKey, mine, () => setAnalysis(a));
        else setAnalysis(a);
        if (mine !== token.current) return;
        setLane(laneNow());
        onState({ state: "done", requests: requests.current });
        if (!firstRun && committed.model === "mc")
          autoTimer.current = setTimeout(() => void runPof(doc, docKey, mine), AUTO_POF_DELAY_MS);
      } catch (e) {
        if (e instanceof Cancelled || mine !== token.current) return;
        setError(e instanceof SolverError ? e.failure.message : String(e));
        onState({ state: "error", requests: requests.current });
      }
    })();
  }, [doc]);

  const commit = (field: FieldKey, value: number | null) => {
    if (value === null) {
      setHints((h) => ({ ...h, [field]: rangeHint(t, field) })); // the range and the unit; nothing is sent
      return;
    }
    setHints((h) => {
      const { [field]: _gone, ...rest } = h;
      return rest;
    });
    if (committed.values[field] !== value)
      setCommitted({ ...committed, values: { ...committed.values, [field]: value } });
  };

  if (!base || !doc) return <p className={styles.note}>{t("c1wb.loading")}</p>;

  const bishop = analysis?.fos.find((r) => r.method === "bishop");
  const spencer = analysis?.fos.find((r) => r.method === "spencer");
  const stale = pof !== null && pof.key !== docKey;
  const livePof = pof && !stale ? pof.result : null;
  const baked = committed.model === "mc" ? bakedFor(bases.baked, base.sectionId, committed.values) : null;
  const solveOk = lane.solve !== null && lane.solve <= SOLVE_GATE_MS;
  const pofOk = lane.pof !== null && lane.pof <= POF_GATE_MS;
  const laneState =
    lane.solve === null || lane.pof === null ? null : solveOk && pofOk ? "LIVE" : "PRECOMPUTE";
  const fields =
    committed.model === "mc"
      ? CONTROL_KEYS
      : [...CONTROL_KEYS.filter((k) => k !== "cohesion" && k !== "friction"), ...HB_KEYS];

  return (
    <section className={styles.workbench} aria-labelledby="c1wb-title" data-testid="c1-workbench">
      <h3 id="c1wb-title">{t("c1wb.title")}</h3>
      <p className={styles.note}>{t("c1wb.intro")}</p>
      <div className={styles.pickers}>
        <fieldset>
          <legend>{t("c1wb.section")}</legend>
          {SECTION_KEYS.filter((k) => bases.sections[k]).map((k) => (
            <label key={k} className={styles.radio}>
              <input
                type="radio"
                name="c1wb-section"
                checked={committed.section === k}
                onChange={() => setCommitted({ ...committed, section: k })}
              />
              {t("c1wb.sectionOption", { k: k.slice(1) })}
            </label>
          ))}
        </fieldset>
        <fieldset>
          <legend>{t("c1wb.model")}</legend>
          {(["mc", "hb"] as Model[]).map((m) => (
            <label key={m} className={styles.radio}>
              <input
                type="radio"
                name="c1wb-model"
                checked={committed.model === m}
                onChange={() => setCommitted({ ...committed, model: m })}
              />
              {t(m === "mc" ? "c1wb.modelMc" : "c1wb.modelHb")}
            </label>
          ))}
        </fieldset>
      </div>
      <div className={styles.fields}>
        {fields.map((f) => (
          <NumberField
            key={f}
            field={f}
            label={t(`c1wb.label.${f}`)}
            committed={committed.values[f]}
            hint={hints[f] ?? null}
            onCommit={commit}
          />
        ))}
      </div>
      {error && (
        <p role="alert" className={styles.error}>
          {t("c1wb.error", { message: error })}
        </p>
      )}
      <SectionFigure
        base={base}
        analysis={analysis}
        label={t("c1wb.figure", { k: committed.section.slice(1) })}
        axisX={t("c1wb.axisX")}
        axisZ={t("c1wb.axisZ")}
      />
      <div className={styles.outputs}>
        <div className={styles.output}>
          <span className={styles.name}>{t("c1wb.fosBishop")}</span>
          <span className={styles.big} data-testid="c1-fos-bishop">
            {bishop?.fos !== undefined ? fmt(bishop.fos) : analysis ? t("c1wb.noSurface") : WAIT}
          </span>
          <small className={styles.disclaimer}>{t("c1wb.disclaimer")}</small>
        </div>
        <div className={styles.output}>
          <span className={styles.name}>{t("c1wb.fosSpencer")}</span>
          <span className={styles.big} data-testid="c1-fos-spencer">
            {spencer?.fos !== undefined ? fmt(spencer.fos) : analysis ? t("c1wb.noSurface") : WAIT}
          </span>
          <small className={styles.disclaimer}>{t("c1wb.disclaimer")}</small>
        </div>
        <div className={styles.output}>
          <span className={styles.name}>{t("c1wb.pofLive")}</span>
          <span className={styles.big} data-testid="c1-pof-live">
            {livePof ? `${pct(livePof.pof)} %` : pofState.running ? WAIT : NONE}
          </span>
          <small>{t("c1wb.pofLabel")}</small>
          {livePof && (
            <small>
              {t("c1wb.pofInterval")}:{" "}
              {`(${pct(livePof.wilson_95.lower)} – ${pct(livePof.wilson_95.upper)}) %`}
            </small>
          )}
          <small className={styles.disclaimer}>{t("c1wb.disclaimer")}</small>
          <button
            type="button"
            className={styles.run}
            onClick={() => void runPof(doc, docKey, token.current)}
            disabled={pofState.running}
          >
            {t("c1wb.run")}
          </button>
          {pofState.running && (
            <output className={styles.note}>
              {t("c1wb.running", { done: pofState.done, total: pofState.total })}
            </output>
          )}
          {stale && !pofState.running && <small className={styles.note}>{t("c1wb.stale")}</small>}
          <small className={styles.note}>
            {t("c1wb.pofSettings", { n: doc.analysis.pof?.samples, seed: POF_SEED })}{" "}
            {committed.model === "hb" ? t("c1wb.pofHint") : ""}
          </small>
        </div>
        <div className={styles.output}>
          <span className={styles.name}>{t("c1wb.pofBaked")}</span>
          <span className={styles.big} data-testid="c1-pof-baked">
            {baked
              ? `${fmt(baked.pofPercent)} % (${fmt(baked.loPercent)} – ${fmt(baked.hiPercent)})`
              : t("c1wb.pofBakedNone")}
          </span>
          {baked && (
            <small className={styles.note}>
              {t("c1wb.pofBakedNote", { n: baked.samples, k: baked.candidates, slices: baked.slices })}
            </small>
          )}
          <small className={styles.disclaimer}>{t("c1wb.disclaimer")}</small>
          <span className={styles.name}>
            {t("c1wb.pofDiff")} ({t("c1wb.pofDiffUnit")})
          </span>
          <span className={styles.big} data-testid="c1-pof-difference">
            {baked && livePof ? fmt(100 * livePof.pof - baked.pofPercent) : NONE}
          </span>
        </div>
      </div>
      {bishop?.critical_circle && (
        <p className={styles.note}>
          {t("c1wb.circle", {
            x: fmt(bishop.critical_circle.centre_x_m, 1),
            z: fmt(bishop.critical_circle.centre_z_m, 1),
            r: fmt(bishop.critical_circle.radius_m, 1),
            rejected: bishop.rejected_circles,
            total: bishop.circles_evaluated,
          })}{" "}
          {spencer?.theta_deg !== undefined ? t("c1wb.theta", { theta: fmt(spencer.theta_deg, 1) }) : ""}
        </p>
      )}
      <AcceptanceLevels fos={bishop?.fos ?? null} pofPercent={livePof ? 100 * livePof.pof : null} />
      <p className={styles.lane} data-testid="c1-lane-geotech" data-lane={laneState ?? "PRECOMPUTE"}>
        <span className={styles.badge}>{t("c1wb.lane")}</span>{" "}
        <strong>
          {laneState === "LIVE"
            ? t("c1wb.laneLive")
            : laneState === "PRECOMPUTE"
              ? t("c1wb.lanePre")
              : t("c1wb.laneWaiting")}
        </strong>{" "}
        {lane.solve !== null && lane.pof !== null
          ? t("c1wb.laneMeasured", { solve: fmt(lane.solve, 1), pof: fmt(lane.pof / 1000, 2) })
          : ""}
      </p>
    </section>
  );
}

function bakedFor(rows: BakedRow[], sectionId: string, v: Values): BakedRow | null {
  const close = (a: number, b: number) => Math.abs(a - b) <= 1e-9 * Math.max(1, Math.abs(b));
  return (
    rows.find(
      (r) =>
        r.section === sectionId &&
        r.model === "mohr-coulomb" &&
        close(r.cohesion, v.cohesion) &&
        close(r.friction, v.friction) &&
        close(r.unitWeight, v["unit-weight"]) &&
        close(r.ru, v.ru),
    ) ?? null
  );
}

/**
 * The geotech engine of the C1 Simulate tab: the live workbench once the parity report of the section engine passes and the page left
 * T0, the precomputed lane with the notice otherwise.
 */
export function C1GeotechPanel({ tier }: { tier: PanelTier }) {
  const { t } = useTranslation("cases");
  const parity = useParity();
  // the section engine is pure TypeScript: it computes on every tier but T0, and only with a passing parity report of its own
  const live = parity.status === "confirmed" && tier !== "t0";
  const bases = useBases(live);
  const [panel, setPanel] = useState<{ state: EngineState; requests: number }>({
    state: "idle",
    requests: 0,
  });
  if (!live) {
    return (
      <EnginePanel
        engine="geotech"
        mode="replay"
        state="replay"
        requests={0}
        tier={tier}
        notice={parity.status === "loading" ? null : t("engine.notice.parity")}
      />
    );
  }
  const none = bases.status === "ready" && Object.keys(bases.sections).length === 0;
  return (
    <EnginePanel
      engine="geotech"
      mode={none ? "replay" : "live"}
      state={none ? "replay" : panel.state}
      requests={panel.requests}
      tier={tier}
      notice={
        none
          ? t("c1wb.unavailable")
          : parity.ratio !== undefined
            ? t("c1wb.parity", { version: SECTION_ENGINE_VERSION, ratio: parity.ratio.toExponential(1) })
            : null
      }
    >
      {bases.status === "loading" ? (
        <p className={styles.note}>{t("c1wb.loading")}</p>
      ) : none ? null : (
        <Workbench bases={bases} onState={setPanel} />
      )}
    </EnginePanel>
  );
}

export { DEFAULTS };
