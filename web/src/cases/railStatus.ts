import { type ArtefactRecord, CASE_IDS, type CaseId } from "./types";

/** What a case has ready: the runs with a published result, and the UTC date of the latest of them (FR-018-89). */
export interface RailStatus {
  results: number;
  /** `YYYY-MM-DD`, or null when the case has no published result. */
  latest: string | null;
}

const RUN_DATE = /^(\d{4})(\d{2})(\d{2})T\d{6}Z/;

/**
 * The status of each of the 12 cases from the web manifest: the summary artefact of a published run (id ending `-results`) that
 * lists the case is one result; the date comes from the run id (a UTC timestamp). Nothing published is zero results, never a guess.
 */
export function railStatuses(artefacts: readonly ArtefactRecord[]): Record<CaseId, RailStatus> {
  const out = {} as Record<CaseId, RailStatus>;
  for (const id of CASE_IDS) {
    const runs = new Set(
      artefacts.filter((a) => a.id.endsWith("-results") && a.cases?.includes(id)).map((a) => a.run_id),
    );
    const newest = [...runs].sort().at(-1);
    const m = newest ? RUN_DATE.exec(newest) : null;
    out[id] = { results: runs.size, latest: m ? `${m[1]}-${m[2]}-${m[3]}` : null };
  }
  return out;
}
