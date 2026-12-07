import { ChartsTab } from "~/cases/ChartsTab";
import { caseRegistry } from "~/cases/registry";
import { publishedBundles } from "~/results/bundles";

/** The charts of a case for the App: the published runs' charts and result rows, with no placeholder (FR-018-101). Its own chunk (NFR-018-02). */
export default function ShowcaseCharts({ caseId }: { caseId: string }) {
  return (
    <ChartsTab
      caseId={caseId}
      registry={caseRegistry}
      rows={publishedBundles.flatMap((bundle) => bundle.comparison)}
      placeholders={false}
    />
  );
}
