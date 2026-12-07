import { artefactsOfCase } from "./manifest";
import { type ArtefactRecord, CASE_IDS, type CaseId } from "./types";

/** The three layers a case needs for its page (showcase-redefinition-2026-12-02.md section 3; the render layer L4 is shown when it exists, it never gates a page). */
export const READINESS_LAYERS = ["dynamic3d", "physics", "model"] as const;
export type ReadinessLayer = (typeof READINESS_LAYERS)[number];

export interface CaseReadiness {
  /** L1 and one of L2 or L3 are published. */
  ready: boolean;
  layers: Record<ReadinessLayer, boolean>;
  /** What a case that is not ready still needs, in the order of `READINESS_LAYERS`; empty when ready. The physics and the model layers are alternatives, so a case with neither lists both. */
  missing: ReadinessLayer[];
}

const isReplayManifest = (a: ArtefactRecord) =>
  (a.kind === "shard" || a.kind === "field") && a.path.endsWith("/replay-manifest.json");
const isModelResult = (a: ArtefactRecord) => a.path.endsWith("/coco-results.json");

/**
 * Whether a case page may exist, computed from the web manifest alone (FR-018-98): a case is ready when its published artefacts give its dynamic
 * 3D layer (a replay manifest of pose, particle, point or field shards that names the case), and one of a physics layer (chart series of a run
 * of the case) or a trained-model layer (COCO results of a model on the case's frames). An artefact counts for a case only when its `cases`
 * list names it: an artefact with no list belongs to no page.
 */
export function caseReadiness(artefacts: readonly ArtefactRecord[], caseId: string): CaseReadiness {
  const own = artefactsOfCase(artefacts, caseId);
  const layers = {
    dynamic3d: own.some(isReplayManifest),
    physics: own.some((a) => a.kind === "chart-series"),
    model: own.some(isModelResult),
  };
  const ready = layers.dynamic3d && (layers.physics || layers.model);
  const missing: ReadinessLayer[] = [];
  if (!ready) {
    if (!layers.dynamic3d) missing.push("dynamic3d");
    if (!layers.physics && !layers.model) missing.push("physics", "model");
  }
  return { ready, layers, missing };
}

/** The readiness of each of the twelve cases, in canonical order. */
export function readinessOfAll(artefacts: readonly ArtefactRecord[]): Record<CaseId, CaseReadiness> {
  const out = {} as Record<CaseId, CaseReadiness>;
  for (const id of CASE_IDS) out[id] = caseReadiness(artefacts, id);
  return out;
}
