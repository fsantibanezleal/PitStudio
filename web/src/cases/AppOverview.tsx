import { useTranslation } from "react-i18next";
import { Link } from "react-router";
import { casePath } from "~/shell/paths";
import { StatusText } from "./CaseRail";
import styles from "./cases.module.css";
import type { RailStatus } from "./railStatus";
import { type CaseId, type CaseRegistry, caseEntry, type Lang, orderedCaseIds, pick } from "./types";

/** The compact overview of the App: one row per case with its status and latest run, each linking to the case (FR-009, FR-018-89). */
export function AppOverview({
  registry,
  status,
}: {
  registry: CaseRegistry;
  status: Partial<Record<CaseId, RailStatus>>;
}) {
  const { t, i18n } = useTranslation("cases");
  const lang: Lang = i18n.resolvedLanguage === "es" ? "es" : "en";
  return (
    <section aria-labelledby="overview-title" data-testid="app-overview">
      <h2 id="overview-title">{t("overview.title")}</h2>
      <p>{t("overview.lead")}</p>
      <div className={styles.tableWrap}>
        <table className={styles.table} data-table="app-overview">
          <caption className={styles.srOnly}>{t("overview.caption")}</caption>
          <thead>
            <tr>
              <th scope="col">{t("overview.case")}</th>
              <th scope="col">{t("overview.name")}</th>
              <th scope="col">{t("overview.category")}</th>
              <th scope="col">{t("overview.status")}</th>
              <th scope="col">{t("overview.latest")}</th>
            </tr>
          </thead>
          <tbody>
            {orderedCaseIds(registry).map((id) => {
              const entry = caseEntry(registry, id);
              if (!entry) return null;
              const st = status[id];
              return (
                <tr key={id} data-case-id={id}>
                  <th scope="row">
                    <Link to={casePath(id)} aria-label={`${t("overview.open")} ${id}`}>
                      {id}
                    </Link>
                  </th>
                  <td>{pick(entry.title, lang)}</td>
                  <td>{entry.category}</td>
                  <td>{st ? <StatusText status={{ results: st.results, latest: null }} /> : null}</td>
                  <td>{st?.latest ?? ""}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </section>
  );
}
