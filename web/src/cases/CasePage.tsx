import { useTranslation } from "react-i18next";
import { Link, Navigate } from "react-router";
import { CaseShowcase } from "~/features/showcase/CaseShowcase";
import { NotFound } from "~/shell/NotFound";
import { useHydrated } from "~/shell/useHydrated";
import { useWebManifest } from "./manifest";
import { caseReadiness } from "./readiness";
import { caseRegistry } from "./registry";
import { type CaseEntry, type CaseId, caseEntry, isCaseId, type Lang, pick } from "./types";

/**
 * A case page exists only for a case that is ready (FR-018-98). Until the web manifest is read the page holds the case's question; a case
 * that is not ready never renders a page: it says it is in production, with a link for a visitor without scripts, and goes to /app/.
 */
function ReadyGate({ caseId, entry }: { caseId: CaseId; entry: CaseEntry }) {
  const { t, i18n } = useTranslation("cases");
  const lang: Lang = i18n.resolvedLanguage === "es" ? "es" : "en";
  const hydrated = useHydrated();
  const manifest = useWebManifest();
  if (manifest.status === "ready" && caseReadiness(manifest.artefacts, caseId).ready) {
    return <CaseShowcase caseId={caseId} entry={entry} />;
  }
  const decided = manifest.status === "ready";
  return (
    <article>
      <h1>
        {caseId} · {pick(entry.title, lang)}
      </h1>
      <p data-testid="case-question">{pick(entry.question, lang)}</p>
      {decided && (
        <p>
          {t("rail.inProduction")} · <Link to="/app/">{t("case.back")}</Link>
        </p>
      )}
      {decided && hydrated && <Navigate to="/app/" replace />}
    </article>
  );
}

/** A case page for a canonical id; any other id is the app's not-found page and loads nothing (FR-018-13). */
export function CasePage({ id }: { id: string | undefined }) {
  const entry = isCaseId(id) ? caseEntry(caseRegistry, id) : undefined;
  if (!isCaseId(id) || !entry) return <NotFound />;
  return <ReadyGate caseId={id} entry={entry} />;
}
