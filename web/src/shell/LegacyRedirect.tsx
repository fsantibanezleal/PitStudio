import { useTranslation } from "react-i18next";
import { Link, Navigate, useLocation } from "react-router";
import { legacyTarget } from "./paths";
import { useHydrated } from "./useHydrated";

/**
 * An old address (`/cases/<id>/`, `/studio/...`, `/theory`, `/methods...`, `/results`): the visitor is sent to the page that holds
 * its content now, with the query and the fragment kept (FR-018-90). Where scripts do not run, the page shows the link to the new one.
 */
export function LegacyRedirect() {
  const { t } = useTranslation("shell");
  const { pathname, search, hash } = useLocation();
  const hydrated = useHydrated();
  const target = legacyTarget(pathname);
  if (target === null) return null;
  return (
    <article>
      <p>
        {t("moved")} <Link to={`${target}${search}${hash}`}>{t("movedLink")}</Link>
      </p>
      {/* a redirect needs the browser: the prerendered page holds the link above */}
      {hydrated && <Navigate to={`${target}${search}${hash}`} replace />}
    </article>
  );
}
