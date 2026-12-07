// T-018-125 [red] · FR-018-103: the frame viewer draws a trained model's recorded predictions on the frames of a published run: boxes with class and score,
// masks as a translucent layer, the ground truth in a second style the visitor toggles, a score threshold, and a slot `onRunInBrowser(image)` that an
// in-browser engine fills to rerun the same frame live. It reads a COCO results file plus the instances file (images, annotations) of the run, whole or not
// at all. Oracles: the COCO conventions (bbox is x, y, width, height in pixels of the image; results carry a score and a category id) and the contracts
// coco-instances.schema.json and detection-eval.schema.json; fixture files written by hand.
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { renderApp } from "~/test-support/render";
import { categoryColour, readOverlayRun } from "./cocoOverlay";
import { FrameViewer } from "./FrameViewer";
import { ModelResults } from "./ModelResults";
import { registerRunInBrowser, runInBrowserFor } from "./runInBrowser";

const BASE = "/assets/runs/20261203T000000Z-b2-detector/";
const categories = [
  { id: 1, name: "haul_truck" },
  { id: 2, name: "shovel" },
  { id: 3, name: "light_vehicle" },
  { id: 4, name: "person" },
  { id: 5, name: "boulder" },
];
const poly = [10, 10, 60, 10, 60, 40, 10, 40];
const instances = {
  images: [
    { id: 1, file_name: "frames/f1.png", width: 320, height: 200 },
    { id: 2, file_name: "frames/f2.png", width: 320, height: 200 },
  ],
  categories,
  annotations: [
    {
      id: 1,
      image_id: 1,
      category_id: 1,
      bbox: [10, 10, 50, 30],
      segmentation: [poly],
      area: 1500,
      iscrowd: 0,
    },
    {
      id: 2,
      image_id: 2,
      category_id: 2,
      bbox: [100, 50, 40, 40],
      segmentation: [[100, 50, 140, 50, 140, 90, 100, 90]],
      area: 1600,
      iscrowd: 0,
    },
  ],
};
const results = [
  { image_id: 1, category_id: 1, bbox: [12, 11, 48, 29], score: 0.92, segmentation: [poly] },
  { image_id: 1, category_id: 4, bbox: [200, 100, 20, 40], score: 0.1 },
  { image_id: 2, category_id: 2, bbox: [101, 52, 38, 38], score: 0.8 },
];

describe("FR-018-103 · reading a run", () => {
  it("FR-018-103 · a valid pair gives the frames with their urls, the predictions and the ground truth by image", () => {
    const run = readOverlayRun(instances, results, BASE);
    expect(run).not.toBeNull();
    expect(run?.images.map((i) => i.url)).toEqual([`${BASE}frames/f1.png`, `${BASE}frames/f2.png`]);
    expect(run?.predictions.get(1)?.map((b) => b.category)).toEqual(["haul_truck", "person"]);
    expect(run?.truth.get(2)?.[0]?.bbox).toEqual([100, 50, 40, 40]);
  });

  it("FR-018-103 · a file that breaks any rule is nothing: a score above 1, an unknown image or class, a box off the frame, a path that leaves the folder", () => {
    const bad = (mut: (r: typeof results, i: typeof instances) => unknown) => {
      const r = JSON.parse(JSON.stringify(results));
      const i = JSON.parse(JSON.stringify(instances));
      const out = mut(r, i) as { results?: unknown; instances?: unknown } | undefined;
      return readOverlayRun(out?.instances ?? i, out?.results ?? r, BASE);
    };
    expect(
      bad((r) => {
        (r[0] as { score: number }).score = 1.5;
      }),
    ).toBeNull();
    expect(
      bad((r) => {
        (r[0] as { image_id: number }).image_id = 99;
      }),
    ).toBeNull();
    expect(
      bad((r) => {
        (r[0] as { category_id: number }).category_id = 77;
      }),
    ).toBeNull();
    expect(
      bad((r) => {
        (r[0] as { bbox: number[] }).bbox = [0, 0, 99999, 5];
      }),
    ).toBeNull();
    expect(
      bad((_, i) => {
        i.images[0]!.file_name = "../outside.png";
      }),
    ).toBeNull();
    expect(bad(() => ({ results: { not: "an array" } }))).toBeNull();
    expect(readOverlayRun(null, results, BASE)).toBeNull();
    expect(readOverlayRun(instances, results, BASE)).not.toBeNull();
  });

  it("FR-018-103 · a class has one stable colour, and classes differ", () => {
    expect(categoryColour(1)).toBe(categoryColour(1));
    expect(new Set([1, 2, 3, 4, 5].map(categoryColour)).size).toBe(5);
  });
});

const run = readOverlayRun(instances, results, BASE);

describe("FR-018-103 · the viewer", () => {
  it("FR-018-103 · shows the first frame with its predictions above the score threshold, each labelled with class and score, and nothing of the ground truth", async () => {
    const { container } = await renderApp(<FrameViewer run={run!} producer="Detected with D-FINE-N" />);
    const img = container.querySelector("img") as HTMLImageElement;
    expect(img.getAttribute("src")).toBe(`${BASE}frames/f1.png`);
    expect(img.getAttribute("width")).toBe("320");
    const preds = container.querySelectorAll('[data-kind="prediction"]');
    expect(preds).toHaveLength(1);
    expect(
      container.querySelector('[data-kind="prediction"] text, text[data-kind="label"]')?.textContent,
    ).toBe("haul_truck 0.92");
    expect(container.querySelectorAll('[data-kind="truth"]')).toHaveLength(0);
    expect(container.querySelector("svg")?.getAttribute("role")).toBe("img");
    expect(container.querySelector("[data-producer]")?.textContent).toBe("Detected with D-FINE-N");
  });

  it("FR-018-103 · the mask is a translucent polygon, and the ground truth appears in a second style when the visitor asks", async () => {
    const { container } = await renderApp(<FrameViewer run={run!} />);
    const mask = container.querySelector('polygon[data-kind="mask"]') as SVGElement;
    expect(mask).not.toBeNull();
    expect(Number(mask.getAttribute("fill-opacity"))).toBeGreaterThan(0);
    expect(Number(mask.getAttribute("fill-opacity"))).toBeLessThan(0.6);
    fireEvent.click(screen.getByRole("checkbox", { name: /ground truth/i }));
    const truth = container.querySelector('[data-kind="truth"]') as SVGElement;
    expect(truth).not.toBeNull();
    expect(truth.getAttribute("stroke-dasharray")).toBeTruthy();
    const pred = container.querySelector('rect[data-kind="prediction"]') as SVGElement;
    expect(pred.getAttribute("stroke-dasharray")).toBeNull();
    fireEvent.click(screen.getByRole("checkbox", { name: /masks/i }));
    expect(container.querySelector('polygon[data-kind="mask"]')).toBeNull();
  });

  it("FR-018-103 · lowering the score threshold shows the weak prediction, and the next frame shows its own boxes", async () => {
    const { container } = await renderApp(<FrameViewer run={run!} />);
    fireEvent.change(screen.getByRole("slider", { name: /score/i }), { target: { value: "0.05" } });
    expect(container.querySelectorAll('[data-kind="prediction"]')).toHaveLength(2);
    fireEvent.click(screen.getByRole("button", { name: /next/i }));
    expect((container.querySelector("img") as HTMLImageElement).getAttribute("src")).toBe(
      `${BASE}frames/f2.png`,
    );
    expect(container.querySelectorAll('[data-kind="prediction"]')).toHaveLength(1);
    expect(container.querySelector('[data-kind="label"]')?.textContent).toBe("shovel 0.80");
  });

  it("FR-018-103 · without a slot there is no Run in your browser button; with one it reruns the shown frame and draws the live boxes in a third style", async () => {
    const without = await renderApp(<FrameViewer run={run!} />);
    expect(screen.queryByRole("button", { name: /run in your browser/i })).toBeNull();
    without.unmount();
    const live = vi.fn(async (image: { id: number }) => [
      {
        categoryId: 1,
        category: "haul_truck",
        bbox: [14, 12, 45, 28] as [number, number, number, number],
        score: 0.9,
        image: image.id,
      },
    ]);
    const { container } = await renderApp(<FrameViewer run={run!} onRunInBrowser={live as never} />);
    fireEvent.click(screen.getByRole("button", { name: /run in your browser/i }));
    await waitFor(() => expect(container.querySelector('[data-kind="live"]')).not.toBeNull());
    expect(live).toHaveBeenCalledTimes(1);
    const frame = live.mock.calls[0]?.[0] as { id: number } | undefined;
    expect(frame?.id).toBe(1);
    expect(container.querySelector('[data-kind="live"]')?.getAttribute("stroke-dasharray")).toBeTruthy();
  });

  it("FR-018-103 · an engine that fails says so in one line and keeps the recorded predictions", async () => {
    const { container } = await renderApp(
      <FrameViewer
        run={run!}
        onRunInBrowser={async () => {
          throw new Error("the model could not start");
        }}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: /run in your browser/i }));
    expect((await screen.findByRole("alert")).textContent).toContain("the model could not start");
    expect(container.querySelectorAll('[data-kind="prediction"]')).toHaveLength(1);
  });

  it("FR-018-103 · the labels are Spanish in Spanish", async () => {
    await renderApp(<FrameViewer run={run!} />, { lang: "es" });
    expect(screen.getByRole("checkbox", { name: /verdad de terreno/i })).toBeTruthy();
    expect(screen.getByRole("checkbox", { name: /máscaras/i })).toBeTruthy();
  });
});

describe("FR-018-103 · the slot registry and the model results of a case", () => {
  it("FR-018-103 · an engine registers for a case, and the viewer of that case finds it", () => {
    expect(runInBrowserFor("B2")).toBeNull();
    const fn = async () => [];
    registerRunInBrowser("B2", fn);
    expect(runInBrowserFor("B2")).toBe(fn);
    registerRunInBrowser("B2", null);
    expect(runInBrowserFor("B2")).toBeNull();
  });

  afterEach(() => vi.unstubAllGlobals());

  it("FR-018-103 · a case with COCO results published shows its frame viewer; a case without any shows nothing at all", async () => {
    const record = {
      id: "b2-coco-results",
      run_id: "20261203T000000Z-b2-detector",
      git_sha: "a".repeat(40),
      path: "assets/runs/20261203T000000Z-b2-detector/coco-results.json",
      bytes: 10,
      sha256: "1".repeat(64),
      kind: "table",
      producer: { tool: "d-fine", stage: { id: "s50_evaluate" } },
      inputs: [],
      cases: ["B2"],
      lane: "static",
    };
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        const u = String(url);
        const doc = u.endsWith("coco-results.json")
          ? results
          : u.endsWith("coco-instances.json")
            ? instances
            : null;
        return { ok: doc !== null, json: async () => doc };
      }),
    );
    const none = await renderApp(<ModelResults caseId="A1" artefacts={[record as never]} />);
    expect(none.container.innerHTML).toBe("");
    none.unmount();
    await renderApp(<ModelResults caseId="B2" artefacts={[record as never]} />);
    const section = await screen.findByTestId("showcase-models");
    await waitFor(() => expect(within(section).getAllByRole("img").length).toBeGreaterThan(0));
    expect(section.querySelector('[data-visual="detection"]')).not.toBeNull();
  });
});
