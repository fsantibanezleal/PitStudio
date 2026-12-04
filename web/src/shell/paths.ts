// The addresses of the app in one place (FR-018-88, FR-018-91). The App holds every case at `/app/<id>/`; the studio, theory, methods
// and results pages live under Knowledge. `legacyTarget` maps the old addresses to the new ones (FR-018-90).

export type KnowledgePage = "theory" | "methods" | "results" | "studio";

/** A case inside the App, optionally on one of its tabs. */
export function casePath(id: string, tab?: string): string {
  return `/app/${encodeURIComponent(id)}/${tab ? `?tab=${encodeURIComponent(tab)}` : ""}`;
}

export function knowledgePath(page?: KnowledgePage): string {
  return page ? `/knowledge/${page}/` : "/knowledge/";
}

/** The Knowledge page of one case, "How this was computed" (FR-018-102). */
export const knowledgeCasePath = (id: string): string => `/knowledge/cases/${encodeURIComponent(id)}/`;

export const methodPath = (slug: string): string => `/knowledge/methods/${encodeURIComponent(slug)}/`;
export const studioToolPath = (id: string): string => `/knowledge/studio/tools/${encodeURIComponent(id)}/`;
export const studioRunPath = (id: string): string => `/knowledge/studio/runs/${encodeURIComponent(id)}/`;

const KNOWLEDGE_PAGES = new Set<string>(["theory", "methods", "results", "studio"]);

/**
 * The new address of an old one, or null when the path is not an old address. Only the first segment after the page name is used for
 * a case; deeper segments of the Knowledge pages are kept as text. The result always starts with a single `/`.
 */
export function legacyTarget(pathname: string): string | null {
  const parts = pathname.split("/").filter((p) => p.length > 0);
  const [head, ...rest] = parts;
  if (head === undefined) return null;
  if (head === "cases") {
    const id = rest[0];
    return id && !id.includes("\\") ? `/app/${id}/` : "/app/";
  }
  if (!KNOWLEDGE_PAGES.has(head)) return null;
  const tail = rest.filter((p) => !p.includes("\\"));
  return `/knowledge/${[head, ...tail].join("/")}/`;
}

export const studioPath = (): string => "/knowledge/studio/";
export const studioRunsPath = (): string => "/knowledge/studio/runs/";
export const studioGpuPath = (): string => "/knowledge/studio/gpu/";
