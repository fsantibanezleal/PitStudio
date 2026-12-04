// T-018-120 [red] · FR-018-97: the site builds. Every route of FR-018-90 and FR-018-91, and every page those redirects lead to, is on the
// prerender list of `react-router.config.ts` and renders without an error; the build wrapper retries a prerender request that failed for a
// transport reason (a refused or reset connection, a timeout: the failures of 2026-12-02 and 2026-12-03 under a saturated CPU, with an
// empty message after the path) and never one that the server answered with an error status (a real render failure).
// Oracles: the route lists of FR-018-90 and FR-018-91 written by hand from the spec; the failure texts copied from the failed builds.
import { render, screen } from "@testing-library/react";
import { I18nextProvider } from "react-i18next";
import { createMemoryRouter, type RouteObject, RouterProvider, useParams } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { CASE_IDS } from "~/cases/types";
import { i18n } from "~/shell/i18n";
import config from "../../react-router.config";
import { isTransientPrerenderFailure } from "../../scripts/build-retry.mjs";

const STATIC = [
  "/",
  "/app",
  "/knowledge",
  "/knowledge/theory",
  "/knowledge/methods",
  "/knowledge/results",
  "/knowledge/studio",
  "/knowledge/studio/runs",
  "/knowledge/studio/gpu",
];
const OLD = [
  "/cases",
  ...CASE_IDS.map((id) => `/cases/${id}`),
  "/theory",
  "/methods",
  "/results",
  "/studio",
  "/studio/runs",
  "/studio/gpu",
];
// the targets of FR-018-90 and the Knowledge sub-navigation of FR-018-91
const TARGETS = [
  "/app",
  ...CASE_IDS.map((id) => `/app/${id}`),
  "/knowledge",
  "/knowledge/theory",
  "/knowledge/methods",
  "/knowledge/methods/m01",
  "/knowledge/results",
  "/knowledge/studio",
  "/knowledge/studio/runs",
  "/knowledge/studio/gpu",
];

function listed(): Promise<string[]> {
  const prerender = config.prerender as (a: {
    getStaticPaths: () => string[];
  }) => string[] | Promise<string[]>;
  return Promise.resolve(prerender({ getStaticPaths: () => STATIC }));
}

afterEach(() => vi.unstubAllGlobals());

describe("FR-018-97 · the prerender list", () => {
  it("FR-018-97 · lists every old address, every target of FR-018-90 and every Knowledge page, once", async () => {
    const paths = await listed();
    for (const p of [...OLD, ...TARGETS, ...STATIC]) expect(paths, p).toContain(p);
    expect(new Set(paths).size).toBe(paths.length);
  });
});

const modules = import.meta.glob("./*.tsx");
function tree(): RouteObject[] {
  const lazyOf = (file: string) => async () => {
    const mod = await (
      modules[`./${file}.tsx`] as () => Promise<{
        default: React.ComponentType<{ params: Record<string, string | undefined> }>;
      }>
    )();
    // framework mode passes `params` to a route component; the memory router does not
    const Page = mod.default;
    return {
      Component: () => <Page params={useParams()} />,
    };
  };
  return [
    { index: true, lazy: lazyOf("introduction") },
    {
      path: "app",
      lazy: lazyOf("app"),
      children: [
        { index: true, lazy: lazyOf("app-index") },
        { path: ":id", lazy: lazyOf("app-case") },
      ],
    },
    {
      path: "knowledge",
      lazy: lazyOf("knowledge-layout"),
      children: [
        { index: true, lazy: lazyOf("knowledge") },
        { path: "theory", lazy: lazyOf("theory") },
        { path: "methods", lazy: lazyOf("methods") },
        { path: "methods/:slug", lazy: lazyOf("method") },
        { path: "results", lazy: lazyOf("results") },
        { path: "studio", lazy: lazyOf("studio") },
        { path: "studio/runs", lazy: lazyOf("studio-runs") },
        { path: "studio/gpu", lazy: lazyOf("studio-gpu") },
      ],
    },
    { path: "cases/*", lazy: lazyOf("legacy") },
    { path: "theory/*", lazy: lazyOf("legacy") },
    { path: "methods/*", lazy: lazyOf("legacy") },
    { path: "results/*", lazy: lazyOf("legacy") },
    { path: "studio/*", lazy: lazyOf("legacy") },
  ];
}

describe("FR-018-97 · every listed route renders without an error", () => {
  const pages = [...STATIC, ...OLD, "/app/A1", "/app/E2", "/knowledge/methods/m01"];
  for (const path of pages) {
    it(`FR-018-97 · ${path} renders`, async () => {
      vi.stubGlobal(
        "fetch",
        vi.fn(async () => ({ ok: false, json: async () => null, text: async () => "" })),
      );
      await i18n.changeLanguage("en");
      const errors = vi.spyOn(console, "error").mockImplementation(() => undefined);
      const router = createMemoryRouter(tree(), { initialEntries: [path] });
      render(
        <I18nextProvider i18n={i18n}>
          <RouterProvider router={router} />
        </I18nextProvider>,
      );
      await vi.waitFor(() => expect(router.state.initialized).toBe(true), { timeout: 30000 });
      await vi.waitFor(() => expect(document.body.textContent?.length ?? 0).toBeGreaterThan(0), {
        timeout: 8000,
      });
      expect(router.state.errors ?? null, "the route threw").toBeNull();
      expect(screen.queryByText(/unexpected application error/i)).toBeNull();
      const thrown = errors.mock.calls.filter((c) => /Error: (?!.*(act\())/.test(String(c[0])));
      expect(thrown.map((c) => String(c[0]).slice(0, 120))).toEqual([]);
    }, 60000);
  }
});

describe("FR-018-97 · the build wrapper tells a transport failure from a render failure", () => {
  it("FR-018-97 · the failures of the saturated builds (an empty message after the path, a timeout) are transient", () => {
    expect(
      isTransientPrerenderFailure(
        "Error: Prerender: Request failed for /knowledge/theory/: \n    at defaultHandleError",
      ),
    ).toBe(true);
    expect(isTransientPrerenderFailure("Error: Prerender: Request failed for /knowledge/methods/: \n")).toBe(
      true,
    );
    expect(
      isTransientPrerenderFailure(
        "Error: Prerender: Request timed out for /app/A1/: The operation was aborted",
      ),
    ).toBe(true);
    expect(
      isTransientPrerenderFailure(
        "Error: Prerender: Request failed for /app/: connect ECONNREFUSED 127.0.0.1:4173",
      ),
    ).toBe(true);
    expect(isTransientPrerenderFailure("Error: Prerender: Request failed for /app/: socket hang up")).toBe(
      true,
    );
  });
  it("FR-018-97 · an error status of the server, a type error and a missing file are never retried", () => {
    expect(
      isTransientPrerenderFailure("Error: Prerender: Request failed for /app/A1/: 500 Internal Server Error"),
    ).toBe(false);
    expect(isTransientPrerenderFailure("Error: Prerender: Request failed for /app/A1/: 404 Not Found")).toBe(
      false,
    );
    expect(isTransientPrerenderFailure("error TS2345: Argument of type")).toBe(false);
    expect(isTransientPrerenderFailure("")).toBe(false);
  });
});
