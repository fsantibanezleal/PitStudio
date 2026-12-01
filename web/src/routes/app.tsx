import { useTranslation } from "react-i18next";
import { Outlet, useParams } from "react-router";
import { CaseRail } from "~/cases/CaseRail";
import styles from "~/cases/cases.module.css";
import { useWebManifest } from "~/cases/manifest";
import { railStatuses } from "~/cases/railStatus";
import { caseRegistry } from "~/cases/registry";

// The App (FR-018-88): the case rail stays beside whatever case is open, and selecting a case switches it inside the App.
export default function AppLayout() {
  const { t } = useTranslation("cases");
  const { id } = useParams();
  const manifest = useWebManifest();
  return (
    <div className={styles.explore}>
      <nav data-testid="case-rail" aria-label={t("rail.title")}>
        <CaseRail registry={caseRegistry} selected={id ?? null} status={railStatuses(manifest.artefacts)} />
      </nav>
      <div className={styles.stage}>
        <Outlet />
      </div>
    </div>
  );
}
