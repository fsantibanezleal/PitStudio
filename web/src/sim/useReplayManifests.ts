import { useEffect, useState } from "react";
import type { ArtefactRecord } from "~/cases/types";
import { type ReplayManifest, readReplayManifest, replayManifestsOf } from "./replay";

export interface ReplayRef {
  artefact: ArtefactRecord;
  /** The URL of the manifest file; the shards sit beside it. */
  url: string;
  manifest: ReplayManifest;
}

const KEY = (list: readonly ArtefactRecord[]) => list.map((a) => `${a.id}:${a.sha256}`).join("|");

/**
 * The replay manifests of the case (a few hundred bytes each, FR-018-96): read once the web manifest is known. A file that is missing or
 * fails validation is no replay. The shards are not requested here; the 3D layer asks for them when the visitor plays.
 */
export function useReplayManifests(
  artefacts: readonly ArtefactRecord[],
  caseId: string,
  ready: boolean,
): ReplayRef[] {
  const [refs, setRefs] = useState<ReplayRef[]>([]);
  const found = replayManifestsOf(artefacts, caseId);
  const key = KEY(found);
  // biome-ignore lint/correctness/useExhaustiveDependencies: `key` stands for the manifest records
  useEffect(() => {
    if (!ready || found.length === 0) {
      setRefs([]);
      return;
    }
    const controller = new AbortController();
    const base = import.meta.env.BASE_URL;
    void Promise.all(
      found.map(async (artefact): Promise<ReplayRef | null> => {
        try {
          const url = `${base}${artefact.path}`;
          const res = await fetch(url, { signal: controller.signal });
          const manifest = res.ok ? readReplayManifest(await res.json()) : null;
          return manifest ? { artefact, url, manifest } : null;
        } catch {
          return null;
        }
      }),
    ).then((list) => {
      if (!controller.signal.aborted) setRefs(list.filter((r): r is ReplayRef => r !== null));
    });
    return () => controller.abort();
  }, [ready, key, caseId]);
  return refs;
}
