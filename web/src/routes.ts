import { index, type RouteConfig, route } from "@react-router/dev/routes";

export default [
  // The root is the Introduction (executive view first).
  index("routes/introduction.tsx"),
  // The App: the case rail beside every case; `/app` is the overview, `/app/<id>/` a case (FR-018-88).
  route("app", "routes/app.tsx", [index("routes/app-index.tsx"), route(":id", "routes/app-case.tsx")]),
  // Knowledge: reference, theory, methods, results and studio under one sub-navigation (FR-018-91).
  route("knowledge", "routes/knowledge-layout.tsx", [
    index("routes/knowledge.tsx"),
    route("theory", "routes/theory.tsx"),
    route("methods", "routes/methods.tsx"),
    route("methods/:slug", "routes/method.tsx"),
    // How each case was computed: what the App leaves out (FR-018-102).
    route("cases/:id", "routes/knowledge-case.tsx"),
    route("results", "routes/results.tsx"),
    route("studio", "routes/studio.tsx"),
    route("studio/tools/:toolId", "routes/studio-tool.tsx"),
    route("studio/runs", "routes/studio-runs.tsx"),
    route("studio/runs/:runId", "routes/studio-run.tsx"),
    route("studio/gpu", "routes/studio-gpu.tsx"),
  ]),
  // The old addresses redirect (FR-018-90).
  route("cases/*", "routes/legacy.tsx", { id: "legacy-cases" }),
  route("theory/*", "routes/legacy.tsx", { id: "legacy-theory" }),
  route("methods/*", "routes/legacy.tsx", { id: "legacy-methods" }),
  route("results/*", "routes/legacy.tsx", { id: "legacy-results" }),
  route("studio/*", "routes/legacy.tsx", { id: "legacy-studio" }),
  // Unlisted sandbox of the interactive chart (driven by the browser tests, not linked from the navigation).
  route("charts", "routes/charts.tsx"),
  // Unlisted runner of the browser parity tests (engine fixtures run in the page, DC-018-04).
  route("parity", "routes/parity.tsx"),
  route("*", "routes/not-found.tsx"),
] satisfies RouteConfig;
