import { lazy, Suspense, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useSearchParams } from "react-router";
import { Attribution, BuiltWithUsed, CaseProvider, toolInfos, useCaseView } from "~/cases/BuiltWithView";
import { ChartsTab } from "~/cases/ChartsTab";
import { C1GeotechPanel } from "~/cases/c1/Workbench";
import styles from "~/cases/cases.module.css";
import { useWebManifest } from "~/cases/manifest";
import { type CaseEntry, type CaseId, type Lang, pick } from "~/cases/types";
import { knowledgeCasePath } from "~/shell/paths";
import { useHydrated } from "~/shell/useHydrated";
import { timeDrivenOf } from "~/sim/timeDriven";
import { useReplayManifests } from "~/sim/useReplayManifests";
import { DEFAULT_DURATION_S, useSimClock } from "~/sim/useSimClock";
import { TerrainView } from "~/terrain/TerrainView";
import { useChain, useThreeD } from "~/tier/probe";
import { replayLayersOf, ShowcaseControls } from "./ShowcaseControls";

// Everything below the viewport is its own chunk (NFR-018-02): the first load of a case page holds the shell, the viewport and the controls.
const ShowcaseCharts = lazy(() => import("./ShowcaseCharts"));
const ModelResults = lazy(() => import("./ModelResults").then((m) => ({ default: m.ModelResults })));
const C1GeotechPanel = lazy(() =>
  import("~/cases/c1/Workbench").then((m) => ({ default: m.C1GeotechPanel })),
);

// The rendered scene (poster, stills, clip loader) is drawn after the summary is read in the browser, so its code is a chunk of its own.
const SceneRender = lazy(() => import("~/cases/SceneRender").then((m) => ({ default: m.SceneRender })));

/** The producer line of one replay layer: the solver, its version, the seed and what is drawn (FR-018-72, FR-018-99). */
function ReplayProducers({ replays }: { replays: ReturnType<typeof useReplayManifests> }) {
  const { t } = useTranslation("terrain3d");
  return (
    <>
      {replays.map((r) => (
        <p key={r.artefact.id} className={styles.producer} data-producer="replay">
          {t(r.manifest.kind === "pose" ? "replay.producer" : `replay.producer_${r.manifest.kind}`, {
            tool: r.manifest.solver.name,
            version: r.manifest.solver.version,
            seed: r.manifest.seed,
            count: r.manifest.items,
          })}
        </p>
      ))}
    </>
  );
}

function Showcase({ caseId, entry }: { caseId: CaseId; entry: CaseEntry }) {
  const { t, i18n } = useTranslation("cases");
  const lang: Lang = i18n.resolvedLanguage === "es" ? "es" : "en";
  const [params] = useSearchParams();
  const hydrated = useHydrated();
  const manifest = useWebManifest();
  const threeD = useThreeD();
  const chain = useChain();
  const { render, groups } = useCaseView();
  const [hidden, setHidden] = useState<ReadonlySet<string>>(new Set());
  const replays = useReplayManifests(manifest.artefacts, caseId, manifest.status === "ready");
  const clock = useSimClock({
    duration: Math.max(0, ...replays.map((r) => r.manifest.durationS)) || DEFAULT_DURATION_S,
    fps: entry.clock_fps ?? 10,
    seed: hydrated ? params.get("t") : null,
  });
  const timeDriven = timeDrivenOf(manifest.artefacts, caseId, []).any;
  const toggle = (layer: string) => {
    const next = new Set(hidden);
    if (next.has(layer)) next.delete(layer);
    else next.add(layer);
    setHidden(next);
  };

  return (
    <article>
      <h1>
        {caseId} · {pick(entry.title, lang)}
      </h1>
      <p className={styles.question} data-testid="case-question">
        {pick(entry.question, lang)}
      </p>
      <div className={styles.showcaseStage} data-testid="showcase-stage">
        <section
          className={styles.showcaseViewport}
          data-testid="showcase-viewport"
          data-visual="scene"
          aria-label={t("showcase.viewport")}
        >
          <TerrainView
            caseId={caseId}
            artefacts={manifest.artefacts}
            ready={manifest.status === "ready"}
            threeD={threeD}
            replays={replays}
            clock={clock}
            hidden={hidden}
          />
          {threeD === false && <p>{t("scene.noThreeD")}</p>}
          {replays.length > 0 ? <ReplayProducers replays={replays} /> : <Attribution kind="scene" />}
        </section>
        <ShowcaseControls
          layers={replayLayersOf(replays)}
          hidden={hidden}
          onToggle={toggle}
          clock={timeDriven ? clock : null}
        />
      </div>
      <Suspense fallback={null}>
        <ModelResults caseId={caseId} artefacts={manifest.artefacts} />
      </Suspense>
      {render.model && (
        <section data-testid="showcase-render" aria-label={t("showcase.render")}>
          <Suspense fallback={null}>
            <SceneRender state={render} tools={toolInfos} />
          </Suspense>
        </section>
      )}
      <section data-testid="showcase-charts" aria-label={t("showcase.charts")}>
        <Suspense fallback={null}>
          <ShowcaseCharts caseId={caseId} />
        </Suspense>
      </section>
      {caseId === "C1" && (
        <section data-testid="showcase-live" aria-label={t("showcase.live")}>
          <h2>{t("showcase.live")}</h2>
          <Suspense fallback={null}>
            <C1GeotechPanel tier={chain ? chain.tierOf("geotech") : "t0"} />
          </Suspense>
        </section>
      )}
      <BuiltWithUsed groups={groups} />
      <p>
        <Link to={knowledgeCasePath(caseId)} data-testid="how-computed">
          {t("showcase.howComputed")}
        </Link>
      </p>
    </article>
  );
}

/** The body of a ready case's page (FR-018-101). */
export function CaseShowcase({ caseId, entry }: { caseId: CaseId; entry: CaseEntry }) {
  const manifest = useWebManifest();
  return (
    <CaseProvider
      caseId={caseId}
      entry={entry}
      artefacts={manifest.artefacts}
      ready={manifest.status === "ready"}
      mode="showcase"
    >
      <Showcase caseId={caseId} entry={entry} />
    </CaseProvider>
  );
}
