import { useTranslation } from "react-i18next";
import styles from "~/cases/cases.module.css";
import { ClockControls } from "~/sim/ClockControls";
import type { SimClock } from "~/sim/clock";
import type { ReplayRef } from "~/sim/useReplayManifests";
import { REPLAY_LAYER_OF } from "~/terrain/TerrainView";

/** The layer names the replays of a case are switched with, in a fixed order. */
const ORDER = ["fleet", "particles", "field", "points"] as const;
export type ReplayLayerName = (typeof ORDER)[number];

/** The replay layers a case has, from its published replay manifests (a layer without a manifest is not offered). */
export function replayLayersOf(replays: readonly ReplayRef[]): ReplayLayerName[] {
  const have = new Set(replays.map((r) => REPLAY_LAYER_OF[r.manifest.kind]));
  return ORDER.filter((l) => have.has(l));
}

/**
 * The controls beside the viewport (FR-018-101): a switch for each replay layer the case has and the one clock (play, pause, step, scrub, speed)
 * of the page, which exists only where a time-driven artefact does (FR-018-95).
 */
export function ShowcaseControls({
  layers,
  hidden,
  onToggle,
  clock,
}: {
  layers: readonly ReplayLayerName[];
  hidden: ReadonlySet<string>;
  onToggle: (layer: ReplayLayerName) => void;
  /** Present only when something on the page is time-driven. */
  clock: SimClock | null;
}) {
  const { t } = useTranslation("cases");
  return (
    <aside
      className={styles.controlsColumn}
      data-testid="showcase-controls"
      aria-label={t("showcase.controls")}
    >
      <h2>{t("showcase.controls")}</h2>
      {layers.length > 0 && (
        <fieldset className={styles.layers} aria-label={t("showcase.layers")}>
          {layers.map((layer) => (
            <button
              key={layer}
              type="button"
              className={styles.layer}
              data-layer={layer}
              aria-pressed={!hidden.has(layer)}
              onClick={() => onToggle(layer)}
            >
              {t(`showcase.layer.${layer}`)}
            </button>
          ))}
        </fieldset>
      )}
      {clock && <ClockControls clock={clock} />}
    </aside>
  );
}
