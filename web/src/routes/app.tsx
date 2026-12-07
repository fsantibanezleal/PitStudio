import { useTranslation } from "react-i18next";
import { Outlet, useParams } from "react-router";
import { CaseRail } from "~/cases/CaseRail";
import styles from "~/cases/cases.module.css";
import { useWebManifest } from "~/cases/manifest";
import { railStatuses } from "~/cases/railStatus";
import { readinessOfAll } from "~/cases/readiness";
import { caseRegistry } from "~/cases/registry";
import { isCaseId } from "~/cases/types";
import { NotFound } from "~/shell/NotFound";

function AppShell({ selected }: { selected: string | null }) {
  const { t } = useTranslation("cases");
  const manifest = useWebManifest();
  return (
    <div className={styles.explore}>
      <nav data-testid="case-rail" aria-label={t("rail.title")}>
        <CaseRail
          registry={caseRegistry}
          selected={selected}
          status={railStatuses(manifest.artefacts)}
          readiness={manifest.status === "ready" ? readinessOfAll(manifest.artefacts) : undefined}
        />
      </nav>
      <div className={styles.stage}>
        <Outlet />
      </div>
    </div>
  );
}

// The App (FR-018-88): the case rail stays beside whatever case is open, and selecting a case switches it inside the App. An id that
// is not one of the twelve is the not-found page and loads nothing (FR-018-13).
export default function AppLayout() {
  const { id } = useParams();
  if (id !== undefined && !isCaseId(id)) return <NotFound />;
  return <AppShell selected={id ?? null} />;
}
