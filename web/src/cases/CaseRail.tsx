import { useTranslation } from "react-i18next";
import { Link } from "react-router";
import { casePath } from "~/shell/paths";
import styles from "./cases.module.css";
import type { RailStatus } from "./railStatus";
import {
  CATEGORY_IDS,
  type CaseId,
  type CaseRegistry,
  caseEntry,
  isCaseId,
  type Lang,
  orderedCaseIds,
  pick,
} from "./types";

export interface CaseRailProps {
  registry: CaseRegistry;
  /** A canonical case id; anything else selects nothing. */
  selected?: string | null;
  /** What each case has ready, from `railStatuses`; without it an entry shows no status. */
  status?: Partial<Record<CaseId, RailStatus>>;
}

/** "2 results · latest run 2026-11-25", or "Not yet run" (FR-018-89). */
export function StatusText({ status }: { status: RailStatus }) {
  const { t } = useTranslation("cases");
  if (status.results === 0) return <span className={styles.pending}>{t("rail.notRun")}</span>;
  return (
    <span>
      {t("rail.results", { count: status.results })}
      {status.latest ? ` · ${t("rail.latest", { date: status.latest })}` : ""}
    </span>
  );
}

/** The 12 cases in 5 labelled groups (A to E), in canonical order whatever the key order of the registry (FR-018-02). */
export function CaseRail({ registry, selected, status }: CaseRailProps) {
  const { i18n } = useTranslation("cases");
  const lang: Lang = i18n.resolvedLanguage === "es" ? "es" : "en";
  const ids = orderedCaseIds(registry);
  const current = isCaseId(selected) ? selected : null;

  return (
    <div className={styles.rail}>
      {CATEGORY_IDS.map((letter) => {
        const members = ids.filter((id) => caseEntry(registry, id)?.category === letter);
        const title = Object.hasOwn(registry.categories, letter)
          ? pick(registry.categories[letter]?.title, lang)
          : "";
        const labelId = `rail-group-${letter}`;
        return (
          <fieldset key={letter} aria-labelledby={labelId} className={styles.railGroup}>
            <h3 id={labelId} className={styles.railGroupTitle}>
              {letter} · {title}
            </h3>
            <ul className={styles.railList}>
              {members.map((id) => (
                <li key={id} data-case-id={id} className={styles.railItem}>
                  <Link
                    to={casePath(id)}
                    className={styles.railSelect}
                    aria-current={current === id ? "page" : undefined}
                  >
                    <span className={styles.railId}>{id}</span> {pick(caseEntry(registry, id)?.title, lang)}
                    {status?.[id] ? (
                      <span className={styles.unit} data-rail-status>
                        <br />
                        <StatusText status={status[id]} />
                      </span>
                    ) : null}
                  </Link>
                </li>
              ))}
            </ul>
          </fieldset>
        );
      })}
    </div>
  );
}
