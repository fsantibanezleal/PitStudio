import { lazy, Suspense, useCallback, useEffect, useId, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import type { ArtefactRecord } from "~/cases/types";
import { useHydrated } from "~/shell/useHydrated";
import { useMotion } from "~/shell/useReducedMotion";
import type { SimClock } from "~/sim/clock";
import type { ReplayStatus } from "~/sim/useReplayData";
import type { ReplayRef } from "~/sim/useReplayManifests";
import type { Legend } from "./layerMath";
import { megabytes, terrainModel } from "./model";
import styles from "./terrain.module.css";

// The 3D chunk (three.js, R3F, the 3D Tiles renderer) is a dynamic import: it is requested only after hydration, on a page that
// has a published replay or tileset and a browser with WebGL 2 or WebGPU, and never becomes part of the initial JavaScript (NFR-018-02).
const TerrainCanvas = lazy(() => import("./TerrainCanvas"));

type DetailState = "idle" | "loading" | "shown" | "stopped";

/**
 * Cases whose shards are not on the Bingham terrain: the E1 block model is the MineLib Marvin deposit, a frame of its own (FR-018-99). The
 * contract (DC-018-03) has no frame field, so the case names it here (open question of the report of web-showcase-2026-12-03).
 */
export const OWN_FRAME_CASES: Readonly<Record<string, string>> = { E1: "MineLib Marvin" };

/** The union of the bounding boxes of replay manifests (site frame, z up). */
export function unionBox(
  boxes: ReadonlyArray<{ min: number[]; max: number[] }>,
): { min: number[]; max: number[] } | null {
  const first = boxes[0];
  if (!first) return null;
  const min = [...first.min];
  const max = [...first.max];
  for (const b of boxes) {
    for (let k = 0; k < 3; k++) {
      min[k] = Math.min(min[k] as number, b.min[k] as number);
      max[k] = Math.max(max[k] as number, b.max[k] as number);
    }
  }
  return { min, max };
}

/** The three.js layer name a replay kind is switched with: "fleet", "particles", "field" or "points". */
export const REPLAY_LAYER_OF = {
  pose: "fleet",
  particle: "particles",
  field: "field",
  point: "points",
} as const;

/**
 * The viewport of a case (FR-018-01, FR-018-99): the orbitable 3D pit read from the published LOD-0 tileset, with the published replays drawn on it
 * at the clock time (the terrain is absent for a case drawn in a frame of its own), a button that loads the higher levels after a user action
 * (progress, abort), the legend of a field layer, one status line, and keyboard, pointer and reduced-motion operation. A view with nothing to
 * draw renders nothing: the App never shows a placeholder.
 */
export function TerrainView({
  caseId,
  artefacts,
  ready,
  threeD,
  replays = [],
  clock,
  hidden,
}: {
  caseId: string | null;
  artefacts: readonly ArtefactRecord[];
  ready: boolean;
  /** `null` until the capability probe ran; `false` when neither WebGL 2 nor WebGPU exists. */
  threeD: boolean | null;
  /** The published replays of the case, drawn once the visitor plays, steps or scrubs (FR-018-96). */
  replays?: readonly ReplayRef[];
  clock?: SimClock;
  /** Replay layers the visitor switched off, by name (`fleet`, `particles`, `field`, `points`). */
  hidden?: ReadonlySet<string>;
}) {
  const { t } = useTranslation(["terrain3d", "cases"]);
  const hydrated = useHydrated();
  const motion = useMotion();
  const summaryId = useId();
  const ownFrame =
    caseId !== null && Object.hasOwn(OWN_FRAME_CASES, caseId) ? (OWN_FRAME_CASES[caseId] as string) : null;
  const model = useMemo(
    () => (ready && !ownFrame ? terrainModel(artefacts, caseId, import.meta.env.BASE_URL) : null),
    [ready, artefacts, caseId, ownFrame],
  );
  const [renderer, setRenderer] = useState<"webgpu" | "webgl2" | null>(null);
  const [detail, setDetail] = useState<DetailState>("idle");
  const [wantDetail, setWantDetail] = useState(false);
  const [active, setActive] = useState(0);
  const [resetKey, setResetKey] = useState(0);
  const [failed, setFailed] = useState(false);
  const [wanted, setWanted] = useState(false);
  const [statuses, setStatuses] = useState<Record<string, { status: ReplayStatus; detail?: string }>>({});
  const [legends, setLegends] = useState<Record<string, Legend>>({});
  // the replays are asked for when the clock first plays or leaves 0 (never before): their shards are not part of the first view
  useEffect(() => {
    if (!clock || replays.length === 0) return;
    const check = () => {
      const s = clock.getState();
      if (s.playing || s.t > 0) setWanted(true);
    };
    check();
    return clock.subscribe(check);
  }, [clock, replays.length]);
  const onStatus = useCallback(
    (id: string, status: ReplayStatus, why?: string) =>
      setStatuses((s) =>
        s[id]?.status === status && s[id]?.detail === why ? s : { ...s, [id]: { status, detail: why } },
      ),
    [],
  );
  const onLegend = useCallback(
    (id: string, legend: Legend | null) =>
      setLegends((l) => {
        const { [id]: _drop, ...rest } = l;
        return legend ? { ...rest, [id]: legend } : rest;
      }),
    [],
  );
  const onProgress = useCallback((which: "lod0" | "detail", p: { active: number; loaded: number }) => {
    if (which !== "detail") return;
    setActive(p.active);
    setDetail((d) => (d === "loading" && p.loaded > 0 && p.active === 0 ? "shown" : d));
  }, []);
  const onError = useCallback(() => setFailed(true), []);

  const layers = useMemo(
    () =>
      clock
        ? replays.map((r) => ({
            id: r.artefact.id,
            manifestUrl: r.url,
            manifest: r.manifest,
            clock,
            active: wanted,
            hidden: hidden?.has(REPLAY_LAYER_OF[r.manifest.kind]) ?? false,
            onStatus,
            onLegend,
          }))
        : [],
    [replays, clock, wanted, hidden, onStatus, onLegend],
  );
  const frameBox = useMemo(() => unionBox(replays.map((r) => r.manifest.bbox)), [replays]);

  if (!ready) return null;
  const drawable = model !== null || replays.length > 0;
  if (!drawable) return null;
  const showCanvas = hydrated && threeD === true;
  const problems = Object.values(statuses).filter((s) => s.status === "failed");
  const loading = Object.values(statuses).some((s) => s.status === "loading");
  return (
    <div className={styles.view} data-testid="terrain-view" data-state={failed ? "failed" : "used"}>
      {showCanvas && (
        <>
          <div className={styles.canvasBox}>
            <Suspense fallback={<p className={styles.status}>{t("terrain3d:loading")}</p>}>
              <TerrainCanvas
                lod0Url={model ? model.lod0.url : null}
                detailUrl={wantDetail && model?.detail ? model.detail.url : null}
                summaryId={summaryId}
                label={t("terrain3d:canvasLabel")}
                motion={motion}
                resetKey={resetKey}
                onRenderer={setRenderer}
                onProgress={onProgress}
                onError={onError}
                replays={layers}
                frameBox={model ? null : frameBox}
              />
            </Suspense>
            {Object.entries(legends).map(([id, legend]) => (
              <div key={id} className={styles.legend} data-testid="field-legend">
                <strong>{legend.name}</strong> ({legend.unit})
                <div
                  className={styles.legendBar}
                  style={{ background: legend.gradient }}
                  aria-hidden="true"
                />
                <span className={styles.legendRange}>
                  <span>{legend.min}</span>
                  <span>{legend.max}</span>
                </span>
                {legend.threshold > 0 && (
                  <span className={styles.hint}>
                    {t(legend.scale === "diverging" ? "terrain3d:legend.band" : "terrain3d:legend.below", {
                      threshold: legend.threshold,
                      unit: legend.unit,
                    })}
                  </span>
                )}
              </div>
            ))}
          </div>
          <p id={summaryId} data-testid="scene-summary" className={styles.hint}>
            {t("terrain3d:summary", {
              renderer: renderer ? t(`terrain3d:renderer.${renderer}`) : t("terrain3d:renderer.pending"),
            })}
          </p>
          <div className={styles.bar}>
            <button type="button" onClick={() => setResetKey((k) => k + 1)}>
              {t("terrain3d:controls.reset")}
            </button>
            {model?.detail && !wantDetail && (
              <button
                type="button"
                onClick={() => {
                  setWantDetail(true);
                  setDetail("loading");
                }}
              >
                {t("terrain3d:controls.loadDetail", { size: megabytes(model.detail.bytes) })}
              </button>
            )}
            {wantDetail && (
              <button
                type="button"
                onClick={() => {
                  setWantDetail(false);
                  setDetail("stopped");
                }}
              >
                {t("terrain3d:controls.stopDetail")}
              </button>
            )}
            <span className={styles.hint}>{t("terrain3d:controls.hint")}</span>
          </div>
          <p className={styles.status} role="status" aria-live="polite" data-testid="viewport-status">
            {detail === "loading" && t("terrain3d:detail.loading", { active })}
            {detail === "shown" && t("terrain3d:detail.shown")}
            {detail === "stopped" && t("terrain3d:detail.stopped")}
            {failed && t("terrain3d:error")}
            {loading && t("terrain3d:replay.loading")}
            {problems[0] && t("terrain3d:replay.failed", { detail: problems[0].detail ?? "" })}
            {!loading && !problems[0] && !wanted && replays.length > 0 && t("terrain3d:replay.idle")}
          </p>
        </>
      )}
      {ownFrame && (
        <p className={styles.hint} data-testid="own-frame">
          {t("terrain3d:ownFrame", { frame: ownFrame })}
        </p>
      )}
    </div>
  );
}
