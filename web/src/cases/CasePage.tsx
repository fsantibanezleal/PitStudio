import { lazy, Suspense } from "react";
import { useTranslation } from "react-i18next";
import { Link, Navigate, useSearchParams } from "react-router";
import { publishedBundles } from "~/results/bundles";
import { NotFound } from "~/shell/NotFound";
import { Tabs } from "~/shell/Tabs";
import { parseTabParam } from "~/shell/tabParam";
import { useHydrated } from "~/shell/useHydrated";
import { ClockSlot } from "~/sim/ClockSlot";
import { useReplayManifests } from "~/sim/useReplayManifests";
import { DEFAULT_DURATION_S, useSimClock } from "~/sim/useSimClock";
import { TierBadge } from "~/tier/TierBadge";
import { CaseStory } from "./BuiltWithView";
import { artefactsOfCase, latestRunId, useWebManifest } from "./manifest";
import { caseReadiness } from "./readiness";
import { caseRegistry } from "./registry";
import { replayDuration, replayVideosOf } from "./replayVideos";
import { Stage } from "./Stage";
import { type CaseEntry, type CaseId, caseEntry, isCaseId, type Lang, pick } from "./types";

// Each tab other than the Scene is its own chunk, requested when the visitor opens it (NFR-018-02): the initial JavaScript of a case
// page holds the shell, the case story and the Scene tab only.
// The Reproduce block carries the recipe files of the cases: it is its own chunk, drawn once the page is hydrated.
const ReproduceWithRuns = lazy(() =>
  import("./ReproduceWithRuns").then((m) => ({ default: m.ReproduceWithRuns })),
);
const TAB_CHUNKS = {
  simulate: () => import("./SimulateTab").then((m) => ({ default: m.SimulateTab })),
  replay: () => import("./ReplayTab").then((m) => ({ default: m.ReplayTab })),
  charts: () => import("./ChartsTab").then((m) => ({ default: m.ChartsTab })),
  context: () => import("./ContextTab").then((m) => ({ default: m.ContextTab })),
};
const SimulateTab = lazy(TAB_CHUNKS.simulate);
const ReplayTab = lazy(TAB_CHUNKS.replay);
const ChartsTab = lazy(TAB_CHUNKS.charts);
const ContextTab = lazy(TAB_CHUNKS.context);

// A link that names a tab (`?tab=charts`) starts that tab's chunk while the page hydrates, so the tab is drawn as soon as it is selected.
if (typeof window !== "undefined") {
  const named = /[?&]tab=([a-z]+)/.exec(window.location.search)?.[1];
  if (named && Object.hasOwn(TAB_CHUNKS, named)) void TAB_CHUNKS[named as keyof typeof TAB_CHUNKS]();
}

export const CASE_TAB_IDS = ["charts", "simulate", "replay", "context"] as const;

function Workbench({ caseId, entry }: { caseId: CaseId; entry: CaseEntry }) {
  const { t, i18n } = useTranslation("cases");
  const lang: Lang = i18n.resolvedLanguage === "es" ? "es" : "en";
  const [params, setParams] = useSearchParams();
  const hydrated = useHydrated();
  const manifest = useWebManifest();
  const selected = hydrated ? parseTabParam(params.toString(), CASE_TAB_IDS) : CASE_TAB_IDS[0];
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
        {caseId} · {pick(entry.title, lang)}
      </h1>
      <TierBadge />
      <p>
        <Link to="/app/">{t("case.back")}</Link>
      </p>
      <CaseStory
        caseId={caseId}
        entry={entry}
        artefacts={manifest.artefacts}
        ready={manifest.status === "ready"}
        lead={<Stage caseId={caseId} entry={entry} clock={clock} replays={replays} />}
        footer={
          hydrated ? (
            <Suspense fallback={null}>
              <ReproduceWithRuns caseId={caseId} runId={latestRunId(own)} />
            </Suspense>
          ) : null
        }
      >
        {/* the clock is shown once the manifest is known: its duration is the longest replay video */}
        {manifest.status === "ready" && !transportInReplay && (
          <ClockSlot artefacts={manifest.artefacts} caseId={caseId} clock={clock} videos={videos} />
        )}
        <Tabs
          idBase="case"
          label={t("case.tabs")}
          tabs={CASE_TAB_IDS.map((id) => ({ id, label: t(`case.tab.${id}`) }))}
          selected={selected}
          onSelect={select}
        >
          <Suspense fallback={<p>{t("case.tabLoading")}</p>}>
            {selected === "simulate" && <SimulateTab caseId={caseId} registry={caseRegistry} />}
            {selected === "replay" && (
              <ReplayTab caseId={caseId} artefacts={manifest.artefacts} clock={clock} />
            )}
            {selected === "charts" && (
              <ChartsTab
                caseId={caseId}
                registry={caseRegistry}
                rows={publishedBundles.flatMap((bundle) => bundle.comparison)}
              />
            )}
            {selected === "context" && <ContextTab caseId={caseId} registry={caseRegistry} sources={[]} />}
          </Suspense>
        </Tabs>
      </CaseStory>
    </article>
  );
}

/**
 * A case page exists only for a case that is ready (FR-018-98). Until the web manifest is read the page holds the case's question; a case
 * that is not ready never renders a page: it says it is in production, with a link for a visitor without scripts, and goes to /app/.
 */
function ReadyGate({ caseId, entry }: { caseId: CaseId; entry: CaseEntry }) {
  const { t, i18n } = useTranslation("cases");
  const lang: Lang = i18n.resolvedLanguage === "es" ? "es" : "en";
  const hydrated = useHydrated();
  const manifest = useWebManifest();
  if (manifest.status === "ready" && caseReadiness(manifest.artefacts, caseId).ready) {
    return <Workbench caseId={caseId} entry={entry} />;
  }
  const decided = manifest.status === "ready";
  return (
    <article>
      <h1>
        {caseId} · {pick(entry.title, lang)}
      </h1>
      <p data-testid="case-question">{pick(entry.question, lang)}</p>
      {decided && (
        <p>
          {t("rail.inProduction")} · <Link to="/app/">{t("case.back")}</Link>
        </p>
      )}
      {decided && hydrated && <Navigate to="/app/" replace />}
    </article>
  );
}

/** A case page for a canonical id; any other id is the app's not-found page and loads nothing (FR-018-13). */
export function CasePage({ id }: { id: string | undefined }) {
  const entry = isCaseId(id) ? caseEntry(caseRegistry, id) : undefined;
  if (!isCaseId(id) || !entry) return <NotFound />;
  return <ReadyGate caseId={id} entry={entry} />;
}
