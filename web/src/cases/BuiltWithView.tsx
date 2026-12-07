import { createContext, lazy, type ReactNode, Suspense, useContext, useMemo } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";
import { RunChartList } from "~/charts/RunChartList";
import { methodRegistry, methodSlug } from "~/methods/registry";
import { studioRunPath, studioToolPath } from "~/shell/paths";
import { studioIndex, studioTools } from "~/studio/data";
import {
  attributionText,
  type BuiltGroupId,
  type BuiltGroups,
  type BuiltItem,
  deriveBuiltWith,
  type MethodInfo,
  type ToolInfo,
  vendorName,
  visualAttributionText,
} from "./builtWith";
import styles from "./cases.module.css";
import {
  type PublishedCase,
  PublishedCaseContext,
  type PublishedResult,
  usePublishedResults,
} from "./publishedResults";
import { RunGallery } from "./RunGallery";
import { type RenderState, useRenderSummary } from "./renderSummary";
import type { ArtefactRecord, CaseEntry, Lang } from "./types";
import { pick } from "./types";
import { usedForVisual } from "./visualUsed";

// The rendered scene (poster, stills, clip loader) is drawn after the summary is read in the browser, so its code is a chunk of its own.
const SceneRender = lazy(() => import("./SceneRender").then((m) => ({ default: m.SceneRender })));

const GROUP_IDS: BuiltGroupId[] = ["omniverse", "frameworks", "methods", "data"];

export const toolInfos: ToolInfo[] = studioTools.map((t) => {
  const v = studioIndex.tools.find((i) => i.id === t.id)?.version.value;
  return {
    id: t.id,
    name: t.name,
    version: v && v !== "unresolved" ? v : null,
    licence: t.spdx.length > 0 ? t.spdx.join(" or ") : null,
    cases: t.cases,
    status: t.status,
  };
});
export const methodInfos: MethodInfo[] = methodRegistry.map((m) => ({
  id: m.id,
  name: m.name,
  slug: methodSlug(m.id),
}));

interface Attribution {
  groups: BuiltGroups;
  text: (kind: string, ran?: boolean) => string;
}
const AttributionContext = createContext<Attribution | null>(null);

/** The readable producer line of one visual frame (FR-018-72); nothing outside a case page. */
export function Attribution({ kind, ran }: { kind: string; ran?: boolean }) {
  const a = useContext(AttributionContext);
  const text = a?.text(kind, ran) ?? "";
  // a visual with no registry entry has no line rather than an invented one
  if (text === "") return null;
  return (
    <p className={styles.producer} data-producer={kind}>
      {text}
    </p>
  );
}

function Chip({ item, showStatus = true }: { item: BuiltItem; showStatus?: boolean }) {
  const { t } = useTranslation("cases");
  return (
    <li
      className={styles.chip}
      data-chip={item.id}
      data-status={item.status}
      data-nvidia={String(item.nvidia)}
    >
      <Link to={item.href}>
        {item.name}
        {item.version ? ` ${item.version}` : ""}
      </Link>
      {item.licence && <span className={styles.chipMeta}>{item.licence}</span>}
      {item.nvidia && <span className={styles.nvidiaMark}>{t("builtWith.nvidia")}</span>}
      {showStatus && (
        <span className={styles.chipStatus} data-used={String(item.status === "used")}>
          {t(`builtWith.${item.status}`)}
        </span>
      )}
    </li>
  );
}

/** The Built with section: a native disclosure, collapsed on every load; its summary row counts the used and the planned parts (FR-018-80). */
export function BuiltWithSection({ groups }: { groups: BuiltGroups }) {
  const { t } = useTranslation("cases");
  const all = GROUP_IDS.flatMap((g) => groups[g]);
  const used = all.filter((i) => i.status === "used").length;
  return (
    <section className={styles.builtWith} data-testid="built-with" aria-labelledby="built-with-title">
      <details className={styles.builtDetails}>
        <summary className={styles.builtSummary}>
          <h2 id="built-with-title">{t("builtWith.title")}</h2>
          <span className={styles.unit} data-testid="built-with-counts">
            {t("builtWith.counts", { used, planned: all.length - used })}
          </span>
          <span className={styles.builtChevron} aria-hidden="true" />
        </summary>
        <div className={styles.builtGroups}>
          {GROUP_IDS.map((g) => (
            <div key={g} data-group={g}>
              <h3>{t(`builtWith.group.${g}`)}</h3>
              <ul className={styles.chips}>
                {groups[g].length > 0 ? (
                  groups[g].map((item) => <Chip key={`${g}-${item.id}`} item={item} />)
                ) : (
                  <li className={styles.unit}>{t("builtWith.none")}</li>
                )}
              </ul>
            </div>
          ))}
        </div>
      </details>
    </section>
  );
}

function ResultCard({
  result,
  groups,
  caseId,
}: {
  result: PublishedResult;
  groups: BuiltGroups;
  caseId: string;
}) {
  const { t } = useTranslation("cases");
  const own: BuiltItem[] = result.tools.flatMap((id) => {
    const info = toolInfos.find((x) => x.id === id);
    return info
      ? [
          {
            ...info,
            href: studioToolPath(id),
            nvidia: groups.omniverse.some((i) => i.id === id),
            status: "used" as const,
          },
        ]
      : [];
  });
  const methods = groups.methods
    .filter((m) => result.methods.includes(m.id))
    .map((m) => ({ ...m, status: "used" as const }));
  const words = {
    used: t("builtWith.usedSentence"),
    planned: t("builtWith.plannedSentence"),
    plannedList: (parts: string) =>
      t("builtWith.plannedListSentence", { parts, interpolation: { escapeValue: false } }),
  };
  return (
    <section
      className={styles.panel}
      data-visual="result"
      data-result={result.runId}
      data-verdict={result.verdict}
    >
      <h3>{result.title}</h3>
      {result.verdict === "failed" && <p className={styles.failed}>{t("results.failed")}</p>}
      <p className={styles.unit}>{result.label}</p>
      <ul className={styles.headlines}>
        {result.headline.map((h) => (
          <li key={h.name}>
            <strong>{h.value}</strong> {h.unit} · {h.name}
            {h.note ? <span className={styles.unit}> ({h.note})</span> : null}
          </li>
        ))}
      </ul>
      {result.partial && <p className={styles.unit}>{t("results.partial")}</p>}
      <RunGallery runId={result.runId} />
      <RunChartList caseId={caseId} runId={result.runId} />
      <p className={styles.producer} data-producer="result">
        {attributionText(t("attribution.result"), own.slice(0, 3), methods, words)}
      </p>
      <p className={styles.unit}>
        <Link to={studioRunPath(result.runId)}>{t("results.run")}</Link>
      </p>
    </section>
  );
}

/** What a case page knows about the case's published runs, shared by its parts (the results, the render, the Built with groups). */
export interface CaseView {
  published: PublishedCase;
  render: RenderState;
  groups: BuiltGroups;
}
const CaseViewContext = createContext<CaseView | null>(null);

export function useCaseView(): CaseView {
  const v = useContext(CaseViewContext);
  if (!v) throw new Error("useCaseView is used inside a CaseProvider");
  return v;
}

/** The producers a case's published artefacts name, for the visual of that kind: chart series for charts, replay manifests for the scene. */
function producersOf(artefacts: readonly ArtefactRecord[], caseId: string, kind: string): string[] {
  const own = artefacts.filter((a) => a.cases?.includes(caseId));
  const picked =
    kind === "chart"
      ? own.filter((a) => a.kind === "chart-series")
      : kind === "scene"
        ? own.filter((a) => a.kind === "shard" || a.kind === "field")
        : own;
  return [...new Set(picked.map((a) => a.producer.tool))];
}

/**
 * The published results, the render summary, the Built with groups and the attribution lines of a case (FR-018-72): every visual below it gets a
 * readable producer line. The `showcase` mode (FR-018-101) names only what produced the visual (the tools and methods of its published runs, else
 * the producers of its artefacts), never a planned part.
 */
export function CaseProvider({
  caseId,
  entry,
  artefacts,
  ready,
  mode = "full",
  children,
}: {
  caseId: string;
  entry: CaseEntry;
  artefacts: readonly ArtefactRecord[];
  ready: boolean;
  mode?: "full" | "showcase";
  children: ReactNode;
}) {
  const { t, i18n } = useTranslation("cases");
  const lang: Lang = i18n.resolvedLanguage === "es" ? "es" : "en";
  const published: PublishedCase = usePublishedResults(caseId, artefacts, ready);
  const render = useRenderSummary(caseId, artefacts, ready);
  const renderTools = render.model?.builtWith;
  const groups = useMemo(
    () =>
      deriveBuiltWith({
        entry,
        tools: toolInfos,
        methods: methodInfos,
        usedTools: published.usedTools,
        usedMethods: published.usedMethods,
        renderTools,
        lang,
        caseId,
      }),
    [entry, published, renderTools, lang, caseId],
  );
  const value = useMemo<Attribution>(() => {
    const words = {
      used: t("builtWith.usedSentence"),
      planned: t("builtWith.plannedSentence"),
      plannedList: (parts: string) =>
        t("builtWith.plannedListSentence", { parts, interpolation: { escapeValue: false } }),
    };
    return {
      groups,
      text: (kind, ran) => {
        const verb = t(`attribution.${kind}`, { defaultValue: t("attribution.result") });
        const used = usedForVisual(kind, published.results, entry, ran);
        if (mode === "full") return visualAttributionText(kind, verb, groups, used, words);
        const isMethod = (i: BuiltItem) => groups.methods.some((m) => m.id === i.id);
        const parts = [...groups.omniverse, ...groups.frameworks, ...groups.methods].filter(
          (i) => used.tools.has(i.id) || used.methods.has(i.id),
        );
        if (parts.length > 0) {
          const names = (list: BuiltItem[]) =>
            list.map((i) => `${i.nvidia ? vendorName(i.name) : i.name}${i.version ? ` ${i.version}` : ""}`);
          return `${verb} ${[
            names(parts.filter((i) => !isMethod(i))).join(" + "),
            ...names(parts.filter(isMethod)),
          ]
            .filter((x) => x.length > 0)
            .join(", ")}.`;
        }
        const producers = producersOf(artefacts, caseId, kind);
        return producers.length > 0 ? `${verb} ${producers.join(", ")}.` : "";
      },
    };
  }, [groups, t, published.results, entry, mode, artefacts, caseId]);
  const view = useMemo<CaseView>(() => ({ published, render, groups }), [published, render, groups]);
  return (
    <PublishedCaseContext.Provider value={published}>
      <AttributionContext.Provider value={value}>
        <CaseViewContext.Provider value={view}>{children}</CaseViewContext.Provider>
      </AttributionContext.Provider>
    </PublishedCaseContext.Provider>
  );
}

/**
 * The case story (FR-018-94): the question, the visuals (lead, rendered scene, tabs), then the published results, the Built with section and
 * the footer; its context gives every visual a readable producer attribution.
 */
export function CaseStory({
  caseId,
  entry,
  artefacts,
  ready,
  lead,
  footer,
  children,
}: {
  caseId: string;
  entry: CaseEntry;
  artefacts: readonly ArtefactRecord[];
  ready: boolean;
  /** The case's visual first: the Scene, drawn right after the question (FR-018-94). */
  lead?: ReactNode;
  /** Drawn last, after Built with (the Reproduce block). */
  footer?: ReactNode;
  children: ReactNode;
}) {
  return (
    <CaseProvider caseId={caseId} entry={entry} artefacts={artefacts} ready={ready}>
      <CaseStoryBody caseId={caseId} entry={entry} lead={lead} footer={footer}>
        {children}
      </CaseStoryBody>
    </CaseProvider>
  );
}

function CaseStoryBody({
  caseId,
  entry,
  lead,
  footer,
  children,
}: {
  caseId: string;
  entry: CaseEntry;
  lead?: ReactNode;
  footer?: ReactNode;
  children: ReactNode;
}) {
  const { t, i18n } = useTranslation("cases");
  const lang: Lang = i18n.resolvedLanguage === "es" ? "es" : "en";
  const { published, render, groups } = useCaseView();
  return (
    <>
      <p className={styles.question} data-testid="case-question">
        {pick(entry.question, lang)}
      </p>
      {lead}
      {/* drawn once the results are known, so its stills are not taken for visible while the page above is still short */}
      {published.status === "ready" && (
        <Suspense fallback={null}>
          <SceneRender state={render} tools={toolInfos} />
        </Suspense>
      )}
      <div data-testid="case-main">{children}</div>
      {published.results.length > 0 && (
        <section aria-labelledby="results-title" data-testid="published-results">
          <h2 id="results-title">{t("results.title")}</h2>
          {published.results.map((r) => (
            <ResultCard key={r.runId} result={r} groups={groups} caseId={caseId} />
          ))}
        </section>
      )}
      <BuiltWithSection groups={groups} />
      {footer}
    </>
  );
}

/** The parts that produced the published results, as one compact list (FR-018-101): tools with version and licence, the NVIDIA mark, methods. Planned parts are Knowledge's. */
export function BuiltWithUsed({ groups }: { groups: BuiltGroups }) {
  const { t } = useTranslation("cases");
  const used = GROUP_IDS.map((g) => ({ g, items: groups[g].filter((i) => i.status === "used") })).filter(
    (x) => x.items.length > 0,
  );
  if (used.length === 0) return null;
  return (
    <section
      className={styles.builtWith}
      data-testid="built-with-used"
      aria-labelledby="built-with-used-title"
    >
      <h2 id="built-with-used-title">{t("builtWith.title")}</h2>
      {used.map(({ g, items }) => (
        <div key={g} data-group={g}>
          <h3>{t(`builtWith.group.${g}`)}</h3>
          <ul className={styles.chips}>
            {items.map((item) => (
              <Chip key={`${g}-${item.id}`} item={item} showStatus={false} />
            ))}
          </ul>
        </div>
      ))}
    </section>
  );
}

/** The same section in compact form for one catalogue row (FR-018-72): NVIDIA tools, frameworks and methods as one short line. */
export function BuiltWithCompact({ entry, caseId, lang }: { entry: CaseEntry; caseId: string; lang: Lang }) {
  const { t } = useTranslation("cases");
  const groups = deriveBuiltWith({
    entry,
    tools: toolInfos,
    methods: methodInfos,
    usedTools: new Set(),
    usedMethods: new Set(),
    lang,
    caseId,
  });
  return (
    <div data-testid="built-with-compact" className={styles.compact}>
      {GROUP_IDS.filter((g) => g !== "data").map((g) => (
        <p key={g} data-group={g}>
          <span className={styles.unit}>{t(`builtWith.group.${g}`)}: </span>
          {groups[g].map((i) => (i.nvidia ? vendorName(i.name, t("builtWith.nvidia")) : i.name)).join(", ") ||
            t("builtWith.none")}
        </p>
      ))}
    </div>
  );
}
