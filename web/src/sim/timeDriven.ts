import type { ArtefactRecord } from "~/cases/types";
import { replayManifestsOf } from "./replay";

export interface TimeDriven {
  videos: number;
  replays: number;
  any: boolean;
}

/**
 * What on a page moves with the simulation clock (FR-018-95): the replay videos of the case and the replay manifests of published
 * shards that list the case. Tables, charts and stills are not time-driven, and a page with none of them has no clock.
 */
export function timeDrivenOf(
  artefacts: readonly ArtefactRecord[],
  caseId: string,
  videos: readonly unknown[],
): TimeDriven {
  const replays = replayManifestsOf(artefacts, caseId).length;
  return { videos: videos.length, replays, any: videos.length + replays > 0 };
}
