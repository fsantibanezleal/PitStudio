import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";
import { casePath } from "~/shell/paths";
import { useMotion } from "~/shell/useReducedMotion";
import type { SimClock } from "~/sim/clock";
import type { ReplayRef } from "~/sim/useReplayManifests";
import { TerrainView } from "~/terrain/TerrainView";
import { useThreeD } from "~/tier/probe";
import { Attribution } from "./BuiltWithView";
import styles from "./cases.module.css";
import { LayerToggles } from "./LayerToggles";
import { publishedLayers, useWebManifest } from "./manifest";
import { PublishedKpiTable } from "./PublishedKpiTable";
import { type CaseEntry, type CaseId, LAYER_IDS, type LayerId } from "./types";

/** Layers, scene state and headline KPIs of one case: the Scene tab of the case view. */
export function Stage({
  caseId,
  entry,
  clock,
  replays = [],
}: {
  caseId: CaseId;
  entry: CaseEntry;
  clock?: SimClock;
  replays?: readonly ReplayRef[];
}) {
  const { t } = useTranslation("cases");
  const manifest = useWebManifest();
  const threeD = useThreeD();
  const motion = useMotion();
  const [hidden, setHidden] = useState<ReadonlySet<LayerId>>(new Set());
  const published = publishedLayers(manifest.artefacts, caseId);
  const visible = new Set(
    LAYER_IDS.filter((l) => published.has(l) && !hidden.has(l) && entry.layers.includes(l)),
  );

  const toggle = (layer: LayerId) => {
    const next = new Set(hidden);
    if (visible.has(layer)) next.add(layer);
    else next.delete(layer);
    setHidden(next);
  };

  return (
    <>
      <section className={styles.panel} aria-labelledby="layers-title">
        <h2 id="layers-title">{t("layers.title")}</h2>
        <LayerToggles layers={entry.layers} published={published} visible={visible} onToggle={toggle} />
      </section>
      <section
        className={styles.scene}
        data-testid="scene-state"
        data-visual="scene"
        data-visible-layers={[...visible].join(",")}
        data-motion={motion}
        aria-labelledby="scene-title"
      >
        <div>
          <h2 id="scene-title">{t("scene.title")}</h2>
          <TerrainView
            caseId={caseId}
            artefacts={manifest.artefacts}
            ready={manifest.status === "ready"}
            threeD={threeD}
            replay={replays[0] ?? null}
            clock={clock}
          />
          {threeD === false && <p>{t("scene.noThreeD")}</p>}
          <p className={styles.unit}>
            {t("scene.summary", {
              layers: [...visible].map((l) => t(`layers.${l}`)).join(", ") || t("scene.noLayers"),
            })}
          </p>
          <Attribution kind="scene" />
        </div>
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
        <p>
          <Link to={casePath(caseId)}>{t("kpi.openCase")}</Link>
        </p>
      </section>
    </>
  );
}
