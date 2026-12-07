import { useTranslation } from "react-i18next";
import { NavLink } from "react-router";
import styles from "./shell.module.css";

const PAGES = [
  ["/knowledge/", "reference", true],
  ["/knowledge/theory/", "theory", false],
  ["/knowledge/methods/", "methods", false],
  ["/knowledge/results/", "results", false],
  ["/knowledge/studio/", "studio", false],
] as const;

/** The sub-navigation of every Knowledge page: Reference, Theory, Methods, Results and Studio (FR-018-91). */
export function KnowledgeNav() {
  const { t } = useTranslation("shell");
  return (
    <nav aria-label={t("knowledgeNav.label")} className={styles.subnav}>
      <ul>
        {PAGES.map(([to, key, end]) => (
          <li key={to}>
            <NavLink to={to} end={end}>
              {t(`knowledgeNav.${key}`)}
            </NavLink>
          </li>
        ))}
      </ul>
    </nav>
  );
}
