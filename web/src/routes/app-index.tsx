import { useTranslation } from "react-i18next";
import { AppOverview } from "~/cases/AppOverview";
import { CatalogueView } from "~/cases/CatalogueView";
import styles from "~/cases/cases.module.css";
import { useWebManifest } from "~/cases/manifest";
import { railStatuses } from "~/cases/railStatus";
import { readinessOfAll } from "~/cases/readiness";
import { caseRegistry } from "~/cases/registry";
import { toolRegistry } from "~/cases/tools";
import { TierBadge } from "~/tier/TierBadge";
import type { Route } from "./+types/app-index";

export const meta: Route.MetaFunction = () => [{ title: "PitStudio — open-pit mining simulation studio" }];

/** `/app`: the overview of the twelve cases with their status, and under it the catalogue (FR-018-09). */
export default function AppIndexPage() {
  const { t } = useTranslation(["cases", "app"]);
  const manifest = useWebManifest();
  return (
    <article>
      <h1>{t("app:pages.explore.title")}</h1>
      <p className={styles.unit}>{t("app:pages.explore.lead")}</p>
      <TierBadge />
      <AppOverview
        registry={caseRegistry}
        status={railStatuses(manifest.artefacts)}
        readiness={manifest.status === "ready" ? readinessOfAll(manifest.artefacts) : undefined}
      />
      <details>
        <summary>{t("cases:overview.catalogueSummary")}</summary>
        <CatalogueView registry={caseRegistry} tools={toolRegistry} />
      </details>
    </article>
  );
}
