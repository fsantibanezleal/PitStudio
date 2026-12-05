import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import styles from "~/cases/cases.module.css";
import type { ArtefactRecord } from "~/cases/types";
import { type OverlayRun, readOverlayRun } from "./cocoOverlay";
import { FrameViewer } from "./FrameViewer";
import { runInBrowserFor } from "./runInBrowser";

/** The COCO results files of a case: artefacts named `coco-results.json` that list the case (FR-018-103). */
export function cocoResultsOf(artefacts: readonly ArtefactRecord[], caseId: string): ArtefactRecord[] {
  return artefacts.filter((a) => a.path.endsWith("/coco-results.json") && a.cases?.includes(caseId));
}

interface Loaded {
  artefact: ArtefactRecord;
  run: OverlayRun;
}

/** Reads the results and the instances file of each published pair once; a pair that does not read is nothing. */
function useOverlayRuns(artefacts: readonly ArtefactRecord[], caseId: string): Loaded[] {
  const [loaded, setLoaded] = useState<Loaded[]>([]);
  const found = cocoResultsOf(artefacts, caseId);
  const key = found.map((a) => `${a.id}:${a.sha256}`).join("|");
  // biome-ignore lint/correctness/useExhaustiveDependencies: `key` stands for the artefact records
  useEffect(() => {
    if (found.length === 0) {
      setLoaded([]);
      return;
    }
    const controller = new AbortController();
    const base = import.meta.env.BASE_URL;
    const get = (path: string) =>
      fetch(`${base}${path}`, { signal: controller.signal })
        .then((res) => (res.ok ? res.json() : null))
        .catch(() => null);
    void Promise.all(
      found.map(async (artefact): Promise<Loaded | null> => {
        const folder = artefact.path.slice(0, artefact.path.lastIndexOf("/") + 1);
        const run = readOverlayRun(
          await get(`${folder}coco-instances.json`),
          await get(artefact.path),
          `${base}${folder}`,
        );
        return run ? { artefact, run } : null;
      }),
    ).then((list) => {
      if (!controller.signal.aborted) setLoaded(list.filter((l): l is Loaded => l !== null));
    });
    return () => controller.abort();
  }, [key, caseId]);
  return loaded;
}

/**
 * The trained-model results of a case (L3): one frame viewer per published run, with the slot of the case's in-browser engine when one is
 * registered. A case with none shows nothing: the section is not drawn (FR-018-101).
 */
export function ModelResults({
  caseId,
  artefacts,
}: {
  caseId: string;
  artefacts: readonly ArtefactRecord[];
}) {
  const { t } = useTranslation("cases");
  const runs = useOverlayRuns(artefacts, caseId);
  if (runs.length === 0) return null;
  const engine = runInBrowserFor(caseId);
  return (
    <section data-testid="showcase-models" aria-labelledby="showcase-models-title" className={styles.panel}>
      <h2 id="showcase-models-title">{t("showcase.models")}</h2>
      {runs.map(({ artefact, run }) => (
        <FrameViewer
          key={artefact.id}
          run={run}
          producer={`${t("attribution.detection")} ${artefact.producer.tool}.`}
          onRunInBrowser={engine ?? undefined}
        />
      ))}
    </section>
  );
}
