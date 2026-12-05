import { lazy, Suspense } from "react";
import { useTranslation } from "react-i18next";
import { Link, useSearchParams } from "react-router";
import { Attribution, CaseStory } from "~/cases/BuiltWithView";
import styles from "~/cases/cases.module.css";
import { LayerToggles } from "~/cases/LayerToggles";
import { artefactsOfCase, latestRunId, publishedLayers, useWebManifest } from "~/cases/manifest";
import { PublishedKpiTable } from "~/cases/PublishedKpiTable";
import { caseReadiness } from "~/cases/readiness";
import { caseRegistry } from "~/cases/registry";
import { replayDuration, replayVideosOf } from "~/cases/replayVideos";
import { type CaseEntry, type CaseId, caseEntry, isCaseId, LAYER_IDS, type Lang, pick } from "~/cases/types";
import { NotFound } from "~/shell/NotFound";
import { casePath } from "~/shell/paths";
import { Tabs } from "~/shell/Tabs";
import { parseTabParam } from "~/shell/tabParam";
import { useHydrated } from "~/shell/useHydrated";
import { ClockSlot } from "~/sim/ClockSlot";
import { useReplayManifests } from "~/sim/useReplayManifests";
import { DEFAULT_DURATION_S, useSimClock } from "~/sim/useSimClock";
import { TierBadge } from "~/tier/TierBadge";

// The Reproduce block carries the recipe files of the cases: it is its own chunk, drawn once the page is hydrated. Each tab is a chunk too.
const ReproduceWithRuns = lazy(() =>
  import("~/cases/ReproduceWithRuns").then((m) => ({ default: m.ReproduceWithRuns })),
);
const SimulateTab = lazy(() => import("~/cases/SimulateTab").then((m) => ({ default: m.SimulateTab })));
const ReplayTab = lazy(() => import("~/cases/ReplayTab").then((m) => ({ default: m.ReplayTab })));
const ContextTab = lazy(() => import("~/cases/ContextTab").then((m) => ({ default: m.ContextTab })));

/** The tabs of the Knowledge page of a case (FR-018-102): the engines with their lane and parity, the replay artefacts, the context. */
export const KNOWLEDGE_TAB_IDS = ["simulate", "replay", "context"] as const;

function Body({ caseId, entry }: { caseId: CaseId; entry: CaseEntry }) {
  const { t, i18n } = useTranslation("cases");
  const lang: Lang = i18n.resolvedLanguage === "es" ? "es" : "en";
  const [params, setParams] = useSearchParams();
  const hydrated = useHydrated();
  const manifest = useWebManifest();
  const selected = hydrated ? parseTabParam(params.toString(), KNOWLEDGE_TAB_IDS) : KNOWLEDGE_TAB_IDS[0];
  const own = artefactsOfCase(manifest.artefacts, caseId);
  const videos = replayVideosOf(manifest.artefacts, caseId);
  const replays = useReplayManifests(manifest.artefacts, caseId, manifest.status === "ready");
  const clock = useSimClock({
    duration:
      Math.max(replayDuration(videos) ?? 0, ...replays.map((r) => r.manifest.durationS)) ||
      DEFAULT_DURATION_S,
    fps: entry.clock_fps ?? 10,
    seed: hydrated ? params.get("t") : null,
  });
  const readiness = caseReadiness(manifest.artefacts, caseId);
  const published = publishedLayers(manifest.artefacts, caseId);
  // With replay videos the clock's controls sit inside the first video card, so there is one set of them on the page.
  const transportInReplay = selected === "replay" && videos.length > 0;
  const select = (id: string) => {
    const next = new URLSearchParams(params);
    next.set("tab", id);
    setParams(next, { preventScrollReset: true });
  };

  return (
    <article>
      <h1>
        {t("knowledgeCase.title")} · {caseId} · {pick(entry.title, lang)}
      </h1>
      <p>{t("knowledgeCase.lead")}</p>
      <TierBadge />
      <p>
        {readiness.ready ? (
          <Link to={casePath(caseId)} data-testid="open-in-app">
            {t("knowledgeCase.openApp")}
          </Link>
        ) : (
          <Link to="/app/">{t("case.back")}</Link>
        )}
      </p>
      <CaseStory
        caseId={caseId}
        entry={entry}
        artefacts={manifest.artefacts}
        ready={manifest.status === "ready"}
        lead={
          <>
            <section className={styles.panel} aria-labelledby="layers-title">
              <h2 id="layers-title">{t("layers.title")}</h2>
              <LayerToggles
                layers={entry.layers}
                published={published}
                visible={new Set(LAYER_IDS.filter((l) => published.has(l) && entry.layers.includes(l)))}
                onToggle={() => undefined}
              />
            </section>
            <section
              className={styles.panel}
              data-testid="kpi-panel"
              data-visual="kpi"
              data-case={caseId}
              aria-labelledby="kpi-title"
            >
              <h2 id="kpi-title">{t("kpi.panelTitle")}</h2>
              <PublishedKpiTable caseId={caseId} entry={entry} />
              <Attribution kind="kpi" />
            </section>
          </>
        }
        footer={
          hydrated ? (
            <Suspense fallback={null}>
              <ReproduceWithRuns caseId={caseId} runId={latestRunId(own)} />
            </Suspense>
          ) : null
        }
      >
        {manifest.status === "ready" && !transportInReplay && (
          <ClockSlot artefacts={manifest.artefacts} caseId={caseId} clock={clock} videos={videos} />
        )}
        <Tabs
          idBase="case-knowledge"
          label={t("case.tabs")}
          tabs={KNOWLEDGE_TAB_IDS.map((id) => ({ id, label: t(`case.tab.${id}`) }))}
          selected={selected}
          onSelect={select}
        >
          <Suspense fallback={<p>{t("case.tabLoading")}</p>}>
            {selected === "simulate" && <SimulateTab caseId={caseId} registry={caseRegistry} />}
            {selected === "replay" && (
              <ReplayTab caseId={caseId} artefacts={manifest.artefacts} clock={clock} />
            )}
            {selected === "context" && <ContextTab caseId={caseId} registry={caseRegistry} sources={[]} />}
          </Suspense>
        </Tabs>
      </CaseStory>
    </article>
  );
}

/** `/knowledge/cases/<id>/`, "How this was computed": everything the App leaves out for one case (FR-018-102). An unknown id is the not-found page. */
export function CaseKnowledge({ id }: { id: string | undefined }) {
  const entry = isCaseId(id) ? caseEntry(caseRegistry, id) : undefined;
  if (!isCaseId(id) || !entry) return <NotFound />;
  return <Body caseId={id} entry={entry} />;
}
